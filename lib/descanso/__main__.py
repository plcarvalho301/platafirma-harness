# componente: componente:descanso
"""Ponto de entrada de `python -m descanso` para despacho e execução das coletas."""

from __future__ import annotations

import json
import os
import sys
from typing import Any

from . import coletas

_N_ARGS_COLETAR = 2


def _ler_observacoes_stdin() -> list[Any]:
    if sys.stdin is None or sys.stdin.isatty():
        return []
    bruto = sys.stdin.read().strip()
    if not bruto:
        return []
    try:
        valor = json.loads(bruto)
    except ValueError:
        return [bruto]
    return valor if isinstance(valor, list) else [valor]


def _ato_despachar() -> int:
    sessao_id = (os.environ.get("PF_SESSAO") or "").strip()
    if not sessao_id or sessao_id == "-":
        print("sem sessão aberta para coletar: PF_SESSAO ausente", file=sys.stderr)
        return 2
    cadeira = (os.environ.get("PF_CADEIRA") or "").strip()
    observacoes = _ler_observacoes_stdin()
    coletas.despachar_assincrono(
        sessao_id=sessao_id,
        cadeira=cadeira,
        observacoes=observacoes,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    """Despacha coleta assíncrona (`despachar`) ou executa filho destacado (`_coletar <arq>`)."""
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) == _N_ARGS_COLETAR and args[0] == "_coletar":
        coletas.coletar_arquivo(args[1])
        return 0
    if len(args) == 1 and args[0] == "despachar":
        return _ato_despachar()
    print(
        "uso: python -m descanso (despachar | _coletar <arquivo>)",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
