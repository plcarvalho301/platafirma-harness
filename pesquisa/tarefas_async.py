"""Fila durável em disco e executor assíncrono para percursos e coletas extensas (#4849 t4).

Persiste cada tarefa com identificador UUID v7 em `<raiz_deposito>/.tarefas/<id>.json`
(diretório `0700`, gravação atômica por `mkstemp` + `fsync` + `os.replace`) e o estado
de retomada em `<id>.checkpoint.json` antes de submeter ao `ThreadPoolExecutor`
limitado a dois executores simultâneos e teto de dezesseis tarefas ativas/pendentes.

Cumpre F1, F4, F5, F6, F7, F8, F9, C5, C6, C8, L1, L5 e L9 do gabarito de antipadrões:
  - toda consulta de status e listagem lê diretamente os arquivos em disco;
  - reinício do serviço reconcilia tarefas órfãs para `interrompida`;
  - SIGTERM aciona parada cooperativa gravando checkpoint antes de encerrar.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import extrator
from . import manifesto as M
from . import percorrer as P
from .deposito import validar_slug_deposito
from .envelope import FalhaFonte, UsoInvalido
from .lote import gerar_uuid_v7

if TYPE_CHECKING:
    from .guarda import ProxyLocalGuarda
    from .memoria import MemoriaTrabalhos

DIR_TAREFAS_NOME = ".tarefas"
VERSAO_TAREFA = 1
VERSAO_CHECKPOINT_COLETAR = 1
MAX_EXECUTORES = 2
MAX_TAREFAS_ATIVAS = 16
PRAZO_ASYNC_PADRAO_S = 1800.0
PRAZO_ASYNC_MIN_S = 1.0
PRAZO_ASYNC_MAX_S = 7200.0
MAX_TENTATIVAS_TAREFA = 10
CHECKPOINT_COLETAR_CADA_ITENS = 5
CHECKPOINT_COLETAR_CADA_S = 5.0
TIMEOUT_FECHAMENTO_PADRAO_S = 10.0

ESTADOS_VALIDOS = frozenset(
    {"enfileirada", "em-execucao", "concluida", "interrompida", "cancelada", "falhou"}
)
ESTADOS_ATIVOS = frozenset({"enfileirada", "em-execucao"})
TIPOS_VALIDOS = frozenset({"percorrer", "coletar"})
_RE_ID_TAREFA = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_MODO_DIR_TAREFAS = 0o700
_MODO_ARQ_TAREFA = 0o600


@dataclass
class _HandleTarefa:
    parar: threading.Event
    cancelar: threading.Event
    future: Future[None] | None = None


def _validar_id_tarefa(id_tarefa: str | None) -> str:
    if not isinstance(id_tarefa, str):
        raise UsoInvalido("tarefa-invalida")
    limpo = id_tarefa.strip()
    if not limpo or not _RE_ID_TAREFA.fullmatch(limpo):
        raise UsoInvalido("tarefa-invalida")
    return limpo.lower()


def _validar_prazo_async(prazo_s: float | None) -> float:
    if prazo_s is None:
        return PRAZO_ASYNC_PADRAO_S
    if isinstance(prazo_s, bool) or not isinstance(prazo_s, (int, float)):
        raise UsoInvalido("prazo-async-invalido")
    valor = float(prazo_s)
    if valor < PRAZO_ASYNC_MIN_S or valor > PRAZO_ASYNC_MAX_S:
        raise UsoInvalido("prazo-async-fora-da-faixa")
    return valor


def _gravar_json_atomico(destino: Path, dados: dict[str, Any]) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    conteudo = (json.dumps(dados, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd, tmp_nome = tempfile.mkstemp(prefix=f".{destino.name}.", dir=str(destino.parent))
    try:
        os.fchmod(fd, _MODO_ARQ_TAREFA)
        with os.fdopen(fd, "wb") as fh:
            fh.write(conteudo)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_nome, destino)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_nome)
        raise


def _ler_json_seguro(caminho: Path) -> dict[str, Any] | None:
    try:
        bruto = caminho.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise FalhaFonte("tarefa-ilegivel", detalhe=str(exc)) from exc
    try:
        dados = json.loads(bruto)
    except ValueError as exc:
        raise FalhaFonte("tarefa-corrompida", detalhe=str(exc)) from exc
    if not isinstance(dados, dict):
        raise FalhaFonte("tarefa-corrompida", detalhe="registro não é objeto JSON")
    return dados


def _parsear_iso_utc(texto: Any) -> float | None:
    if not isinstance(texto, str) or not texto:
        return None
    try:
        dt = datetime.fromisoformat(texto.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _resumir_resultado_percorrer(res: dict[str, Any]) -> dict[str, Any]:
    return {
        "semente": res.get("semente"),
        "dominios": res.get("dominios"),
        "parou_por": res.get("parou_por"),
        "pendentes_fila": res.get("pendentes_fila", 0),
        "tem_pendencias": bool(res.get("tem_pendencias", False)),
        "resumo": res.get("resumo"),
        "grafo": res.get("grafo"),
        "sitemaps": res.get("sitemaps"),
        "manifesto": res.get("manifesto"),
    }


def _indexar_custodiadas_manifesto(trab: M.Trabalho) -> dict[str, dict[str, Any]]:
    """Indexa URLs já custodiadas com sucesso em `MANIFESTO.jsonl` para retomada idempotente."""
    index: dict[str, dict[str, Any]] = {}
    for ln in trab.linhas():
        if ln.get("nao_achado") or ln.get("falha"):
            continue
        if ln.get("ato") not in ("ler", "coletar") or not isinstance(ln.get("n"), int):
            continue
        item = {
            "url": str(ln.get("url") or ""),
            "n": ln.get("n"),
            "sha256": ln.get("sha256"),
            "status": ln.get("status"),
            "tipo_real": ln.get("tipo"),
            "binario": bool(ln.get("binario", False)),
            "ok": True,
            "ja_custodiada": True,
        }
        for chave in (ln.get("url"), ln.get("url_final")):
            if isinstance(chave, str) and chave:
                index.setdefault(chave, item)
    return index


def _validar_checkpoint_coletar(dados: Any) -> dict[str, dict[str, Any]]:
    if dados is None:
        return {}
    if not isinstance(dados, dict) or dados.get("versao") != VERSAO_CHECKPOINT_COLETAR or dados.get("tipo") != "coletar":
        raise FalhaFonte("checkpoint-invalido", detalhe="checkpoint de coletar incompatível")
    concluidas = dados.get("concluidas")
    if not isinstance(concluidas, dict) or not all(
        isinstance(k, str) and isinstance(v, dict) for k, v in concluidas.items()
    ):
        raise FalhaFonte("checkpoint-invalido", detalhe="mapa de URLs concluídas inválido")
    return {k: dict(v) for k, v in concluidas.items()}


def _coletar_uma_url(
    url: str,
    trab: M.Trabalho,
    *,
    imagens: bool,
    proxy: ProxyLocalGuarda | None,
    cota: extrator.CotaNavegador,
    reg_mem: Any,
    coletor_url: Callable[[str, M.Trabalho, bool], dict[str, Any]] | None,
) -> dict[str, Any]:
    if coletor_url is not None:
        return coletor_url(url, trab, imagens)
    try:
        r = extrator.ler(
            url,
            trab,
            foco=None,
            render=False,
            max_chars=0,
            offset=0,
            imagens=imagens,
            custodia=True,
            proxy_local=proxy,
            registrar_conexao=trab.grava_conexao,
            cota_navegador=cota,
            memoria=reg_mem,
        )
        item: dict[str, Any] = {
            "url": url,
            "n": r.get("n"),
            "sha256": r["sha256"],
            "status": r["status"],
            "tipo_real": r.get("tipo_real"),
            "binario": r.get("binario", False),
            "ok": True,
        }
        if r.get("imagens"):
            item["imagens"] = r["imagens"]
        if r.get("segunda_tentativa"):
            item["segunda_tentativa"] = r["segunda_tentativa"]
        if r.get("quase_duplicata_de") is not None:
            item["quase_duplicata_de"] = r["quase_duplicata_de"]
        return item
    except FalhaFonte as exc:
        item_err: dict[str, Any] = {"url": url, "ok": False, "causa": exc.causa}
        sug = exc.extra.get("sugestao")
        if sug:
            item_err["sugestao"] = "ler <url> --render" if sug == "--render" else sug
        if exc.extra.get("segunda_tentativa"):
            item_err["segunda_tentativa"] = exc.extra["segunda_tentativa"]
        return item_err


def _validar_parametros_percorrer(parametros: dict[str, Any]) -> dict[str, Any]:
    semente = str(parametros.get("semente") or "").strip()
    if not semente:
        raise UsoInvalido("semente-ausente")
    cfg = P.ConfigPercurso(
        semente=semente,
        dominios=tuple(parametros.get("dominios") or ()),
        profundidade_max=int(parametros.get("profundidade", P.PROFUNDIDADE_PADRAO)),
        teto=int(parametros.get("teto", P.TETO_PADRAO)),
        intervalo_s=float(parametros.get("intervalo", P.INTERVALO_PADRAO_S)),
    )
    semente_limpa, dominios, _ = P._validar_config(cfg)
    return {
        "semente": semente_limpa,
        "dominios": sorted(dominios),
        "profundidade": cfg.profundidade_max,
        "teto": cfg.teto,
        "intervalo": cfg.intervalo_s,
    }


def _validar_parametros_coletar(parametros: dict[str, Any]) -> dict[str, Any]:
    urls_brutas = parametros.get("urls")
    if not isinstance(urls_brutas, list) or not urls_brutas:
        raise UsoInvalido("urls-ausentes")
    urls = [str(u).strip() for u in urls_brutas if str(u).strip()]
    if not urls:
        raise UsoInvalido("urls-ausentes")
    return {
        "urls": urls,
        "imagens": bool(parametros.get("imagens", False)),
    }


class GerenciadorTarefasAsync:
    """Fila durável em disco e pool limitado para percursos e coletas assíncronas."""

    def __init__(
        self,
        raiz_deposito: Path,
        *,
        memoria: MemoriaTrabalhos | None = None,
        proxy: ProxyLocalGuarda | None = None,
        log_conexoes: Path | None = None,
        max_executores: int = MAX_EXECUTORES,
        max_ativas: int = MAX_TAREFAS_ATIVAS,
        coletor_url: Callable[[str, M.Trabalho, bool], dict[str, Any]] | None = None,
        fabrica_opcoes_rede: Callable[[extrator.CotaNavegador, Any], P.OpcoesRede] | None = None,
        relogio_mono: Callable[[], float] = time.monotonic,
    ) -> None:
        self.raiz_deposito = Path(raiz_deposito)
        self.dir_tarefas = self.raiz_deposito / DIR_TAREFAS_NOME
        self._garantir_dir_tarefas()
        self._memoria = memoria
        self._proxy = proxy
        self._log_conexoes = log_conexoes
        self._max_executores = max(1, int(max_executores))
        self._max_ativas = max(1, int(max_ativas))
        self._coletor_url = coletor_url
        self._fabrica_opcoes_rede = fabrica_opcoes_rede
        self._relogio_mono = relogio_mono
        self._lock = threading.Lock()
        self._encerrando = threading.Event()
        self._handles: dict[str, _HandleTarefa] = {}
        self._pool = ThreadPoolExecutor(
            max_workers=self._max_executores,
            thread_name_prefix="pf-tarefa-async",
        )

    def _garantir_dir_tarefas(self) -> None:
        self.dir_tarefas.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(self.dir_tarefas, _MODO_DIR_TAREFAS)

    def trava_operacao(self) -> threading.Lock:
        """Exposta ao gestor do depósito para serializar checagem de descarte com agendamento."""
        return self._lock

    def _caminho_tarefa(self, id_tarefa: str) -> Path:
        return self.dir_tarefas / f"{id_tarefa}.json"

    def _caminho_checkpoint(self, id_tarefa: str) -> Path:
        return self.dir_tarefas / f"{id_tarefa}.checkpoint.json"

    def _listar_arquivos_tarefa(self) -> list[Path]:
        if not self.dir_tarefas.is_dir():
            return []
        out: list[Path] = []
        for entrada in os.scandir(self.dir_tarefas):
            nome = entrada.name
            if (
                nome.startswith(".")
                or not nome.endswith(".json")
                or nome.endswith(".checkpoint.json")
                or not entrada.is_file(follow_symlinks=False)
            ):
                continue
            out.append(Path(entrada.path))
        return out

    def _ler_todas_do_disco(self) -> list[dict[str, Any]]:
        tarefas: list[dict[str, Any]] = []
        for arq in self._listar_arquivos_tarefa():
            try:
                dado = _ler_json_seguro(arq)
            except FalhaFonte:
                continue
            if dado is not None and isinstance(dado.get("id_tarefa"), str):
                tarefas.append(dado)
        tarefas.sort(key=lambda t: str(t.get("id_tarefa") or ""), reverse=True)
        return tarefas

    def _contar_ativas_disco(self) -> int:
        return sum(1 for t in self._ler_todas_do_disco() if t.get("estado") in ESTADOS_ATIVOS)

    def trabalhos_com_tarefa_ativa(self) -> set[str]:
        """Deriva diretamente do disco o conjunto de trabalhos com tarefa ativa/pendente."""
        return {
            str(t["trabalho"])
            for t in self._ler_todas_do_disco()
            if t.get("estado") in ESTADOS_ATIVOS and isinstance(t.get("trabalho"), str)
        }

    def tem_tarefa_ativa(self, trabalho: str) -> bool:
        """Retorna True se o trabalho possui tarefa enfileirada ou em execução em disco."""
        return trabalho in self.trabalhos_com_tarefa_ativa()

    def reconciliar_na_subida(self) -> list[str]:
        """Marca tarefas órfãs (`enfileirada`/`em-execucao`) de processo anterior como `interrompida`."""
        reconciliadas: list[str] = []
        agora = M.agora_utc()
        with self._lock:
            for dado in self._ler_todas_do_disco():
                id_t = str(dado["id_tarefa"])
                if dado.get("estado") in ESTADOS_ATIVOS and id_t not in self._handles:
                    dado["estado"] = "interrompida"
                    dado["causa"] = "servico-reiniciado"
                    dado["atualizada_em"] = agora
                    dado["finalizada_em"] = agora
                    dado["tem_checkpoint"] = self._caminho_checkpoint(id_t).is_file()
                    _gravar_json_atomico(self._caminho_tarefa(id_t), dado)
                    reconciliadas.append(id_t)
        return reconciliadas

    def _persistir_atualizacao(self, id_tarefa: str, **campos: Any) -> dict[str, Any]:
        caminho = self._caminho_tarefa(id_tarefa)
        with self._lock:
            atual = _ler_json_seguro(caminho)
            if atual is None:
                raise FalhaFonte("tarefa-inexistente", id_tarefa=id_tarefa)
            atual.update(campos)
            atual["atualizada_em"] = M.agora_utc()
            _gravar_json_atomico(caminho, atual)
            return dict(atual)

    def _salvar_checkpoint(self, id_tarefa: str, checkpoint: dict[str, Any]) -> None:
        _gravar_json_atomico(self._caminho_checkpoint(id_tarefa), checkpoint)

    def _carregar_checkpoint(self, id_tarefa: str) -> dict[str, Any] | None:
        return _ler_json_seguro(self._caminho_checkpoint(id_tarefa))

    def _remover_checkpoint(self, id_tarefa: str) -> None:
        with contextlib.suppress(FileNotFoundError, OSError):
            self._caminho_checkpoint(id_tarefa).unlink()

    def _agendar(
        self,
        *,
        tipo: str,
        trabalho: str,
        alvo: str,
        parametros: dict[str, Any],
        prazo_async_s: float,
        checkpoint_inicial: dict[str, Any] | None,
        progresso_inicial: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if self._encerrando.is_set():
            raise FalhaFonte("servico-em-encerramento")
        slug = validar_slug_deposito(trabalho)
        prazo = _validar_prazo_async(prazo_async_s)
        id_tarefa = gerar_uuid_v7()
        agora = M.agora_utc()
        registro: dict[str, Any] = {
            "versao": VERSAO_TAREFA,
            "id_tarefa": id_tarefa,
            "tipo": tipo,
            "trabalho": slug,
            "estado": "enfileirada",
            "alvo": alvo,
            "parametros": parametros,
            "prazo_async_s": prazo,
            "criada_em": agora,
            "iniciada_em": None,
            "atualizada_em": agora,
            "finalizada_em": None,
            "pid_dono": os.getpid(),
            "executor": "pf-coleta-pesquisa",
            "tentativas": 1,
            "causa": None,
            "progresso": dict(progresso_inicial) if progresso_inicial else {},
            "resultado": None,
            "tem_checkpoint": checkpoint_inicial is not None,
        }
        with self._lock:
            self._garantir_dir_tarefas()
            if self._contar_ativas_disco() >= self._max_ativas:
                raise FalhaFonte("fila-tarefas-cheia", limite=self._max_ativas)
            if checkpoint_inicial is not None:
                self._salvar_checkpoint(id_tarefa, checkpoint_inicial)
            _gravar_json_atomico(self._caminho_tarefa(id_tarefa), registro)
            handle = _HandleTarefa(parar=threading.Event(), cancelar=threading.Event())
            self._handles[id_tarefa] = handle
            handle.future = self._pool.submit(self._executar_worker, id_tarefa, handle)
        return dict(registro)

    def agendar_percorrer(
        self,
        trabalho: str,
        parametros: dict[str, Any],
        *,
        prazo_async_s: float = PRAZO_ASYNC_PADRAO_S,
        checkpoint_inicial: dict[str, Any] | None = None,
        progresso_inicial: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Persiste e enfileira um percurso assíncrono com checkpoint opcional."""
        params_ok = _validar_parametros_percorrer(parametros)
        return self._agendar(
            tipo="percorrer",
            trabalho=trabalho,
            alvo=params_ok["semente"],
            parametros=params_ok,
            prazo_async_s=prazo_async_s,
            checkpoint_inicial=checkpoint_inicial,
            progresso_inicial=progresso_inicial,
        )

    def agendar_coletar(
        self,
        trabalho: str,
        parametros: dict[str, Any],
        *,
        prazo_async_s: float = PRAZO_ASYNC_PADRAO_S,
        checkpoint_inicial: dict[str, Any] | None = None,
        progresso_inicial: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Persiste e enfileira uma coleta em lote assíncrona com checkpoint opcional."""
        params_ok = _validar_parametros_coletar(parametros)
        urls = params_ok["urls"]
        alvo = f"{len(urls)} URL(s): {urls[0]}"
        return self._agendar(
            tipo="coletar",
            trabalho=trabalho,
            alvo=alvo,
            parametros=params_ok,
            prazo_async_s=prazo_async_s,
            checkpoint_inicial=checkpoint_inicial,
            progresso_inicial=progresso_inicial,
        )

    def status(self, id_tarefa: str) -> dict[str, Any]:
        """Consulta o estado de uma tarefa diretamente do arquivo em disco."""
        id_limpo = _validar_id_tarefa(id_tarefa)
        dado = _ler_json_seguro(self._caminho_tarefa(id_limpo))
        if dado is None:
            raise FalhaFonte("tarefa-inexistente", id_tarefa=id_limpo)
        dado["tem_checkpoint"] = self._caminho_checkpoint(id_limpo).is_file()
        return dado

    def listar(
        self,
        *,
        trabalho: str | None = None,
        estado: str | None = None,
    ) -> dict[str, Any]:
        """Lista tarefas derivadas diretamente dos arquivos em disco com métricas da fila."""
        if estado is not None and estado not in ESTADOS_VALIDOS:
            raise UsoInvalido(f"estado-tarefa-invalido:{estado}")
        slug_filtro = validar_slug_deposito(trabalho) if trabalho else None
        todas = self._ler_todas_do_disco()

        contagem: dict[str, int] = {e: 0 for e in sorted(ESTADOS_VALIDOS)}
        agora_s = time.time()
        mais_antiga_enfileirada: float | None = None
        filtradas: list[dict[str, Any]] = []

        for t in todas:
            est_t = str(t.get("estado") or "")
            if est_t in contagem:
                contagem[est_t] += 1
            if est_t == "enfileirada":
                ts = _parsear_iso_utc(t.get("criada_em"))
                if ts is not None:
                    idade = max(0.0, agora_s - ts)
                    if mais_antiga_enfileirada is None or idade > mais_antiga_enfileirada:
                        mais_antiga_enfileirada = idade
            if slug_filtro and t.get("trabalho") != slug_filtro:
                continue
            if estado and est_t != estado:
                continue
            filtradas.append(t)

        return {
            "tarefas": filtradas,
            "total": len(filtradas),
            "ativas": contagem["enfileirada"] + contagem["em-execucao"],
            "contagem_por_estado": contagem,
            "idade_pendente_mais_antiga_s": (
                round(mais_antiga_enfileirada, 1) if mais_antiga_enfileirada is not None else None
            ),
        }

    def retomar(self, id_tarefa: str, *, prazo_async_s: float | None = None) -> dict[str, Any]:
        """Retoma uma tarefa interrompida ou falha a partir do checkpoint persistido."""
        if self._encerrando.is_set():
            raise FalhaFonte("servico-em-encerramento")
        id_limpo = _validar_id_tarefa(id_tarefa)
        caminho = self._caminho_tarefa(id_limpo)
        with self._lock:
            dado = _ler_json_seguro(caminho)
            if dado is None:
                raise FalhaFonte("tarefa-inexistente", id_tarefa=id_limpo)
            estado = str(dado.get("estado") or "")
            if estado == "concluida":
                raise UsoInvalido("tarefa-ja-concluida")
            if estado in ESTADOS_ATIVOS:
                raise UsoInvalido("tarefa-em-execucao")
            if estado == "cancelada":
                raise UsoInvalido("tarefa-cancelada")
            tentativas = int(dado.get("tentativas") or 1)
            if tentativas >= MAX_TENTATIVAS_TAREFA:
                raise UsoInvalido("limite-retomadas-excedido")
            if self._contar_ativas_disco() >= self._max_ativas:
                raise FalhaFonte("fila-tarefas-cheia", limite=self._max_ativas)
            if prazo_async_s is not None:
                dado["prazo_async_s"] = _validar_prazo_async(prazo_async_s)
            dado["estado"] = "enfileirada"
            dado["tentativas"] = tentativas + 1
            dado["causa"] = None
            dado["finalizada_em"] = None
            dado["pid_dono"] = os.getpid()
            dado["atualizada_em"] = M.agora_utc()
            dado["tem_checkpoint"] = self._caminho_checkpoint(id_limpo).is_file()
            _gravar_json_atomico(caminho, dado)
            handle = _HandleTarefa(parar=threading.Event(), cancelar=threading.Event())
            self._handles[id_limpo] = handle
            handle.future = self._pool.submit(self._executar_worker, id_limpo, handle)
            return dict(dado)

    def cancelar(self, id_tarefa: str) -> dict[str, Any]:
        """Cancela uma tarefa enfileirada, ativa ou interrompida de forma cooperativa."""
        id_limpo = _validar_id_tarefa(id_tarefa)
        caminho = self._caminho_tarefa(id_limpo)
        with self._lock:
            dado = _ler_json_seguro(caminho)
            if dado is None:
                raise FalhaFonte("tarefa-inexistente", id_tarefa=id_limpo)
            estado = str(dado.get("estado") or "")
            if estado == "concluida":
                raise UsoInvalido("tarefa-ja-concluida")
            if estado == "cancelada":
                return dict(dado)
            handle = self._handles.get(id_limpo)
            if handle is not None:
                handle.cancelar.set()
                handle.parar.set()
                cancelado_antes_inicio = bool(handle.future is not None and handle.future.cancel())
                if cancelado_antes_inicio:
                    self._handles.pop(id_limpo, None)
            else:
                cancelado_antes_inicio = True

            agora = M.agora_utc()
            if cancelado_antes_inicio or estado not in ESTADOS_ATIVOS:
                dado["estado"] = "cancelada"
                dado["causa"] = "cancelada-pelo-usuario"
                dado["finalizada_em"] = agora
            else:
                dado["causa"] = "cancelamento-solicitado"
            dado["atualizada_em"] = agora
            _gravar_json_atomico(caminho, dado)
            return dict(dado)

    def fechar(self, *, timeout_s: float = TIMEOUT_FECHAMENTO_PADRAO_S) -> None:
        """Aciona parada cooperativa de todas as tarefas ativas (ex.: SIGTERM)."""
        self._encerrando.set()
        futures: list[Future[None]] = []
        with self._lock:
            for handle in self._handles.values():
                handle.parar.set()
                if handle.future is not None:
                    if not handle.future.cancel():
                        futures.append(handle.future)
        if futures:
            wait(futures, timeout=max(0.1, float(timeout_s)))
        self._pool.shutdown(wait=False, cancel_futures=True)
        agora = M.agora_utc()
        with self._lock:
            for dado in self._ler_todas_do_disco():
                if dado.get("estado") in ESTADOS_ATIVOS:
                    id_t = str(dado["id_tarefa"])
                    dado["estado"] = "interrompida"
                    dado["causa"] = "servico-reiniciado"
                    dado["atualizada_em"] = agora
                    dado["finalizada_em"] = agora
                    dado["tem_checkpoint"] = self._caminho_checkpoint(id_t).is_file()
                    _gravar_json_atomico(self._caminho_tarefa(id_t), dado)

    def _obter_memoria_trabalho(self, trab: M.Trabalho) -> Any:
        if self._memoria is None:
            return None
        return self._memoria.obter(trab.slug, linhas_manifesto=trab.linhas())

    def _executar_worker(self, id_tarefa: str, handle: _HandleTarefa) -> None:
        try:
            dado = _ler_json_seguro(self._caminho_tarefa(id_tarefa))
            if dado is None:
                return
            if handle.cancelar.is_set():
                self._persistir_atualizacao(
                    id_tarefa,
                    estado="cancelada",
                    causa="cancelada-pelo-usuario",
                    finalizada_em=M.agora_utc(),
                )
                return
            if self._encerrando.is_set() or handle.parar.is_set():
                self._persistir_atualizacao(
                    id_tarefa,
                    estado="interrompida",
                    causa="servico-reiniciado",
                    finalizada_em=M.agora_utc(),
                )
                return

            agora = M.agora_utc()
            self._persistir_atualizacao(
                id_tarefa,
                estado="em-execucao",
                iniciada_em=dado.get("iniciada_em") or agora,
                pid_dono=os.getpid(),
            )
            tipo = str(dado.get("tipo") or "")
            if tipo == "percorrer":
                self._rodar_percorrer(id_tarefa, dado, handle)
            elif tipo == "coletar":
                self._rodar_coletar(id_tarefa, dado, handle)
            else:
                raise UsoInvalido(f"tipo-tarefa-desconhecido:{tipo}")
        except (FalhaFonte, UsoInvalido) as exc:
            self._persistir_atualizacao(
                id_tarefa,
                estado="falhou",
                causa=exc.causa,
                finalizada_em=M.agora_utc(),
                tem_checkpoint=self._caminho_checkpoint(id_tarefa).is_file(),
            )
        except Exception as exc:  # noqa: BLE001 — borda do executor assíncrono: registra causa no disco sem derrubar o pool
            self._persistir_atualizacao(
                id_tarefa,
                estado="falhou",
                causa=f"erro-interno:{type(exc).__name__}",
                finalizada_em=M.agora_utc(),
                tem_checkpoint=self._caminho_checkpoint(id_tarefa).is_file(),
            )
        finally:
            with self._lock:
                if self._handles.get(id_tarefa) is handle:
                    self._handles.pop(id_tarefa, None)

    def _rodar_percorrer(self, id_tarefa: str, dado: dict[str, Any], handle: _HandleTarefa) -> None:
        slug = str(dado["trabalho"])
        params = dict(dado.get("parametros") or {})
        prazo_s = float(dado.get("prazo_async_s") or PRAZO_ASYNC_PADRAO_S)
        trab = M.Trabalho(slug, raiz=self.raiz_deposito, custodia=True, log_conexoes=self._log_conexoes)
        reg_mem = self._obter_memoria_trabalho(trab)
        cota = extrator.CotaNavegador()
        ckpt_inicial = self._carregar_checkpoint(id_tarefa)
        cfg = P.ConfigPercurso(
            semente=str(params["semente"]),
            dominios=tuple(params.get("dominios") or ()),
            profundidade_max=int(params.get("profundidade", P.PROFUNDIDADE_PADRAO)),
            teto=int(params.get("teto", P.TETO_PADRAO)),
            intervalo_s=float(params.get("intervalo", P.INTERVALO_PADRAO_S)),
            prazo_total_s=prazo_s,
        )
        opcoes = (
            self._fabrica_opcoes_rede(cota, reg_mem)
            if self._fabrica_opcoes_rede is not None
            else P.OpcoesRede(proxy_local=self._proxy, cota_navegador=cota, memoria=reg_mem)
        )

        def _ao_progredir(prog: dict[str, Any], ckpt: dict[str, Any]) -> None:
            self._salvar_checkpoint(id_tarefa, ckpt)
            self._persistir_atualizacao(id_tarefa, progresso=prog, tem_checkpoint=True)

        res = P.percorrer(
            cfg,
            trab,
            opcoes_rede=opcoes,
            checkpoint_inicial=ckpt_inicial,
            ao_progredir=_ao_progredir,
            deve_parar=handle.parar,
        )
        ckpt_final = res.get("checkpoint")
        resumo_res = _resumir_resultado_percorrer(res)
        progresso_final = {
            "paginas_visitadas": int((res.get("resumo") or {}).get("paginas_visitadas", 0)),
            "requisicoes_get": int((res.get("resumo") or {}).get("requisicoes_get", 0)),
            "teto": cfg.teto,
            "nos": int((res.get("resumo") or {}).get("nos", 0)),
            "arestas": int((res.get("resumo") or {}).get("arestas", 0)),
            "pendentes_fila": int(res.get("pendentes_fila", 0)),
        }

        if handle.cancelar.is_set():
            if ckpt_final is not None:
                self._salvar_checkpoint(id_tarefa, ckpt_final)
            self._persistir_atualizacao(
                id_tarefa,
                estado="cancelada",
                causa="cancelada-pelo-usuario",
                progresso=progresso_final,
                resultado=resumo_res,
                finalizada_em=M.agora_utc(),
                tem_checkpoint=ckpt_final is not None,
            )
            return

        parou_por = str(res.get("parou_por") or "")
        if self._encerrando.is_set() or parou_por == "interrompido":
            if ckpt_final is not None:
                self._salvar_checkpoint(id_tarefa, ckpt_final)
            self._persistir_atualizacao(
                id_tarefa,
                estado="interrompida",
                causa="servico-reiniciado" if self._encerrando.is_set() else "interrompida",
                progresso=progresso_final,
                resultado=resumo_res,
                finalizada_em=M.agora_utc(),
                tem_checkpoint=ckpt_final is not None,
            )
            return

        if parou_por == "prazo" and res.get("tem_pendencias"):
            if ckpt_final is not None:
                self._salvar_checkpoint(id_tarefa, ckpt_final)
            self._persistir_atualizacao(
                id_tarefa,
                estado="interrompida",
                causa="prazo-async-esgotado",
                progresso=progresso_final,
                resultado=resumo_res,
                finalizada_em=M.agora_utc(),
                tem_checkpoint=ckpt_final is not None,
            )
            return

        self._remover_checkpoint(id_tarefa)
        self._persistir_atualizacao(
            id_tarefa,
            estado="concluida",
            causa=None,
            progresso=progresso_final,
            resultado=resumo_res,
            finalizada_em=M.agora_utc(),
            tem_checkpoint=False,
        )

    def _rodar_coletar(self, id_tarefa: str, dado: dict[str, Any], handle: _HandleTarefa) -> None:
        slug = str(dado["trabalho"])
        params = dict(dado.get("parametros") or {})
        urls: list[str] = [str(u) for u in params.get("urls") or []]
        imagens = bool(params.get("imagens", False))
        prazo_s = float(dado.get("prazo_async_s") or PRAZO_ASYNC_PADRAO_S)
        prazo_fim = self._relogio_mono() + prazo_s

        trab = M.Trabalho(slug, raiz=self.raiz_deposito, custodia=True, log_conexoes=self._log_conexoes)
        reg_mem = self._obter_memoria_trabalho(trab)
        cota = extrator.CotaNavegador()
        concluidas = _validar_checkpoint_coletar(self._carregar_checkpoint(id_tarefa))
        custodiadas = _indexar_custodiadas_manifesto(trab)

        puladas = 0
        ultima_gravacao_n = len(concluidas)
        ultima_gravacao_t = self._relogio_mono()
        interrompida_causa: str | None = None

        for indice, url in enumerate(urls):
            if handle.cancelar.is_set():
                interrompida_causa = "cancelada-pelo-usuario"
                break
            if self._encerrando.is_set() or handle.parar.is_set():
                interrompida_causa = "servico-reiniciado" if self._encerrando.is_set() else "interrompida"
                break
            if self._relogio_mono() >= prazo_fim:
                interrompida_causa = "prazo-async-esgotado"
                break

            anterior = concluidas.get(url)
            if anterior is not None and anterior.get("ok"):
                puladas += 1
                continue
            if url in custodiadas:
                concluidas[url] = dict(custodiadas[url])
                puladas += 1
                continue

            item = _coletar_uma_url(
                url,
                trab,
                imagens=imagens,
                proxy=self._proxy,
                cota=cota,
                reg_mem=reg_mem,
                coletor_url=self._coletor_url,
            )
            concluidas[url] = item
            agora_m = self._relogio_mono()
            if (
                (len(concluidas) - ultima_gravacao_n) >= CHECKPOINT_COLETAR_CADA_ITENS
                or (agora_m - ultima_gravacao_t) >= CHECKPOINT_COLETAR_CADA_S
            ):
                ultima_gravacao_n = len(concluidas)
                ultima_gravacao_t = agora_m
                self._gravar_progresso_coletar(id_tarefa, urls, concluidas, puladas, indice + 1)

        self._finalizar_coletar(
            id_tarefa,
            trab=trab,
            urls=urls,
            concluidas=concluidas,
            puladas=puladas,
            interrompida_causa=interrompida_causa,
            cancelada=handle.cancelar.is_set(),
        )

    def _gravar_progresso_coletar(
        self,
        id_tarefa: str,
        urls: list[str],
        concluidas: dict[str, dict[str, Any]],
        puladas: int,
        indice: int,
    ) -> None:
        ckpt = {
            "versao": VERSAO_CHECKPOINT_COLETAR,
            "tipo": "coletar",
            "concluidas": concluidas,
            "indice": indice,
        }
        self._salvar_checkpoint(id_tarefa, ckpt)
        ok_n = sum(1 for v in concluidas.values() if v.get("ok"))
        falhas_n = sum(1 for v in concluidas.values() if not v.get("ok"))
        prog = {
            "processadas": len(concluidas),
            "total": len(urls),
            "ok": ok_n,
            "falhas": falhas_n,
            "puladas": puladas,
        }
        self._persistir_atualizacao(id_tarefa, progresso=prog, tem_checkpoint=True)

    def _finalizar_coletar(
        self,
        id_tarefa: str,
        *,
        trab: M.Trabalho,
        urls: list[str],
        concluidas: dict[str, dict[str, Any]],
        puladas: int,
        interrompida_causa: str | None,
        cancelada: bool,
    ) -> None:
        colhidos = [concluidas[u] for u in urls if u in concluidas]
        ok_n = sum(1 for v in colhidos if v.get("ok"))
        falhas_n = sum(1 for v in colhidos if not v.get("ok"))
        prog = {
            "processadas": len(colhidos),
            "total": len(urls),
            "ok": ok_n,
            "falhas": falhas_n,
            "puladas": puladas,
        }
        resultado = {
            "coletados": colhidos,
            "total": len(colhidos),
            "ok": ok_n,
            "falhas": falhas_n,
            "manifesto": {"arquivo": str(trab.manifesto)},
        }
        if interrompida_causa is not None:
            ckpt = {
                "versao": VERSAO_CHECKPOINT_COLETAR,
                "tipo": "coletar",
                "concluidas": concluidas,
                "indice": len(colhidos),
            }
            self._salvar_checkpoint(id_tarefa, ckpt)
            estado = "cancelada" if cancelada else "interrompida"
            self._persistir_atualizacao(
                id_tarefa,
                estado=estado,
                causa=interrompida_causa,
                progresso=prog,
                resultado=resultado,
                finalizada_em=M.agora_utc(),
                tem_checkpoint=True,
            )
            return

        self._remover_checkpoint(id_tarefa)
        self._persistir_atualizacao(
            id_tarefa,
            estado="concluida",
            causa=None,
            progresso=prog,
            resultado=resultado,
            finalizada_em=M.agora_utc(),
            tem_checkpoint=False,
        )
