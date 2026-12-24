"""Ponto de entrada da peça diagrama."""
from __future__ import annotations

import importlib
import sys

USO = """uso:
  diagrama lint <plano>
  diagrama renderizar <fonte>
  diagrama checar <plano> <svg>
  diagrama conferir-plano <plano>
  diagrama conferir-figura <plano> <svg> <png>
  diagrama embutir <svg> <fonte> [<plano>]
  diagrama receita <svg> [--saida <dir>]
  diagrama atualizar-molde [--envelope <arquivo>] [--raiz-taipa <dir>] [--molde <arquivo>] [--checar]

Atos da peça diagrama:
  lint              valida o plano contra o esquema e as regras estruturais
  renderizar        gera SVG e PNG a partir da fonte declarativa
  checar            executa checagem estrutural entre plano e SVG
  conferir-plano    executa lint e auditor de plano
  conferir-figura   executa checagem estrutural e crítico de figura
  embutir           guarda o plano e a fonte dentro do SVG da figura entregue
  receita           devolve o plano e a fonte guardados no SVG, para redesenhar
  atualizar-molde   confere modelo.html e regrava modelo.drawio, em skills/diagrama, a partir da Taipa
"""

_ATOS: dict[str, tuple[str, str]] = {
    "lint": ("diagrama.lint", "main"),
    "renderizar": ("diagrama.renderizar", "main"),
    "checar": ("diagrama.checagem", "main"),
    "conferir-plano": ("diagrama.juizes", "main_plano"),
    "conferir-figura": ("diagrama.juizes", "main_figura"),
    "embutir": ("diagrama.receita", "main_embutir"),
    "receita": ("diagrama.receita", "main_receita"),
    "atualizar-molde": ("diagrama.molde", "main"),
}


def main(argv: list[str] | None = None) -> int:
    """Despacha o ato pedido para o módulo correspondente da peça diagrama."""
    if argv is None:
        argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help", "ajuda"):
        print(USO)
        return 0
    ato = argv[0]
    destino = _ATOS.get(ato)
    if destino is None:
        print(f"diagrama: ato desconhecido '{ato}'\n\n{USO}", file=sys.stderr)
        return 2
    modulo = importlib.import_module(destino[0])
    executor = getattr(modulo, destino[1])
    return int(executor(argv[1:]))


if __name__ == "__main__":
    sys.exit(main())
