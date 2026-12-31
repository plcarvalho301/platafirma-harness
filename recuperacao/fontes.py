"""Registro das fontes — derivado da tabela `Fontes da plataforma` do catálogo.

Resolve a lista de fontes a partir da tabela declarada do catálogo na release, com
contingência no seed embutido, sem consultar rotas legadas do acervo.
"""
from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from .gerador import ErroTabelaFontes, FonteInfo, le_tabela_fontes


class Classe(StrEnum):
    """Classe de consulta (§5). Decide o timeout (§8) e a exigência de `sinal` (§3, inv. 2)."""

    EXATA = "exata"
    SEMANTICA = "semantica"


def _constroi_fontes(
    caminho: Path | str | None = None,
    texto: str | None = None,
) -> tuple[type[StrEnum], dict[StrEnum, Classe], dict[str, FonteInfo]]:
    infos: list[FonteInfo] = []
    try:
        infos = le_tabela_fontes(caminho=caminho, texto=texto)
    except (FileNotFoundError, ErroTabelaFontes):
        infos = []
    if not infos:
        infos = [
            FonteInfo("board", "trabalho", "ti", "HTTP", "exata", "", "", 0),
            FonteInfo("fila", "mensagem", "ti", "stream", "exata", "", "", 0),
            FonteInfo("mesa", "memoria", "ia", "postgres", "exata", "", "", 0),
            FonteInfo("registro", "decisao", "gestao-operacional", "git", "exata", "", "", 0),
            FonteInfo("wiki", "conhecimento", "dados", "HTTP", "exata", "", "", 0),
            FonteInfo(
                "acervo",
                "conhecimento",
                "dados",
                "HTTP",
                "semantica",
                "leitura pela API do acervo (api:acervo) via ClienteAcervo",
                "",
                0,
            ),
        ]

    membros = {info.slug.upper().replace("-", "_"): info.slug for info in infos}
    _FonteEnum = StrEnum("Fonte", membros)
    _classes = {_FonteEnum(info.slug): Classe(info.classe) for info in infos}
    _por_slug = {info.slug: info for info in infos}
    return _FonteEnum, _classes, _por_slug


Fonte, CLASSE, _INFO = _constroi_fontes()

_DOMINIO_SEED = {
    "board": "plataforma",
    "fila": "mensageria",
    "mesa": "plataforma",
    "registro": "plataforma",
    "wiki": "plataforma-wiki",
    "acervo": "plataforma-acervo",
}

_TIPO_SEED = {
    "board": "documento",
    "fila": "mensagem",
    "mesa": "documento",
    "registro": "documento",
    "wiki": "wiki",
    "acervo": "acervo",
}

_PREFIXO_SOBRE_SEED = {
    "board": "item:",
    "fila": "caixa:",
    "mesa": "mem:",
    "registro": "adr:",
    "wiki": "wiki:",
    "acervo": "acervo:",
}

_PREFIXO_CHAVE_SEED = {
    "board": ("item:",),
    "fila": ("caixa:",),
    "mesa": ("mem:",),
    "registro": ("arq:", "seg:", "ont:", "infra:", "integracao:", "org:"),
    "wiki": ("wiki:",),
    "acervo": ("acervo:",),
}


def _faceta(slug: str, campo: str, seed: dict, default):
    """Faceta da tabela de fontes com fallback no seed de contingência pelo slug."""
    info = _INFO.get(slug)
    if info is not None:
        valor = getattr(info, campo)
        if valor:
            return valor
    return seed.get(slug, default)


DOMINIO: dict[Fonte, str] = {f: _faceta(f.value, "dominio", _DOMINIO_SEED, "plataforma") for f in Fonte}
TIPO: dict[Fonte, str] = {f: _faceta(f.value, "tipo", _TIPO_SEED, "documento") for f in Fonte}
PREFIXO_SOBRE: dict[Fonte, str] = {
    f: _faceta(f.value, "prefixo_sobre", _PREFIXO_SOBRE_SEED, f"{f.value}:") for f in Fonte
}
PREFIXO_CHAVE: dict[Fonte, tuple[str, ...]] = {
    f: tuple(_faceta(f.value, "prefixo_chave", _PREFIXO_CHAVE_SEED, (f"{f.value}:",))) for f in Fonte
}

_TIMEOUT_SEED: dict[Classe, int] = {
    Classe.EXATA: 250,
    Classe.SEMANTICA: 2000,
}
TIMEOUT_MS: dict[Classe, int] = dict(_TIMEOUT_SEED)


def classe(fonte: Fonte) -> Classe:
    """Retorna a classe de consulta (`exata` ou `semantica`) da fonte informada."""
    return CLASSE[Fonte(fonte)]


def timeout_ms(fonte: Fonte) -> int:
    """Retorna o prazo em milissegundos aplicável à classe da fonte informada."""
    return TIMEOUT_MS[classe(fonte)]
