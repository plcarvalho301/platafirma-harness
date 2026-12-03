"""Tokenizador da casa num lugar só, para a porta, a lousa, o hook e a métrica (#4120, #4632).

Padroniza a contagem em tokens sob prioridade `api > tokenizador_local > estimativa_bytes`
(regra 4596.r46), usa o tokenizador canônico qwen2.5 (`terceiros/tokenizers/qwen2.5.json`)
quando o uso nativo da API não é informado, recorre à estimativa conservadora
`(len(utf8) + 3) // 4` apenas quando o pacote `tokenizers` ou o arquivo estão ausentes,
e converte tetos físicos em caracteres com margem conservadora cross-model.
"""
from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

RAIZ = Path(__file__).resolve().parent.parent
TOKENIZADOR_PADRAO = str(RAIZ / "terceiros" / "tokenizers" / "qwen2.5.json")

OrigemTokens = Literal["api", "tokenizador_local", "estimativa_bytes"]

CHARS_POR_TOKEN_PADRAO = 4.0
MARGEM_SEGURANCA_PADRAO = 0.85
TETO_CARACTERES_HOOK_CODE = 10_000

_CHAVES_DIRETAS_USO_API: tuple[str, ...] = ("total_tokens", "context_tokens")
_CHAVES_COMPONENTES_USO_API: tuple[str, ...] = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)
_PREFIXO_ESTIMATIVA = "ESTIMATIVA"

_CACHE_MEDIDOR: dict[str, tuple[Callable[[str], int], str]] = {}


@dataclass(frozen=True)
class MedicaoTokens:
    """Resultado tipado de contagem em tokens com declaração da origem e do método."""

    tokens: int
    origem: OrigemTokens
    metodo: str
    detalhes: dict[str, Any] = field(default_factory=dict)


def caminho_tokenizador() -> str:
    """Devolve o caminho ativo do tokenizador local padrão."""
    return os.environ.get("PLATAFIRMA_TOKENIZADOR") or TOKENIZADOR_PADRAO


def _estimar_tokens_utf8(texto: str) -> int:
    if not texto:
        return 0
    return (len(texto.encode("utf-8")) + 3) // 4


def medidor(caminho: str | None = None) -> tuple[Callable[[str], int], str]:
    """Devolve função de contagem e descrição do método para o tokenizador local."""
    c = caminho or caminho_tokenizador()
    if c in _CACHE_MEDIDOR:
        return _CACHE_MEDIDOR[c]

    try:
        from tokenizers import Tokenizer

        if os.path.isfile(c):
            tk = Tokenizer.from_file(c)
            res = (lambda s: len(tk.encode(s).ids), "tokenizador qwen2.5")
            _CACHE_MEDIDOR[c] = res
            return res
        motivo = f"tokenizador ausente: {c}"
    except ImportError:
        motivo = "modulo `tokenizers` ausente"

    res = (_estimar_tokens_utf8, f"ESTIMATIVA por bytes/4 ({motivo})")
    _CACHE_MEDIDOR[c] = res
    return res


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
    "MARGEM_SEGURANCA_PADRAO",
    "TETO_CARACTERES_HOOK_CODE",
    "TETO_TOKENS_HOOK_CODE",
    "TOKENIZADOR_PADRAO",
    "MedicaoTokens",
    "OrigemTokens",
    "caminho_tokenizador",
    "conta_tokens",
    "excede_orcamento_tokens",
    "medidor",
    "medir_tokens",
    "teto_tokens_de_caracteres",
]
