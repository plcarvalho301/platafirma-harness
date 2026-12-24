"""Adaptador HTTP direto para modelo local Qwen via Ollama (2026.4777.p1, p7, r4, r7, r9; 2026.5153.r16).

Executa delegações em modelo local contra o daemon em loopback (`127.0.0.1:11434`), com:
- validação de loopback em `base_url` e `url_porta`, recusando ferramentas fora de cadeirinha
  ou em recorte com escrita;
- cliente HTTP sem estado contra a portinha MCP (`/mcp`) aceitando `application/json` e
  `text/event-stream`, com `Authorization: Bearer` mascarado em qualquer erro;
- medição de contexto (sistema, tarefa, ferramentas e histórico por turno) no tokenizador
  local Qwen (`lib/tokenizador.py`) sem truncamento silencioso;
- pré-voo HTTP rápido em `/api/version` e `/api/tags` validando tag e digest SHA-256 travado;
- fila de 1 slot GPU por `fcntl.flock` em `raizes.instancia()/var/tmp/delegacoes/ollama-gpu.lock`;
- guarda de VRAM via `/api/ps` e `nvidia-smi` contra `vram_max_mib` e folga mínima da placa;
- laço multi-turno em `POST /api/chat` com `stream: true`, `think: false`, `keep_alive` curto,
  `num_ctx` explícito, `num_predict` limitado e `temperature: 0`, com corte limpo em
  `parou-no-teto` (nunca saída 5) ao atingir teto de turnos, chamadas, contexto, porta ou prazo.
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import math
import os
import shutil
import stat
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import raizes
import tokenizador

from . import (
    DESFECHO_PAROU_NO_TETO,
    RE_DESFECHO,
    SAIDA_DEPENDENCIA,
    SAIDA_INDETERMINAVEL,
    SAIDA_OK,
    SAIDA_RECUSA,
    SAIDA_USO,
    ErroDelegacao,
    ResultadoExecucaoDelegacao,
)
from .ambiente import (
    URL_PORTA_DELEGACAO_PADRAO,
    exigir_token_bearer,
    mascarar_segredos,
    validar_url_loopback,
)
from .montador import extrair_desfecho

URL_OLLAMA_PADRAO = "http://127.0.0.1:11434"
TIMEOUT_PRE_VOO_S = 3.0
TIMEOUT_SILENCIO_S = 60.0
TIMEOUT_CHAMADA_PORTA_S = 60.0
TIMEOUT_LISTAR_PORTA_MIN_S = 10.0
FOLGA_ENCERRAMENTO_S = 5.0
KEEP_ALIVE_PADRAO = "2m"
NUM_CTX_PADRAO = 16384
NUM_PREDICT_PADRAO = 2048
TETO_TURNOS_PADRAO = 8
TETO_CHAMADAS_PADRAO = 15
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
HTTP_UNAUTHORIZED = 401
COLUNAS_VRAM_MIN = 2
MODO_DIR_TRAVA = stat.S_IRWXU
MODO_ARQ_TRAVA = stat.S_IRUSR | stat.S_IWUSR

_VERSAO_MCP_CANONICA = "2026-07-28"
_CODIGO_TETO_ATINGIDO = "teto-atingido"
_MOTIVO_SUBSESSAO_REVOGADA = "subsessao-revogada"
_SENIORIDADES_COM_RECORTE = frozenset({"junior", "pleno"})
_HOSTS_LOOPBACK: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
_ATOS_CATALOGO_LEITURA: frozenset[str] = frozenset({"ler", "verificar"})
_ATOS_OPERACAO_LEITURA: frozenset[str] = frozenset(
    {
        "buscar",
        "carteira",
        "comentarios",
        "consultar",
        "decidir",
        "diff",
        "ensaiar",
        "estado",
        "estados",
        "historico",
        "isolacao",
        "ler",
        "ler-analise",
        "listar",
        "listar-tudo",
        "modelos",
        "oscap",
        "pesquisar",
        "ssg",
        "status",
        "sub",
        "tipos",
        "verificar",
    }
)
_META_MCP_CANONICO: dict[str, Any] = {
    "io.modelcontextprotocol/protocolVersion": _VERSAO_MCP_CANONICA,
    "io.modelcontextprotocol/clientInfo": {"name": "adaptador-ollama", "version": "1.0"},
    "io.modelcontextprotocol/clientCapabilities": {},
}


@dataclass(frozen=True, slots=True)
class PedidoOllama:
    """Insumos consolidados para uma invocação do adaptador Ollama local."""

    projecao: Mapping[str, Any]
    sistema: str
    tarefa: str
    url_porta: str = URL_PORTA_DELEGACAO_PADRAO
    token_bearer: str = ""
    verbos: Sequence[str] = ()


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
    num_predict_alvo: int
    teto_turnos: int
    teto_chamadas: int
    tempo_maximo: float
    vram_max_mib: int
    prazo_fila_s: float
    credencial: str
    keep_alive: str
    verbos: tuple[str, ...]
    url_porta: str
    token_bearer: str


@dataclass(frozen=True, slots=True)
class _OrcamentoEntrada:
    entrada_pre_voo: int
    num_predict: int
    metodo_tokenizador: str


@dataclass(frozen=True, slots=True)
class _RespostaMcp:
    resultado: dict[str, Any] | None = None
    erro_rpc: dict[str, Any] | None = None
    parada: str = ""


@dataclass(frozen=True, slots=True)
class _CtxChatOllama:
    abrir_http: Callable[..., Any]
    deadline_exec: float
    duracao_fila_ms: int
    orcamento: _OrcamentoEntrada
    tools_ollama: list[dict[str, Any]]
    tools_json: str


@dataclass(slots=True)
class _EstadoStream:
    partes: list[str] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    pensou: bool = False
    prompt_eval_count: int = 0
    eval_count: int = 0
    load_duration: int = 0
    prompt_eval_duration: int = 0
    eval_duration: int = 0
    total_duration: int = 0
    done_reason: str = ""
    concluido: bool = False


@dataclass(slots=True)
class _EstadoLaco:
    prompt_eval_count: int = 0
    eval_count: int = 0
    load_duration: int = 0
    prompt_eval_duration: int = 0
    eval_duration: int = 0
    total_duration: int = 0
    turnos: int = 0
    chamadas: int = 0
    ultimo_conteudo: str = ""
    req_id: int = 1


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


def _validar_ferramentas_locais(
    projecao: Mapping[str, Any], pedido: PedidoOllama
) -> tuple[tuple[str, ...], str, str]:
    superficie = projecao.get("superficie") if isinstance(projecao.get("superficie"), Mapping) else {}
    verbos_proj = tuple(str(v).strip() for v in (superficie.get("verbos") or ()) if str(v).strip())
    verbos_ped = tuple(str(v).strip() for v in (pedido.verbos or ()) if str(v).strip())
    verbos = tuple(dict.fromkeys((*verbos_proj, *verbos_ped)))
    if not verbos:
        return (), "", ""

    senioridade = str(projecao.get("senioridade") or "").strip()
    if senioridade not in _SENIORIDADES_COM_RECORTE:
        raise ErroDelegacao(
            SAIDA_RECUSA,
            "ollama-ferramentas-vedadas",
            f"adaptador Ollama só habilita ferramentas na júnior e na pleno (senioridade={senioridade or 'ausente'})",
        )

    atos_cat = [str(a).strip() for a in (superficie.get("atos_catalogo") or ()) if str(a).strip()]
    if atos_cat:
        fora = sorted({a for a in atos_cat if a not in _ATOS_CATALOGO_LEITURA})
        if fora:
            raise ErroDelegacao(
                SAIDA_RECUSA,
                "ollama-ferramentas-vedadas",
                f"adaptador Ollama recusa ferramentas fora de leitura (atos_catalogo={fora})",
            )
    else:
        apv = superficie.get("atos_por_verbo") if isinstance(superficie.get("atos_por_verbo"), Mapping) else {}
        if not apv:
            raise ErroDelegacao(
                SAIDA_RECUSA,
                "ollama-ferramentas-vedadas",
                "adaptador Ollama exige recorte de leitura declarado para habilitar ferramentas",
            )
        for verbo, lista_atos in apv.items():
            for ato in lista_atos or ():
                if str(ato).strip() not in _ATOS_OPERACAO_LEITURA:
                    raise ErroDelegacao(
                        SAIDA_RECUSA,
                        "ollama-ferramentas-vedadas",
                        f"adaptador Ollama recusa ato fora de leitura ({verbo} {ato})",
                    )

    url_porta = validar_url_loopback(pedido.url_porta)
    token_bearer = exigir_token_bearer(pedido.token_bearer)
    return verbos, url_porta, token_bearer


def _medir_texto_local(texto: str, medir_tokens_fn: Callable[[str], Any] | None) -> tuple[int, str]:
    if not texto:
        return 0, "tokenizador qwen2.5"
    medir = medir_tokens_fn or tokenizador.medir_tokens
    med = medir(texto)
    if getattr(med, "origem", None) != "tokenizador_local":
        metodo = getattr(med, "metodo", None) or "indisponível"
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "tokenizador-qwen-indisponivel",
            f"tokenizador local Qwen indisponível para medição ({metodo})",
        )
    return int(med.tokens), str(getattr(med, "metodo", "tokenizador qwen2.5"))


def _validar_orcamento_entrada(
    sistema: str,
    tarefa: str,
    tools_json: str,
    *,
    num_ctx: int,
    num_predict_alvo: int,
    medir_tokens_fn: Callable[[str], Any] | None,
) -> _OrcamentoEntrada:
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
    tok_tools = 0
    if tools_json:
        tok_tools, _ = _medir_texto_local(tools_json, medir)
    entrada_pre_voo = int(med_sys.tokens) + int(med_tar.tokens) + tok_tools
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
    num_predict = min(int(num_predict_alvo), espaco_saida)
    metodo_tok = str(getattr(med_sys, "metodo", "tokenizador qwen2.5"))
    return _OrcamentoEntrada(
        entrada_pre_voo=entrada_pre_voo,
        num_predict=num_predict,
        metodo_tokenizador=metodo_tok,
    )


def _serializar_mensagens_para_medicao(messages: Sequence[Mapping[str, Any]]) -> str:
    partes: list[str] = []
    for msg in messages:
        role = str(msg.get("role") or "")
        conteudo = str(msg.get("content") or "")
        partes.append(f"{role}:{conteudo}")
        tcs = msg.get("tool_calls")
        if tcs:
            partes.append(json.dumps(tcs, ensure_ascii=False))
    return "\n".join(partes)


def _orcamento_turno(
    messages: Sequence[Mapping[str, Any]],
    params: _ParametrosOllama,
    cfg: ConfigAdaptadorOllama,
    tools_json: str,
) -> int | None:
    """Devolve `num_predict` disponível para o turno ou `None` se estourar `num_ctx`."""
    tok_hist, _ = _medir_texto_local(_serializar_mensagens_para_medicao(messages), cfg.medir_tokens_fn)
    tok_tools = 0
    if tools_json:
        tok_tools, _ = _medir_texto_local(tools_json, cfg.medir_tokens_fn)
    espaco_saida = params.num_ctx - (tok_hist + tok_tools) - MARGEM_RESERVA_CTX
    if espaco_saida < MIN_TOKENS_SAIDA:
        return None
    return min(params.num_predict_alvo, espaco_saida)


def _extrair_parametros(pedido: PedidoOllama, cfg: ConfigAdaptadorOllama) -> _ParametrosOllama:
    base_url = validar_base_url_ollama(cfg.base_url)
    projecao = pedido.projecao
    verbos, url_porta, token_bearer = _validar_ferramentas_locais(projecao, pedido)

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
    teto_turnos = max(1, int(teto.get("turnos") or TETO_TURNOS_PADRAO))
    teto_chamadas = max(1, int(teto.get("chamadas") or TETO_CHAMADAS_PADRAO))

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
        num_predict_alvo=num_predict_alvo,
        teto_turnos=teto_turnos,
        teto_chamadas=teto_chamadas,
        tempo_maximo=tempo_maximo,
        vram_max_mib=vram_max_mib,
        prazo_fila_s=prazo_fila,
        credencial=f"local:{conta_id}",
        keep_alive=cfg.keep_alive,
        verbos=verbos,
        url_porta=url_porta,
        token_bearer=token_bearer,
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


def _extrair_jsonrpc_http(corpo: str, req_id: int) -> dict[str, Any] | None:
    """Extrai o objeto JSON-RPC de resposta `application/json` ou `text/event-stream`."""
    limpo = corpo.strip()
    if not limpo:
        return None
    if limpo.startswith("{"):
        try:
            obj = json.loads(limpo)
            return obj if isinstance(obj, dict) else None
        except ValueError:
            return None
    candidatos: list[dict[str, Any]] = []
    bloco: list[str] = []
    for linha in (*limpo.splitlines(), ""):
        if linha.startswith("data:"):
            bloco.append(linha[5:].lstrip())
            continue
        if not linha.strip() and bloco:
            trecho = "\n".join(bloco).strip()
            bloco.clear()
            if not trecho:
                continue
            try:
                obj = json.loads(trecho)
            except ValueError:
                continue
            if isinstance(obj, dict):
                candidatos.append(obj)
    for item in candidatos:
        if item.get("id") == req_id and ("result" in item or "error" in item):
            return item
    for item in reversed(candidatos):
        if "result" in item or "error" in item:
            return item
    return candidatos[-1] if candidatos else None


def _chamar_mcp_porta(
    params: _ParametrosOllama,
    cfg: ConfigAdaptadorOllama,
    *,
    abrir_http: Callable[..., Any],
    metodo: str,
    rpc_params: Mapping[str, Any],
    req_id: int,
    timeout_s: float,
    deadline_exec: float,
) -> _RespostaMcp:
    restante = deadline_exec - cfg.relogio()
    if restante <= 0:
        return _RespostaMcp(parada=f"tempo_maximo={int(params.tempo_maximo)}s")
    payload = {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": metodo,
        "params": {**rpc_params, "_meta": _META_MCP_CANONICO},
    }
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "Authorization": f"Bearer {params.token_bearer}",
        "MCP-Protocol-Version": _VERSAO_MCP_CANONICA,
        "Mcp-Method": metodo,
    }
    nome_mcp = rpc_params.get("name")
    if isinstance(nome_mcp, str) and nome_mcp:
        headers["Mcp-Name"] = nome_mcp
    req = urllib.request.Request(
        params.url_porta,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    timeout_efetivo = max(TIMEOUT_SOCKET_MIN_S, min(timeout_s, restante))
    try:
        with abrir_http(req, timeout=timeout_efetivo) as resp:
            status = _status_http(resp)
            if status == HTTP_UNAUTHORIZED:
                return _RespostaMcp(parada=_MOTIVO_SUBSESSAO_REVOGADA)
            if status != HTTP_OK:
                raise ErroDelegacao(
                    SAIDA_DEPENDENCIA,
                    "porta-delegacao-indisponivel",
                    f"portinha respondeu HTTP {status} em {metodo}",
                )
            bruto = resp.read()
    except ErroDelegacao:
        raise
    except urllib.error.HTTPError as exc:
        if exc.code == HTTP_UNAUTHORIZED:
            return _RespostaMcp(parada=_MOTIVO_SUBSESSAO_REVOGADA)
        det = ""
        with contextlib.suppress(OSError, ValueError):
            corpo_err = exc.read()
            if isinstance(corpo_err, (bytes, bytearray)) and corpo_err:
                det = f": {corpo_err.decode('utf-8', errors='replace').strip()[:200]}"
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "porta-delegacao-indisponivel",
            mascarar_segredos(f"portinha respondeu HTTP {exc.code} em {metodo}{det}"),
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        if _eh_erro_timeout(exc) and cfg.relogio() >= deadline_exec:
            return _RespostaMcp(parada=f"tempo_maximo={int(params.tempo_maximo)}s")
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "porta-delegacao-indisponivel",
            mascarar_segredos(f"falha ao chamar portinha em {metodo}: {exc}"),
        ) from exc

    texto = bruto.decode("utf-8", errors="replace") if isinstance(bruto, (bytes, bytearray)) else str(bruto)
    msg = _extrair_jsonrpc_http(texto, req_id)
    if msg is None:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "porta-delegacao-indisponivel",
            f"resposta JSON-RPC/SSE inválida da portinha em {metodo}",
        )
    if isinstance(msg.get("error"), Mapping):
        return _RespostaMcp(erro_rpc=dict(msg["error"]))
    if isinstance(msg.get("result"), Mapping):
        return _RespostaMcp(resultado=dict(msg["result"]))
    raise ErroDelegacao(
        SAIDA_DEPENDENCIA,
        "porta-delegacao-indisponivel",
        f"resposta da portinha sem `result` nem `error` em {metodo}",
    )


def _converter_tools_ollama(tools_mcp: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    convertidas: list[dict[str, Any]] = []
    for item in tools_mcp:
        if not isinstance(item, Mapping):
            continue
        nome = str(item.get("name") or "").strip()
        if not nome:
            continue
        desc = str(item.get("description") or "").strip()
        esquema = item.get("inputSchema")
        parametros = dict(esquema) if isinstance(esquema, Mapping) else {"type": "object", "properties": {}}
        convertidas.append(
            {
                "type": "function",
                "function": {
                    "name": nome,
                    "description": desc,
                    "parameters": parametros,
                },
            }
        )
    return convertidas


def _listar_tools_porta(
    params: _ParametrosOllama,
    cfg: ConfigAdaptadorOllama,
    *,
    abrir_http: Callable[..., Any],
    deadline_exec: float,
) -> tuple[list[dict[str, Any]], str]:
    timeout_listar = max(cfg.timeout_pre_voo_s, TIMEOUT_LISTAR_PORTA_MIN_S)
    resp = _chamar_mcp_porta(
        params,
        cfg,
        abrir_http=abrir_http,
        metodo="tools/list",
        rpc_params={},
        req_id=1,
        timeout_s=timeout_listar,
        deadline_exec=deadline_exec,
    )
    if resp.parada:
        return [], resp.parada
    if resp.erro_rpc is not None or resp.resultado is None:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "porta-delegacao-indisponivel",
            mascarar_segredos(f"tools/list recusado pela portinha: {resp.erro_rpc}"),
        )
    brutas = resp.resultado.get("tools")
    if not isinstance(brutas, list):
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "porta-delegacao-indisponivel",
            "tools/list da portinha sem lista `tools`",
        )
    return _converter_tools_ollama(brutas), ""


def _inspecionar_resultado_tool(result: Mapping[str, Any]) -> tuple[str, str]:
    """Extrai texto para o modelo e eventual motivo de parada (`teto-atingido` / `subsessao-revogada`)."""
    partes_texto: list[str] = []
    conteudo = result.get("content")
    if isinstance(conteudo, list):
        for bloco in conteudo:
            if isinstance(bloco, Mapping) and bloco.get("type") == "text":
                trecho = bloco.get("text")
                if isinstance(trecho, str) and trecho:
                    partes_texto.append(trecho)
    estruturado = result.get("structuredContent")
    texto = "\n".join(partes_texto).strip()
    if not texto:
        fonte = estruturado if isinstance(estruturado, Mapping) else result
        texto = json.dumps(fonte, ensure_ascii=False)

    doc: Mapping[str, Any] | None = estruturado if isinstance(estruturado, Mapping) else None
    if doc is None and texto.startswith("{"):
        with contextlib.suppress(ValueError):
            parsed = json.loads(texto)
            if isinstance(parsed, Mapping):
                doc = parsed

    if doc is not None:
        desfecho = doc.get("desfecho") if isinstance(doc.get("desfecho"), Mapping) else {}
        falha = doc.get("falha") if isinstance(doc.get("falha"), Mapping) else {}
        codigo = str(doc.get("codigo") or desfecho.get("codigo") or "")
        onde = str(doc.get("onde") or falha.get("onde") or "")
        if codigo == _CODIGO_TETO_ATINGIDO or doc.get("teto_atingido") is True:
            return texto, _CODIGO_TETO_ATINGIDO
        if onde == "subsessao":
            return texto, _MOTIVO_SUBSESSAO_REVOGADA
    return texto, ""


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
            f"VRAM livre ({vram.livre_mib} MiB) abaixo do necessário para {tag.nome} "
            f"({exigida_mib} MiB = {estimada_mib} MiB + {FOLGA_MINIMA_GPU_MIB} MiB de folga)"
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
    orcamento: _OrcamentoEntrada,
    acum: _EstadoLaco,
    *,
    duracao_fila_ms: int,
) -> dict[str, Any]:
    return {
        "entrada": acum.prompt_eval_count or orcamento.entrada_pre_voo or None,
        "saida": acum.eval_count or None,
        "entrada_pre_voo": orcamento.entrada_pre_voo,
        "metodo_tokenizador": orcamento.metodo_tokenizador,
        "num_ctx": params.num_ctx,
        "num_predict": orcamento.num_predict,
        "turnos": acum.turnos,
        "custo_usd": 0,
        "variacao_uso": None,
        "chamadas": acum.chamadas,
        "duracao_fila_ms": duracao_fila_ms,
        "duracao_carga_ms": _ns_para_ms(acum.load_duration),
        "duracao_prompt_ms": _ns_para_ms(acum.prompt_eval_duration),
        "duracao_geracao_ms": _ns_para_ms(acum.eval_duration),
        "duracao_total_ms": _ns_para_ms(acum.total_duration),
    }


def _acumular_stream(acum: _EstadoLaco, estado: _EstadoStream, *, contar_turno: bool) -> None:
    acum.prompt_eval_count += estado.prompt_eval_count
    acum.eval_count += estado.eval_count
    acum.load_duration += estado.load_duration
    acum.prompt_eval_duration += estado.prompt_eval_duration
    acum.eval_duration += estado.eval_duration
    acum.total_duration += estado.total_duration
    if contar_turno:
        acum.turnos += 1
    parcial = "".join(estado.partes).strip()
    if parcial:
        acum.ultimo_conteudo = parcial


def _resultado_parou_no_teto(
    params: _ParametrosOllama,
    orcamento: _OrcamentoEntrada,
    acum: _EstadoLaco,
    *,
    duracao_fila_ms: int,
    motivo_parada: str,
    estado_parcial: _EstadoStream | None = None,
) -> ResultadoExecucaoDelegacao:
    if estado_parcial is not None:
        _acumular_stream(acum, estado_parcial, contar_turno=False)
    conteudo_parcial = acum.ultimo_conteudo.strip()
    return ResultadoExecucaoDelegacao(
        desfecho=DESFECHO_PAROU_NO_TETO,
        conteudo=conteudo_parcial or f"Execução interrompida no teto ({motivo_parada}).",
        exit_code=SAIDA_OK,
        uso=_montar_uso(params, orcamento, acum, duracao_fila_ms=duracao_fila_ms),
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
    tcs = msg.get("tool_calls")
    if isinstance(tcs, list):
        for tc in tcs:
            if isinstance(tc, Mapping):
                estado.tool_calls.append(dict(tc))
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


def _consumir_stream_turno(
    resp: Any,
    params: _ParametrosOllama,
    cfg: ConfigAdaptadorOllama,
    deadline_exec: float,
) -> tuple[_EstadoStream, str | None]:
    estado = _EstadoStream()
    ultimo_evento = cfg.relogio()
    try:
        while not estado.concluido:
            timeout_leitura, motivo_corte = _verificar_prazos_stream(
                params, cfg, deadline_exec, ultimo_evento
            )
            if motivo_corte is not None:
                return estado, motivo_corte
            _ajustar_timeout_socket(resp, timeout_leitura)
            linha = resp.readline()
            if not linha:
                break
            agora_pos = cfg.relogio()
            if _processar_evento_stream(linha, estado):
                ultimo_evento = agora_pos
            if not estado.concluido and agora_pos >= deadline_exec:
                return estado, f"tempo_maximo={int(params.tempo_maximo)}s"
    except (TimeoutError, OSError) as exc:
        if _eh_erro_timeout(exc):
            return estado, _motivo_timeout(params, cfg, deadline_exec)
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "ollama-indisponivel",
            mascarar_segredos(f"conexão interrompida no stream de /api/chat: {exc}"),
        ) from exc
    return estado, None


def _chamar_turno_ollama(
    messages: Sequence[Mapping[str, Any]],
    num_predict: int,
    params: _ParametrosOllama,
    cfg: ConfigAdaptadorOllama,
    ctx: _CtxChatOllama,
) -> tuple[_EstadoStream, str | None]:
    restante = ctx.deadline_exec - cfg.relogio()
    if restante <= 0:
        return _EstadoStream(), f"tempo_maximo={int(params.tempo_maximo)}s"
    payload: dict[str, Any] = {
        "model": params.modelo_execucao,
        "messages": list(messages),
        "stream": True,
        "think": False,
        "keep_alive": params.keep_alive,
        "options": {
            "num_ctx": params.num_ctx,
            "num_predict": num_predict,
            "temperature": 0,
        },
    }
    if ctx.tools_ollama:
        payload["tools"] = ctx.tools_ollama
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
            return _consumir_stream_turno(resp, params, cfg, ctx.deadline_exec)
    except ErroDelegacao:
        raise
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
        if _eh_erro_timeout(exc):
            return _EstadoStream(), _motivo_timeout(params, cfg, ctx.deadline_exec)
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "ollama-indisponivel",
            mascarar_segredos(f"falha ao chamar {url}: {exc}"),
        ) from exc


def _normalizar_tool_call(tc: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    fn = tc.get("function") if isinstance(tc.get("function"), Mapping) else {}
    nome = str(fn.get("name") or tc.get("name") or "").strip()
    args_raw = fn.get("arguments")
    if isinstance(args_raw, str):
        try:
            parsed = json.loads(args_raw)
        except ValueError:
            parsed = {}
        args = dict(parsed) if isinstance(parsed, Mapping) else {}
    elif isinstance(args_raw, Mapping):
        args = dict(args_raw)
    else:
        args = {}
    return nome, args


def _custo_chamada_tool(arguments: Mapping[str, Any]) -> int:
    lote = arguments.get("lote")
    if isinstance(lote, list) and lote:
        return len(lote)
    return 1


def _executar_chamadas_tool(
    tool_calls: Sequence[Mapping[str, Any]],
    messages: list[dict[str, Any]],
    params: _ParametrosOllama,
    cfg: ConfigAdaptadorOllama,
    ctx: _CtxChatOllama,
    acum: _EstadoLaco,
) -> str | None:
    """Executa as chamadas de ferramenta na portinha; devolve `motivo_parada` ou `None`."""
    for tc in tool_calls:
        if ctx.deadline_exec - cfg.relogio() <= 0:
            return f"tempo_maximo={int(params.tempo_maximo)}s"
        nome_tool, args_tool = _normalizar_tool_call(tc)
        custo = _custo_chamada_tool(args_tool)
        if acum.chamadas + custo > params.teto_chamadas:
            return f"chamadas={params.teto_chamadas}"
        acum.req_id += 1
        resp = _chamar_mcp_porta(
            params,
            cfg,
            abrir_http=ctx.abrir_http,
            metodo="tools/call",
            rpc_params={"name": nome_tool, "arguments": args_tool},
            req_id=acum.req_id,
            timeout_s=TIMEOUT_CHAMADA_PORTA_S,
            deadline_exec=ctx.deadline_exec,
        )
        acum.chamadas += custo
        if resp.parada:
            return resp.parada
        if resp.erro_rpc is not None:
            texto_tool = json.dumps({"erro": resp.erro_rpc}, ensure_ascii=False)
        else:
            texto_tool, motivo_porta = _inspecionar_resultado_tool(resp.resultado or {})
            if motivo_porta:
                return motivo_porta
        msg_tool: dict[str, Any] = {
            "role": "tool",
            "tool_name": nome_tool,
            "content": texto_tool,
        }
        messages.append(msg_tool)
    return None


def _finalizar_entrega_chat(
    params: _ParametrosOllama,
    ctx: _CtxChatOllama,
    estado: _EstadoStream,
    acum: _EstadoLaco,
    num_predict_turno: int,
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
    if estado.done_reason == "length" and RE_DESFECHO.search(conteudo) is None:
        desfecho = DESFECHO_PAROU_NO_TETO
        motivo_parada = f"num_predict={num_predict_turno}"
    return ResultadoExecucaoDelegacao(
        desfecho=desfecho,
        conteudo=conteudo,
        exit_code=SAIDA_OK,
        uso=_montar_uso(params, ctx.orcamento, acum, duracao_fila_ms=ctx.duracao_fila_ms),
        credencial=params.credencial,
        motivo_parada=motivo_parada,
    )


def _chamar_chat_ollama(
    pedido: PedidoOllama,
    params: _ParametrosOllama,
    cfg: ConfigAdaptadorOllama,
    ctx: _CtxChatOllama,
    acum: _EstadoLaco,
) -> ResultadoExecucaoDelegacao:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": pedido.sistema},
        {"role": "user", "content": pedido.tarefa},
    ]
    while True:
        if acum.turnos == 0:
            num_predict_turno = ctx.orcamento.num_predict
        else:
            num_predict_calc = _orcamento_turno(messages, params, cfg, ctx.tools_json)
            if num_predict_calc is None:
                return _resultado_parou_no_teto(
                    params,
                    ctx.orcamento,
                    acum,
                    duracao_fila_ms=ctx.duracao_fila_ms,
                    motivo_parada=f"num_ctx={params.num_ctx}",
                )
            num_predict_turno = num_predict_calc

        estado, motivo_corte = _chamar_turno_ollama(messages, num_predict_turno, params, cfg, ctx)
        if motivo_corte is not None:
            return _resultado_parou_no_teto(
                params,
                ctx.orcamento,
                acum,
                duracao_fila_ms=ctx.duracao_fila_ms,
                motivo_parada=motivo_corte,
                estado_parcial=estado,
            )

        _acumular_stream(acum, estado, contar_turno=True)
        if not estado.tool_calls or not params.verbos:
            return _finalizar_entrega_chat(params, ctx, estado, acum, num_predict_turno)

        messages.append(
            {
                "role": "assistant",
                "content": "".join(estado.partes),
                "tool_calls": estado.tool_calls,
            }
        )
        if acum.turnos >= params.teto_turnos:
            return _resultado_parou_no_teto(
                params,
                ctx.orcamento,
                acum,
                duracao_fila_ms=ctx.duracao_fila_ms,
                motivo_parada=f"turnos={params.teto_turnos}",
            )
        motivo_tool = _executar_chamadas_tool(estado.tool_calls, messages, params, cfg, ctx, acum)
        if motivo_tool is not None:
            return _resultado_parou_no_teto(
                params,
                ctx.orcamento,
                acum,
                duracao_fila_ms=ctx.duracao_fila_ms,
                motivo_parada=motivo_tool,
            )


def executar_ollama(
    pedido: PedidoOllama,
    *,
    config: ConfigAdaptadorOllama | None = None,
) -> ResultadoExecucaoDelegacao:
    """Executa delegação em modelo local Qwen via Ollama, com ou sem ferramentas de leitura."""
    cfg = config or ConfigAdaptadorOllama()
    inicio_exec = cfg.relogio()
    params = _extrair_parametros(pedido, cfg)
    abrir_http = _criar_abridor_http(cfg.abrir_http)

    prazo_exec_s = max(1.0, params.tempo_maximo - float(cfg.folga_encerramento_s))
    deadline_exec = inicio_exec + prazo_exec_s

    tools_ollama: list[dict[str, Any]] = []
    tools_json = ""
    if params.verbos:
        tools_ollama, parada_porta = _listar_tools_porta(
            params, cfg, abrir_http=abrir_http, deadline_exec=deadline_exec
        )
        if parada_porta:
            return _resultado_parou_no_teto(
                params,
                _OrcamentoEntrada(0, params.num_predict_alvo, ""),
                _EstadoLaco(),
                duracao_fila_ms=0,
                motivo_parada=parada_porta,
            )
        if tools_ollama:
            tools_json = json.dumps(tools_ollama, ensure_ascii=False)

    orcamento = _validar_orcamento_entrada(
        pedido.sistema,
        pedido.tarefa,
        tools_json,
        num_ctx=params.num_ctx,
        num_predict_alvo=params.num_predict_alvo,
        medir_tokens_fn=cfg.medir_tokens_fn,
    )
    tag = _pre_voo_ollama(params, abrir_http=abrir_http, timeout_s=cfg.timeout_pre_voo_s)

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
            orcamento=orcamento,
            tools_ollama=tools_ollama,
            tools_json=tools_json,
        )
        acum = _EstadoLaco()
        try:
            return _chamar_chat_ollama(pedido, params, cfg, ctx, acum)
        except ErroDelegacao as exc:
            if acum.turnos and not exc.uso:
                exc.uso = _montar_uso(params, orcamento, acum, duracao_fila_ms=duracao_fila_ms)
            raise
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
    "TETO_CHAMADAS_PADRAO",
    "TETO_TURNOS_PADRAO",
    "TIMEOUT_CHAMADA_PORTA_S",
    "TIMEOUT_PRE_VOO_S",
    "TIMEOUT_SILENCIO_S",
    "URL_OLLAMA_PADRAO",
    "VRAM_MAX_PADRAO_MIB",
    "ConfigAdaptadorOllama",
    "PedidoOllama",
    "executar_ollama",
    "validar_base_url_ollama",
]
