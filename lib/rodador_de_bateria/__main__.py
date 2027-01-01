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
from .fala import (
    executar_bateria_fala,
    formatar_comparativo_fala,
    formatar_relatorio_fala,
    listar_placar_fala,
)
from .motor import consultar_placar, executar_rodada, formatar_placar_texto
from .triplas import (
    eh_fonte_triplas,
    executar_bateria_triplas,
    formatar_comparativo_triplas,
    formatar_relatorio_triplas,
    listar_placar_triplas,
)


def _montar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rodador-de-bateria",
        description="Dispara casos de bateria por delegação ou contra embedders e fecha o placar.",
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

    p_fala = sub.add_parser("fala", help="Roda bateria de motor da fala contra um embedder, em sombra.")
    p_fala.add_argument("--fonte", required=True, help="Origem: bateria:<slug> ou arquivo YAML/MD")
    p_fala.add_argument("--embedder", required=True, help="Slug, nome no hub ou rótulo do embedder registrado")
    p_fala.add_argument("--rodada", default=None, help="Identificador da rodada")
    p_fala.add_argument("--variante", default="", help="Força nome da variante no relatório")
    p_fala.add_argument("--piso-inventou", type=float, default=None, help="Piso opcional de silêncio no ajuste")
    p_fala.add_argument("--base-dir", type=Path, default=None)
    p_fala.add_argument("--json", action="store_true", dest="como_json")

    p_pfala = sub.add_parser("placar-fala", help="Compara rodadas gravadas de uma bateria de fala entre embedders.")
    p_pfala.add_argument("--fonte", required=True, help="bateria:<slug>")
    p_pfala.add_argument("--base-dir", type=Path, default=None)
    p_pfala.add_argument("--json", action="store_true", dest="como_json")

    p_triplas = sub.add_parser("triplas", help="Roda bateria de tradução em triplas contra um embedder, em sombra.")
    p_triplas.add_argument("--fonte", required=True, help="Origem: bateria:<slug> ou arquivo YAML/MD")
    p_triplas.add_argument("--embedder", required=True, help="Slug, nome no hub ou rótulo do embedder registrado")
    p_triplas.add_argument("--rodada", default=None, help="Identificador da rodada")
    p_triplas.add_argument("--variante", default="", help="Força nome da variante no relatório")
    p_triplas.add_argument("--fatia", default="avaliacao", choices=["ajuste", "avaliacao"])
    p_triplas.add_argument("--limiar", type=float, default=None, help="Limiar fixo de similaridade (pula grade no ajuste)")
    p_triplas.add_argument("--folga", type=float, default=None, help="Folga fixa sobre o negativo mais próximo")
    p_triplas.add_argument("--base-dir", type=Path, default=None)
    p_triplas.add_argument("--json", action="store_true", dest="como_json")

    p_ptriplas = sub.add_parser("placar-triplas", help="Compara rodadas gravadas de uma bateria em triplas.")
    p_ptriplas.add_argument("--fonte", required=True, help="bateria:<slug>")
    p_ptriplas.add_argument("--base-dir", type=Path, default=None)
    p_ptriplas.add_argument("--json", action="store_true", dest="como_json")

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
            saida_txt = formatar_placar_texto(placar)
        elif args.ato == "placar":
            placar = consultar_placar(
                fonte=args.fonte,
                caso_json=args.caso_json,
                leitor=args.leitor,
                rodada_id=args.rodada,
                caso_unico=args.caso,
                base_dir=args.base_dir,
            )
            saida_txt = formatar_placar_texto(placar)
        elif args.ato == "fala":
            if eh_fonte_triplas(args.fonte):
                placar = executar_bateria_triplas(
                    fonte=args.fonte,
                    embedder=args.embedder,
                    rodada_id=args.rodada,
                    variante=args.variante,
                    base_dir=args.base_dir,
                )
                saida_txt = formatar_relatorio_triplas(placar)
            else:
                placar = executar_bateria_fala(
                    fonte=args.fonte,
                    embedder=args.embedder,
                    rodada_id=args.rodada,
                    variante=args.variante,
                    piso_inventou=args.piso_inventou,
                    base_dir=args.base_dir,
                )
                saida_txt = formatar_relatorio_fala(placar)
        elif args.ato == "triplas":
            placar = executar_bateria_triplas(
                fonte=args.fonte,
                embedder=args.embedder,
                rodada_id=args.rodada,
                variante=args.variante,
                fatia=args.fatia,
                limiar=args.limiar,
                folga=args.folga,
                base_dir=args.base_dir,
            )
            saida_txt = formatar_relatorio_triplas(placar)
        elif args.ato == "placar-triplas":
            placar = listar_placar_triplas(fonte=args.fonte, base_dir=args.base_dir)
            saida_txt = formatar_comparativo_triplas(placar)
        else:
            placar = listar_placar_fala(fonte=args.fonte, base_dir=args.base_dir)
            saida_txt = formatar_comparativo_fala(placar)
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
        sys.stdout.write(saida_txt + "\n")
    return SAIDA_OK


if __name__ == "__main__":
    raise SystemExit(main())
