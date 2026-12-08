"""Tokenizador da casa num lugar só, para a porta, a lousa, o hook e a métrica (#4120, #4632, #4866).

Padroniza a contagem em tokens sob prioridade `api > tokenizador_local > estimativa_bytes`
(regra 4596.r46), usa o tokenizador canônico qwen2.5 (`terceiros/tokenizers/qwen2.5.json`)
quando o uso nativo da API não é informado, recorre à estimativa conservadora
`(len(utf8) + 3) // 4` apenas quando o pacote `tokenizers` ou o arquivo estão indisponíveis,
sem gravar falha permanente em cache e emitindo sinal estruturado em log e estado de saúde
para observabilidade.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

_LOG = logging.getLogger("harness.tokenizador")

RAIZ = Path(__file__).resolve().parent.parent
TOKENIZADOR_PADRAO = str(RAIZ / "terceiros" / "tokenizers" / "qwen2.5.json")

OrigemTokens = Literal["api", "tokenizador_local", "estimativa_bytes"]

CHARS_POR_TOKEN_PADRAO = 4.0
MARGEM_SEGURANCA_PADRAO = 0.85
TETO_CARACTERES_HOOK_CODE = 10_000
INTERVALO_RETENTATIVA_S = 60.0

_METODO_LOCAL_ROTULO = "tokenizador qwen2.5"
_METODO_SAUDE_QWEN = "qwen2.5"
_METODO_SAUDE_FALLBACK = "estimativa_bytes_4"
_METODO_SAUDE_NAO_VERIFICADO = "nao_verificado"
_LIMITE_RESUMO_SAUDE = 160

_CHAVES_DIRETAS_USO_API: tuple[str, ...] = ("total_tokens", "context_tokens")
_CHAVES_COMPONENTES_USO_API: tuple[str, ...] = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)
_PREFIXO_ESTIMATIVA = "ESTIMATIVA"


@dataclass
class _RegistroFalha:
    """Estado transitório de falha de carga, sujeito a retentativa após resfriamento."""

    ultimo_ensaio_mono: float
    motivo: str
    falhas: int
    degradado_desde: str


@dataclass(frozen=True)
class EstadoTokenizador:
    """Retrato observável da saúde do tokenizador local no processo."""

    saudavel: bool
    metodo: str
    caminho: str
    motivo: str | None = None
    falhas: int = 0
    degradado_desde: str | None = None


@dataclass(frozen=True)
class MedicaoTokens:
    """Resultado tipado de contagem em tokens com declaração da origem e do método."""

    tokens: int
    origem: OrigemTokens
    metodo: str
    detalhes: dict[str, Any] = field(default_factory=dict)


_LOCK = threading.Lock()
# Cache positivo exclusivo: guarda apenas tokenizadores qwen2.5 carregados com sucesso,
# nunca falhas ou fallbacks permanentes no processo (#4866, dt-1931).
_CACHE_MEDIDOR: dict[str, tuple[Callable[[str], int], str]] = {}
_FALHAS_ATIVAS: dict[str, _RegistroFalha] = {}


def caminho_tokenizador() -> str:
    """Devolve o caminho ativo do tokenizador local padrão."""
    for var in ("PF_TOKENIZADOR_JSON", "PLATAFIRMA_TOKENIZADOR"):
        expl = (os.environ.get(var) or "").strip()
        if expl:
            return expl
    return TOKENIZADOR_PADRAO


def _estimar_tokens_utf8(texto: str) -> int:
    if not texto:
        return 0
    return (len(texto.encode("utf-8")) + 3) // 4


def _tentar_carregar_local(caminho: str) -> tuple[Callable[[str], int] | None, str | None]:
    if not os.path.isfile(caminho):
        return None, f"tokenizador ausente: {caminho}"
    try:
        from tokenizers import Tokenizer  # type: ignore[import-not-found]
    except ImportError:
        return None, "modulo `tokenizers` ausente"
    try:
        tk = Tokenizer.from_file(caminho)
    except Exception as exc:  # noqa: BLE001 — degradação graciosa registrada na observabilidade
        return None, f"erro ao carregar {caminho}: {type(exc).__name__}: {exc}"
    return (lambda s: len(tk.encode(s).ids)), None


def _registrar_falha(caminho: str, motivo: str, agora_mono: float) -> int:
    agora_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with _LOCK:
        anterior = _FALHAS_ATIVAS.get(caminho)
        falhas = anterior.falhas + 1 if anterior is not None else 1
        desde = anterior.degradado_desde if anterior is not None else agora_iso
        _FALHAS_ATIVAS[caminho] = _RegistroFalha(
            ultimo_ensaio_mono=agora_mono,
            motivo=motivo,
            falhas=falhas,
            degradado_desde=desde,
        )
    _LOG.error(
        "tokenizador degradado para %s: caminho=%s motivo=%s falhas=%d",
        _METODO_SAUDE_FALLBACK,
        caminho,
        motivo,
        falhas,
    )
    return falhas


def medidor(caminho: str | None = None) -> tuple[Callable[[str], int], str]:
    """Devolve função de contagem e descrição do método para o tokenizador local."""
    c = caminho or caminho_tokenizador()
    agora_mono = time.monotonic()

    with _LOCK:
        if c in _CACHE_MEDIDOR:
            return _CACHE_MEDIDOR[c]
        falha_ativa = _FALHAS_ATIVAS.get(c)
        if (
            falha_ativa is not None
            and (agora_mono - falha_ativa.ultimo_ensaio_mono) < INTERVALO_RETENTATIVA_S
        ):
            falha_ativa.falhas += 1
            return _estimar_tokens_utf8, f"{_PREFIXO_ESTIMATIVA} por bytes/4 ({falha_ativa.motivo})"

    fn, motivo = _tentar_carregar_local(c)
    if fn is not None:
        res = (fn, _METODO_LOCAL_ROTULO)
        with _LOCK:
            _CACHE_MEDIDOR[c] = res
            anterior = _FALHAS_ATIVAS.pop(c, None)
            if anterior is None and caminho is None:
                anterior = _FALHAS_ATIVAS.pop(TOKENIZADOR_PADRAO, None)
        if anterior is not None:
            _LOG.warning(
                "tokenizador recuperado para %s: caminho=%s falhas_anteriores=%d",
                _METODO_SAUDE_QWEN,
                c,
                anterior.falhas,
            )
        return res

    motivo_efetivo = motivo or f"tokenizador indisponível: {c}"
    _registrar_falha(c, motivo_efetivo, agora_mono)
    return _estimar_tokens_utf8, f"{_PREFIXO_ESTIMATIVA} por bytes/4 ({motivo_efetivo})"


def estado_tokenizador(
    caminho: str | None = None,
    *,
    verificar: bool = False,
) -> EstadoTokenizador:
    """Devolve o estado atual de saúde do tokenizador local para observabilidade."""
    c = caminho or caminho_tokenizador()
    if verificar:
        medidor(c)
    with _LOCK:
        if c in _CACHE_MEDIDOR:
            return EstadoTokenizador(
                saudavel=True,
                metodo=_METODO_SAUDE_QWEN,
                caminho=c,
            )
        falha = _FALHAS_ATIVAS.get(c)
        if falha is not None:
            return EstadoTokenizador(
                saudavel=False,
                metodo=_METODO_SAUDE_FALLBACK,
                caminho=c,
                motivo=falha.motivo,
                falhas=falha.falhas,
                degradado_desde=falha.degradado_desde,
            )
    return EstadoTokenizador(
        saudavel=False,
        metodo=_METODO_SAUDE_NAO_VERIFICADO,
        caminho=c,
        motivo="tokenizador ainda não verificado",
    )


def resumo_saude_tokenizador(caminho: str | None = None) -> str:
    """Devolve resumo curto em linha única para cabeçalho `/health` (`x-pf-tokenizador`)."""
    est = estado_tokenizador(caminho, verificar=True)
    if est.saudavel:
        return _METODO_SAUDE_QWEN
    bruto = " ".join(str(est.motivo or _METODO_SAUDE_FALLBACK).split())
    if len(bruto) > _LIMITE_RESUMO_SAUDE:
        bruto = bruto[: _LIMITE_RESUMO_SAUDE - 3] + "..."
    return f"degradado ({bruto})"


def limpar_cache() -> None:
    """Limpa o cache positivo e o registro transitório de falhas do tokenizador."""
    with _LOCK:
        _CACHE_MEDIDOR.clear()
        _FALHAS_ATIVAS.clear()


def conta_tokens(texto: str, caminho: str | None = None) -> tuple[int, str]:
    """Conta tokens via tokenizador local padrão (ou estimativa conservadora quando ausente)."""
    fn, metodo = medidor(caminho)
    if not texto:
        return 0, metodo
    return fn(texto), metodo


def _inteiro_nao_negativo(valor: Any) -> int | None:
    if isinstance(valor, bool) or not isinstance(valor, int) or valor < 0:
        return None
    return valor


def _extrair_chave_direta_uso_api(
    uso_api: Mapping[str, Any],
) -> tuple[bool, int | None, dict[str, int], str | None]:
    for chave_direta in _CHAVES_DIRETAS_USO_API:
        if chave_direta in uso_api and uso_api[chave_direta] is not None:
            valor = _inteiro_nao_negativo(uso_api[chave_direta])
            if valor is None:
                return True, None, {}, f"uso_api.{chave_direta} inválido ou negativo"
            return True, valor, {chave_direta: valor}, None
    return False, None, {}, None


def _somar_componentes_uso_api(
    uso_api: Mapping[str, Any],
) -> tuple[int | None, dict[str, int], str | None]:
    componentes: dict[str, int] = {}
    for chave in _CHAVES_COMPONENTES_USO_API:
        if chave in uso_api and uso_api[chave] is not None:
            valor = _inteiro_nao_negativo(uso_api[chave])
            if valor is None:
                return None, {}, f"uso_api.{chave} inválido ou negativo"
            componentes[chave] = valor
    if not componentes:
        return None, {}, "uso_api sem campos de contagem reconhecidos"
    total = sum(componentes.values())
    componentes["total_tokens"] = total
    return total, componentes, None


def _extrair_uso_api(
    uso_api: Mapping[str, Any] | int | None,
) -> tuple[int | None, dict[str, int], str | None]:
    if uso_api is None:
        return None, {}, None
    if isinstance(uso_api, bool):
        return None, {}, "uso_api booleano inválido"
    if isinstance(uso_api, int):
        if uso_api < 0:
            return None, {}, "uso_api negativo"
        return uso_api, {"total_tokens": uso_api}, None
    if not isinstance(uso_api, Mapping):
        return None, {}, f"uso_api com tipo não suportado: {type(uso_api).__name__}"

    encontrou, valor, detalhes, motivo = _extrair_chave_direta_uso_api(uso_api)
    if encontrou:
        return valor, detalhes, motivo
    return _somar_componentes_uso_api(uso_api)


def medir_tokens(
    texto: str,
    *,
    uso_api: Mapping[str, Any] | int | None = None,
    caminho: str | None = None,
) -> MedicaoTokens:
    """Mede tokens priorizando uso nativo da API, depois tokenizador local e por fim bytes/4."""
    tokens_api, detalhes_api, motivo_invalido = _extrair_uso_api(uso_api)
    if tokens_api is not None:
        return MedicaoTokens(
            tokens=tokens_api,
            origem="api",
            metodo="uso nativo da API",
            detalhes=detalhes_api,
        )

    tokens, metodo = conta_tokens(texto, caminho=caminho)
    origem: OrigemTokens = (
        "estimativa_bytes" if metodo.startswith(_PREFIXO_ESTIMATIVA) else "tokenizador_local"
    )
    detalhes: dict[str, Any] = {
        "caracteres": len(texto),
        "bytes_utf8": len(texto.encode("utf-8")),
    }
    if motivo_invalido:
        detalhes["uso_api_ignorado"] = motivo_invalido
    return MedicaoTokens(tokens=tokens, origem=origem, metodo=metodo, detalhes=detalhes)


def teto_tokens_de_caracteres(
    teto_caracteres: int,
    *,
    chars_por_token: float = CHARS_POR_TOKEN_PADRAO,
    margem_seguranca: float = MARGEM_SEGURANCA_PADRAO,
) -> int:
    """Converte teto físico em caracteres para orçamento conservador em tokens."""
    if isinstance(teto_caracteres, bool) or not isinstance(teto_caracteres, int) or teto_caracteres <= 0:
        raise ValueError(f"teto_caracteres deve ser inteiro positivo, recebido: {teto_caracteres!r}")
    if (
        isinstance(chars_por_token, bool)
        or not isinstance(chars_por_token, (int, float))
        or float(chars_por_token) <= 0.0
    ):
        raise ValueError(f"chars_por_token deve ser positivo, recebido: {chars_por_token!r}")
    if (
        isinstance(margem_seguranca, bool)
        or not isinstance(margem_seguranca, (int, float))
        or not (0.0 < float(margem_seguranca) <= 1.0)
    ):
        raise ValueError(f"margem_seguranca deve estar em (0, 1], recebido: {margem_seguranca!r}")
    return int((teto_caracteres / float(chars_por_token)) * float(margem_seguranca))


TETO_TOKENS_HOOK_CODE = teto_tokens_de_caracteres(TETO_CARACTERES_HOOK_CODE)


def excede_orcamento_tokens(
    texto: str,
    orcamento_tokens: int,
    *,
    teto_caracteres: int | None = None,
    uso_api: Mapping[str, Any] | int | None = None,
    caminho: str | None = None,
) -> bool:
    """Verifica se `texto` ultrapassa o orçamento em tokens ou o teto físico em caracteres."""
    if isinstance(orcamento_tokens, bool) or not isinstance(orcamento_tokens, int) or orcamento_tokens < 0:
        raise ValueError(f"orcamento_tokens deve ser inteiro não negativo, recebido: {orcamento_tokens!r}")
    if teto_caracteres is not None and (
        isinstance(teto_caracteres, bool) or not isinstance(teto_caracteres, int) or teto_caracteres <= 0
    ):
        raise ValueError(f"teto_caracteres deve ser inteiro positivo, recebido: {teto_caracteres!r}")
    if teto_caracteres is not None and len(texto) > teto_caracteres:
        return True
    medicao = medir_tokens(texto, uso_api=uso_api, caminho=caminho)
    return medicao.tokens > orcamento_tokens


__all__ = [
    "CHARS_POR_TOKEN_PADRAO",
    "INTERVALO_RETENTATIVA_S",
    "MARGEM_SEGURANCA_PADRAO",
    "TETO_CARACTERES_HOOK_CODE",
    "TETO_TOKENS_HOOK_CODE",
    "TOKENIZADOR_PADRAO",
    "EstadoTokenizador",
    "MedicaoTokens",
    "OrigemTokens",
    "caminho_tokenizador",
    "conta_tokens",
    "estado_tokenizador",
    "excede_orcamento_tokens",
    "limpar_cache",
    "medidor",
    "medir_tokens",
    "resumo_saude_tokenizador",
    "teto_tokens_de_caracteres",
]
