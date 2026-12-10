"""Entrada CLI `python -m verificador <verbo> verificar …` (card #4941)."""
from __future__ import annotations

import json
import sys
from collections.abc import Sequence

from cliente_io.leitor import sanitizar_recebido
from cliente_io.recusa import Recusa

from . import executar

_MIN_ARGS = 2
_REGRA_USO = "ato:verificar §Qual é a forma e a regra de unidade da chamada?"


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < _MIN_ARGS or args[1] != "verificar":
        recusa = Recusa(
            2,
            "chave-invalida",
            onde="cli",
            recebido=sanitizar_recebido(" ".join(args)),
            regra=_REGRA_USO,
            cura="use: python -m verificador <verbo> verificar [<substrato>] [<alvo>] [--regua <chave>] [--orcamento-ms <n>] [--json]",
            proximo="<verbo> verificar <alvo> [--regua <chave>]",
        )
        sys.stderr.write(json.dumps(recusa.campos(), ensure_ascii=False) + "\n")
        sys.stderr.flush()
        return recusa.saida
    return executar(args[0], args[2:])


if __name__ == "__main__":
    raise SystemExit(main())
