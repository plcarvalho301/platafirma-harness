"""Percurso em largura de um site sem API, com cortesia, checkpoint e grafo JSONL.

Visita páginas por HTTP sob a guarda única de rede, esperando intervalo mínimo
entre pedidos ao mesmo host sobre uma única conexão keep-alive por host,
consultando HEAD em links de arquivo (com leitura parcial GET de até 4 KiB
quando HEAD falha), descobrindo URLs por sitemap (`.xml` e `.xml.gz`) e links
internos, tentando segunda tentativa pelo navegador quando 403/503/queda barra
página ou sitemap (dentro da cota por host), marcando quase-duplicatas no mesmo
trabalho, emitindo checkpoint serializável em JSON para retomada e parada
cooperativa, e gravando o grafo completo em `grafo.jsonl` (2026.4473.r4, r10,
r11, r16, r17; #4849 t4).
"""

from __future__ import annotations

import contextlib
import heapq
import json
import re
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urldefrag, urlsplit

from . import duplicata as D
from . import extrator
from . import manifesto as M
from . import robots as R
from .deposito import gravar_bytes_atomico
from .envelope import FalhaFonte, UsoInvalido
from .guarda import ProxyLocalGuarda, RegistradorConexao, UrlRecusada, criar_transporte_guarda, verifica_url
from .prazo import CONEXAO_S, PRAZO_TOTAL_S

if TYPE_CHECKING:
    from .memoria import RegistroTrabalho

INTERVALO_PADRAO_S = 0.2
PROFUNDIDADE_PADRAO = 3
TETO_PADRAO = 100
TIMEOUT_PERCURSO_S = 20.0
# Abaixo do TIMEOUT_HTTP_S (42 s) do cliente fino em pesquisa/atos.py (DT #1796),
# deixando folga para gravar grafo.jsonl e responder antes de o cliente desistir.
PRAZO_TOTAL_PERCURSO_S = PRAZO_TOTAL_S

VERSAO_CHECKPOINT = 1
CHECKPOINT_CADA_PAGINAS = 5
CHECKPOINT_CADA_SEGUNDOS = 5.0
_PRIO_TUPLA_LEN = 6
_ENTRADA_FILA_LEN = 4


class _PrazoPercursoEsgotado(Exception):
    """Sinal interno para encerrar o percurso dentro do prazo total."""


class _ParadaPercursoSolicitada(Exception):
    """Sinal interno para parada cooperativa por cancelamento ou SIGTERM."""


MAX_REDIRECIONAMENTOS = 10
MAX_SITEMAPS = 8
MAX_URLS_SITEMAP = 5_000
MIN_TETO_ARQUIVOS = 200
MAX_BYTES_LEITURA_PARCIAL = 4096
MAX_RETRY_AFTER_PERCURSO_S = 30.0

_HTTP_OK_MIN = 200
_HTTP_OK_MAX = 300
_HTTP_REDIRECT_MAX = 400
_HTTP_429 = 429
_HTTP_503 = 503
_CODIGOS_REDIRECT = frozenset({301, 302, 303, 307, 308})
_RE_CONTENT_RANGE = re.compile(r"bytes\s+\d+-\d+/(\d+)", re.IGNORECASE)
_EXTS_ARQUIVO = frozenset(
    {
        ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
        ".odt", ".ods", ".odp", ".rtf", ".csv", ".tsv",
        ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".epub",
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".bmp", ".tif", ".tiff",
        ".mp3", ".mp4", ".ogg", ".wav", ".webm", ".avi", ".mov",
        ".exe", ".msi", ".dmg", ".apk", ".iso",
    }
)
_RE_SEGMENTO_ARQUIVO_CMS = re.compile(
    r"\.(?:pdf|docx?|xlsx?|pptx?|odt|ods|odp|zip|csv|epub|png|jpe?g|gif|webp|svg)/(?:@@download|view|download)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ConfigPercurso:
    """Parâmetros de entrada do ato `percorrer`."""

    semente: str
    dominios: tuple[str, ...] = ()
    profundidade_max: int = PROFUNDIDADE_PADRAO
    teto: int = TETO_PADRAO
    intervalo_s: float = INTERVALO_PADRAO_S
    prazo_total_s: float | None = PRAZO_TOTAL_PERCURSO_S


@dataclass(frozen=True)
class OpcoesRede:
    """Pontos de injeção de rede, navegador e memória para execução e testes."""

    requisitor: Callable[[str, str], extrator.Resposta] | None = None
    transport_por_host: Callable[[str], Any] | None = None
    guarda_resolvedor: Callable[[str], list[str]] | None = None
    dormir: Callable[[float], None] = time.sleep
    relogio_mono: Callable[[], float] = time.monotonic
    derivador: Callable[[str, str], dict[str, str]] | None = None
    proxy_local: ProxyLocalGuarda | None = None
    cota_navegador: extrator.CotaNavegador | None = None
    renderizador: extrator.Renderizador | None = None
    memoria: RegistroTrabalho | None = None


def eh_link_de_arquivo(url: str) -> bool:
    """Identifica links de arquivo/mídia (incluindo rotas `/@@download/` e `/@@images/` do Plone)."""
    caminho = (urlsplit(url).path or "").lower()
    if not caminho or caminho.endswith((".xml", ".xml.gz")):
        return False
    if "/@@download/" in caminho or "/@@images/" in caminho or caminho.endswith("/@@download"):
        return True
    if _RE_SEGMENTO_ARQUIVO_CMS.search(caminho):
        return True
    sufixo = Path(caminho.rstrip("/")).suffix.lower()
    return sufixo in _EXTS_ARQUIVO


def _normalizar_host(host: str) -> str:
    limpo = host.strip().lower().rstrip(".")
    if "://" in limpo:
        limpo = (urlsplit(limpo).hostname or "").lower().rstrip(".")
    return limpo.split("/", 1)[0].split(":", 1)[0]


def _validar_config(cfg: ConfigPercurso) -> tuple[str, frozenset[str], str]:
    if cfg.profundidade_max < 0:
        raise UsoInvalido("profundidade-negativa")
    if cfg.teto < 1:
        raise UsoInvalido("teto-invalido")
    if cfg.intervalo_s < 0:
        raise UsoInvalido("intervalo-negativo")
    if cfg.prazo_total_s is not None and cfg.prazo_total_s <= 0:
        raise UsoInvalido("prazo-total-invalido")

    semente_limpa = urldefrag((cfg.semente or "").strip())[0]
    partes = urlsplit(semente_limpa)
    esquema = (partes.scheme or "").lower()
    host_semente = (partes.hostname or "").lower().rstrip(".")
    if esquema not in ("http", "https") or not host_semente:
        raise UsoInvalido("semente-invalida")

    if cfg.dominios:
        brutos = [p.strip() for item in cfg.dominios for p in item.split(",")]
        if any(not b for b in brutos):
            raise UsoInvalido("dominio-vazio")
        dominios = frozenset(_normalizar_host(b) for b in brutos if _normalizar_host(b))
    else:
        dominios = frozenset({host_semente})

    if host_semente not in dominios:
        raise UsoInvalido("semente-fora-dos-dominios")

    caminho_base = partes.path.rstrip("/")
    prefixo = f"{esquema}://{partes.netloc.lower()}{caminho_base}" if caminho_base else ""
    return semente_limpa, dominios, prefixo


def _chave_origem(url: str) -> tuple[str, str, str]:
    p = urlsplit(url)
    esquema = (p.scheme or "https").lower()
    host = (p.hostname or "").lower().rstrip(".")
    netloc = (p.netloc or host).lower()
    return esquema, host, netloc


def _tamanho_content_range(valor: str | None) -> int | None:
    if not valor:
        return None
    m = _RE_CONTENT_RANGE.search(valor)
    return int(m.group(1)) if m else None


class _ControladorCortesia:
    """Mantém 1 conexão HTTP por host, intervalo mínimo, cota de navegador e guarda única."""

    def __init__(
        self,
        intervalo_s: float,
        dominios: frozenset[str],
        rede: OpcoesRede,
        *,
        registrar_conexao: RegistradorConexao | None = None,
        trabalho: str | None = None,
    ) -> None:
        self.intervalo_s = intervalo_s
        self.dominios = dominios
        self.rede = rede
        self.registrar_conexao = registrar_conexao
        self.trabalho = trabalho
        self.deve_parar: threading.Event | None = None
        self.clientes_host: dict[str, Any] = {}
        self.conexoes_criadas: dict[str, int] = {}
        self.ultimo_pedido: dict[str, float] = {}
        self.robots_por_host: dict[str, R.PoliticaRobots] = {}
        self.esperas: list[dict[str, Any]] = []
        self.pedidos_feitos: list[dict[str, Any]] = []
        self.retry_after_usado: set[str] = set()
        self.hosts_limite_taxa: set[str] = set()
        self._inicio_mono = rede.relogio_mono()
        self._prazo_fim: float | None = None

    def definir_prazo(self, prazo_total_s: float | None) -> None:
        if prazo_total_s is None:
            self._prazo_fim = None
            return
        self._prazo_fim = self._inicio_mono + float(prazo_total_s)

    def definir_parada(self, deve_parar: threading.Event | None) -> None:
        self.deve_parar = deve_parar

    def parada_solicitada(self) -> bool:
        return self.deve_parar is not None and self.deve_parar.is_set()

    def tempo_restante(self) -> float | None:
        if self._prazo_fim is None:
            return None
        return max(0.0, self._prazo_fim - self.rede.relogio_mono())

    def prazo_esgotado(self) -> bool:
        resta = self.tempo_restante()
        return resta is not None and resta <= 0.0

    def exigir_prazo(self) -> float | None:
        if self.parada_solicitada():
            raise _ParadaPercursoSolicitada()
        resta = self.tempo_restante()
        if resta is not None and resta <= 0.0:
            raise _PrazoPercursoEsgotado()
        return resta

    def _dormir_cooperativo(self, segundos: float) -> None:
        if self.deve_parar is not None and self.rede.dormir is time.sleep:
            if self.deve_parar.wait(segundos):
                raise _ParadaPercursoSolicitada()
            return
        self.rede.dormir(segundos)
        if self.parada_solicitada():
            raise _ParadaPercursoSolicitada()

    def _timeout_pedido(self) -> Any:
        import httpx

        resta = self.exigir_prazo()
        if resta is None:
            return httpx.Timeout(TIMEOUT_PERCURSO_S, connect=CONEXAO_S)
        limite = max(0.05, min(TIMEOUT_PERCURSO_S, resta))
        return httpx.Timeout(limite, connect=min(CONEXAO_S, limite))

    def fechar(self) -> None:
        for cli in self.clientes_host.values():
            cli.close()
        self.clientes_host.clear()

    def navegador_habilitado(self) -> bool:
        return self.rede.renderizador is not None or (
            self.rede.proxy_local is not None and self.rede.cota_navegador is not None
        )

    def verifica_guarda(self, url: str) -> None:
        try:
            verifica_url(
                url,
                resolvedor=self.rede.guarda_resolvedor,
                registrar_conexao=self.registrar_conexao,
                trabalho=self.trabalho,
            )
        except UrlRecusada as rec:
            raise FalhaFonte(f"guarda-de-rede:{rec.causa}") from rec

    def _obter_pool_host(self, host: str) -> Any:
        import httpx

        if host in self.clientes_host:
            return self.clientes_host[host]
        limites = httpx.Limits(max_connections=1, max_keepalive_connections=1)
        if self.rede.transport_por_host:
            transport = self.rede.transport_por_host(host)
        else:
            transport = criar_transporte_guarda(
                resolvedor=self.rede.guarda_resolvedor,
                registrar_conexao=self.registrar_conexao,
                trabalho=self.trabalho,
                limits=limites,
            )
        novo = httpx.Client(
            timeout=httpx.Timeout(TIMEOUT_PERCURSO_S, connect=CONEXAO_S),
            follow_redirects=False,
            trust_env=False,
            limits=limites,
            transport=transport,
            headers={"User-Agent": M.UA, "Accept": "*/*"},
        )
        self.clientes_host[host] = novo
        self.conexoes_criadas[host] = self.conexoes_criadas.get(host, 0) + 1
        return novo

    def _intervalo_do_host(self, host: str) -> float:
        pol = self.robots_por_host.get(host)
        if pol and pol.crawl_delay is not None:
            return max(self.intervalo_s, pol.crawl_delay)
        return self.intervalo_s

    def _aguardar_cortesia(self, host: str) -> None:
        anterior = self.ultimo_pedido.get(host)
        if anterior is None:
            return
        exigido = self._intervalo_do_host(host)
        restante = exigido - (self.rede.relogio_mono() - anterior)
        if restante > 0:
            resta_prazo = self.exigir_prazo()
            if resta_prazo is not None and restante >= resta_prazo:
                raise _PrazoPercursoEsgotado()
            self.esperas.append({"host": host, "segundos": round(restante, 4)})
            self._dormir_cooperativo(restante)

    def _ler_stream_http(
        self, r: Any, metodo: str, url: str, max_bytes: int | None
    ) -> extrator.Resposta:
        hora = M.agora_utc()
        corpo = bytearray()
        if metodo != "HEAD" and r.status_code not in _CODIGOS_REDIRECT:
            for pedaco in r.iter_bytes():
                if self.parada_solicitada():
                    raise _ParadaPercursoSolicitada()
                if self.prazo_esgotado():
                    raise _PrazoPercursoEsgotado()
                corpo.extend(pedaco)
                if max_bytes is not None and len(corpo) >= max_bytes:
                    del corpo[max_bytes:]
                    break
                if len(corpo) > extrator.TETO_BYTES:
                    raise FalhaFonte("corpo-acima-do-teto", status=r.status_code)
        return extrator.Resposta(
            corpo=bytes(corpo),
            status=r.status_code,
            cabecalhos=list(r.headers.multi_items()),
            url_pedida=url,
            url_final=str(r.url),
            hora=hora,
        )

    def _um_hop(
        self,
        metodo: str,
        url: str,
        *,
        headers_extra: dict[str, str] | None = None,
        max_bytes: int | None = None,
    ) -> extrator.Resposta:
        import httpx

        self.exigir_prazo()
        _, host, _ = _chave_origem(url)
        if self.rede.requisitor is not None or self.rede.transport_por_host is not None:
            self.verifica_guarda(url)
        self._aguardar_cortesia(host)
        self.exigir_prazo()
        self.pedidos_feitos.append({"metodo": metodo, "url": url, "host": host})
        try:
            if self.rede.requisitor is not None:
                resp = self.rede.requisitor(metodo, url)
                if max_bytes is not None and len(resp.corpo) > max_bytes:
                    resp = extrator.Resposta(
                        corpo=resp.corpo[:max_bytes],
                        status=resp.status,
                        cabecalhos=resp.cabecalhos,
                        url_pedida=resp.url_pedida,
                        url_final=resp.url_final,
                        hora=resp.hora,
                        redirecionamentos=resp.redirecionamentos,
                    )
            else:
                cli = self._obter_pool_host(host)
                with cli.stream(metodo, url, headers=headers_extra, timeout=self._timeout_pedido()) as r:
                    resp = self._ler_stream_http(r, metodo, url, max_bytes)
        except UrlRecusada as rec:
            raise FalhaFonte(f"guarda-de-rede:{rec.causa}") from rec
        except httpx.HTTPError as exc:
            if self.parada_solicitada():
                raise _ParadaPercursoSolicitada() from None
            if isinstance(exc, httpx.TimeoutException) and self.prazo_esgotado():
                raise _PrazoPercursoEsgotado() from None
            raise FalhaFonte(f"rede:{type(exc).__name__}", detalhe=str(exc)[:200]) from exc
        finally:
            self.ultimo_pedido[host] = self.rede.relogio_mono()
        return resp

    def garantir_robots(self, url: str) -> R.PoliticaRobots:
        esquema, host, netloc = _chave_origem(url)
        existente = self.robots_por_host.get(host)
        if existente is not None:
            return existente
        url_rob = f"{esquema}://{netloc}/robots.txt"
        self.verifica_guarda(url_rob)
        atual = url_rob
        resp: extrator.Resposta | None = None
        try:
            for _ in range(MAX_REDIRECIONAMENTOS + 1):
                r = self._um_hop("GET", atual)
                loc = r.cabecalho("location")
                if r.status in _CODIGOS_REDIRECT and loc and loc.strip():
                    from urllib.parse import urljoin

                    atual = urljoin(atual, loc.strip())
                    continue
                resp = r
                break
        except FalhaFonte:
            pol_erro = R.analisa_robots("", status=None, host=host)
            self.robots_por_host[host] = pol_erro
            return pol_erro

        if resp is None:
            pol_vazia = R.analisa_robots("", status=None, host=host)
            self.robots_por_host[host] = pol_vazia
            return pol_vazia
        texto, _ = extrator.decodifica(resp.corpo, resp.cabecalho("content-type"), html=False)
        pol = R.analisa_robots(texto, status=resp.status, host=host)
        self.robots_por_host[host] = pol
        return pol

    def pode_buscar(self, url: str) -> tuple[bool, str | None]:
        del url
        return True, None

    def pedir(
        self,
        metodo: str,
        url: str,
        *,
        exigir_dominio: bool = True,
        headers_extra: dict[str, str] | None = None,
        max_bytes: int | None = None,
    ) -> extrator.Resposta:
        from urllib.parse import urljoin

        saltos: list[dict[str, Any]] = []
        atual = url
        for _ in range(MAX_REDIRECIONAMENTOS + 1):
            _, host_atual, _ = _chave_origem(atual)
            if exigir_dominio and host_atual not in self.dominios:
                raise FalhaFonte("redirecionamento-fora-do-dominio", destino=atual)
            r = self._um_hop(metodo, atual, headers_extra=headers_extra, max_bytes=max_bytes)
            if r.status in _CODIGOS_REDIRECT:
                loc = r.cabecalho("location")
                if not loc or not loc.strip():
                    raise FalhaFonte("redirecionamento-sem-destino", status=r.status)
                destino = urldefrag(urljoin(atual, loc.strip()))[0]
                saltos.append({"status": r.status, "de": atual, "para": destino})
                atual = destino
                continue
            return extrator.Resposta(
                corpo=r.corpo,
                status=r.status,
                cabecalhos=r.cabecalhos,
                url_pedida=url,
                url_final=atual,
                hora=r.hora,
                redirecionamentos=saltos,
            )
        raise FalhaFonte("redirecionamentos-demais", redirecionamentos=len(saltos))

    def tentar_retry_after(self, host: str, resp: extrator.Resposta) -> bool:
        """Espera Retry-After até 30 s uma vez por host; na segunda marca limite-de-taxa."""
        if host in self.retry_after_usado:
            self.hosts_limite_taxa.add(host)
            return False
        retry_s = extrator.parsear_retry_after(resp.cabecalho("retry-after"))
        espera = min(MAX_RETRY_AFTER_PERCURSO_S, retry_s if retry_s is not None else 0.0)
        self.retry_after_usado.add(host)
        if espera > 0:
            resta_prazo = self.exigir_prazo()
            if resta_prazo is not None and espera >= resta_prazo:
                raise _PrazoPercursoEsgotado()
            self.esperas.append({"host": host, "segundos": round(espera, 4), "retry_after": True})
            self._dormir_cooperativo(espera)
        return True

    def renderizar_segunda_tentativa(self, url: str) -> tuple[dict[str, Any] | None, str]:
        """Tenta segunda tentativa pelo navegador dentro da cota; devolve (resultado, marca)."""
        if not self.navegador_habilitado():
            return None, ""
        resta_prazo = self.exigir_prazo()
        _, host, _ = _chave_origem(url)
        prazo_render = extrator.TIMEOUT_RENDER_S
        if self.rede.cota_navegador is not None:
            vaga = self.rede.cota_navegador.pedir_vaga(host)
            if vaga is None:
                return None, "cota-esgotada"
            prazo_render = vaga
        if resta_prazo is not None:
            prazo_render = min(prazo_render, max(0.1, resta_prazo))
        if self.rede.renderizador is not None:
            return self.rede.renderizador(url), "navegador"
        res = extrator._renderizador_crawl4ai(
            url,
            prazo_s=prazo_render,
            proxy_local=self.rede.proxy_local,
            trabalho=self.trabalho or "percorrer",
            guarda_resolvedor=self.rede.guarda_resolvedor,
            registrar_conexao=self.registrar_conexao,
            capturar_tela=False,
        )
        return res, "navegador"


_FATIA_FILHOS_CONTEUDO = 6
_PrioFila = tuple[int, int, int, int, int, int]


def _variantes_barra(url: str) -> tuple[str, ...]:
    partes = urlsplit(url)
    if partes.query or not partes.path or partes.path == "/":
        return (url,)
    sem_barra = url.rstrip("/")
    return (url, sem_barra) if url.endswith("/") else (url, f"{url}/")


@dataclass
class _EstadoGrafo:
    dominios: frozenset[str]
    prefixo_semente: str
    urls_sitemap: set[str] = field(default_factory=set)
    sitemaps_lidos: list[dict[str, Any]] = field(default_factory=list)
    nos_por_id: dict[str, dict[str, Any]] = field(default_factory=dict)
    alias_para_no: dict[str, str] = field(default_factory=dict)
    chaves_pagina_conhecida: dict[str, str] = field(default_factory=dict)
    hashes_expandidos: set[str] = field(default_factory=set)
    arestas: list[dict[str, Any]] = field(default_factory=list)
    fila: list[tuple[int, _PrioFila, int, str]] = field(default_factory=list)
    melhor_prof_enfileirada: dict[str, int] = field(default_factory=dict)
    melhor_prof_conteudo: dict[str, int] = field(default_factory=dict)
    melhor_prioridade: dict[str, _PrioFila] = field(default_factory=dict)
    enfileiradas_sitemap: set[str] = field(default_factory=set)
    visitadas_get: set[str] = field(default_factory=set)
    arquivos_checados: set[str] = field(default_factory=set)
    seq: int = 0
    paginas_get: int = 0
    bateu_teto: bool = False
    bateu_profundidade: bool = False
    bateu_prazo: bool = False
    bateu_parada: bool = False
    sitemaps_descobertos: bool = False

    def escopo_fora(self, url: str) -> int:
        return 0 if (self.prefixo_semente and url.startswith(self.prefixo_semente)) else 1

    def registrar_pagina_conhecida(self, forma: str, chave_no: str) -> None:
        self.alias_para_no[forma] = chave_no
        for var in _variantes_barra(forma):
            self.chaves_pagina_conhecida.setdefault(var, chave_no)

    def enfileirar_clique(
        self,
        url: str,
        prof: int,
        *,
        prof_ed: int | None = None,
        ordem_ed: int = 0,
    ) -> None:
        prof_ant = self.melhor_prof_enfileirada.get(url)
        prof_min = prof if prof_ant is None or prof < prof_ant else prof_ant
        self.melhor_prof_enfileirada[url] = prof_min

        fora = self.escopo_fora(url)
        ruido = 1 if (urlsplit(url).query or "/resolveuid/" in url) else 0
        if prof_ed is not None:
            ed_ant = self.melhor_prof_conteudo.get(url)
            ed_min = prof_ed if ed_ant is None or prof_ed < ed_ant else ed_ant
            self.melhor_prof_conteudo[url] = ed_min
            direto_semente = ed_min <= 1
            faixa = 0 if direto_semente else (ordem_ed // _FATIA_FILHOS_CONTEUDO)
            ordem_local = 0 if direto_semente else (ordem_ed % _FATIA_FILHOS_CONTEUDO)
            nova_prio: _PrioFila = (
                fora, 0, ed_min + faixa, faixa, ed_min,
                ordem_local + ruido * _FATIA_FILHOS_CONTEUDO,
            )
        else:
            nova_prio = (fora, 1, prof_min, 0, prof_min, ruido)

        prio_ant = self.melhor_prioridade.get(url)
        if prio_ant is not None and prio_ant <= nova_prio:
            return
        self.melhor_prioridade[url] = nova_prio
        self.seq += 1
        heapq.heappush(self.fila, (0, nova_prio, self.seq, url))

    def enfileirar_sitemap(self, url: str, prof_ordem: int) -> None:
        if url in self.melhor_prof_enfileirada or url in self.enfileiradas_sitemap:
            return
        self.enfileiradas_sitemap.add(url)
        fora = self.escopo_fora(url)
        ruido = 1 if urlsplit(url).query else 0
        prio: _PrioFila = (fora, 1, prof_ordem, 0, prof_ordem, ruido)
        self.seq += 1
        heapq.heappush(self.fila, (1, prio, self.seq, url))


@dataclass
class _ContextoPercurso:
    cfg: ConfigPercurso
    trab: M.Trabalho
    cortesia: _ControladorCortesia
    est: _EstadoGrafo
    semente: str = ""
    ao_progredir: Callable[[dict[str, Any], dict[str, Any]], None] | None = None
    ultima_emissao_paginas: int = 0
    ultima_emissao_mono: float = 0.0


def _eh_inteiro(valor: Any) -> bool:
    return isinstance(valor, int) and not isinstance(valor, bool)


def _validar_prio_tupla(bruto: Any) -> _PrioFila:
    if not isinstance(bruto, list) or len(bruto) != _PRIO_TUPLA_LEN or not all(_eh_inteiro(v) for v in bruto):
        raise FalhaFonte("checkpoint-invalido", detalhe="prioridade de fila malformada")
    return (bruto[0], bruto[1], bruto[2], bruto[3], bruto[4], bruto[5])


def _validar_lista_str(dados: dict[str, Any], campo: str) -> list[str]:
    val = dados.get(campo)
    if not isinstance(val, list) or not all(isinstance(item, str) for item in val):
        raise FalhaFonte("checkpoint-invalido", detalhe=f"campo {campo} inválido")
    return list(val)


def _validar_dict_str_str(dados: dict[str, Any], campo: str) -> dict[str, str]:
    val = dados.get(campo)
    if not isinstance(val, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in val.items()):
        raise FalhaFonte("checkpoint-invalido", detalhe=f"campo {campo} inválido")
    return dict(val)


def _validar_dict_str_int(dados: dict[str, Any], campo: str) -> dict[str, int]:
    val = dados.get(campo)
    if not isinstance(val, dict) or not all(isinstance(k, str) and _eh_inteiro(v) for k, v in val.items()):
        raise FalhaFonte("checkpoint-invalido", detalhe=f"campo {campo} inválido")
    return dict(val)


def _validar_lista_dict(dados: dict[str, Any], campo: str) -> list[dict[str, Any]]:
    val = dados.get(campo)
    if not isinstance(val, list) or not all(isinstance(item, dict) for item in val):
        raise FalhaFonte("checkpoint-invalido", detalhe=f"campo {campo} inválido")
    return [dict(item) for item in val]


def _validar_fila_checkpoint(bruto: Any) -> list[tuple[int, _PrioFila, int, str]]:
    if not isinstance(bruto, list):
        raise FalhaFonte("checkpoint-invalido", detalhe="fila ausente ou inválida")
    fila: list[tuple[int, _PrioFila, int, str]] = []
    for item in bruto:
        if not isinstance(item, list) or len(item) != _ENTRADA_FILA_LEN:
            raise FalhaFonte("checkpoint-invalido", detalhe="entrada de fila malformada")
        origem, prio_bruta, seq, url = item
        if not _eh_inteiro(origem) or not _eh_inteiro(seq) or not isinstance(url, str) or not url:
            raise FalhaFonte("checkpoint-invalido", detalhe="tipos inválidos na fila")
        fila.append((origem, _validar_prio_tupla(prio_bruta), seq, url))
    heapq.heapify(fila)
    return fila


def serializar_checkpoint(est: _EstadoGrafo, *, semente: str) -> dict[str, Any]:
    """Serializa `_EstadoGrafo` usando apenas tipos JSON primitivos e listas ordenadas."""
    return {
        "versao": VERSAO_CHECKPOINT,
        "tipo": "percorrer",
        "semente": semente,
        "dominios": sorted(est.dominios),
        "prefixo_semente": est.prefixo_semente,
        "sitemaps_descobertos": bool(est.sitemaps_descobertos),
        "urls_sitemap": sorted(est.urls_sitemap),
        "sitemaps_lidos": list(est.sitemaps_lidos),
        "nos_por_id": dict(est.nos_por_id),
        "alias_para_no": dict(est.alias_para_no),
        "chaves_pagina_conhecida": dict(est.chaves_pagina_conhecida),
        "hashes_expandidos": sorted(est.hashes_expandidos),
        "arestas": list(est.arestas),
        "fila": [[origem, list(prio), seq, url] for origem, prio, seq, url in sorted(est.fila)],
        "melhor_prof_enfileirada": dict(est.melhor_prof_enfileirada),
        "melhor_prof_conteudo": dict(est.melhor_prof_conteudo),
        "melhor_prioridade": {u: list(p) for u, p in est.melhor_prioridade.items()},
        "enfileiradas_sitemap": sorted(est.enfileiradas_sitemap),
        "visitadas_get": sorted(est.visitadas_get),
        "arquivos_checados": sorted(est.arquivos_checados),
        "seq": int(est.seq),
        "paginas_get": int(est.paginas_get),
        "bateu_teto": bool(est.bateu_teto),
        "bateu_profundidade": bool(est.bateu_profundidade),
    }


def _contar_pendentes_fila(est: _EstadoGrafo) -> int:
    vistos: set[str] = set()
    for _, _, _, url in est.fila:
        if url not in est.visitadas_get and url not in est.chaves_pagina_conhecida:
            vistos.add(url)
    return len(vistos)


def _contar_pendentes_sitemap(est: _EstadoGrafo) -> int:
    return sum(
        1
        for u in est.urls_sitemap
        if u not in est.visitadas_get
        and u not in est.alias_para_no
        and u not in est.enfileiradas_sitemap
    )


def snapshot_progresso(est: _EstadoGrafo, cfg: ConfigPercurso) -> dict[str, Any]:
    """Monta resumo leve do andamento atual do percurso para persistência de status."""
    paginas_ok = sum(1 for no in est.nos_por_id.values() if no.get("tipo_no") == "pagina")
    return {
        "paginas_visitadas": paginas_ok,
        "requisicoes_get": est.paginas_get,
        "teto": cfg.teto,
        "nos": len(est.nos_por_id),
        "arestas": len(est.arestas),
        "pendentes_fila": _contar_pendentes_fila(est),
        "pendentes_sitemap": _contar_pendentes_sitemap(est),
        "arquivos_checados": len(est.arquivos_checados),
    }


def _restaurar_estado_checkpoint(
    dados: Any,
    *,
    semente: str,
    dominios: frozenset[str],
    prefixo: str,
) -> _EstadoGrafo:
    if not isinstance(dados, dict):
        raise FalhaFonte("checkpoint-invalido", detalhe="checkpoint deve ser objeto JSON")
    if dados.get("versao") != VERSAO_CHECKPOINT or dados.get("tipo") != "percorrer":
        raise FalhaFonte("checkpoint-invalido", detalhe="versão ou tipo de checkpoint incompatível")
    semente_ckpt = dados.get("semente")
    if not isinstance(semente_ckpt, str) or semente_ckpt != semente:
        raise FalhaFonte("checkpoint-invalido", detalhe="semente divergente do checkpoint")
    doms_ckpt = _validar_lista_str(dados, "dominios")
    if frozenset(doms_ckpt) != dominios:
        raise FalhaFonte("checkpoint-invalido", detalhe="domínios divergentes do checkpoint")
    nos_raw = dados.get("nos_por_id")
    if not isinstance(nos_raw, dict) or not all(isinstance(k, str) and isinstance(v, dict) for k, v in nos_raw.items()):
        raise FalhaFonte("checkpoint-invalido", detalhe="nos_por_id inválido")
    prios_raw = dados.get("melhor_prioridade")
    if not isinstance(prios_raw, dict) or not all(isinstance(k, str) for k in prios_raw):
        raise FalhaFonte("checkpoint-invalido", detalhe="melhor_prioridade inválido")
    melhor_prio = {k: _validar_prio_tupla(v) for k, v in prios_raw.items()}
    seq = dados.get("seq")
    paginas_get = dados.get("paginas_get")
    if not _eh_inteiro(seq) or seq < 0 or not _eh_inteiro(paginas_get) or paginas_get < 0:
        raise FalhaFonte("checkpoint-invalido", detalhe="contadores inválidos no checkpoint")

    return _EstadoGrafo(
        dominios=dominios,
        prefixo_semente=str(dados.get("prefixo_semente") if isinstance(dados.get("prefixo_semente"), str) else prefixo),
        urls_sitemap=set(_validar_lista_str(dados, "urls_sitemap")),
        sitemaps_lidos=_validar_lista_dict(dados, "sitemaps_lidos"),
        nos_por_id={k: dict(v) for k, v in nos_raw.items()},
        alias_para_no=_validar_dict_str_str(dados, "alias_para_no"),
        chaves_pagina_conhecida=_validar_dict_str_str(dados, "chaves_pagina_conhecida"),
        hashes_expandidos=set(_validar_lista_str(dados, "hashes_expandidos")),
        arestas=_validar_lista_dict(dados, "arestas"),
        fila=_validar_fila_checkpoint(dados.get("fila")),
        melhor_prof_enfileirada=_validar_dict_str_int(dados, "melhor_prof_enfileirada"),
        melhor_prof_conteudo=_validar_dict_str_int(dados, "melhor_prof_conteudo"),
        melhor_prioridade=melhor_prio,
        enfileiradas_sitemap=set(_validar_lista_str(dados, "enfileiradas_sitemap")),
        visitadas_get=set(_validar_lista_str(dados, "visitadas_get")),
        arquivos_checados=set(_validar_lista_str(dados, "arquivos_checados")),
        seq=seq,
        paginas_get=paginas_get,
        bateu_teto=bool(dados.get("bateu_teto", False)),
        bateu_profundidade=bool(dados.get("bateu_profundidade", False)),
        bateu_prazo=False,
        bateu_parada=False,
        sitemaps_descobertos=bool(dados.get("sitemaps_descobertos", True)),
    )


def _emitir_progresso_se_preciso(ctx: _ContextoPercurso, *, forcar: bool = False) -> None:
    if ctx.ao_progredir is None:
        return
    agora = ctx.cortesia.rede.relogio_mono()
    delta_pag = ctx.est.paginas_get - ctx.ultima_emissao_paginas
    delta_t = agora - ctx.ultima_emissao_mono
    if not forcar and delta_pag < CHECKPOINT_CADA_PAGINAS and delta_t < CHECKPOINT_CADA_SEGUNDOS:
        return
    ctx.ultima_emissao_paginas = ctx.est.paginas_get
    ctx.ultima_emissao_mono = agora
    ctx.ao_progredir(
        snapshot_progresso(ctx.est, ctx.cfg),
        serializar_checkpoint(ctx.est, semente=ctx.semente),
    )


def _atualizar_prof_minima(no: dict[str, Any], nova_prof: int | None) -> None:
    atual = no.get("profundidade")
    if nova_prof is None:
        return
    if atual is None or nova_prof < atual:
        no["profundidade"] = nova_prof


def _registrar_pulada(est: _EstadoGrafo, url: str, motivo: str, prof: int | None) -> None:
    no = est.nos_por_id.get(url)
    if no is None:
        est.nos_por_id[url] = {
            "tipo": "no", "id": url, "tipo_no": "pulada", "urls": [url],
            "profundidade": prof, "pedida": False, "pulada": True, "motivo": motivo, "status": None,
        }
        est.alias_para_no[url] = url
        return
    _atualizar_prof_minima(no, prof)


def _registrar_erro_http(
    est: _EstadoGrafo,
    url: str,
    causa: str,
    prof: int | None,
    resp: extrator.Resposta | None = None,
    *,
    segunda_tentativa: str | None = None,
) -> None:
    chave = est.alias_para_no.get(url, url)
    existente = est.nos_por_id.get(chave)
    if existente is not None and existente.get("tipo_no") == "pagina":
        _atualizar_prof_minima(existente, prof)
        return
    urls = [url]
    if resp and resp.url_final and resp.url_final not in urls:
        urls.append(resp.url_final)
    no_err: dict[str, Any] = {
        "tipo": "no", "id": url, "tipo_no": "erro",
        "url_pedida": url, "url_final": resp.url_final if resp else None,
        "urls": urls, "profundidade": prof, "pedida": True, "pulada": False,
        "status": resp.status if resp else None,
        "redirecionamentos": resp.redirecionamentos if resp else [],
        "causa": causa,
    }
    if segunda_tentativa:
        no_err["segunda_tentativa"] = segunda_tentativa
    est.nos_por_id[url] = no_err
    est.alias_para_no[url] = url


def _registrar_no_arquivo(
    est: _EstadoGrafo,
    url: str,
    resp: extrator.Resposta,
    prof: int | None,
    *,
    info: dict[str, Any],
) -> None:
    formas = [url]
    for salto in resp.redirecionamentos:
        if salto["para"] not in formas:
            formas.append(salto["para"])
    if resp.url_final not in formas:
        formas.append(resp.url_final)
    no: dict[str, Any] = {
        "tipo": "no", "id": url, "tipo_no": "arquivo",
        "metodo": info["metodo"], "url_pedida": url, "url_final": resp.url_final,
        "urls": formas, "profundidade": prof, "pedida": True, "pulada": False,
        "status": resp.status, "redirecionamentos": resp.redirecionamentos,
        "tipo_conteudo": info.get("ct"), "tamanho_bytes": info.get("tamanho"),
    }
    if info.get("segunda_tentativa"):
        no["segunda_tentativa"] = info["segunda_tentativa"]
    est.nos_por_id[url] = no
    for f in formas:
        est.alias_para_no[f] = url


def _checar_arquivo_parcial(ctx: _ContextoPercurso, url: str, prof: int | None) -> None:
    est = ctx.est
    try:
        resp = ctx.cortesia.pedir(
            "GET",
            url,
            headers_extra={"Range": f"bytes=0-{MAX_BYTES_LEITURA_PARCIAL - 1}"},
            max_bytes=MAX_BYTES_LEITURA_PARCIAL,
        )
    except FalhaFonte as exc:
        _registrar_erro_http(est, url, exc.causa, prof, segunda_tentativa="get-parcial")
        return

    if resp.status is None or not (_HTTP_OK_MIN <= resp.status < _HTTP_OK_MAX):
        causa = f"status-{resp.status}" if resp.status else "status-ausente"
        _registrar_erro_http(est, url, causa, prof, resp=resp, segunda_tentativa="get-parcial")
        return

    tipo, _ = extrator.tipo_real(resp.corpo, resp.cabecalho("content-type"))
    tamanho = _tamanho_content_range(resp.cabecalho("content-range"))
    if tamanho is None:
        tam_raw = (resp.cabecalho("content-length") or "").strip()
        tamanho = int(tam_raw) if tam_raw.isdigit() else None
    _registrar_no_arquivo(
        est,
        url,
        resp,
        prof,
        info={"metodo": "GET-parcial", "ct": tipo, "tamanho": tamanho, "segunda_tentativa": "get-parcial"},
    )
    ctx.trab.grava_linha(
        {
            "ato": "percorrer", "url": url, "url_final": resp.url_final,
            "status": resp.status, "metodo": "GET-parcial", "tipo": tipo,
            "tamanho_bytes": tamanho, "segunda_tentativa": "get-parcial", "nao_achado": False,
        }
    )


def _checar_arquivo_head(ctx: _ContextoPercurso, url: str, prof: int | None) -> None:
    est = ctx.est
    teto_arquivos = max(ctx.cfg.teto * 2, MIN_TETO_ARQUIVOS)
    if url in est.arquivos_checados or len(est.arquivos_checados) >= teto_arquivos:
        if url in est.nos_por_id:
            _atualizar_prof_minima(est.nos_por_id[url], prof)
        return
    est.arquivos_checados.add(url)
    try:
        resp = ctx.cortesia.pedir("HEAD", url)
    except FalhaFonte as exc:
        if exc.causa.startswith("guarda-de-rede:"):
            _registrar_erro_http(est, url, exc.causa, prof)
            return
        _checar_arquivo_parcial(ctx, url, prof)
        return

    if resp.status is None or not (_HTTP_OK_MIN <= resp.status < _HTTP_REDIRECT_MAX):
        _checar_arquivo_parcial(ctx, url, prof)
        return

    ct = extrator._mime(resp.cabecalho("content-type"))
    tam_raw = (resp.cabecalho("content-length") or "").strip()
    tamanho = int(tam_raw) if tam_raw.isdigit() else None
    _registrar_no_arquivo(est, url, resp, prof, info={"metodo": "HEAD", "ct": ct, "tamanho": tamanho})


def _eh_retry_after(resp: extrator.Resposta | None) -> bool:
    if resp is None:
        return False
    if resp.status == _HTTP_429:
        return True
    return resp.status == _HTTP_503 and extrator.parsear_retry_after(resp.cabecalho("retry-after")) is not None


def _eh_bloqueio_percurso(causa: str, resp: extrator.Resposta | None) -> bool:
    if causa.startswith("guarda-de-rede:") or causa == "status-401" or _eh_retry_after(resp):
        return False
    return causa in extrator.CAUSAS_DE_BLOQUEIO or causa.startswith("rede:")


def _renderizar_sitemap_barrado(
    ctx: _ContextoPercurso, url_sm: str, causa: str
) -> tuple[bytes | None, str | None, str | None]:
    if url_sm.lower().endswith(".xml.gz"):
        ctx.trab.grava_linha(
            {"ato": "percorrer", "url": url_sm, "nao_achado": True, "causa": "sitemap-gz-sem-navegador"}
        )
        return None, None, "sitemap-gz-sem-navegador"
    try:
        res_nav, marca = ctx.cortesia.renderizar_segunda_tentativa(url_sm)
    except FalhaFonte as exc_nav:
        return None, "navegador", exc_nav.causa
    if marca == "cota-esgotada":
        return None, "cota-esgotada", causa
    if res_nav is None:
        return None, None, causa
    bruto = res_nav.get("corpo")
    if isinstance(bruto, (bytes, bytearray)) and bruto:
        return bytes(bruto), "navegador", None
    dom = res_nav.get("dom") or ""
    if dom.strip():
        return dom.encode("utf-8"), "navegador", None
    return None, "navegador", "render-sem-dom"


def _obter_corpo_sitemap_com_cortesia(
    ctx: _ContextoPercurso, url_sm: str
) -> tuple[bytes | None, str | None, str | None]:
    """Devolve `(corpo_xml, segunda_tentativa, causa_falha)` para um sitemap."""
    _, host, _ = _chave_origem(url_sm)
    for tentativa in range(2):
        resp: extrator.Resposta | None = None
        causa: str | None = None
        try:
            resp = ctx.cortesia.pedir("GET", url_sm)
            if resp.status is not None and _HTTP_OK_MIN <= resp.status < _HTTP_OK_MAX and resp.corpo:
                return resp.corpo, None, None
            causa = f"status-{resp.status}" if resp.status else "corpo-vazio"
        except FalhaFonte as exc:
            causa = exc.causa

        if _eh_retry_after(resp) and resp is not None:
            if tentativa == 0 and ctx.cortesia.tentar_retry_after(host, resp):
                continue
            return None, None, "limite-de-taxa"
        if causa and _eh_bloqueio_percurso(causa, resp):
            return _renderizar_sitemap_barrado(ctx, url_sm, causa)
        return None, None, causa or "sitemap-falhou"
    return None, None, "limite-de-taxa"


def _ingerir_um_sitemap(ctx: _ContextoPercurso, url_sm: str) -> list[str]:
    est = ctx.est
    corpo, seg_tent, causa_falha = _obter_corpo_sitemap_com_cortesia(ctx, url_sm)
    if corpo is None:
        item_err: dict[str, Any] = {"url": url_sm, "ok": False, "causa": causa_falha or "sitemap-falhou"}
        if seg_tent:
            item_err["segunda_tentativa"] = seg_tent
        est.sitemaps_lidos.append(item_err)
        return []
    try:
        extraido = extrator.extrai_sitemap(corpo)
    except FalhaFonte as exc:
        est.sitemaps_lidos.append({"url": url_sm, "ok": False, "causa": exc.causa})
        return []

    chave_ord = lambda u: 0 if (est.prefixo_semente and u.startswith(est.prefixo_semente)) else 1
    subs = sorted(extraido["sitemaps"], key=chave_ord)
    adicionadas = 0
    for u_bruta in sorted(extraido["urls"], key=chave_ord):
        if len(est.urls_sitemap) >= MAX_URLS_SITEMAP:
            break
        u = urldefrag(u_bruta.strip())[0]
        if _chave_origem(u)[1] in est.dominios:
            est.urls_sitemap.add(u)
            adicionadas += 1
    item_ok: dict[str, Any] = {"url": url_sm, "ok": True, "urls": adicionadas, "sitemaps": len(subs)}
    if seg_tent:
        item_ok["segunda_tentativa"] = seg_tent
    est.sitemaps_lidos.append(item_ok)
    return subs


def _descobrir_sitemaps(ctx: _ContextoPercurso, semente: str) -> None:
    esquema, _, netloc = _chave_origem(semente)
    pol = ctx.cortesia.garantir_robots(semente)
    fila_sm = (
        list(pol.sitemaps)
        if pol.sitemaps
        else [f"{esquema}://{netloc}/sitemap.xml", f"{esquema}://{netloc}/sitemap.xml.gz"]
    )
    vistos_sm: set[str] = set()
    while fila_sm and len(vistos_sm) < MAX_SITEMAPS:
        if ctx.cortesia.parada_solicitada():
            ctx.est.bateu_parada = True
            return
        if ctx.cortesia.prazo_esgotado():
            ctx.est.bateu_prazo = True
            return
        url_sm = urldefrag(fila_sm.pop(0).strip())[0]
        if not url_sm or url_sm in vistos_sm or _chave_origem(url_sm)[1] not in ctx.est.dominios:
            continue
        vistos_sm.add(url_sm)
        for sub in _ingerir_um_sitemap(ctx, url_sm):
            if sub not in vistos_sm:
                fila_sm.append(sub)


def _formas_url_da_pagina(resp: extrator.Resposta, meta: dict[str, Any]) -> list[str]:
    formas: list[str] = []
    for cand in (
        resp.url_pedida,
        *(s["de"] for s in resp.redirecionamentos),
        *(s["para"] for s in resp.redirecionamentos),
        resp.url_final,
        meta.get("canonical"),
        meta.get("url_base"),
    ):
        if cand:
            limpa = urldefrag(str(cand))[0]
            if limpa and limpa not in formas:
                formas.append(limpa)
    return formas


def _fundir_no_pagina(
    est: _EstadoGrafo,
    resp: extrator.Resposta,
    meta: dict[str, Any],
    custodia: dict[str, Any],
    prof: int | None,
) -> str:
    url_final_limpa = urldefrag(resp.url_final)[0]
    chave_no = meta["canonical"] or url_final_limpa
    formas = _formas_url_da_pagina(resp, meta)
    em_sm = any(f in est.urls_sitemap for f in formas)
    existente = est.nos_por_id.get(chave_no)

    if existente is not None and existente.get("tipo_no") == "pagina":
        for f in formas:
            if f not in existente["urls"]:
                existente["urls"].append(f)
            est.registrar_pagina_conhecida(f, chave_no)
        _atualizar_prof_minima(existente, prof)
        if em_sm:
            existente["em_sitemap"] = True
        return chave_no

    novo = {
        "tipo": "no", "id": chave_no, "tipo_no": "pagina",
        "pedida": True, "pulada": False, "status": resp.status,
        "url_pedida": resp.url_pedida, "url_final": resp.url_final,
        "url_base": meta["url_base"], "redirecionamentos": resp.redirecionamentos,
        "canonical": meta["canonical"], "urls": formas, "profundidade": prof,
        "em_sitemap": em_sm, "titulo": meta["titulo"], "breadcrumb": meta["breadcrumb"],
        "data_visivel": meta["data_visivel"], "links_total": len(meta["links"]),
        **custodia,
    }
    est.nos_por_id[chave_no] = novo
    for f in formas:
        est.registrar_pagina_conhecida(f, chave_no)
    return chave_no


def _custodiar_pagina(
    trab: M.Trabalho,
    resp: extrator.Resposta,
    tipo_info: tuple[str, str],
    derivador: Callable[[str, str], dict[str, str]] | None,
    *,
    memoria: RegistroTrabalho | None = None,
) -> tuple[dict[str, Any], str, list[int] | None]:
    tipo, tipo_por = tipo_info
    sha = M.sha256_bytes(resp.corpo)
    n = trab.proximo_n()
    ext = extrator._EXT.get(tipo, "html")
    p_bruto = trab.guarda_bruto(n, resp.corpo, ext)
    trab.guarda_bruto(n, extrator._resposta_json(resp, sha, tipo, tipo_por), "resposta.json")

    ct = resp.cabecalho("content-type")
    html = tipo in extrator.TIPOS_HTML
    texto, _ = extrator.decodifica(resp.corpo, ct, html=html)
    texto_derivado = ""
    if html:
        try:
            d = (derivador or extrator._derivador_crawl4ai)(texto, resp.url_final)
            md_fit = (d.get("md_fit") or "").strip()
            md_raw = (d.get("md_raw") or "").strip()
            md_principal = md_fit or md_raw
            if md_principal:
                trab.guarda_derivado(n, md_principal, "md")
                texto_derivado = md_principal
            if md_fit and md_raw:
                trab.guarda_derivado(n, md_raw, "raw.md")
        except (FalhaFonte, extrator._SemDerivado, OSError, RuntimeError) as exc:
            sys.stderr.write(f"percorrer: aviso de derivação em {resp.url_final}: {exc}\n")
    elif texto.strip():
        trab.guarda_derivado(n, texto, "md")
        texto_derivado = texto

    cust: dict[str, Any] = {"n": n, "sha256": sha, "bruto": str(p_bruto), "tipo_real": tipo}
    assinatura: list[int] | None = None
    if memoria is not None and texto_derivado:
        ref_dup, assinatura = D.verificar_quase_duplicata(texto_derivado, str(n), memoria)
        if ref_dup is not None:
            cust["quase_duplicata_de"] = ref_dup
    return cust, (texto if html else ""), assinatura


def _enfileirar_destino_link(
    est: _EstadoGrafo,
    dest: str,
    niveis_prox: tuple[int | None, int | None],
    estado_ed: tuple[set[str], list[int]],
    *,
    em_cromo: bool,
) -> None:
    prox_prof, prox_prof_ed = niveis_prox
    if prox_prof is None:
        return
    alvo_no = est.chaves_pagina_conhecida.get(dest)
    if dest in est.visitadas_get or alvo_no is not None:
        if alvo_no and alvo_no in est.nos_por_id:
            no_ex = est.nos_por_id[alvo_no]
            if dest not in no_ex["urls"]:
                no_ex["urls"].append(dest)
            _atualizar_prof_minima(no_ex, prox_prof)
        return
    if em_cromo or prox_prof_ed is None:
        est.enfileirar_clique(dest, prox_prof)
        return
    vistos_pag, ordens = estado_ed
    chave_pag = dest.rstrip("/") or dest
    if chave_pag in vistos_pag:
        return
    vistos_pag.add(chave_pag)
    fora = est.escopo_fora(dest)
    ordem = ordens[fora]
    ordens[fora] += 1
    est.enfileirar_clique(dest, prox_prof, prof_ed=prox_prof_ed, ordem_ed=ordem)


def _processar_links_da_pagina(
    ctx: _ContextoPercurso,
    no_pag: dict[str, Any],
    url_origem: str,
    links: list[dict[str, Any]],
    niveis: tuple[int | None, int | None],
) -> None:
    est = ctx.est
    prof, prof_ed = niveis
    chave_no = str(no_pag["id"])
    sha_corpo = str(no_pag["sha256"])
    ja_expandido = sha_corpo in est.hashes_expandidos
    est.hashes_expandidos.add(sha_corpo)
    prox_prof = (prof + 1) if prof is not None else None
    prox_prof_ed = (prof_ed + 1) if prof_ed is not None else None
    estado_ed: tuple[set[str], list[int]] = (set(), [0, 0])
    arquivos_para_checar: list[str] = []

    for lk in links:
        dest = lk["destino"]
        dom_ok = bool(dest and _chave_origem(dest)[1] in est.dominios)
        em_cromo = bool(lk.get("em_cromo"))
        aresta = {
            "tipo": "aresta", "de": chave_no, "url_origem": url_origem,
            "href": lk["href"], "texto": lk["texto"], "destino": dest,
            "mesmo_dominio": lk["mesmo_dominio"], "dominio_permitido": dom_ok,
            "em_cromo": em_cromo, "quebrada": lk["quebrada"], "motivo": lk["motivo"],
        }
        est.arestas.append(aresta)
        if ja_expandido or lk["quebrada"] or not dest or not dom_ok:
            continue
        if eh_link_de_arquivo(dest):
            arquivos_para_checar.append(dest)
            continue
        if prof is not None and prof >= ctx.cfg.profundidade_max:
            est.bateu_profundidade = True
            continue
        _enfileirar_destino_link(
            est, dest, (prox_prof, prox_prof_ed), estado_ed, em_cromo=em_cromo
        )

    for dest_arq in arquivos_para_checar:
        _checar_arquivo_head(ctx, dest_arq, prox_prof)


def _renderizar_pagina_barrada(
    ctx: _ContextoPercurso, url: str, resp: extrator.Resposta | None, causa: str
) -> tuple[extrator.Resposta | None, str | None, str | None]:
    try:
        res_nav, marca = ctx.cortesia.renderizar_segunda_tentativa(url)
    except FalhaFonte as exc_nav:
        return resp, "navegador", exc_nav.causa
    if marca == "cota-esgotada":
        return resp, "cota-esgotada", causa
    if res_nav is None:
        return resp, None, causa
    dom = res_nav.get("dom") or ""
    if not dom.strip():
        return resp, "navegador", "render-sem-dom"
    resp_nav = extrator.Resposta(
        corpo=dom.encode("utf-8"),
        status=int(res_nav.get("status") or 200),
        cabecalhos=[("content-type", "text/html; charset=utf-8")],
        url_pedida=url,
        url_final=res_nav.get("url_final") or url,
        hora=M.agora_utc(),
    )
    return resp_nav, "navegador", None


def _obter_pagina_com_cortesia(
    ctx: _ContextoPercurso, url: str
) -> tuple[extrator.Resposta | None, str | None, str | None]:
    """Busca página por HTTP com Retry-After único por host e segunda tentativa pelo navegador."""
    _, host, _ = _chave_origem(url)
    if host in ctx.cortesia.hosts_limite_taxa:
        return None, None, "limite-de-taxa"

    for tentativa in range(2):
        resp: extrator.Resposta | None = None
        causa: str | None = None
        try:
            resp = ctx.cortesia.pedir("GET", url)
            if resp.status is not None and _HTTP_OK_MIN <= resp.status < _HTTP_OK_MAX and resp.corpo:
                return resp, None, None
            causa = f"status-{resp.status}" if resp.status else "corpo-vazio"
        except FalhaFonte as exc:
            causa = exc.causa

        if _eh_retry_after(resp) and resp is not None:
            if tentativa == 0 and ctx.cortesia.tentar_retry_after(host, resp):
                continue
            return resp, None, "limite-de-taxa"
        if causa and _eh_bloqueio_percurso(causa, resp):
            return _renderizar_pagina_barrada(ctx, url, resp, causa)
        return resp, None, causa or "corpo-vazio"
    return None, None, "limite-de-taxa"


def _obter_ou_devolver_fila(
    ctx: _ContextoPercurso,
    url: str,
    item_fila: tuple[int, _PrioFila, int, str] | None,
) -> tuple[extrator.Resposta | None, str | None, str | None]:
    est = ctx.est
    est.visitadas_get.add(url)
    est.paginas_get += 1
    try:
        return _obter_pagina_com_cortesia(ctx, url)
    except (_PrazoPercursoEsgotado, _ParadaPercursoSolicitada):
        est.visitadas_get.discard(url)
        est.paginas_get = max(0, est.paginas_get - 1)
        if item_fila is not None:
            heapq.heappush(est.fila, item_fila)
        raise


def _registrar_falha_pagina(
    ctx: _ContextoPercurso,
    url: str,
    prof: int | None,
    resp_info: tuple[extrator.Resposta | None, str | None, str | None],
) -> None:
    resp, seg_tent, causa_falha = resp_info
    linha_err: dict[str, Any] = {
        "ato": "percorrer", "url": url, "nao_achado": True, "causa": causa_falha or "erro", "ua": M.UA,
    }
    if resp is not None:
        linha_err["url_final"] = resp.url_final
        linha_err["status"] = resp.status
    if seg_tent:
        linha_err["segunda_tentativa"] = seg_tent
    ctx.trab.grava_linha(linha_err)
    _registrar_erro_http(ctx.est, url, causa_falha or "erro", prof, resp=resp, segunda_tentativa=seg_tent)


def _visitar_uma_pagina(
    ctx: _ContextoPercurso,
    url: str,
    niveis: tuple[int | None, int | None],
    *,
    item_fila: tuple[int, _PrioFila, int, str] | None = None,
) -> None:
    est = ctx.est
    prof, prof_ed = niveis
    if eh_link_de_arquivo(url):
        _checar_arquivo_head(ctx, url, prof)
        return
    if est.paginas_get >= ctx.cfg.teto:
        est.bateu_teto = True
        return

    resp, seg_tent, causa_falha = _obter_ou_devolver_fila(ctx, url, item_fila)
    if causa_falha is not None or resp is None:
        _registrar_falha_pagina(ctx, url, prof, (resp, seg_tent, causa_falha))
        return

    tipo, tipo_por = extrator.tipo_real(resp.corpo, resp.cabecalho("content-type"))
    custodia, html_txt, assinatura = _custodiar_pagina(
        ctx.trab,
        resp,
        (tipo, tipo_por),
        ctx.cortesia.rede.derivador,
        memoria=ctx.cortesia.rede.memoria,
    )
    if seg_tent:
        custodia["segunda_tentativa"] = seg_tent
    meta = (
        extrator.extrai_metadados_pagina(html_txt, resp.url_final)
        if tipo in extrator.TIPOS_HTML
        else {
            "url_base": resp.url_final, "canonical": None, "titulo": None,
            "breadcrumb": [], "data_visivel": None, "links": [],
        }
    )
    chave_no = _fundir_no_pagina(est, resp, meta, custodia, prof)
    linha_ok: dict[str, Any] = {
        "ato": "percorrer", "n": custodia["n"], "url": resp.url_pedida, "url_final": resp.url_final,
        "canonical": meta["canonical"], "profundidade": est.nos_por_id[chave_no]["profundidade"],
        "status": resp.status, "sha256": custodia["sha256"], "bruto": custodia["bruto"],
        "tipo": tipo, "tipo_por": tipo_por, "titulo": meta["titulo"],
        "breadcrumb": meta["breadcrumb"], "data_visivel": meta["data_visivel"],
        "redirecionamentos": resp.redirecionamentos, "bytes": len(resp.corpo),
        "nao_achado": False, "ua": M.UA,
    }
    if seg_tent:
        linha_ok["segunda_tentativa"] = seg_tent
    if custodia.get("quase_duplicata_de") is not None:
        linha_ok["quase_duplicata_de"] = custodia["quase_duplicata_de"]
    if assinatura is not None:
        linha_ok["assinatura_minhash"] = assinatura
    ctx.trab.grava_linha(linha_ok)
    _processar_links_da_pagina(
        ctx, est.nos_por_id[chave_no], resp.url_final, meta["links"], (prof, prof_ed)
    )


def _gravar_grafo_jsonl(trab: M.Trabalho, est: _EstadoGrafo) -> tuple[Path, str, list[dict[str, Any]]]:
    nos = list(est.nos_por_id.values())
    linhas_jsonl: list[str] = [json.dumps(no, ensure_ascii=False) for no in nos]
    for ar in est.arestas:
        dest = ar.get("destino")
        no_dest = (
            (est.alias_para_no.get(dest) or est.chaves_pagina_conhecida.get(dest) or dest)
            if dest
            else None
        )
        linhas_jsonl.append(json.dumps({**ar, "destino_no": no_dest}, ensure_ascii=False))
    conteudo = ("\n".join(linhas_jsonl) + "\n").encode() if linhas_jsonl else b""
    sha = M.sha256_bytes(conteudo)
    p_grafo = trab.dir / "grafo.jsonl"
    gravar_bytes_atomico(p_grafo, conteudo)
    return p_grafo, sha, nos


def _motivo_parada(est: _EstadoGrafo) -> str:
    if est.bateu_parada:
        return "interrompido"
    if est.bateu_prazo:
        return "prazo"
    if est.bateu_teto:
        return "teto"
    if est.bateu_profundidade:
        return "profundidade"
    return "esgotado"


def _drenar_fila(ctx: _ContextoPercurso) -> None:
    est = ctx.est
    while est.fila:
        if ctx.cortesia.parada_solicitada():
            est.bateu_parada = True
            break
        if ctx.cortesia.prazo_esgotado():
            est.bateu_prazo = True
            break
        item_fila = heapq.heappop(est.fila)
        origem_fila, _, _, url = item_fila
        prof = est.melhor_prof_enfileirada.get(url) if origem_fila == 0 else None
        prof_ed = est.melhor_prof_conteudo.get(url) if origem_fila == 0 else None
        no_pag = est.chaves_pagina_conhecida.get(url)
        if url in est.visitadas_get or no_pag is not None:
            alvo_no = no_pag or est.alias_para_no.get(url)
            if alvo_no and alvo_no in est.nos_por_id:
                no = est.nos_por_id[alvo_no]
                if url not in no["urls"]:
                    no["urls"].append(url)
                _atualizar_prof_minima(no, prof)
            continue
        if est.paginas_get >= ctx.cfg.teto and not eh_link_de_arquivo(url):
            est.bateu_teto = True
            break
        _visitar_uma_pagina(ctx, url, (prof, prof_ed), item_fila=item_fila)
        _emitir_progresso_se_preciso(ctx)


def _executar_laco_percurso(ctx: _ContextoPercurso, semente: str, prefixo: str) -> None:
    est = ctx.est
    ctx.cortesia.verifica_guarda(semente)
    try:
        if not est.sitemaps_descobertos:
            _descobrir_sitemaps(ctx, semente)
            if not est.bateu_prazo and not est.bateu_parada:
                est.sitemaps_descobertos = True
                if semente not in est.visitadas_get and semente not in est.melhor_prof_enfileirada:
                    est.enfileirar_clique(semente, 0, prof_ed=0)

        while not est.bateu_prazo and not est.bateu_parada:
            _drenar_fila(ctx)
            if est.bateu_prazo or est.bateu_parada or est.bateu_teto or est.paginas_get >= ctx.cfg.teto:
                break
            pendentes_sm = [
                u
                for u in sorted(
                    est.urls_sitemap,
                    key=lambda x: 0 if (prefixo and x.startswith(prefixo)) else 1,
                )
                if u not in est.visitadas_get
                and u not in est.alias_para_no
                and u not in est.enfileiradas_sitemap
            ]
            if not pendentes_sm:
                break
            for u_sm in pendentes_sm:
                est.enfileirar_sitemap(u_sm, ctx.cfg.profundidade_max + 1)
    except _ParadaPercursoSolicitada:
        est.bateu_parada = True
    except _PrazoPercursoEsgotado:
        est.bateu_prazo = True


def percorrer(  # noqa: PLR0913 — contrato público explícito da task t4 com parâmetros opcionais nomeados
    cfg: ConfigPercurso,
    trab: M.Trabalho,
    *,
    opcoes_rede: OpcoesRede | None = None,
    checkpoint_inicial: dict[str, Any] | None = None,
    ao_progredir: Callable[[dict[str, Any], dict[str, Any]], None] | None = None,
    deve_parar: threading.Event | None = None,
) -> dict[str, Any]:
    """Executa o percurso em largura e devolve o resumo + referência ao `grafo.jsonl`."""
    semente, dominios, prefixo = _validar_config(cfg)
    est = (
        _restaurar_estado_checkpoint(checkpoint_inicial, semente=semente, dominios=dominios, prefixo=prefixo)
        if checkpoint_inicial is not None
        else _EstadoGrafo(dominios=dominios, prefixo_semente=prefixo)
    )
    rede = opcoes_rede or OpcoesRede()
    cortesia = _ControladorCortesia(
        cfg.intervalo_s,
        dominios,
        rede,
        registrar_conexao=trab.grava_conexao,
        trabalho=trab.slug,
    )
    cortesia.definir_prazo(cfg.prazo_total_s)
    cortesia.definir_parada(deve_parar)
    ctx = _ContextoPercurso(
        cfg=cfg,
        trab=trab,
        cortesia=cortesia,
        est=est,
        semente=semente,
        ao_progredir=ao_progredir,
        ultima_emissao_paginas=est.paginas_get,
        ultima_emissao_mono=rede.relogio_mono(),
    )

    with contextlib.redirect_stdout(sys.stderr):
        try:
            _executar_laco_percurso(ctx, semente, prefixo)
        finally:
            cortesia.fechar()

    p_grafo, sha_grafo, nos = _gravar_grafo_jsonl(trab, est)
    _emitir_progresso_se_preciso(ctx, forcar=True)
    paginas_ok = [n for n in nos if n.get("tipo_no") == "pagina"]
    puladas = [n for n in nos if n.get("tipo_no") == "pulada"]
    arquivos = [n for n in nos if n.get("tipo_no") == "arquivo"]
    erros = [n for n in nos if n.get("tipo_no") == "erro"]
    quebradas = [a for a in est.arestas if a.get("quebrada")]
    parou_por = _motivo_parada(est)
    pendentes_fila = _contar_pendentes_fila(est)
    pendentes_sm = _contar_pendentes_sitemap(est)
    tem_pendencias = bool(
        (est.bateu_prazo or est.bateu_parada)
        and est.paginas_get < cfg.teto
        and (not est.sitemaps_descobertos or pendentes_fila > 0 or pendentes_sm > 0)
    )
    checkpoint_out = (
        serializar_checkpoint(est, semente=semente)
        if (est.bateu_prazo or est.bateu_parada or tem_pendencias)
        else None
    )

    linha_m = trab.grava_linha(
        {
            "ato": "percorrer", "semente": semente, "dominios": sorted(dominios),
            "profundidade_max": cfg.profundidade_max, "teto": cfg.teto,
            "prazo_total_s": cfg.prazo_total_s, "parou_por": parou_por,
            "status": 200, "paginas": len(paginas_ok), "nos": len(nos),
            "arestas": len(est.arestas), "arestas_quebradas": len(quebradas),
            "puladas_robots": len(puladas), "arquivos_head": len(arquivos),
            "grafo": str(p_grafo), "sha256": sha_grafo, "ua": M.UA,
        }
    )

    return {
        "semente": semente, "dominios": sorted(dominios),
        "profundidade_max": cfg.profundidade_max, "teto": cfg.teto,
        "intervalo_s": cfg.intervalo_s, "prazo_total_s": cfg.prazo_total_s, "parou_por": parou_por,
        "pendentes_fila": pendentes_fila,
        "tem_pendencias": tem_pendencias,
        "checkpoint": checkpoint_out,
        "resumo": {
            "paginas_visitadas": len(paginas_ok), "requisicoes_get": est.paginas_get,
            "nos": len(nos), "arestas": len(est.arestas), "arestas_quebradas": len(quebradas),
            "puladas_robots": len(puladas), "arquivos_head": len(arquivos),
            "erros_http": len(erros),
            "canonicals_com_multiplas_urls": sum(1 for p in paginas_ok if len(p.get("urls", [])) > 1),
            "esperas_cortesia": len(cortesia.esperas),
            "conexoes_por_host": cortesia.conexoes_criadas,
        },
        "sitemaps": est.sitemaps_lidos,
        "grafo": {"arquivo": str(p_grafo), "sha256": sha_grafo, "nos": len(nos), "arestas": len(est.arestas)},
        "nos": nos, "arestas_quebradas": quebradas,
        "manifesto": trab.ref_manifesto(linha_m),
    }
