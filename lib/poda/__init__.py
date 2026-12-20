"""Poda de retornos no harness: lava ruído e tira repetição, sem cortar por tamanho.

Executável por processo via `python -m poda` a partir de `lib`,
sem importação pelo processo da porta no core.
"""
from __future__ import annotations

from .poda import (
    LedgerSessao,
    atos_que_escrevem,
    derrama,
    eh_cosmetica,
    eh_escrita,
    lavar,
    linha_humana,
    perfil_verbo,
    podar_envelope,
    podar_texto,
    resolver_ato,
    sha_servido,
)

__all__ = [
    "LedgerSessao",
    "atos_que_escrevem",
    "derrama",
    "eh_cosmetica",
    "eh_escrita",
    "lavar",
    "linha_humana",
    "perfil_verbo",
    "podar_envelope",
    "podar_texto",
    "resolver_ato",
    "sha_servido",
]
