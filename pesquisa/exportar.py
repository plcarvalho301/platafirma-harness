"""Exportação de trabalho custodiado (2026.4473.r7).

A gravação em `~/AI/entrada` foi removida na migração para a conta isolada.
O envio seletivo para triagem na MediaWiki local entra na story #4752; até lá,
toda invocação de `exportar` devolve erro nomeado `mediawiki-nao-implantada`.
"""

from __future__ import annotations

from typing import Any

from . import manifesto as M
from .envelope import FalhaFonte

_MSG_MEDIAWIKI = (
    "A exportação para ~/AI/entrada foi removida; o envio seletivo à MediaWiki local "
    "entra na story #4752."
)


def exportar(
    trab: "M.Trabalho",
    rotulo: str | None = None,
    excluir: list[str] | None = None,
) -> dict[str, Any]:
    """Recusa exportação até a MediaWiki local ser implantada (#4752)."""
    del trab, rotulo, excluir
    raise FalhaFonte("mediawiki-nao-implantada", detalhe=_MSG_MEDIAWIKI)


def juntar(
    trab: "M.Trabalho",
    titulo: str,
    rotulo: str | None = None,
    excluir: list[str] | None = None,
) -> dict[str, Any]:
    """Recusa exportação consolidada até a MediaWiki local ser implantada (#4752)."""
    del trab, titulo, rotulo, excluir
    raise FalhaFonte("mediawiki-nao-implantada", detalhe=_MSG_MEDIAWIKI)
