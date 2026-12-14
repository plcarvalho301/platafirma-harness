"""Recusa estruturada das antigas operações de lousa no verbo `fila` (#5002).

Intercepta toda forma antiga de lousa (`ler`, `listar`, `criar`, `trocar`,
`apagar`) e as variantes legadas (`ver`, `item`, `corpo`, `fez`), devolvendo
saída 2 com código `ato-retirado` e cura apontando o ato equivalente em
`expediente`, sem abrir conexão com o Valkey. Para `listar` e `trocar` sem a
classe `balde`, devolve `classe-ausente` ou `classe-invalida` orientando apenas
`balde`.
"""
from __future__ import annotations

import sys
from pathlib import Path

_REPO_REAL = Path(__file__).resolve().parents[2]
_LIB_DIR = str(_REPO_REAL / "lib")
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

from ajuda.servir import DetalheRecusaUso, recusar_flag, recusar_uso
from cliente_io.recusa import Recusa, escrever_lista

CLASSES_LOUSA = ("lousa",)
CLASSES_CAIXA = frozenset({"caixa", "cartas"})
FORMAS_CLASSE_BALDE = frozenset({"listar", "trocar"})
FORMAS_RETIRADAS_LOUSA = frozenset({"criar", "apagar", "ver", "item", "corpo", "fez"})

_EQUIVALENTE_EXPEDIENTE: dict[str, tuple[str, str]] = {
    "ler": (
        "expediente ler",
        "A lousa saiu do verbo fila. Use expediente ler para consultar a mesa de trabalho.",
    ),
    "listar": (
        "expediente ler",
        "A lousa saiu do verbo fila. Use expediente ler para consultar a mesa de trabalho.",
    ),
    "ver": (
        "expediente ler",
        "A lousa saiu do verbo fila. Use expediente ler para consultar a mesa de trabalho.",
    ),
    "criar": (
        "expediente anotar",
        "A lousa saiu do verbo fila. Use expediente anotar para criar ou atualizar itens na mesa de trabalho.",
    ),
    "trocar": (
        "expediente anotar",
        "A lousa saiu do verbo fila. Use expediente anotar para criar ou atualizar itens na mesa de trabalho.",
    ),
    "item": (
        "expediente anotar",
        "A lousa saiu do verbo fila. Use expediente anotar para criar ou atualizar itens na mesa de trabalho.",
    ),
    "corpo": (
        "expediente anotar",
        "A lousa saiu do verbo fila. Use expediente anotar para criar ou atualizar itens na mesa de trabalho.",
    ),
    "apagar": (
        "expediente riscar",
        "A lousa saiu do verbo fila. Use expediente riscar para encerrar itens na mesa de trabalho.",
    ),
    "fez": (
        "expediente riscar",
        "A lousa saiu do verbo fila. Use expediente riscar para encerrar itens na mesa de trabalho.",
    ),
}


def _recusar_lousa_retirada(forma: str, argv: list[str], *, com_classe_lousa: bool) -> int:
    proximo, cura = _EQUIVALENTE_EXPEDIENTE[forma]
    onde = f"fila {forma} lousa" if com_classe_lousa else f"fila {forma}"
    partes = [forma, *argv] if argv else [forma]
    return escrever_lista(
        [
            Recusa(
                saida=2,
                codigo="ato-retirado",
                onde=onde,
                recebido=" ".join(partes),
                regra="verbo:fila#o-que-trava",
                cura=cura,
                proximo=proximo,
            )
        ],
        verbo="fila",
        ato=forma,
    )


def _recusar_classe_balde(forma: str, codigo: str, recebido: str) -> int:
    if codigo == "classe-ausente":
        regra = f"fila {forma} exige a classe alvo: balde"
        cura = f"Informe a classe balde: fila {forma} balde."
    else:
        regra = f"fila {forma} aceita apenas a classe balde"
        cura = f"Use fila {forma} balde como classe alvo."
    return recusar_uso(
        "fila",
        forma,
        DetalheRecusaUso(
            codigo=codigo,
            onde=f"fila {forma}",
            recebido=recebido,
            regra=regra,
            cura=cura,
            proximo=f"fila {forma} --help",
        ),
    )


def executar_forma_lousa(forma: str, argv: list[str]) -> int:
    """Recusa operações antigas de lousa e variantes apontando o expediente, ou cobra `balde`."""
    if forma in FORMAS_RETIRADAS_LOUSA:
        return _recusar_lousa_retirada(forma, argv, com_classe_lousa=False)
    if not argv:
        return _recusar_classe_balde(forma, "classe-ausente", "(ausente)")
    classe = argv[0]
    if classe in CLASSES_LOUSA and forma in _EQUIVALENTE_EXPEDIENTE:
        return _recusar_lousa_retirada(forma, argv, com_classe_lousa=True)
    if forma == "listar" and classe in CLASSES_CAIXA:
        return recusar_uso(
            "fila",
            "listar",
            DetalheRecusaUso(
                codigo="forma-invalida",
                onde="fila listar",
                recebido=classe,
                regra="fila listar lista apenas baldes declarados",
                cura=(
                    "A caixa de cartas não se lista com fila listar (que lista apenas baldes). "
                    "Para ler cartas não tratadas, use fila ler --penduradas (ou fila ler para apenas as novas)."
                ),
                proximo="fila ler --penduradas",
            ),
        )
    if classe.startswith("-"):
        return recusar_flag("fila", forma, classe)
    return _recusar_classe_balde(forma, "classe-invalida", classe)
