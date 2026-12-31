"""Cliente HTTP único da API do acervo (`api:acervo`)."""
from __future__ import annotations

from .cliente import (
    ACERVO_URL_PADRAO,
    ClienteAcervo,
    ErroAPI,
    RespostaAPI,
    montar_cabecalhos,
    resolver_url_base,
)

__all__ = [
    "ACERVO_URL_PADRAO",
    "ClienteAcervo",
    "ErroAPI",
    "RespostaAPI",
    "montar_cabecalhos",
    "resolver_url_base",
]
