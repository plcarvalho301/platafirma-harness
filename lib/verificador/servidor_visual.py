"""servidor_visual — borda local somente leitura em 127.0.0.1 para telas da Taipa (card #5201).

Fornece servidores efêmeros vinculados exclusivamente a `127.0.0.1:0` (encerrados em `finally`)
para as famílias de tela da casa:

- Quatro telas do servidor das telas (`tela:hub`, `tela:lousa`, `tela:casa`, `tela:figuras`):
  hospeda o `criar_app` real de `taipa/servidor-das-telas/app.py` via `uvicorn` em thread
  dedicada com `ClienteVistasLeitura` injetado em `enviar_porta`, `/taipa/*` servido de
  `pacote.dir_taipa` sob `cabecalhos.conf` (com CSP sandbox em `/taipa/icones/*.svg`),
  montagem de `registro/telas/hub.html` para `tela:hub` e bloqueio de qualquer método HTTP
  além de `GET` e `HEAD` com HTTP 405 gravado na trilha.
- Tela do rastreador (`tela:rastreador`, cinco sub-vistas: `quadros`, `card`, `balde`,
  `capacidades`, `hierarquia`): serve as cascas estáticas e `/taipa/*` com `cabecalhos.conf`
  e proxy exclusivamente `GET` sobre as rotas de leitura de `ofertas/api/rastreador.yaml`
  no estado `cheio` (com `x-auth-request-preferred-username: <sujeito>`) ou envelopes
  contratuais fixos validados nos estados raros (RFC 9457 em erro).
- Defesa em profundidade: exige sujeito humano autenticado (`PF_SUJEITO` / `PLATAFIRMA_SUJEITO`)
  e valida estados aplicáveis por família de tela antes de abrir qualquer soquete local.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from cliente_io.leitor import sanitizar_recebido
from cliente_io.recusa import Recusa

from .coleta_visual import (
    _resolver_binario_verbo,
    _resolver_release_raiz,
    exigir_sujeito_visual,
    pasta_importavel,
)
from .sondas_host import SondasHost
from .tipos import (
    ROTAS_SUBVISTA_CASA,
    ROTAS_SUBVISTA_LOUSA,
    PacoteVisualColhido,
    RecorteVisual,
    estados_aplicaveis_tela,
)
from .vistas_leitura import (
    HORA_CONTRATUAL_VELHO,
    UUID_DIAGRAMA_CONTRATUAL,
    UUID_FIGURA_CONTRATUAL,
    ClienteVistasLeitura,
)

_REGRA_SERVIDOR_VISUAL = "politica:0001 · politica:0004 · politica:0007 · 2026.5180.r3"
CSP_SANDBOX_ICONE_SVG = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
METODOS_LEITURA_HTTP = frozenset({"GET", "HEAD"})
TELAS_SERVIDOR_ASGI = frozenset({"tela:hub", "tela:lousa", "tela:casa", "tela:figuras"})
_ARRANQUE_UVICORN_TIMEOUT_S = 8.0

_RE_ADD_HEADER = re.compile(r'^\s*add_header\s+([A-Za-z0-9-]+)\s+"([^"]*)"\s*(?:always)?\s*;')
_RE_ICONE_SVG = re.compile(r"^/taipa/icones/[A-Za-z0-9/_-]+\.svg$")
_RE_PARAM_OPENAPI = re.compile(r"\{[^/}]+\}")

_TIPOS_CONTEUDO: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".xml": "application/xml; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}

_HTML_POR_SUBVISTA_RASTREADOR: Mapping[str, str] = {
    "/": "quadros.html",
    "/quadros": "quadros.html",
    "/card": "card.html",
    "/balde": "balde.html",
    "/capacidades": "capacidades.html",
    "/hierarquia": "hierarquia.html",
}

_ROTAS_GET_COMUNS_RASTREADOR: tuple[str, ...] = (
    "/api/registro",
    "/api/espera-dono",
    "/api/carimbo",
    "/api/eu",
)

_ROTAS_GET_POR_SUBVISTA: Mapping[str, tuple[str, ...]] = {
    "quadros": (
        *_ROTAS_GET_COMUNS_RASTREADOR,
        "/api/compromisso",
        "/api/fluxos",
        "/api/fluxos/{fluxo}",
        "/api/itens",
        "/api/itens/{ref}/transicoes",
        "/api/quadro/{tipo}",
    ),
    "card": (
        *_ROTAS_GET_COMUNS_RASTREADOR,
        "/api/compromisso",
        "/api/fluxos",
        "/api/itens",
        "/api/itens/{ref}",
        "/api/chaves/{chave}",
        "/api/itens/{ref}/aceite",
        "/api/itens/{ref}/comentarios",
        "/api/itens/{ref}/insumos",
        "/api/itens/{ref}/insumos/{iid}",
        "/api/figuras/{ref}/{iid}",
        "/api/itens/{ref}/transicoes",
        "/api/itens/{ref}/eventos",
        "/api/itens/{ref}/secoes",
        "/api/itens/{ref}/secoes/{chave}",
        "/api/itens/{ref}/inventario",
        "/api/itens/{ref}/abrange",
        "/api/itens/{ref}/metricas",
    ),
    "balde": (
        *_ROTAS_GET_COMUNS_RASTREADOR,
        "/api/eventos/schemas/baldes",
        "/api/eventos/baldes/{slug}",
        "/api/eventos/baldes/{slug}/{chave}",
    ),
    "capacidades": (
        *_ROTAS_GET_COMUNS_RASTREADOR,
        "/api/mapa-capacidades",
    ),
    "hierarquia": (
        *_ROTAS_GET_COMUNS_RASTREADOR,
        "/api/compromisso",
        "/api/fluxos",
        "/api/itens",
        "/api/itens/{ref}",
        "/api/chaves/{chave}",
    ),
}

_REF_CARD_CONTRATUAL = "5201"
_REF_EPICO_CONTRATUAL = "5180"


def _recusa_servidor(
    recebido: str,
    cura: str,
    *,
    saida: int = 3,
    codigo: str = "dependencia-sem-resposta",
    onde: str = "servidor-visual",
) -> Recusa:
    return Recusa(
        saida=saida,
        codigo=codigo,
        onde=onde,
        recebido=sanitizar_recebido(recebido),
        regra=_REGRA_SERVIDOR_VISUAL,
        cura=cura,
    )


def validar_estado_aplicavel(
    alvo_chave: str,
    estado: str,
    exemplos: Sequence[str] = (),
) -> None:
    """Recusa na saída 2 (`flag-invalida`) estado raro inaplicável à família da tela."""
    permitidos = estados_aplicaveis_tela(alvo_chave, exemplos)
    if not permitidos or estado not in permitidos:
        lista = ", ".join(permitidos) if permitidos else "nenhum"
        raise _recusa_servidor(
            f"{alvo_chave}:{estado}",
            f"estado '{estado}' não se aplica a '{alvo_chave}'; estados aplicáveis: {lista}",
            saida=2,
            codigo="flag-invalida",
            onde="estado",
        )


def parsear_cabecalhos_conf(caminho: Path | None) -> tuple[tuple[str, str], ...]:
    """Lê diretivas `add_header` de `cabecalhos.conf` sem executar nginx."""
    if caminho is None or not caminho.is_file():
        return ()
    pares: list[tuple[str, str]] = []
    try:
        linhas = caminho.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ()
    for linha in linhas:
        m = _RE_ADD_HEADER.match(linha)
        if m:
            pares.append((m.group(1), m.group(2)))
    return tuple(pares)


def cabecalhos_para_caminho(
    caminho: str,
    cabecalhos_base: Sequence[tuple[str, str]],
) -> tuple[tuple[str, str], ...]:
    """Aplica `cabecalhos.conf` e impõe CSP sandbox específico para `/taipa/icones/*.svg`."""
    if not _RE_ICONE_SVG.fullmatch(caminho):
        return tuple(cabecalhos_base)
    filtrados = [
        (nome, valor)
        for nome, valor in cabecalhos_base
        if nome.lower() not in ("content-security-policy", "content-security-policy-report-only")
    ]
    filtrados.insert(0, ("Content-Security-Policy", CSP_SANDBOX_ICONE_SVG))
    return tuple(filtrados)


def cabecalhos_da_tela_de_figuras(
    caminho: str,
    cabecalhos_base: Sequence[tuple[str, str]],
    url_base: str,
) -> tuple[tuple[str, str], ...]:
    """Libera em `/figuras` as molduras do desenho e do editor da própria origem, e nenhuma outra.

    Espelha a borda de produção (`platafirma-core@deploy/casa/nginx.conf`, `location ^~ /figuras`),
    que soma esse `frame-src` à política comum. As demais rotas seguem sem moldura.
    """
    if not caminho.startswith("/figuras"):
        return tuple(cabecalhos_base)
    moldura = f"frame-src {url_base}/api/figuras/ {url_base}/editor-de-diagramas/"
    return tuple(
        (
            nome,
            f"{valor.rstrip('; ')}; {moldura}"
            if nome.lower() == "content-security-policy" and "frame-src" not in valor
            else valor,
        )
        for nome, valor in cabecalhos_base
    )


def _tem_segmento_oculto(rel_limpo: str) -> bool:
    for parte in rel_limpo.split("/"):
        if parte.startswith(".") and parte not in ("", "."):
            return True
    return False


def _resolver_estatico_seguro(
    raiz_real: Path,
    rel_limpo: str,
    *,
    tentar_index: bool,
) -> tuple[int, Path | None]:
    rel = rel_limpo.lstrip("/")
    if _tem_segmento_oculto(rel):
        return 404, None
    if not rel:
        if not tentar_index:
            return 404, None
        rel = "index.html"
    candidato = (raiz_real / rel).resolve(strict=False)
    try:
        candidato.relative_to(raiz_real)
    except ValueError:
        return 403, None
    if candidato.is_dir() and tentar_index:
        candidato = (candidato / "index.html").resolve(strict=False)
        try:
            candidato.relative_to(raiz_real)
        except ValueError:
            return 403, None
    if not candidato.is_file():
        return 404, None
    return 200, candidato


def _problem_json(status: int, titulo: str, detalhe: str) -> bytes:
    return json.dumps(
        {
            "type": "about:blank",
            "title": titulo,
            "status": status,
            "detail": detalhe,
        },
        ensure_ascii=False,
    ).encode("utf-8")


@dataclass(frozen=True, slots=True)
class RegistroRequisicaoLocal:
    metodo: str
    rota: str
    status: int
    modo: str

    def como_dict(self) -> dict[str, Any]:
        return {
            "metodo": self.metodo,
            "rota": self.rota,
            "status": self.status,
            "modo": self.modo,
        }


@dataclass(frozen=True, slots=True)
class RegistroEscritaBloqueada:
    metodo: str
    rota: str
    status: int
    motivo: str

    def como_dict(self) -> dict[str, Any]:
        return {
            "metodo": self.metodo,
            "rota": self.rota,
            "status": self.status,
            "motivo": self.motivo,
        }


class ColetorTrilhaServidor:
    """Coletor thread-safe das leituras realizadas e bloqueios disparados na borda efêmera."""

    def __init__(self, *, cliente_vistas: ClienteVistasLeitura | None = None) -> None:
        self._lock = threading.Lock()
        self._requisicoes: list[RegistroRequisicaoLocal] = []
        self._escritas_bloqueadas: list[RegistroEscritaBloqueada] = []
        self._erro_fatal: Recusa | None = None
        self._cliente_vistas = cliente_vistas

    def registrar_requisicao(self, metodo: str, rota: str, status: int, modo: str) -> None:
        with self._lock:
            self._requisicoes.append(
                RegistroRequisicaoLocal(metodo=metodo, rota=rota, status=status, modo=modo)
            )

    def registrar_escrita_bloqueada(
        self,
        metodo: str,
        rota: str,
        status: int,
        motivo: str,
    ) -> None:
        with self._lock:
            self._escritas_bloqueadas.append(
                RegistroEscritaBloqueada(
                    metodo=metodo,
                    rota=rota,
                    status=status,
                    motivo=motivo,
                )
            )

    def registrar_erro_fatal(self, recusa: Recusa) -> None:
        with self._lock:
            if self._erro_fatal is None:
                self._erro_fatal = recusa

    def verificar_erro_fatal(self) -> None:
        with self._lock:
            erro = self._erro_fatal
        if erro is not None:
            raise erro
        if self._cliente_vistas is not None:
            self._cliente_vistas.verificar_erro_fatal()

    def violacoes_bloqueantes(self) -> tuple[str, ...]:
        """Devolve mensagens legíveis de todas as escritas/violações barradas na borda."""
        mensagens: list[str] = []
        with self._lock:
            for item in self._escritas_bloqueadas:
                mensagens.append(
                    f"escrita ou rota bloqueada na borda efêmera ({item.metodo} {item.rota} → HTTP {item.status}): {item.motivo}"
                )
        if self._cliente_vistas is not None:
            for viol in self._cliente_vistas.obter_violacoes():
                mensagens.append(
                    f"ato bloqueado no cliente de vistas ({viol.vista}:{viol.verbo} {viol.ato}): {viol.motivo}"
                )
        return tuple(mensagens)

    def resumo(self) -> dict[str, Any]:
        with self._lock:
            dados: dict[str, Any] = {
                "requisicoes_lidas": [r.como_dict() for r in self._requisicoes],
                "escritas_bloqueadas": [e.como_dict() for e in self._escritas_bloqueadas],
            }
        if self._cliente_vistas is not None:
            dados.update(self._cliente_vistas.resumo_trilha())
        return dados


@dataclass(frozen=True, slots=True)
class ServidorLocalAtivo:
    """Alça imutável devolvida pelos context managers do servidor local efêmero."""

    url_base: str
    cabecalhos_aplicados: tuple[str, ...]
    trilha: ColetorTrilhaServidor
    atualizar_tema: Callable[[str], None]
    atualizar_estado: Callable[[str], None]
    atualizar_subvista: Callable[[str], None] | None = None
    rota_inicial_sugerida: Callable[[str, str | None], str] | None = None


def _abrir_soquete_loopback(alvo_chave: str) -> tuple[socket.socket, int]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(64)
        porta = int(sock.getsockname()[1])
        return sock, porta
    except OSError as exc:
        sock.close()
        raise _recusa_servidor(
            alvo_chave,
            f"falha ao abrir soquete local em 127.0.0.1: {exc}",
        ) from exc


def _resolver_app_dir_servidor_telas(pacote: PacoteVisualColhido) -> Path:
    if pacote.dir_servidor_telas is None:
        raise _recusa_servidor(
            pacote.alvo,
            "pacote visual sem diretório do servidor das telas",
        )
    candidatos: list[Path] = [pacote.dir_servidor_telas / "app"]
    if pacote.raiz_bancada is not None:
        candidatos.append(pacote.raiz_bancada / "app")
    candidatos.append(pacote.dir_servidor_telas.parent.parent / "app")
    for cand in candidatos:
        if cand.is_dir():
            return cand
    raise _recusa_servidor(
        str(pacote.dir_servidor_telas),
        f"diretório 'app/' das telas ausente (procurado em {', '.join(str(c) for c in candidatos)})",
    )


def _carregar_modulo_servidor_telas(dir_servidor: Path) -> Any:
    arq_app = dir_servidor / "app.py"
    if not arq_app.is_file():
        raise _recusa_servidor(str(arq_app), "arquivo app.py do servidor das telas ausente")
    nome_mod = f"_pf_visual_srv_telas_{hashlib.sha256(str(arq_app).encode()).hexdigest()[:12]}"
    spec = importlib.util.spec_from_file_location(nome_mod, str(arq_app))
    if spec is None or spec.loader is None:
        raise _recusa_servidor(str(arq_app), "não foi possível preparar carga de app.py")
    modulo = importlib.util.module_from_spec(spec)
    sys.modules[nome_mod] = modulo
    try:
        with pasta_importavel(dir_servidor):
            spec.loader.exec_module(modulo)
    except Exception as exc:  # noqa: BLE001 -- falha de import/carga vira coleta saída 3
        sys.modules.pop(nome_mod, None)
        raise _recusa_servidor(
            str(arq_app),
            f"falha ao carregar servidor-das-telas/app.py: {type(exc).__name__}: {exc}",
        ) from exc
    if not callable(getattr(modulo, "criar_app", None)):
        raise _recusa_servidor(str(arq_app), "servidor-das-telas/app.py sem função criar_app")
    return modulo


_RE_CAMINHO_FIGURA = re.compile(
    r"/figuras/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
    re.IGNORECASE,
)


def _extrair_uuids_caminho(valor: Any) -> list[str]:
    itens: list[str] = []
    if isinstance(valor, str):
        itens.append(valor)
    elif isinstance(valor, Sequence) and not isinstance(valor, (bytes, bytearray)):
        for elem in valor:
            if isinstance(elem, str):
                itens.append(elem)
    encontrados: list[str] = []
    for texto in itens:
        for match in _RE_CAMINHO_FIGURA.finditer(texto):
            uid = match.group(1)
            if uid not in encontrados:
                encontrados.append(uid)
    return encontrados


def _executar_busca_json(
    binario: Path,
    args: Sequence[str],
    *,
    env: Mapping[str, str],
    deadline: float,
) -> dict[str, Any] | None:
    restante = deadline - time.monotonic()
    if restante <= 0.5:
        return None
    try:
        proc = subprocess.run(
            [str(binario), *args],
            capture_output=True,
            text=True,
            timeout=min(4.0, restante),
            env=dict(env),
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        return None
    try:
        dados = json.loads(proc.stdout)
    except ValueError:
        return None
    return dados if isinstance(dados, dict) else None


def _confirmar_desenho_vivo(
    binario: Path,
    uuid_cand: str,
    *,
    env: Mapping[str, str],
    deadline: float,
) -> bool:
    dados = _executar_busca_json(
        binario,
        ("ler", f"desenho:{uuid_cand}", "--json"),
        env=env,
        deadline=deadline,
    )
    if dados is None:
        return False
    conteudo = dados.get("conteudo")
    if isinstance(conteudo, Mapping):
        return bool(conteudo.get("id") or conteudo.get("conteudo"))
    if isinstance(conteudo, str) and conteudo.strip():
        try:
            desenho = json.loads(conteudo)
        except ValueError:
            return False
        return isinstance(desenho, Mapping) and bool(desenho.get("id") or desenho.get("conteudo"))
    return False


def _descobrir_uuid_desenho_vivo(
    *,
    release_raiz: Path,
    env: Mapping[str, str],
    sujeito: str,
    deadline: float,
) -> str | None:
    binario = _resolver_binario_verbo("busca", release_raiz=release_raiz, env=env)
    if binario is None:
        return None
    restante = deadline - time.monotonic()
    if restante <= 0.5:
        return None
    amb = dict(env)
    amb["PF_SUJEITO"] = sujeito
    amb["PLATAFIRMA_SUJEITO"] = sujeito
    testados: set[str] = set()
    for classe in ("diagrama", "figura"):
        if deadline - time.monotonic() <= 0.5:
            break
        consulta = _executar_busca_json(
            binario,
            ("consultar", "--classe", classe, "--json"),
            env=amb,
            deadline=deadline,
        )
        fichas = consulta.get("fichas") if isinstance(consulta, Mapping) else None
        if not isinstance(fichas, list):
            continue
        for item in fichas:
            if not isinstance(item, Mapping):
                continue
            candidatos = _extrair_uuids_caminho(item.get("caminho"))
            if not candidatos:
                chave = str(item.get("chave") or "").strip()
                if not chave:
                    continue
                detalhe = _executar_busca_json(
                    binario,
                    ("consultar", chave, "--json"),
                    env=amb,
                    deadline=deadline,
                )
                ficha_obj = detalhe.get("ficha") if isinstance(detalhe, Mapping) else None
                dados_ficha = ficha_obj.get("dados") if isinstance(ficha_obj, Mapping) else None
                if isinstance(dados_ficha, Mapping):
                    candidatos = _extrair_uuids_caminho(dados_ficha.get("caminho"))
            for uid in candidatos:
                if uid in testados:
                    continue
                testados.add(uid)
                if _confirmar_desenho_vivo(binario, uid, env=amb, deadline=deadline):
                    return uid
    return None


class _BordaLocalASGI:
    """Envoltório ASGI efêmero: serve `/taipa/*`, `hub.html`, bloqueia escrita e aplica cabeçalhos."""

    def __init__(
        self,
        app_interna: Any,
        *,
        alvo_chave: str,
        dir_taipa: Path,
        arq_hub_html: Path | None,
        cabecalhos_base: Sequence[tuple[str, str]],
        url_base: str,
        token_local: str,
        trilha: ColetorTrilhaServidor,
    ) -> None:
        self._app = app_interna
        self._alvo_chave = alvo_chave
        self._raiz_taipa = dir_taipa.resolve()
        self._arq_hub = arq_hub_html.resolve() if arq_hub_html is not None else None
        self._cabecalhos_base = tuple(cabecalhos_base)
        self._url_base = url_base
        self._token_local = token_local.encode("ascii")
        self._trilha = trilha

    @staticmethod
    async def _responder_bytes(
        send: Any,
        *,
        status: int,
        corpo: bytes,
        tipo: str,
        cabecalhos: Sequence[tuple[str, str]],
        extras: Sequence[tuple[str, str]] = (),
        somente_cabecalhos: bool = False,
    ) -> None:
        headers: list[tuple[bytes, bytes]] = [
            (b"content-type", tipo.encode("latin-1")),
            (b"content-length", str(len(corpo)).encode("ascii")),
        ]
        vistos = {"content-type", "content-length"}
        for nome, valor in (*extras, *cabecalhos):
            chave = nome.lower()
            if chave in vistos:
                continue
            vistos.add(chave)
            headers.append((chave.encode("latin-1"), valor.encode("latin-1")))
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": b"" if somente_cabecalhos else corpo})

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self._app(scope, receive, send)
            return

        metodo = str(scope.get("method") or "GET").upper()
        caminho = unquote(str(scope.get("path") or "/"))
        somente_cab = metodo == "HEAD"

        if metodo not in METODOS_LEITURA_HTTP:
            motivo = f"método {metodo} recusado na borda local somente leitura"
            self._trilha.registrar_escrita_bloqueada(metodo, caminho, 405, motivo)
            corpo = json.dumps({"erro": motivo}, ensure_ascii=False).encode("utf-8")
            await self._responder_bytes(
                send,
                status=405,
                corpo=corpo,
                tipo="application/json; charset=utf-8",
                cabecalhos=self._cabecalhos_base,
                extras=(("Allow", "GET, HEAD"), ("Cache-Control", "no-store")),
            )
            return

        if caminho.startswith("/taipa/"):
            rel = caminho.removeprefix("/taipa/")
            status, arq = _resolver_estatico_seguro(self._raiz_taipa, rel, tentar_index=False)
            cabs = cabecalhos_para_caminho(caminho, self._cabecalhos_base)
            self._trilha.registrar_requisicao(metodo, caminho, status, "estatico")
            if status != 200 or arq is None:
                await self._responder_bytes(
                    send,
                    status=status,
                    corpo=b"",
                    tipo="text/plain; charset=utf-8",
                    cabecalhos=cabs,
                    somente_cabecalhos=True,
                )
                return
            corpo = arq.read_bytes()
            tipo = _TIPOS_CONTEUDO.get(arq.suffix.lower(), "application/octet-stream")
            await self._responder_bytes(
                send,
                status=200,
                corpo=corpo,
                tipo=tipo,
                cabecalhos=cabs,
                extras=(("Cache-Control", "no-store"),),
                somente_cabecalhos=somente_cab,
            )
            return

        if self._alvo_chave == "tela:hub" and caminho in ("/", "/hub", "/hub/"):
            if self._arq_hub is None or not self._arq_hub.is_file():
                self._trilha.registrar_requisicao(metodo, caminho, 404, "estatico")
                await self._responder_bytes(
                    send,
                    status=404,
                    corpo=b"hub.html ausente",
                    tipo="text/plain; charset=utf-8",
                    cabecalhos=self._cabecalhos_base,
                    somente_cabecalhos=somente_cab,
                )
                return
            corpo = self._arq_hub.read_bytes()
            self._trilha.registrar_requisicao(metodo, caminho, 200, "estatico")
            await self._responder_bytes(
                send,
                status=200,
                corpo=corpo,
                tipo="text/html; charset=utf-8",
                cabecalhos=self._cabecalhos_base,
                extras=(("Cache-Control", "no-store"),),
                somente_cabecalhos=somente_cab,
            )
            return

        # Injeta cabeçalho de identidade local para que o app do servidor das telas
        # opere sob o sujeito validado sem depender de oauth2-proxy.
        headers_in = [
            (k, v)
            for k, v in (scope.get("headers") or ())
            if k.lower() != b"x-forwarded-access-token"
        ]
        headers_in.append((b"x-forwarded-access-token", self._token_local))
        escopo_adj = dict(scope)
        escopo_adj["headers"] = headers_in

        status_resp = {"codigo": 200}
        cabs_rota = cabecalhos_da_tela_de_figuras(caminho, self._cabecalhos_base, self._url_base)

        async def _send_com_cabecalhos(msg: dict[str, Any]) -> None:
            if msg.get("type") == "http.response.start":
                status_resp["codigo"] = int(msg.get("status") or 200)
                atuais = list(msg.get("headers") or ())
                nomes_atuais = {k.lower() for k, _ in atuais}
                for nome, valor in cabs_rota:
                    chave_b = nome.lower().encode("latin-1")
                    if chave_b not in nomes_atuais:
                        atuais.append((chave_b, valor.encode("latin-1")))
                        nomes_atuais.add(chave_b)
                msg = dict(msg)
                msg["headers"] = atuais
            await send(msg)

        await self._app(escopo_adj, receive, _send_com_cabecalhos)
        self._trilha.registrar_requisicao(metodo, caminho, status_resp["codigo"], "asgi")


@contextmanager
def abrir_servidor_das_telas(
    *,
    alvo_chave: str,
    pacote: PacoteVisualColhido,
    recorte: RecorteVisual,
    env: Mapping[str, str] | None = None,
    release_raiz: Path | None = None,
    prazo_s: float = 60.0,
) -> Iterator[ServidorLocalAtivo]:
    """Sobe em `127.0.0.1:0` o servidor ASGI real para `tela:hub|lousa|casa|figuras`."""
    if alvo_chave not in TELAS_SERVIDOR_ASGI:
        raise _recusa_servidor(
            alvo_chave,
            f"alvo '{alvo_chave}' não pertence ao servidor das telas",
            saida=2,
            codigo="flag-invalida",
        )
    for estado in recorte.estados:
        validar_estado_aplicavel(alvo_chave, estado, recorte.exemplos)

    amb_env = os.environ if env is None else env
    sujeito = exigir_sujeito_visual(
        {"PF_SUJEITO": pacote.sujeito} if pacote.sujeito else amb_env,
        recebido=alvo_chave,
    )
    rel_raiz = _resolver_release_raiz(release_raiz, amb_env)
    deadline = time.monotonic() + max(1.0, float(prazo_s))
    slug = alvo_chave.split(":", 1)[-1]

    if pacote.dir_servidor_telas is None or not pacote.dir_servidor_telas.is_dir():
        raise _recusa_servidor(
            alvo_chave,
            "pacote visual sem diretório do servidor das telas",
        )
    if not pacote.dir_taipa.is_dir():
        raise _recusa_servidor(
            alvo_chave,
            "pacote visual sem diretório da Taipa",
        )

    dir_app = _resolver_app_dir_servidor_telas(pacote)
    dir_erro = pacote.dir_servidor_telas / "erro"
    dir_ativos = pacote.dir_servidor_telas / "ativos"
    cabecalhos = parsear_cabecalhos_conf(pacote.cabecalhos_conf)

    cliente_vistas = ClienteVistasLeitura(
        vista_principal=slug,
        sujeito=sujeito,
        estado=recorte.estados[0],
        tema=recorte.temas[0],
        release_raiz=rel_raiz,
        env=amb_env,
        deadline=deadline,
    )
    trilha = ColetorTrilhaServidor(cliente_vistas=cliente_vistas)

    try:
        import uvicorn
    except ImportError as exc:
        raise _recusa_servidor(
            alvo_chave,
            f"uvicorn ausente no ambiente Python dos verbos: {exc}",
        ) from exc

    modulo_app = _carregar_modulo_servidor_telas(pacote.dir_servidor_telas)
    sock, porta = _abrir_soquete_loopback(alvo_chave)
    url_base = f"http://127.0.0.1:{porta}"

    try:
        app_interna = modulo_app.criar_app(
            app_dir=dir_app,
            erro_dir=dir_erro,
            ativos_dir=dir_ativos,
            origens_permitidas=frozenset({url_base}),
            cabecalho_identidade="x-forwarded-access-token",
            enviar_porta=cliente_vistas.enviar,
        )
    except Exception as exc:  # noqa: BLE001 -- erro ao instanciar app vira coleta saída 3
        sock.close()
        raise _recusa_servidor(
            alvo_chave,
            f"falha ao instanciar criar_app do servidor das telas: {type(exc).__name__}: {exc}",
        ) from exc

    borda = _BordaLocalASGI(
        app_interna,
        alvo_chave=alvo_chave,
        dir_taipa=pacote.dir_taipa,
        arq_hub_html=pacote.arq_hub_html,
        cabecalhos_base=cabecalhos,
        url_base=url_base,
        token_local=f"pf-visual-local-{sujeito}",
        trilha=trilha,
    )

    config = uvicorn.Config(
        borda,
        host="127.0.0.1",
        port=porta,
        lifespan="on",
        log_level="critical",
        access_log=False,
        timeout_keep_alive=1,
    )
    servidor = uvicorn.Server(config)
    servidor.install_signal_handlers = lambda: None  # type: ignore[method-assign]
    erro_thread: list[BaseException] = []

    def _correr() -> None:
        try:
            servidor.run(sockets=[sock])
        except BaseException as exc:  # noqa: BLE001 -- captura falha de arranque da thread
            erro_thread.append(exc)

    thread = threading.Thread(target=_correr, daemon=True)
    thread.start()

    limite_arranque = min(deadline, time.monotonic() + _ARRANQUE_UVICORN_TIMEOUT_S)
    while not servidor.started and thread.is_alive() and time.monotonic() < limite_arranque:
        time.sleep(0.02)

    if not servidor.started:
        servidor.should_exit = True
        thread.join(timeout=3.0)
        sock.close()
        detalhe = str(erro_thread[0]) if erro_thread else "tempo limite no arranque do uvicorn"
        raise _recusa_servidor(
            alvo_chave,
            f"servidor ASGI local não iniciou em 127.0.0.1:{porta}: {detalhe}",
        )

    uuid_figura_vivo: dict[str, str | None] = {"valor": None, "buscado": False}

    def _rota_sugerida(estado: str, subvista: str | None) -> str:
        if alvo_chave == "tela:hub":
            return "/"
        if alvo_chave == "tela:lousa":
            return ROTAS_SUBVISTA_LOUSA[subvista or "cadeiras"]
        if alvo_chave == "tela:casa":
            return ROTAS_SUBVISTA_CASA[subvista or "catalogo"]
        if alvo_chave == "tela:figuras":
            if subvista == "diagrama":
                return f"/figuras/{UUID_DIAGRAMA_CONTRATUAL}"
            if estado == "cheio":
                if not uuid_figura_vivo["buscado"]:
                    uuid_figura_vivo["buscado"] = True
                    uuid_figura_vivo["valor"] = _descobrir_uuid_desenho_vivo(
                        release_raiz=rel_raiz,
                        env=amb_env,
                        sujeito=sujeito,
                        deadline=deadline,
                    )
                if not uuid_figura_vivo["valor"]:
                    raise _recusa_servidor(
                        "tela:figuras",
                        (
                            "nenhum desenho publicado acessível via 'busca' nas fichas de "
                            "diagrama ou figura para abrir tela:figuras no estado cheio"
                        ),
                    )
                return f"/figuras/{uuid_figura_vivo['valor']}"
            return f"/figuras/{UUID_FIGURA_CONTRATUAL}"
        return "/"

    try:
        if alvo_chave == "tela:figuras" and "cheio" in recorte.estados:
            uuid_figura_vivo["buscado"] = True
            uuid_figura_vivo["valor"] = _descobrir_uuid_desenho_vivo(
                release_raiz=rel_raiz,
                env=amb_env,
                sujeito=sujeito,
                deadline=deadline,
            )
            if not uuid_figura_vivo["valor"]:
                raise _recusa_servidor(
                    "tela:figuras",
                    (
                        "nenhum desenho publicado acessível via 'busca' nas fichas de "
                        "diagrama ou figura para abrir tela:figuras no estado cheio"
                    ),
                )
        yield ServidorLocalAtivo(
            url_base=url_base,
            cabecalhos_aplicados=tuple(nome for nome, _ in cabecalhos),
            trilha=trilha,
            atualizar_tema=cliente_vistas.definir_tema,
            atualizar_estado=cliente_vistas.definir_estado,
            rota_inicial_sugerida=_rota_sugerida,
        )
    finally:
        servidor.should_exit = True
        thread.join(timeout=5.0)
        try:
            sock.close()
        except OSError:
            pass


# ==============================================================================
# Adaptador proxy somente GET de `tela:rastreador` (contrato rastreador.yaml)
# ==============================================================================


@dataclass(frozen=True, slots=True)
class ContratoRastreadorAPI:
    """Rotas GET e rotas exclusivas de mutação lidas de `ofertas/api/rastreador.yaml`."""

    caminho: Path
    rotas_get: tuple[tuple[str, re.Pattern[str]], ...]
    rotas_so_mutacao: tuple[tuple[str, re.Pattern[str]], ...]

    def casar_get(self, caminho_req: str) -> str | None:
        for template, regex in self.rotas_get:
            if regex.fullmatch(caminho_req):
                return template
        return None

    def casar_mutacao(self, caminho_req: str) -> str | None:
        for template, regex in self.rotas_so_mutacao:
            if regex.fullmatch(caminho_req):
                return template
        return None


def _compilar_template_openapi(template: str) -> re.Pattern[str]:
    partes = _RE_PARAM_OPENAPI.split(template)
    escapado = "[^/]+".join(re.escape(p) for p in partes)
    return re.compile(f"^{escapado}$")


def resolver_caminho_openapi_rastreador(
    *,
    release_raiz: Path,
    pacote: PacoteVisualColhido,
    env: Mapping[str, str],
) -> Path:
    """Localiza `platafirma-rastreador@ofertas/api/rastreador.yaml`."""
    override = (env.get("PF_RASTREADOR_OPENAPI") or "").strip()
    candidatos: list[Path] = []
    if override:
        candidatos.append(Path(override))
    if pacote.card and pacote.raiz_bancada is not None:
        candidatos.append(
            pacote.raiz_bancada.parent.parent
            / "platafirma-rastreador"
            / pacote.card
            / "ofertas"
            / "api"
            / "rastreador.yaml"
        )
    candidatos.append(
        release_raiz / "platafirma-rastreador" / "current" / "ofertas" / "api" / "rastreador.yaml"
    )
    for cand in candidatos:
        if cand.is_file():
            return cand
    raise _recusa_servidor(
        "ofertas/api/rastreador.yaml",
        f"contrato OpenAPI do rastreador ausente (procurado em {', '.join(str(c) for c in candidatos)})",
        onde="rastreador-openapi",
    )


def carregar_contrato_rastreador(caminho: Path) -> ContratoRastreadorAPI:
    """Carrega e valida operações `GET` e rotas de mutação de `ofertas/api/rastreador.yaml`."""
    import yaml

    try:
        doc = yaml.safe_load(caminho.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise _recusa_servidor(
            str(caminho),
            f"contrato rastreador.yaml ilegível em {caminho}: {exc}",
            onde="rastreador-openapi",
        ) from exc
    paths = doc.get("paths") if isinstance(doc, Mapping) else None
    if not isinstance(paths, Mapping) or not paths:
        raise _recusa_servidor(
            str(caminho),
            f"contrato rastreador.yaml sem mapa 'paths' em {caminho}",
            onde="rastreador-openapi",
        )

    gets: list[tuple[str, re.Pattern[str]]] = []
    mutacoes: list[tuple[str, re.Pattern[str]]] = []
    for template_raw, ops in paths.items():
        if not isinstance(template_raw, str) or not isinstance(ops, Mapping):
            continue
        template = template_raw.strip()
        if not template.startswith("/api/"):
            continue
        metodos = {str(k).lower() for k in ops}
        if "get" in metodos:
            gets.append((template, _compilar_template_openapi(template)))
        elif metodos & {"post", "put", "patch", "delete"}:
            mutacoes.append((template, _compilar_template_openapi(template)))

    # Ordena rotas mais específicas (sem parâmetro) antes das parametrizadas.
    def _chave_ord(par: tuple[str, re.Pattern[str]]) -> tuple[bool, int, str]:
        return ("{" in par[0], -len(par[0]), par[0])

    gets.sort(key=_chave_ord)
    mutacoes.sort(key=_chave_ord)
    return ContratoRastreadorAPI(
        caminho=caminho,
        rotas_get=tuple(gets),
        rotas_so_mutacao=tuple(mutacoes),
    )


def validar_listas_rastreador_contra_openapi(
    contrato: ContratoRastreadorAPI,
    subvistas: Sequence[str],
) -> None:
    """Valida que toda rota GET da lista branca das sub-vistas existe como GET em rastreador.yaml."""
    gets_set = {tpl for tpl, _ in contrato.rotas_get}
    for sub in subvistas:
        rotas = _ROTAS_GET_POR_SUBVISTA.get(sub)
        if not rotas:
            raise _recusa_servidor(
                sub,
                f"sub-vista '{sub}' sem contrato de rotas GET definido",
                onde="rastreador-openapi",
            )
        faltando = [r for r in rotas if r not in gets_set]
        if faltando:
            raise _recusa_servidor(
                ",".join(faltando),
                f"rota(s) GET da sub-vista '{sub}' ausente(s) em {contrato.caminho}: {', '.join(faltando)}",
                onde="rastreador-openapi",
            )


def _envelope_raro_rastreador(template: str, *, estado: str) -> tuple[int, str, bytes]:
    """Devolve `(status, content_type, body)` contratual para estados raros do rastreador."""
    if estado == "erro":
        return (
            503,
            "application/problem+json; charset=utf-8",
            _problem_json(
                503,
                "API do rastreador indisponível",
                "Envelope contratual de erro da conferência visual (sem contato com produção).",
            ),
        )

    vazio = estado == "vazio"
    item_exemplo: dict[str, Any] = {
        "id": int(_REF_CARD_CONTRATUAL),
        "chave": f"2026.{_REF_CARD_CONTRATUAL}",
        "titulo": "Renderização local somente leitura das telas",
        "nivel": 2,
        "nivel_nome": "story",
        "estado": "em-execucao",
        "fluxo": "construir-entrega",
        "cadeira": "seguranca",
        "executor": "engenharia",
        "pai": int(_REF_EPICO_CONTRATUAL),
        "pai_chave": f"2026.{_REF_EPICO_CONTRATUAL}",
        "ancestrais": [
            {
                "id": int(_REF_EPICO_CONTRATUAL),
                "chave": f"2026.{_REF_EPICO_CONTRATUAL}",
                "titulo": "Conferência visual sob demanda de telas e peças da Taipa",
                "nivel": 1,
                "estado": "em-execucao",
            }
        ],
        "filhas": [],
        "bloqueada_por": [],
        "atualizado_em": f"2026-12-20T{HORA_CONTRATUAL_VELHO}:00Z",
    }

    epico_exemplo: dict[str, Any] = {
        "id": int(_REF_EPICO_CONTRATUAL),
        "chave": f"2026.{_REF_EPICO_CONTRATUAL}",
        "titulo": "Conferência visual sob demanda de telas e peças da Taipa",
        "nivel": 1,
        "nivel_nome": "feature",
        "estado": "em-execucao",
        "fluxo": "entregar-valor",
        "cadeira": "design",
        "executor": "engenharia",
        "ancestrais": [],
        "filhas": [] if vazio else [item_exemplo],
        "bloqueada_por": [],
        "atualizado_em": f"2026-12-20T{HORA_CONTRATUAL_VELHO}:00Z",
    }

    item_vazio = {"id": int(_REF_CARD_CONTRATUAL), "titulo": "Sem dados", "estado": "priorizada", "filhas": []}
    mapa: dict[str, Any] = {
        "/api/registro": {
            "estados": [
                {"estado": "priorizada", "nome": "Priorizada", "fase": "funil"},
                {"estado": "em-execucao", "nome": "Em execução", "fase": "delivery"},
                {"estado": "entregue", "nome": "Entregue", "fase": "terminal"},
            ],
            "niveis": [
                {"nivel": 0, "nome": "epico"},
                {"nivel": 1, "nome": "feature"},
                {"nivel": 2, "nome": "story"},
                {"nivel": 3, "nome": "task"},
                {"nivel": 4, "nome": "ideia"},
            ],
            "cadeiras": [
                {"slug": "engenharia", "nome": "Engenharia"},
                {"slug": "design", "nome": "Design"},
                {"slug": "seguranca", "nome": "Segurança"},
            ],
        },
        "/api/compromisso": {
            "colunas": [
                {"codigo": "pedido", "codigo_canonico": "pedido", "nome": "Pedido"},
                {"codigo": "prometido", "codigo_canonico": "prometido", "nome": "Prometido"},
                {"codigo": "executando", "codigo_canonico": "executando", "nome": "Executando"},
                {"codigo": "apresentado", "codigo_canonico": "apresentado", "nome": "Apresentado"},
            ],
            "raias": [
                {"codigo": "entregar-valor", "nome": "Entregar valor", "fluxos": ["entregar-valor"]},
                {"codigo": "construir-entrega", "nome": "Construir entrega", "fluxos": ["construir-entrega"]},
            ],
            "backlog": [],
            "matriz": {"em-execucao": "executando", "priorizada": "prometido"},
        },
        "/api/fluxos": [
            {"slug": "entregar-valor", "nome": "Entregar valor", "estagios": ["priorizada", "em-execucao"]},
            {"slug": "construir-entrega", "nome": "Construir entrega", "estagios": ["priorizada", "em-execucao"]},
        ],
        "/api/espera-dono": {
            "do_dono": {
                "perguntas": [],
                "prontos_para_aposta": [],
                "em_homologacao": [],
                "total": 0,
            },
            "com_cadeiras": {"cards": [], "abertos": 0, "orfaos": 0},
            "gerado_em": f"2026-12-20T{HORA_CONTRATUAL_VELHO}:00Z",
        },
        "/api/carimbo": {"carimbo": "2026-12-20T11:45:00Z", "itens": 0 if vazio else 1},
        "/api/eu": {"usuario": "visual-contrato", "autenticado": True},
        "/api/itens": [] if vazio else [epico_exemplo, item_exemplo],
        "/api/quadro/{tipo}": {"colunas": [], "itens": [] if vazio else [item_exemplo]},
        "/api/itens/{ref}": item_vazio if vazio else epico_exemplo,
        "/api/chaves/{chave}": item_vazio if vazio else epico_exemplo,
        "/api/itens/{ref}/aceite": {"linhas": [], "rodada_aberta": False},
        "/api/itens/{ref}/comentarios": [],
        "/api/itens/{ref}/insumos": [],
        "/api/itens/{ref}/transicoes": [],
        "/api/itens/{ref}/eventos": [],
        "/api/itens/{ref}/secoes": [],
        "/api/itens/{ref}/abrange": [],
        "/api/itens/{ref}/inventario": {"pecas": [], "regras": [], "produtos": []},
        "/api/itens/{ref}/metricas": {"lead_time_s": None, "cycle_time_s": None},
        "/api/eventos/schemas/baldes": {
            "baldes": []
            if vazio
            else [
                {
                    "balde": "debito-tecnico",
                    "nome": "Débitos técnicos",
                    "identidade_item": {"sufixo": "dt"},
                    "ciclo": {"jeitos_de_saida": ["resolvida", "despachada", "cancelada", "englobada"]},
                    "dados": {
                        "obrigatorios": {
                            "stack": {"eixo": True, "rotulo": "Stack", "tipo": "texto"},
                            "capacidade": {"eixo": True, "rotulo": "Capacidade", "tipo": "lista_chave_ficha"},
                            "produto": {"eixo": True, "rotulo": "Produto", "tipo": "lista_chave_ficha"},
                            "conserto": {
                                "eixo": True,
                                "rotulo": "Conserto",
                                "tipo": "enum",
                                "valores": ["codigo", "ficha-ou-documento", "codigo-e-ficha-ou-documento"],
                            },
                        }
                    },
                }
            ],
        },
        "/api/eventos/baldes/{slug}": {
            "itens": []
            if vazio
            else [
                {
                    "balde": "debito-tecnico",
                    "chave": "2026.0001.dt",
                    "texto": "Item contratual para conferência visual",
                    "estado": "aberta",
                    "medido_em": "2026-12-20",
                    "admitido_em": f"2026-12-20T{HORA_CONTRATUAL_VELHO}:00Z",
                    "dados": {"stack": "stack:harness", "cadeira": "engenharia"},
                }
            ],
        },
        "/api/eventos/baldes/{slug}/{chave}": {
            "balde": "debito-tecnico",
            "chave": "2026.0001.dt",
            "texto": "Item contratual",
            "estado": "aberta",
            "medido_em": "2026-12-20",
            "dados": {"stack": "stack:harness", "cadeira": "engenharia"},
        },
        "/api/mapa-capacidades": {
            "procedencia": {
                "fornada": "contrato-visual-01",
                "lida_em": "2026-12-20",
                "fornadas": 1,
            },
            "capacidades": []
            if vazio
            else [{"slug": "qualidade", "rotulo": "Qualidade", "autoridade": "engenharia"}],
            "caminhos": []
            if vazio
            else [
                {
                    "slug": "entregar-valor",
                    "rotulo": "Entregar valor",
                    "tipo": "o-funil",
                    "processa": "card",
                }
            ],
            "matriz": {} if vazio else {"entregar-valor": {"usa": ["qualidade"], "carece_de": []}},
            "frases": {"todo_fluxo": {}, "por_caminho": {}}
            if vazio
            else {
                "todo_fluxo": {},
                "por_caminho": {
                    "entregar-valor": {"qualidade": "Entregar valor usa a capacidade qualidade."}
                },
            },
            "notas_transversais": {},
        },
    }
    dado = mapa.get(template, {})

    return 200, "application/json; charset=utf-8", json.dumps(dado, ensure_ascii=False).encode("utf-8")


def _descobrir_ref_rastreador_vivo(
    *,
    base_rastreador: str,
    sujeito: str,
    subvista: str,
    deadline: float,
) -> str:
    """Escolhe na lista servida o card que a conferência abre, pela chave que a tela põe no endereço."""
    import httpx

    restante = deadline - time.monotonic()
    if restante <= 0.5:
        return _REF_EPICO_CONTRATUAL if subvista == "hierarquia" else _REF_CARD_CONTRATUAL
    try:
        with httpx.Client(timeout=min(5.0, restante), follow_redirects=False) as cli:
            resp = cli.get(
                f"{base_rastreador}/api/itens?limite_terminal=1",
                headers={
                    "x-auth-request-preferred-username": sujeito,
                    "Accept": "application/json",
                },
            )
        if resp.status_code != 200:
            return _REF_EPICO_CONTRATUAL if subvista == "hierarquia" else _REF_CARD_CONTRATUAL
        dados = resp.json()
        itens = dados if isinstance(dados, list) else (dados.get("itens") if isinstance(dados, Mapping) else [])
        if not isinstance(itens, list):
            return _REF_EPICO_CONTRATUAL if subvista == "hierarquia" else _REF_CARD_CONTRATUAL
        if subvista == "hierarquia":
            for it in itens:
                if isinstance(it, Mapping) and it.get("nivel") in (0, 1) and it.get("chave"):
                    return str(it["chave"])
        for it in itens:
            if isinstance(it, Mapping) and it.get("chave"):
                return str(it["chave"])
    except (httpx.HTTPError, ValueError, OSError):
        pass
    return _REF_EPICO_CONTRATUAL if subvista == "hierarquia" else _REF_CARD_CONTRATUAL


@contextmanager
def abrir_servidor_rastreador(
    *,
    pacote: PacoteVisualColhido,
    recorte: RecorteVisual,
    env: Mapping[str, str] | None = None,
    release_raiz: Path | None = None,
    prazo_s: float = 60.0,
) -> Iterator[ServidorLocalAtivo]:
    """Sobe em `127.0.0.1:0` a borda estática + proxy somente GET de `tela:rastreador`."""
    for estado in recorte.estados:
        validar_estado_aplicavel("tela:rastreador", estado, recorte.exemplos)

    amb_env = os.environ if env is None else env
    sujeito = exigir_sujeito_visual(
        {"PF_SUJEITO": pacote.sujeito} if pacote.sujeito else amb_env,
        recebido="tela:rastreador",
    )
    rel_raiz = _resolver_release_raiz(release_raiz, amb_env)
    deadline = time.monotonic() + max(1.0, float(prazo_s))

    if pacote.dir_tela is None or not pacote.dir_tela.is_dir():
        raise _recusa_servidor(
            "tela:rastreador",
            "pacote visual de tela:rastreador sem diretório estático compilado",
        )
    if not pacote.dir_taipa.is_dir():
        raise _recusa_servidor(
            "tela:rastreador",
            "pacote visual de tela:rastreador sem diretório da Taipa",
        )

    subvistas = recorte.subvistas or ("quadros",)
    caminho_openapi = resolver_caminho_openapi_rastreador(
        release_raiz=rel_raiz,
        pacote=pacote,
        env=amb_env,
    )
    contrato = carregar_contrato_rastreador(caminho_openapi)
    validar_listas_rastreador_contra_openapi(contrato, subvistas)

    base_rastreador = SondasHost._base_rastreador(amb_env)  # noqa: SLF001 -- reutiliza resolução canônica
    raiz_tela = pacote.dir_tela.resolve()
    raiz_taipa = pacote.dir_taipa.resolve()
    cabecalhos = parsear_cabecalhos_conf(pacote.cabecalhos_conf)
    trilha = ColetorTrilhaServidor()

    estado_mut = {
        "tema": recorte.temas[0] if recorte.temas else "claro",
        "estado": recorte.estados[0] if recorte.estados else "cheio",
        "subvista": subvistas[0],
        "url_base": "",
    }
    import httpx

    lock_estado = threading.Lock()
    lock_clientes = threading.Lock()
    clientes_http: list[httpx.Client] = []
    cliente_local = threading.local()

    def _obter_cliente_http() -> httpx.Client:
        cli = getattr(cliente_local, "cliente", None)
        if cli is None or cli.is_closed:
            cli = httpx.Client(
                follow_redirects=False,
                limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
            )
            cliente_local.cliente = cli
            with lock_clientes:
                clientes_http.append(cli)
        return cli

    def _fechar_clientes_http() -> None:
        with lock_clientes:
            abertos = list(clientes_http)
            clientes_http.clear()
        for cli in abertos:
            try:
                cli.close()
            except OSError:
                pass

    class _ServidorRastreadorHTTP(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    def _ler_estado() -> tuple[str, str, str, str]:
        with lock_estado:
            return (
                estado_mut["tema"],
                estado_mut["estado"],
                estado_mut["subvista"],
                estado_mut["url_base"],
            )

    def _enviar_resposta(
        handler: BaseHTTPRequestHandler,
        *,
        status: int,
        corpo: bytes,
        tipo: str,
        caminho_req: str,
        extras: Sequence[tuple[str, str]] = (),
        enviar_corpo: bool = True,
    ) -> None:
        cabs = cabecalhos_para_caminho(caminho_req, cabecalhos)
        handler.send_response(status)
        handler.send_header("Content-Type", tipo)
        handler.send_header("Content-Length", str(len(corpo)))
        vistos = {"content-type", "content-length"}
        for nome, valor in (*extras, *cabs):
            chave = nome.lower()
            if chave in vistos:
                continue
            vistos.add(chave)
            handler.send_header(nome, valor)
        handler.end_headers()
        if enviar_corpo and corpo:
            handler.wfile.write(corpo)

    class _HandlerRastreador(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            del format, args

        def _recusar_escrita(self) -> None:
            caminho = unquote(urlsplit(self.path).path)
            metodo = str(self.command or "POST").upper()
            motivo = f"método HTTP {metodo} recusado no adaptador somente leitura do rastreador"
            trilha.registrar_escrita_bloqueada(metodo, caminho, 405, motivo)
            corpo = _problem_json(405, "Método não permitido", motivo)
            _enviar_resposta(
                self,
                status=405,
                corpo=corpo,
                tipo="application/problem+json; charset=utf-8",
                caminho_req=caminho,
                extras=(("Allow", "GET, HEAD"), ("Cache-Control", "no-store")),
            )

        do_POST = _recusar_escrita
        do_PUT = _recusar_escrita
        do_PATCH = _recusar_escrita
        do_DELETE = _recusar_escrita
        do_OPTIONS = _recusar_escrita

        def _atender_api(self, caminho: str, query: str, *, enviar_corpo: bool) -> None:
            tema, estado, subvista, url_base = _ler_estado()
            if caminho == "/api/preferencia/tema":
                corpo = json.dumps({"valor": tema}).encode("utf-8")
                trilha.registrar_requisicao("GET", caminho, 200, "estatico")
                _enviar_resposta(
                    self,
                    status=200,
                    corpo=corpo,
                    tipo="application/json; charset=utf-8",
                    caminho_req=caminho,
                    extras=(("Cache-Control", "no-store"),),
                    enviar_corpo=enviar_corpo,
                )
                return
            if caminho == "/api/faces":
                corpo = json.dumps(
                    {
                        "telas": [
                            {
                                "id": "rastreador",
                                "rotulo": "Rastreador",
                                "href": f"{url_base}/quadros",
                                "posicao": 1,
                                "face": "rastreador",
                            }
                        ]
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                trilha.registrar_requisicao("GET", caminho, 200, "estatico")
                _enviar_resposta(
                    self,
                    status=200,
                    corpo=corpo,
                    tipo="application/json; charset=utf-8",
                    caminho_req=caminho,
                    extras=(("Cache-Control", "no-store"),),
                    enviar_corpo=enviar_corpo,
                )
                return

            tpl_get = contrato.casar_get(caminho)
            if tpl_get is None:
                tpl_mut = contrato.casar_mutacao(caminho)
                if tpl_mut is not None:
                    motivo = f"rota de mutação '{tpl_mut}' recusada em modo somente leitura"
                    trilha.registrar_escrita_bloqueada("GET", caminho, 403, motivo)
                    _enviar_resposta(
                        self,
                        status=403,
                        corpo=_problem_json(403, "Rota proibida", motivo),
                        tipo="application/problem+json; charset=utf-8",
                        caminho_req=caminho,
                        extras=(("Cache-Control", "no-store"),),
                        enviar_corpo=enviar_corpo,
                    )
                    return
                _enviar_resposta(
                    self,
                    status=404,
                    corpo=_problem_json(404, "Rota não declarada", f"rota '{caminho}' ausente em rastreador.yaml"),
                    tipo="application/problem+json; charset=utf-8",
                    caminho_req=caminho,
                    extras=(("Cache-Control", "no-store"),),
                    enviar_corpo=enviar_corpo,
                )
                return

            permitidas = _ROTAS_GET_POR_SUBVISTA.get(subvista, ())
            if tpl_get not in permitidas:
                motivo = f"rota '{tpl_get}' fora da lista GET da sub-vista '{subvista}'"
                trilha.registrar_escrita_bloqueada("GET", caminho, 403, motivo)
                _enviar_resposta(
                    self,
                    status=403,
                    corpo=_problem_json(403, "Rota fora da sub-vista", motivo),
                    tipo="application/problem+json; charset=utf-8",
                    caminho_req=caminho,
                    extras=(("Cache-Control", "no-store"),),
                    enviar_corpo=enviar_corpo,
                )
                return

            if estado != "cheio":
                st, tipo, corpo = _envelope_raro_rastreador(tpl_get, estado=estado)
                trilha.registrar_requisicao("GET", caminho, st, "envelope")
                _enviar_resposta(
                    self,
                    status=st,
                    corpo=corpo,
                    tipo=tipo,
                    caminho_req=caminho,
                    extras=(("Cache-Control", "no-store"),),
                    enviar_corpo=enviar_corpo,
                )
                return

            restante = deadline - time.monotonic()
            if restante <= 0.0:
                rec = _recusa_servidor(
                    caminho,
                    "prazo monotônico esgotado ao consultar API do rastreador no estado cheio",
                    saida=5,
                    codigo="tempo-esgotado",
                )
                trilha.registrar_erro_fatal(rec)
                _enviar_resposta(
                    self,
                    status=504,
                    corpo=_problem_json(504, "Prazo esgotado", rec.cura),
                    tipo="application/problem+json; charset=utf-8",
                    caminho_req=caminho,
                    extras=(("Cache-Control", "no-store"),),
                    enviar_corpo=enviar_corpo,
                )
                return

            url_destino = f"{base_rastreador}{caminho}" + (f"?{query}" if query else "")
            try:
                resp = _obter_cliente_http().get(
                    url_destino,
                    headers={
                        "x-auth-request-preferred-username": sujeito,
                        "Accept": "application/json",
                    },
                    timeout=httpx.Timeout(
                        min(12.0, max(0.5, restante)),
                        connect=min(4.0, max(0.5, restante)),
                    ),
                )
            except httpx.TimeoutException:
                rec = _recusa_servidor(
                    caminho,
                    f"API do rastreador excedeu o prazo em GET {caminho}",
                    saida=5,
                    codigo="tempo-esgotado",
                )
                trilha.registrar_erro_fatal(rec)
                _enviar_resposta(
                    self,
                    status=504,
                    corpo=_problem_json(504, "Prazo esgotado", rec.cura),
                    tipo="application/problem+json; charset=utf-8",
                    caminho_req=caminho,
                    extras=(("Cache-Control", "no-store"),),
                    enviar_corpo=enviar_corpo,
                )
                return
            except (httpx.HTTPError, OSError) as exc:
                rec = _recusa_servidor(
                    caminho,
                    f"API do rastreador indisponível em GET {caminho}: {exc}",
                )
                trilha.registrar_erro_fatal(rec)
                _enviar_resposta(
                    self,
                    status=503,
                    corpo=_problem_json(503, "API indisponível", rec.cura),
                    tipo="application/problem+json; charset=utf-8",
                    caminho_req=caminho,
                    extras=(("Cache-Control", "no-store"),),
                    enviar_corpo=enviar_corpo,
                )
                return

            trilha.registrar_requisicao(
                "GET",
                f"{caminho}?{query}" if query else caminho,
                resp.status_code,
                "proxy-get",
            )
            tipo_resp = resp.headers.get("content-type") or "application/json; charset=utf-8"
            _enviar_resposta(
                self,
                status=resp.status_code,
                corpo=resp.content,
                tipo=tipo_resp,
                caminho_req=caminho,
                extras=(("Cache-Control", "no-store"),),
                enviar_corpo=enviar_corpo,
            )

        def _servir(self, *, enviar_corpo: bool) -> None:
            partes = urlsplit(self.path)
            caminho = unquote(partes.path)
            if caminho.startswith("/api/"):
                self._atender_api(caminho, partes.query, enviar_corpo=enviar_corpo)
                return
            if caminho.startswith("/taipa/"):
                rel = caminho.removeprefix("/taipa/")
                status, arq = _resolver_estatico_seguro(raiz_taipa, rel, tentar_index=False)
            elif caminho in _HTML_POR_SUBVISTA_RASTREADOR:
                status, arq = _resolver_estatico_seguro(
                    raiz_tela, _HTML_POR_SUBVISTA_RASTREADOR[caminho], tentar_index=False
                )
            else:
                status, arq = _resolver_estatico_seguro(raiz_tela, caminho, tentar_index=False)
            trilha.registrar_requisicao("GET" if enviar_corpo else "HEAD", caminho, status, "estatico")
            if status != 200 or arq is None:
                _enviar_resposta(
                    self,
                    status=status,
                    corpo=b"",
                    tipo="text/plain; charset=utf-8",
                    caminho_req=caminho,
                    enviar_corpo=False,
                )
                return
            corpo = arq.read_bytes()
            tipo = _TIPOS_CONTEUDO.get(arq.suffix.lower(), "application/octet-stream")
            _enviar_resposta(
                self,
                status=200,
                corpo=corpo,
                tipo=tipo,
                caminho_req=caminho,
                extras=(("Cache-Control", "no-store"),),
                enviar_corpo=enviar_corpo,
            )

        def do_GET(self) -> None:
            self._servir(enviar_corpo=True)

        def do_HEAD(self) -> None:
            self._servir(enviar_corpo=False)

    try:
        servidor = _ServidorRastreadorHTTP(("127.0.0.1", 0), _HandlerRastreador)
    except OSError as exc:
        _fechar_clientes_http()
        raise _recusa_servidor(
            "tela:rastreador",
            f"falha ao iniciar servidor efêmero do rastreador em 127.0.0.1: {exc}",
        ) from exc

    porta = int(servidor.server_address[1])
    url_base = f"http://127.0.0.1:{porta}"
    estado_mut["url_base"] = url_base
    thread = threading.Thread(
        target=servidor.serve_forever,
        kwargs={"poll_interval": 0.1},
        daemon=True,
    )
    thread.start()

    refs_cache: dict[str, str] = {}

    def _atualizar_tema(novo: str) -> None:
        with lock_estado:
            estado_mut["tema"] = novo

    def _atualizar_estado(novo: str) -> None:
        with lock_estado:
            estado_mut["estado"] = novo

    def _atualizar_subvista(nova: str) -> None:
        with lock_estado:
            estado_mut["subvista"] = nova

    def _rota_sugerida(estado: str, subvista: str | None) -> str:
        sub = subvista or "quadros"
        if sub == "quadros":
            return "/quadros"
        if sub == "balde":
            return "/balde"
        if sub == "capacidades":
            return "/capacidades"
        if sub in ("card", "hierarquia"):
            if estado == "cheio":
                if sub not in refs_cache:
                    refs_cache[sub] = _descobrir_ref_rastreador_vivo(
                        base_rastreador=base_rastreador,
                        sujeito=sujeito,
                        subvista=sub,
                        deadline=deadline,
                    )
                ref = refs_cache[sub]
            else:
                ref = _REF_EPICO_CONTRATUAL if sub == "hierarquia" else _REF_CARD_CONTRATUAL
            return f"/{sub}#/{ref}"
        return "/quadros"

    try:
        yield ServidorLocalAtivo(
            url_base=url_base,
            cabecalhos_aplicados=tuple(nome for nome, _ in cabecalhos),
            trilha=trilha,
            atualizar_tema=_atualizar_tema,
            atualizar_estado=_atualizar_estado,
            atualizar_subvista=_atualizar_subvista,
            rota_inicial_sugerida=_rota_sugerida,
        )
    finally:
        servidor.shutdown()
        servidor.server_close()
        thread.join(timeout=3.0)
        _fechar_clientes_http()
