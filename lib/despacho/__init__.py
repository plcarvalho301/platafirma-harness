"""despacho — cliente e borda comum para o ato `despachar` do core (card #4455, t6 e t11)."""
from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS: dict[str, str] = {
    "AmbienteBordaDespachar": ".borda",
    "ConfigClienteDespacho": ".cliente",
    "DelegadorSuiteDespacho": ".suite",
    "PedidoBordaDespachar": ".borda",
    "PedidoBordaLerExecucao": ".borda",
    "PedidoClienteDespacho": ".cliente",
    "RespostaClienteDespacho": ".cliente",
    "converter_chamada_despachar": ".borda",
    "despachar_pela_borda": ".borda",
    "despachar_pelo_core": ".cliente",
    "executar_ato": ".borda",
    "executar_despachar": ".borda",
    "executar_ler_execucao": ".borda",
    "ler_execucao": ".execucao",
    "ler_execucao_pela_borda": ".borda",
    "verbo_declara_despachar": ".borda",
}

__all__ = [
    "AmbienteBordaDespachar",
    "ConfigClienteDespacho",
    "DelegadorSuiteDespacho",
    "PedidoBordaDespachar",
    "PedidoBordaLerExecucao",
    "PedidoClienteDespacho",
    "RespostaClienteDespacho",
    "converter_chamada_despachar",
    "despachar_pela_borda",
    "despachar_pelo_core",
    "executar_ato",
    "executar_despachar",
    "executar_ler_execucao",
    "ler_execucao",
    "ler_execucao_pela_borda",
    "verbo_declara_despachar",
]


def __getattr__(nome: str) -> Any:
    """Resolve reexportações sob demanda (PEP 562) para evitar RuntimeWarning em `python -m`."""
    modulo_nome = _EXPORTS.get(nome)
    if modulo_nome is None:
        raise AttributeError(f"module {__name__!r} has no attribute {nome!r}")
    valor = getattr(import_module(modulo_nome, __name__), nome)
    globals()[nome] = valor
    return valor


def __dir__() -> list[str]:
    """Expõe os símbolos públicos reexportados em `dir(despacho)`."""
    return sorted(set(globals()) | set(__all__))
