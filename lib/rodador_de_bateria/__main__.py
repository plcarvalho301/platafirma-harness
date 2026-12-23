"""Ponto de entrada CLI do motor rodador de bateria (`python -m rodador_de_bateria`)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import (
    LEITORES_VALIDOS,
    ORCAMENTO_PADRAO_S,
    PARALELO_PADRAO,
    REPETICOES_PADRAO,
    SAIDA_OK,
    SAIDA_USO,
    ErroRodador,
)
from .motor import consultar_placar, executar_rodada, formatar_placar_texto


def _montar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rodador-de-bateria",
        description="Dispara casos de bateria por delegação, guarda execuções e fecha o placar.",
    )
    sub = parser.add_subparsers(dest="ato")

    p_rodar = sub.add_parser("rodar", help="Dispara o que falta numa rodada e devolve o placar.")
    p_rodar.add_argument("--fonte", default="", help="Origem: insumo:<card>:<iid>, bateria:<slug> ou arquivo")
    p_rodar.add_argument("--caso-json", default=None, help="Definição inline em JSON/YAML para teste ou caso único")
    p_rodar.add_argument("--leitor", required=True, choices=list(LEITORES_VALIDOS))
    p_rodar.add_argument("--rodada", default=None, help="Identificador da rodada em aberto")
    p_rodar.add_argument("--nova", action="store_true", help="Abre uma nova rodada sem aproveitar entregas anteriores")
    p_rodar.add_argument("--casos", default="", help="Lista de ids de casos separados por vírgula")
    p_rodar.add_argument("--repeticoes", type=int, default=REPETICOES_PADRAO)
    p_rodar.add_argument("--paralelo", type=int, default=PARALELO_PADRAO)
    p_rodar.add_argument("--orcamento-s", type=int, default=ORCAMENTO_PADRAO_S)
    p_rodar.add_argument("--base-dir", type=Path, default=None)
    p_rodar.add_argument("--json", action="store_true", dest="como_json")

    p_placar = sub.add_parser("placar", help="Recalcula e exibe o placar de uma rodada gravada.")
    p_placar.add_argument("--fonte", default="", help="Origem: insumo:<card>:<iid>, bateria:<slug> ou arquivo")
    p_placar.add_argument("--caso-json", default=None, help="Definição inline em JSON/YAML")
    p_placar.add_argument("--leitor", default="", choices=["", *LEITORES_VALIDOS])
    p_placar.add_argument("--rodada", default=None, help="Identificador da rodada")
    p_placar.add_argument("--caso", default=None, help="Exibe também as entregas inteiras deste caso")
    p_placar.add_argument("--base-dir", type=Path, default=None)
    p_placar.add_argument("--json", action="store_true", dest="como_json")

    return parser


def _parsear_lista_casos(bruto: str) -> list[str] | None:
    itens = [parte.strip() for parte in (bruto or "").split(",") if parte.strip()]
    return itens or None


def main(argv: list[str] | None = None) -> int:
    parser = _montar_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else SAIDA_USO

    if not args.ato:
        parser.print_help(sys.stderr)
        return SAIDA_USO

    try:
        if args.ato == "rodar":
            placar = executar_rodada(
                fonte=args.fonte,
                caso_json=args.caso_json,
                leitor=args.leitor,
                rodada_id=args.rodada,
                nova=args.nova,
                casos_filtro=_parsear_lista_casos(args.casos),
                repeticoes=args.repeticoes,
                paralelo=args.paralelo,
                orcamento_s=args.orcamento_s,
                base_dir=args.base_dir,
            )
        else:
            placar = consultar_placar(
                fonte=args.fonte,
                caso_json=args.caso_json,
                leitor=args.leitor,
                rodada_id=args.rodada,
                caso_unico=args.caso,
                base_dir=args.base_dir,
            )
    except ErroRodador as exc:
        if getattr(args, "como_json", False):
            sys.stderr.write(
                json.dumps({"codigo": exc.codigo, "erro": exc.mensagem}, ensure_ascii=False) + "\n"
            )
        else:
            sys.stderr.write(f"rodador-de-bateria: {exc.codigo}: {exc.mensagem}\n")
        return exc.saida

    if args.como_json:
        sys.stdout.write(json.dumps(placar, ensure_ascii=False, indent=2) + "\n")
    else:
        sys.stdout.write(formatar_placar_texto(placar) + "\n")
    return SAIDA_OK


if __name__ == "__main__":
    raise SystemExit(main())
