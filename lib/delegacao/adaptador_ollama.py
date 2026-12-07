"""Adaptador HTTP direto para modelo local Qwen via Ollama (2026.4777.p1, p7, r4, r7, r9).

Executa a cadeirinha `quinzinho` em turno único e sem ferramentas contra o daemon
local em loopback (`127.0.0.1:11434`), com:
- validação de loopback em `base_url` e ausência de ferramentas (`superficie.verbos`);
- medição de contexto pelo tokenizador Qwen (`lib/tokenizador.py`) sem truncamento silencioso;
- pré-voo HTTP rápido em `/api/version` e `/api/tags` validando tag e digest SHA-256 travado;
- fila de 1 slot GPU por `fcntl.flock` em `raizes.instancia()/var/tmp/delegacoes/ollama-gpu.lock`;
- guarda de VRAM via `/api/ps` e `nvidia-smi` contra `vram_max_mib` e folga mínima da placa;
- chamada `POST /api/chat` com `stream: true`, `think: false`, `keep_alive` curto,
  `num_ctx` explícito, `num_predict` limitado e `temperature: 0`, com corte limpo em
  `parou-no-teto` (nunca saída 5) antes de `RuntimeMaxSec`.
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import math
import os
import re
import shutil
import stat
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import raizes
import tokenizador

from . import (
    DESFECHO_PAROU_NO_TETO,
    SAIDA_DEPENDENCIA,
    SAIDA_INDETERMINAVEL,
    SAIDA_OK,
    SAIDA_RECUSA,
    SAIDA_USO,
    ErroDelegacao,
    ResultadoExecucaoDelegacao,
)
from .ambiente import mascarar_segredos
from .montador import extrair_desfecho

URL_OLLAMA_PADRAO = "http://127.0.0.1:11434"
TIMEOUT_PRE_VOO_S = 3.0
TIMEOUT_SILENCIO_S = 60.0
FOLGA_ENCERRAMENTO_S = 5.0
KEEP_ALIVE_PADRAO = "2m"
NUM_CTX_PADRAO = 16384
NUM_PREDICT_PADRAO = 2048
MARGEM_RESERVA_CTX = 256
MIN_TOKENS_SAIDA = 64
VRAM_MAX_PADRAO_MIB = 12288
FOLGA_MINIMA_GPU_MIB = 512
MARGEM_KV_MIN_MIB = 512
RAZAO_KV_POR_TOKEN_CTX = 8
TAMANHO_FALLBACK_TAG_MIB = 2048
PRAZO_FILA_MIN_S = 5.0
PRAZO_FILA_MAX_S = 60.0
FRACAO_PRAZO_FILA = 0.4
INTERVALO_POLL_FILA_S = 0.25
INTERVALO_POLL_VRAM_S = 0.5
TIMEOUT_NVIDIA_SMI_S = 3.0
TIMEOUT_SOCKET_MIN_S = 0.1
TEMPO_MAXIMO_PADRAO_S = 300.0
BYTES_POR_MIB = 1024 * 1024
NS_POR_MS = 1_000_000
HTTP_OK = 200
COLUNAS_VRAM_MIN = 2
MODO_DIR_TRAVA = stat.S_IRWXU
MODO_ARQ_TRAVA = stat.S_IRUSR | stat.S_IWUSR

_HOSTS_LOOPBACK: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
_RE_DESFECHO_EXPLICITO = re.compile(
    r"(?im)^\s*(?:DESFECHO|FECHO)\s*:\s*(concluiu|parou-no-teto|parou-por-decisao-de-negocio)\s*$"
)


@dataclass(frozen=True, slots=True)
class PedidoOllama:
    """Insumos consolidados para uma invocação do adaptador Ollama local."""

    projecao: Mapping[str, Any]
    sistema: str
    tarefa: str


@dataclass(frozen=True, slots=True)
class ConfigAdaptadorOllama:
    """Dependências e parâmetros injetáveis do adaptador Ollama."""

    base_url: str = URL_OLLAMA_PADRAO
    arquivo_trava_gpu: Path | None = None
    timeout_pre_voo_s: float = TIMEOUT_PRE_VOO_S
    timeout_silencio_s: float = TIMEOUT_SILENCIO_S
    prazo_fila_s: float | None = None
    folga_encerramento_s: float = FOLGA_ENCERRAMENTO_S
    keep_alive: str = KEEP_ALIVE_PADRAO
    num_predict_padrao: int = NUM_PREDICT_PADRAO
    abrir_http: Callable[..., Any] | None = None
    ler_vram: Callable[[], tuple[int, int] | Mapping[str, Any]] | None = None
    medir_tokens_fn: Callable[[str], Any] | None = None
    relogio: Callable[[], float] = time.monotonic
    dormir: Callable[[float], None] = time.sleep


@dataclass(frozen=True, slots=True)
class _LeituraVram:
    livre_mib: int
    total_mib: int


@dataclass(frozen=True, slots=True)
class _InfoTagOllama:
    nome: str
    digest: str
    size_bytes: int


@dataclass(frozen=True, slots=True)
class _ParametrosOllama:
    base_url: str
    modelo_execucao: str
    digest_esperado: str
    num_ctx: int
    num_predict: int
    entrada_pre_voo: int
    metodo_tokenizador: str
    tempo_maximo: float
    vram_max_mib: int
    prazo_fila_s: float
    credencial: str
    keep_alive: str


@dataclass(frozen=True, slots=True)
class _CtxChatOllama:
    abrir_http: Callable[..., Any]
    deadline_exec: float
    duracao_fila_ms: int


@dataclass(slots=True)
class _EstadoStream:
    partes: list[str] = field(default_factory=list)
    pensou: bool = False
    prompt_eval_count: int = 0
    eval_count: int = 0
    load_duration: int = 0
    prompt_eval_duration: int = 0
    eval_duration: int = 0
    total_duration: int = 0
    done_reason: str = ""
    concluido: bool = False


def validar_base_url_ollama(base_url: str) -> str:
    """Recusa qualquer URL Ollama fora do loopback HTTP (2026.4777.r7)."""
    limpa = (base_url or "").strip()
    partes = urlsplit(limpa)
    host = (partes.hostname or "").lower()
    if partes.scheme not in {"http", "https"} or host not in _HOSTS_LOOPBACK:
        raise ErroDelegacao(
            SAIDA_RECUSA,
            "ollama-nao-loopback",
            f"base_url do Ollama fora de loopback: {mascarar_segredos(limpa)}",
        )
    return limpa.rstrip("/")


def _normalizar_digest(valor: Any) -> str:
    texto = str(valor or "").strip().lower()
    if texto.startswith("sha256:"):
        return texto.removeprefix("sha256:")
    return texto


def _ns_para_ms(valor_ns: int) -> int:
    if valor_ns <= 0:
        return 0
    return int(valor_ns // NS_POR_MS)


def _criar_abridor_http(abrir_http: Callable[..., Any] | None) -> Callable[..., Any]:
    if abrir_http is not None:
        return abrir_http
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return opener.open


def _validar_orcamento_entrada(
    sistema: str,
    tarefa: str,
    *,
    num_ctx: int,
    num_predict_padrao: int,
    medir_tokens_fn: Callable[[str], Any] | None,
) -> tuple[int, int, str]:
    medir = medir_tokens_fn or tokenizador.medir_tokens
    med_sys = medir(sistema)
    med_tar = medir(tarefa)
    if (
        getattr(med_sys, "origem", None) != "tokenizador_local"
        or getattr(med_tar, "origem", None) != "tokenizador_local"
    ):
        metodo = getattr(med_sys, "metodo", None) or getattr(med_tar, "metodo", None) or "indisponível"
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "tokenizador-qwen-indisponivel",
            f"tokenizador local Qwen indisponível para pré-voo ({metodo})",
        )
    entrada_pre_voo = int(med_sys.tokens) + int(med_tar.tokens)
    espaco_saida = num_ctx - entrada_pre_voo - MARGEM_RESERVA_CTX
    if espaco_saida < MIN_TOKENS_SAIDA:
        raise ErroDelegacao(
            SAIDA_USO,
            "entrada-excede-contexto",
            (
                f"entrada ({entrada_pre_voo} tokens pelo tokenizador Qwen) excede o orçamento útil "
                f"de num_ctx={num_ctx} (margem={MARGEM_RESERVA_CTX}, mínimo de saída={MIN_TOKENS_SAIDA})"
            ),
        )
    num_predict = min(int(num_predict_padrao), espaco_saida)
    return entrada_pre_voo, num_predict, str(getattr(med_sys, "metodo", "tokenizador qwen2.5"))


def _extrair_parametros(pedido: PedidoOllama, cfg: ConfigAdaptadorOllama) -> _ParametrosOllama:
    base_url = validar_base_url_ollama(cfg.base_url)
    projecao = pedido.projecao
    superficie = projecao.get("superficie") if isinstance(projecao.get("superficie"), Mapping) else {}
    verbos = tuple(str(v) for v in (superficie.get("verbos") or ()) if str(v).strip())
    if verbos:
        raise ErroDelegacao(
            SAIDA_RECUSA,
            "ollama-ferramentas-vedadas",
            f"adaptador Ollama não habilita ferramentas (superficie.verbos={list(verbos)})",
        )

    modelo_info = projecao.get("modelo") if isinstance(projecao.get("modelo"), Mapping) else {}
    teto = projecao.get("teto") if isinstance(projecao.get("teto"), Mapping) else {}
    conta_info = projecao.get("conta_pagadora") if isinstance(projecao.get("conta_pagadora"), Mapping) else {}

    modelo_execucao = str(modelo_info.get("modelo_execucao") or "").strip()
    if not modelo_execucao:
        raise ErroDelegacao(
            SAIDA_USO,
            "modelo-ollama-ausente",
            "projeção sem modelo.modelo_execucao declarado para Ollama",
        )
    digest_esperado = _normalizar_digest(modelo_info.get("digest"))
    num_ctx = int(teto.get("num_ctx") or NUM_CTX_PADRAO)
    tempo_maximo = float(teto.get("tempo_maximo") or TEMPO_MAXIMO_PADRAO_S)
    vram_max_mib = int(teto.get("vram_max_mib") or VRAM_MAX_PADRAO_MIB)
    num_predict_alvo = int(teto.get("num_predict") or cfg.num_predict_padrao)

    entrada_pre_voo, num_predict, metodo_tok = _validar_orcamento_entrada(
        pedido.sistema,
        pedido.tarefa,
        num_ctx=num_ctx,
        num_predict_padrao=num_predict_alvo,
        medir_tokens_fn=cfg.medir_tokens_fn,
    )
    prazo_fila = (
        float(cfg.prazo_fila_s)
        if cfg.prazo_fila_s is not None
        else min(PRAZO_FILA_MAX_S, max(PRAZO_FILA_MIN_S, tempo_maximo * FRACAO_PRAZO_FILA))
    )
    conta_id = str(conta_info.get("id") or "ollama").strip()
    return _ParametrosOllama(
        base_url=base_url,
        modelo_execucao=modelo_execucao,
        digest_esperado=digest_esperado,
        num_ctx=num_ctx,
        num_predict=num_predict,
        entrada_pre_voo=entrada_pre_voo,
        metodo_tokenizador=metodo_tok,
        tempo_maximo=tempo_maximo,
        vram_max_mib=vram_max_mib,
        prazo_fila_s=prazo_fila,
        credencial=f"local:{conta_id}",
        keep_alive=cfg.keep_alive,
    )


def _status_http(resp: Any) -> int:
    status = getattr(resp, "status", None)
    if isinstance(status, int):
        return status
    getcode = getattr(resp, "getcode", None)
    if callable(getcode):
        codigo = getcode()
        if isinstance(codigo, int):
            return codigo
    return HTTP_OK


def _http_json_get(
    abrir_http: Callable[..., Any],
    url: str,
    *,
    timeout_s: float,
) -> dict[str, Any]:
    req = urllib.request.Request(url, method="GET")
    try:
        with abrir_http(req, timeout=timeout_s) as resp:
            status = _status_http(resp)
            if status != HTTP_OK:
                raise ErroDelegacao(
                    SAIDA_DEPENDENCIA,
                    "ollama-indisponivel",
                    f"GET {url} respondeu HTTP {status}",
                )
            bruto = resp.read()
    except ErroDelegacao:
        raise
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "ollama-indisponivel",
            mascarar_segredos(f"falha ao consultar {url}: {exc}"),
        ) from exc

    texto = bruto.decode("utf-8", errors="replace") if isinstance(bruto, (bytes, bytearray)) else str(bruto)
    try:
        dados = json.loads(texto)
    except ValueError as exc:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "ollama-indisponivel",
            mascarar_segredos(f"resposta JSON inválida de {url}: {exc}"),
        ) from exc
    if not isinstance(dados, dict):
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "ollama-indisponivel",
            f"resposta inesperada de {url}: esperado objeto JSON",
        )
    return dados


def _tag_casa(item: Mapping[str, Any], modelo_execucao: str) -> bool:
    candidatos = {str(item.get("name") or "").strip(), str(item.get("model") or "").strip()}
    candidatos.discard("")
    return modelo_execucao in candidatos or (
        ":" not in modelo_execucao and f"{modelo_execucao}:latest" in candidatos
    )


def _pre_voo_ollama(
    params: _ParametrosOllama,
    *,
    abrir_http: Callable[..., Any],
    timeout_s: float,
) -> _InfoTagOllama:
    _http_json_get(abrir_http, f"{params.base_url}/api/version", timeout_s=timeout_s)
    tags_doc = _http_json_get(abrir_http, f"{params.base_url}/api/tags", timeout_s=timeout_s)
    modelos = tags_doc.get("models")
    if not isinstance(modelos, list):
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "ollama-indisponivel",
            "resposta de /api/tags sem lista `models`",
        )
    encontrada: Mapping[str, Any] | None = None
    for item in modelos:
        if isinstance(item, Mapping) and _tag_casa(item, params.modelo_execucao):
            encontrada = item
            break
    if encontrada is None:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "modelo-ollama-ausente",
            f"tag {params.modelo_execucao!r} ausente em {params.base_url}/api/tags",
        )
    if not params.digest_esperado:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "digest-modelo-ausente",
            f"projeção sem modelo.digest travado para {params.modelo_execucao!r}",
        )
    digest_servido = _normalizar_digest(encontrada.get("digest"))
    if not digest_servido or digest_servido != params.digest_esperado:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "digest-modelo-divergente",
            (
                f"digest de {params.modelo_execucao!r} diverge do travado "
                f"(esperado={params.digest_esperado[:12]}, servido={digest_servido[:12] or 'ausente'})"
            ),
        )
    size_bytes = int(encontrada.get("size") or 0)
    return _InfoTagOllama(
        nome=str(encontrada.get("name") or params.modelo_execucao),
        digest=digest_servido,
        size_bytes=size_bytes,
    )


def _caminho_trava_gpu(cfg: ConfigAdaptadorOllama) -> Path:
    if cfg.arquivo_trava_gpu is not None:
        return Path(cfg.arquivo_trava_gpu)
    return raizes.instancia() / "var" / "tmp" / "delegacoes" / "ollama-gpu.lock"


def _adquirir_trava_gpu(
    caminho: Path,
    *,
    deadline_fila: float,
    relogio: Callable[[], float],
    dormir: Callable[[float], None],
) -> int:
    try:
        caminho.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(caminho.parent, MODO_DIR_TRAVA)
        fd = os.open(str(caminho), os.O_CREAT | os.O_RDWR, MODO_ARQ_TRAVA)
        os.fchmod(fd, MODO_ARQ_TRAVA)
    except OSError as exc:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "gpu-ocupada",
            mascarar_segredos(f"não foi possível abrir trava de GPU em {caminho}: {exc}"),
        ) from exc

    adquirido = False
    while not adquirido:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            adquirido = True
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN):
                with contextlib.suppress(OSError):
                    os.close(fd)
                raise ErroDelegacao(
                    SAIDA_DEPENDENCIA,
                    "gpu-ocupada",
                    mascarar_segredos(f"falha ao adquirir flock em {caminho}: {exc}"),
                ) from exc
            restante = deadline_fila - relogio()
            if restante <= 0:
                with contextlib.suppress(OSError):
                    os.close(fd)
                raise ErroDelegacao(
                    SAIDA_DEPENDENCIA,
                    "gpu-ocupada",
                    f"slot único de GPU ocupado além do limite de fila ({caminho.name})",
                ) from exc
            dormir(min(INTERVALO_POLL_FILA_S, restante))
    return fd


def _ler_vram_nvidia_smi() -> _LeituraVram:
    binario = shutil.which("nvidia-smi")
    if not binario:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "vram-insuficiente",
            "nvidia-smi indisponível no host para conferir VRAM livre",
        )
    try:
        res = subprocess.run(
            [
                binario,
                "--query-gpu=memory.free,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_NVIDIA_SMI_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "vram-insuficiente",
            mascarar_segredos(f"falha ao consultar nvidia-smi: {exc}"),
        ) from exc
    if res.returncode != 0:
        detalhe = mascarar_segredos((res.stderr or res.stdout or "").strip()[:300])
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "vram-insuficiente",
            f"nvidia-smi saiu {res.returncode}: {detalhe}",
        )
    primeira = next((ln.strip() for ln in res.stdout.splitlines() if ln.strip()), "")
    partes = [p.strip() for p in primeira.split(",")]
    if len(partes) < COLUNAS_VRAM_MIN:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "vram-insuficiente",
            f"saída inesperada de nvidia-smi: {primeira!r}",
        )
    try:
        livre_mib = int(float(partes[0]))
        total_mib = int(float(partes[1]))
    except ValueError as exc:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "vram-insuficiente",
            f"valores inválidos de VRAM em nvidia-smi: {primeira!r}",
        ) from exc
    return _LeituraVram(livre_mib=livre_mib, total_mib=total_mib)


def _normalizar_leitura_vram(bruto: Any) -> _LeituraVram:
    if isinstance(bruto, _LeituraVram):
        return bruto
    if isinstance(bruto, tuple) and len(bruto) == COLUNAS_VRAM_MIN:
        return _LeituraVram(livre_mib=int(bruto[0]), total_mib=int(bruto[1]))
    if isinstance(bruto, Mapping):
        total = int(bruto.get("total_mib") or 0)
        if "livre_mib" in bruto and bruto["livre_mib"] is not None:
            return _LeituraVram(livre_mib=int(bruto["livre_mib"]), total_mib=total)
        if "usada_mib" in bruto and bruto["usada_mib"] is not None:
            return _LeituraVram(livre_mib=max(0, total - int(bruto["usada_mib"])), total_mib=total)
    raise ErroDelegacao(
        SAIDA_DEPENDENCIA,
        "vram-insuficiente",
        f"leitura de VRAM em formato não suportado: {type(bruto).__name__}",
    )


def _consultar_residente_ps(
    params: _ParametrosOllama,
    *,
    abrir_http: Callable[..., Any],
    timeout_s: float,
) -> int | None:
    doc = _http_json_get(abrir_http, f"{params.base_url}/api/ps", timeout_s=timeout_s)
    modelos = doc.get("models")
    if not isinstance(modelos, list):
        return None
    for item in modelos:
        if not isinstance(item, Mapping):
            continue
        digest_item = _normalizar_digest(item.get("digest"))
        if _tag_casa(item, params.modelo_execucao) or (
            digest_item and digest_item == params.digest_esperado
        ):
            size_vram = int(item.get("size_vram") or 0)
            return math.ceil(size_vram / BYTES_POR_MIB) if size_vram > 0 else 0
    return None


def _estimar_vram_necessaria_mib(size_bytes: int, num_ctx: int) -> int:
    size_mib = math.ceil(size_bytes / BYTES_POR_MIB) if size_bytes > 0 else TAMANHO_FALLBACK_TAG_MIB
    margem_kv = max(MARGEM_KV_MIN_MIB, num_ctx // RAZAO_KV_POR_TOKEN_CTX)
    return size_mib + margem_kv


def _avaliar_vram_uma_vez(
    params: _ParametrosOllama,
    tag: _InfoTagOllama,
    *,
    abrir_http: Callable[..., Any],
    ler_vram_fn: Callable[[], Any],
    timeout_pre_voo_s: float,
) -> tuple[bool, bool, str]:
    """Devolve `(ok, fatal, motivo)` para a conferência atual de VRAM."""
    residente_mib = _consultar_residente_ps(
        params,
        abrir_http=abrir_http,
        timeout_s=timeout_pre_voo_s,
    )
    try:
        vram = _normalizar_leitura_vram(ler_vram_fn())
    except ErroDelegacao:
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "vram-insuficiente",
            mascarar_segredos(f"falha ao ler VRAM da GPU: {exc}"),
        ) from exc

    if residente_mib is not None:
        if residente_mib > params.vram_max_mib:
            return (
                False,
                True,
                f"modelo residente ocupa {residente_mib} MiB acima de vram_max_mib={params.vram_max_mib}",
            )
        if vram.livre_mib >= FOLGA_MINIMA_GPU_MIB:
            return True, False, ""
        return (
            False,
            False,
            f"VRAM livre ({vram.livre_mib} MiB) abaixo da folga mínima ({FOLGA_MINIMA_GPU_MIB} MiB)",
        )

    estimada_mib = _estimar_vram_necessaria_mib(tag.size_bytes, params.num_ctx)
    if estimada_mib > params.vram_max_mib:
        return (
            False,
            True,
            (
                f"porte estimado de {tag.nome} ({estimada_mib} MiB com num_ctx={params.num_ctx}) "
                f"excede vram_max_mib={params.vram_max_mib}"
            ),
        )
    exigida_mib = estimada_mib + FOLGA_MINIMA_GPU_MIB
    if vram.livre_mib >= exigida_mib:
        return True, False, ""
    return (
        False,
        False,
        (
            f"VRAM livre ({vram.livre_mib} MiB / {vram.total_mib} MiB) insuficiente para "
            f"{tag.nome} (exigido {exigida_mib} MiB = {estimada_mib} MiB + {FOLGA_MINIMA_GPU_MIB} MiB de folga)"
        ),
    )


def _aguardar_vram_disponivel(
    params: _ParametrosOllama,
    tag: _InfoTagOllama,
    cfg: ConfigAdaptadorOllama,
    *,
    abrir_http: Callable[..., Any],
    deadline_fila: float,
) -> None:
    ler_vram_fn = cfg.ler_vram or _ler_vram_nvidia_smi
    disponivel = False
    while not disponivel:
        ok, fatal, motivo = _avaliar_vram_uma_vez(
            params,
            tag,
            abrir_http=abrir_http,
            ler_vram_fn=ler_vram_fn,
            timeout_pre_voo_s=cfg.timeout_pre_voo_s,
        )
        if ok:
            disponivel = True
        else:
            restante = deadline_fila - cfg.relogio()
            if fatal or restante <= 0:
                raise ErroDelegacao(SAIDA_DEPENDENCIA, "vram-insuficiente", motivo)
            cfg.dormir(min(INTERVALO_POLL_VRAM_S, restante))


def _ajustar_timeout_socket(resp: Any, timeout_s: float) -> None:
    fp = getattr(resp, "fp", None)
    raw = getattr(fp, "raw", None)
    sock = getattr(raw, "_sock", None)
    settimeout = getattr(sock, "settimeout", None)
    if callable(settimeout):
        with contextlib.suppress(OSError):
            settimeout(max(TIMEOUT_SOCKET_MIN_S, timeout_s))


def _eh_erro_timeout(exc: BaseException) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    if isinstance(exc, urllib.error.URLError):
        return isinstance(exc.reason, TimeoutError)
    return False


def _motivo_timeout(params: _ParametrosOllama, cfg: ConfigAdaptadorOllama, deadline_exec: float) -> str:
    if cfg.relogio() >= deadline_exec:
        return f"tempo_maximo={int(params.tempo_maximo)}s"
    return f"silencio={int(cfg.timeout_silencio_s)}s"


def _montar_uso(
    params: _ParametrosOllama,
    estado: _EstadoStream,
    *,
    duracao_fila_ms: int,
) -> dict[str, Any]:
    return {
        "entrada": estado.prompt_eval_count or params.entrada_pre_voo,
        "saida": estado.eval_count,
        "entrada_pre_voo": params.entrada_pre_voo,
        "metodo_tokenizador": params.metodo_tokenizador,
        "num_ctx": params.num_ctx,
        "num_predict": params.num_predict,
        "duracao_fila_ms": duracao_fila_ms,
        "duracao_carga_ms": _ns_para_ms(estado.load_duration),
        "duracao_prompt_ms": _ns_para_ms(estado.prompt_eval_duration),
        "duracao_geracao_ms": _ns_para_ms(estado.eval_duration),
        "duracao_total_ms": _ns_para_ms(estado.total_duration),
    }


def _resultado_parou_no_teto(
    params: _ParametrosOllama,
    estado: _EstadoStream,
    *,
    duracao_fila_ms: int,
    motivo_parada: str,
) -> ResultadoExecucaoDelegacao:
    conteudo_parcial = "".join(estado.partes).strip()
    return ResultadoExecucaoDelegacao(
        desfecho=DESFECHO_PAROU_NO_TETO,
        conteudo=conteudo_parcial or f"Execução interrompida no teto ({motivo_parada}).",
        exit_code=SAIDA_OK,
        uso=_montar_uso(params, estado, duracao_fila_ms=duracao_fila_ms),
        credencial=params.credencial,
        motivo_parada=motivo_parada,
    )


def _processar_evento_stream(linha: bytes | str, estado: _EstadoStream) -> bool:
    texto = linha.decode("utf-8", errors="replace") if isinstance(linha, (bytes, bytearray)) else str(linha)
    limpa = texto.strip()
    if not limpa:
        return False
    try:
        ev = json.loads(limpa)
    except ValueError as exc:
        raise ErroDelegacao(
            SAIDA_INDETERMINAVEL,
            "ollama-stream-invalido",
            mascarar_segredos(f"evento NDJSON inválido de /api/chat: {exc}"),
        ) from exc
    if not isinstance(ev, Mapping):
        return False
    if ev.get("error"):
        raise ErroDelegacao(
            SAIDA_INDETERMINAVEL,
            "ollama-falhou",
            mascarar_segredos(f"erro do Ollama durante /api/chat: {ev['error']}"),
        )
    msg = ev.get("message") if isinstance(ev.get("message"), Mapping) else {}
    if msg.get("thinking"):
        estado.pensou = True
    pedaco = msg.get("content")
    if isinstance(pedaco, str) and pedaco:
        estado.partes.append(pedaco)
    if ev.get("done"):
        estado.prompt_eval_count = int(ev.get("prompt_eval_count") or 0)
        estado.eval_count = int(ev.get("eval_count") or 0)
        estado.load_duration = int(ev.get("load_duration") or 0)
        estado.prompt_eval_duration = int(ev.get("prompt_eval_duration") or 0)
        estado.eval_duration = int(ev.get("eval_duration") or 0)
        estado.total_duration = int(ev.get("total_duration") or 0)
        estado.done_reason = str(ev.get("done_reason") or "")
        estado.concluido = True
    return True


def _verificar_prazos_stream(
    params: _ParametrosOllama,
    cfg: ConfigAdaptadorOllama,
    deadline_exec: float,
    ultimo_evento: float,
) -> tuple[float, str | None]:
    agora = cfg.relogio()
    restante_exec = deadline_exec - agora
    if restante_exec <= 0:
        return 0.0, f"tempo_maximo={int(params.tempo_maximo)}s"
    restante_silencio = cfg.timeout_silencio_s - (agora - ultimo_evento)
    if restante_silencio <= 0:
        return 0.0, f"silencio={int(cfg.timeout_silencio_s)}s"
    return min(restante_exec, restante_silencio), None


def _finalizar_stream_chat(
    params: _ParametrosOllama,
    estado: _EstadoStream,
    *,
    duracao_fila_ms: int,
) -> ResultadoExecucaoDelegacao:
    conteudo = "".join(estado.partes)
    if not conteudo.strip():
        motivo = (
            "o modelo gastou o turno em thinking e não produziu message.content"
            if estado.pensou
            else "o modelo devolveu message.content vazio"
        )
        raise ErroDelegacao(SAIDA_INDETERMINAVEL, "ollama-resposta-vazia", motivo)

    desfecho = extrair_desfecho(conteudo)
    motivo_parada = ""
    if estado.done_reason == "length" and _RE_DESFECHO_EXPLICITO.search(conteudo) is None:
        desfecho = DESFECHO_PAROU_NO_TETO
        motivo_parada = f"num_predict={params.num_predict}"
    return ResultadoExecucaoDelegacao(
        desfecho=desfecho,
        conteudo=conteudo,
        exit_code=SAIDA_OK,
        uso=_montar_uso(params, estado, duracao_fila_ms=duracao_fila_ms),
        credencial=params.credencial,
        motivo_parada=motivo_parada,
    )


def _consumir_stream_chat(
    resp: Any,
    params: _ParametrosOllama,
    cfg: ConfigAdaptadorOllama,
    ctx: _CtxChatOllama,
) -> ResultadoExecucaoDelegacao:
    estado = _EstadoStream()
    ultimo_evento = cfg.relogio()
    try:
        while not estado.concluido:
            timeout_leitura, motivo_corte = _verificar_prazos_stream(
                params, cfg, ctx.deadline_exec, ultimo_evento
            )
            if motivo_corte is not None:
                return _resultado_parou_no_teto(
                    params, estado, duracao_fila_ms=ctx.duracao_fila_ms, motivo_parada=motivo_corte
                )
            _ajustar_timeout_socket(resp, timeout_leitura)
            linha = resp.readline()
            if not linha:
                break
            agora_pos = cfg.relogio()
            if _processar_evento_stream(linha, estado):
                ultimo_evento = agora_pos
            if not estado.concluido and agora_pos >= ctx.deadline_exec:
                return _resultado_parou_no_teto(
                    params,
                    estado,
                    duracao_fila_ms=ctx.duracao_fila_ms,
                    motivo_parada=f"tempo_maximo={int(params.tempo_maximo)}s",
                )
    except (TimeoutError, OSError) as exc:
        if _eh_erro_timeout(exc):
            return _resultado_parou_no_teto(
                params,
                estado,
                duracao_fila_ms=ctx.duracao_fila_ms,
                motivo_parada=_motivo_timeout(params, cfg, ctx.deadline_exec),
            )
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "ollama-indisponivel",
            mascarar_segredos(f"conexão interrompida no stream de /api/chat: {exc}"),
        ) from exc

    return _finalizar_stream_chat(params, estado, duracao_fila_ms=ctx.duracao_fila_ms)


def _chamar_chat_ollama(
    pedido: PedidoOllama,
    params: _ParametrosOllama,
    cfg: ConfigAdaptadorOllama,
    ctx: _CtxChatOllama,
) -> ResultadoExecucaoDelegacao:
    restante = ctx.deadline_exec - cfg.relogio()
    if restante <= 0:
        return _resultado_parou_no_teto(
            params,
            _EstadoStream(),
            duracao_fila_ms=ctx.duracao_fila_ms,
            motivo_parada=f"tempo_maximo={int(params.tempo_maximo)}s",
        )
    payload = {
        "model": params.modelo_execucao,
        "messages": [
            {"role": "system", "content": pedido.sistema},
            {"role": "user", "content": pedido.tarefa},
        ],
        "stream": True,
        "think": False,
        "keep_alive": params.keep_alive,
        "options": {
            "num_ctx": params.num_ctx,
            "num_predict": params.num_predict,
            "temperature": 0,
        },
    }
    url = f"{params.base_url}/api/chat"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    timeout_inicial = max(TIMEOUT_SOCKET_MIN_S, min(cfg.timeout_silencio_s, restante))
    try:
        with ctx.abrir_http(req, timeout=timeout_inicial) as resp:
            status = _status_http(resp)
            if status != HTTP_OK:
                raise ErroDelegacao(
                    SAIDA_DEPENDENCIA,
                    "ollama-indisponivel",
                    f"POST {url} respondeu HTTP {status}",
                )
            return _consumir_stream_chat(resp, params, cfg, ctx)
    except ErroDelegacao:
        raise
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
        if _eh_erro_timeout(exc):
            return _resultado_parou_no_teto(
                params,
                _EstadoStream(),
                duracao_fila_ms=ctx.duracao_fila_ms,
                motivo_parada=_motivo_timeout(params, cfg, ctx.deadline_exec),
            )
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "ollama-indisponivel",
            mascarar_segredos(f"falha ao chamar {url}: {exc}"),
        ) from exc


def executar_ollama(
    pedido: PedidoOllama,
    *,
    config: ConfigAdaptadorOllama | None = None,
) -> ResultadoExecucaoDelegacao:
    """Executa uma delegação sem ferramentas em modelo local Qwen via Ollama."""
    cfg = config or ConfigAdaptadorOllama()
    inicio_exec = cfg.relogio()
    params = _extrair_parametros(pedido, cfg)
    abrir_http = _criar_abridor_http(cfg.abrir_http)
    tag = _pre_voo_ollama(params, abrir_http=abrir_http, timeout_s=cfg.timeout_pre_voo_s)

    prazo_exec_s = max(1.0, params.tempo_maximo - float(cfg.folga_encerramento_s))
    deadline_exec = inicio_exec + prazo_exec_s
    inicio_fila = cfg.relogio()
    deadline_fila = min(inicio_fila + params.prazo_fila_s, deadline_exec)

    fd_trava = _adquirir_trava_gpu(
        _caminho_trava_gpu(cfg),
        deadline_fila=deadline_fila,
        relogio=cfg.relogio,
        dormir=cfg.dormir,
    )
    try:
        _aguardar_vram_disponivel(
            params,
            tag,
            cfg,
            abrir_http=abrir_http,
            deadline_fila=deadline_fila,
        )
        duracao_fila_ms = max(0, int((cfg.relogio() - inicio_fila) * 1000))
        ctx = _CtxChatOllama(
            abrir_http=abrir_http,
            deadline_exec=deadline_exec,
            duracao_fila_ms=duracao_fila_ms,
        )
        return _chamar_chat_ollama(pedido, params, cfg, ctx)
    finally:
        with contextlib.suppress(OSError):
            os.close(fd_trava)


__all__ = [
    "FOLGA_ENCERRAMENTO_S",
    "FOLGA_MINIMA_GPU_MIB",
    "KEEP_ALIVE_PADRAO",
    "MARGEM_RESERVA_CTX",
    "NUM_CTX_PADRAO",
    "NUM_PREDICT_PADRAO",
    "TIMEOUT_PRE_VOO_S",
    "TIMEOUT_SILENCIO_S",
    "URL_OLLAMA_PADRAO",
    "VRAM_MAX_PADRAO_MIB",
    "ConfigAdaptadorOllama",
    "PedidoOllama",
    "executar_ollama",
    "validar_base_url_ollama",
]
