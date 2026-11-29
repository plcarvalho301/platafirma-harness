"""Padrões da esteira: lugar único para paciência, prazo por caso e quarentena (#4502)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

GUARDAS_VALIDAS: frozenset[str] = frozenset(
    {
        "admissao",
        "sincronizacao",
        "subida",
        "release",
        "promocao",
    }
)

PACIENCIA_PADRAO_S: dict[str, float] = {
    "sincronizacao": 300.0,
    "subida": 900.0,
}

PRAZO_CASO_PADRAO_S: dict[str, float] = {
    "sincronizacao": 1.0,
}

PRAZO_QUARENTENA_DIAS: int = 30


def _validar_guarda(guarda: str) -> str:
    chave = str(guarda or "").strip()
    if chave not in GUARDAS_VALIDAS:
        raise ValueError(f"guarda desconhecida: {guarda!r}")
    return chave


def _extrair_numero_positivo(valor: Any) -> float | None:
    if isinstance(valor, bool) or valor is None:
        return None
    if isinstance(valor, (int, float)):
        num = float(valor)
        if num > 0:
            return num
    return None


def _buscar_no_compromisso(
    compromisso: Mapping[str, Any] | None,
    guarda: str,
    chaves: tuple[str, ...],
) -> float | None:
    if not isinstance(compromisso, Mapping):
        return None

    for chave in chaves:
        bruto = compromisso.get(chave)
        if isinstance(bruto, Mapping):
            achado = _extrair_numero_positivo(bruto.get(guarda))
            if achado is not None:
                return achado
        else:
            achado = _extrair_numero_positivo(bruto)
            if achado is not None:
                return achado

    guardas_cfg = compromisso.get("guardas")
    if isinstance(guardas_cfg, Mapping):
        bloco = guardas_cfg.get(guarda)
        if isinstance(bloco, Mapping):
            for chave in chaves:
                achado = _extrair_numero_positivo(bloco.get(chave))
                if achado is not None:
                    return achado

    return None


def resolver_paciencia(
    guarda: str,
    compromisso: Mapping[str, Any] | None = None,
) -> float | None:
    """Devolve a paciência em segundos da guarda, usando a do compromisso quando declarada."""
    chave = _validar_guarda(guarda)
    sobrescrito = _buscar_no_compromisso(
        compromisso,
        chave,
        ("paciencia_s", "paciencia"),
    )
    if sobrescrito is not None:
        return sobrescrito
    return PACIENCIA_PADRAO_S.get(chave)


def resolver_prazo_caso(
    guarda: str,
    compromisso: Mapping[str, Any] | None = None,
) -> float | None:
    """Devolve o prazo por caso em segundos da guarda, usando o do compromisso quando declarado."""
    chave = _validar_guarda(guarda)
    sobrescrito = _buscar_no_compromisso(
        compromisso,
        chave,
        ("prazo_caso_s", "prazo_caso"),
    )
    if sobrescrito is not None:
        return sobrescrito
    return PRAZO_CASO_PADRAO_S.get(chave)


def resolver_prazo_quarentena_dias(
    compromisso: Mapping[str, Any] | None = None,
) -> int:
    """Devolve o prazo de quarentena em dias, usando o do compromisso quando declarado."""
    if isinstance(compromisso, Mapping):
        for chave in ("prazo_quarentena_dias", "quarentena_dias"):
            bruto = compromisso.get(chave)
            if not isinstance(bruto, bool) and isinstance(bruto, int) and bruto > 0:
                return bruto
    return PRAZO_QUARENTENA_DIAS
