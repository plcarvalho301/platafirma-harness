"""Carga das frases da prática: corta em frases cada fala do dono que ainda não tem frase no balde.

    python -m frases_da_pratica [--prazo-s <segundos>]
    python -m frases_da_pratica --bateria
    python -m frases_da_pratica --coladas [--verificar]

Com --bateria, leva ao balde os casos da bateria da fala, e a conta fecha em
casos = com fala + sem fala.

A carga para de pegar fala nova quando o prazo acaba, e a rodada seguinte retoma pelas falas que
ficaram sem frase. A saída é a conta da rodada, sem texto de fala:
lidas = cortadas + estacionadas + já cortadas + sem oração + recusadas + sem laudo + não alcançadas.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone

from . import (
    ROTA_FALAS,
    Eventos,
    Recusada,
    SemBalde,
    bateria,
    coladas,
    cortar_ou_estacionar,
    laudo_por_soquete,
)

# A porta interrompe a chamada da peça aos 300 s; a conta tem de sair antes disso.
PRAZO_PADRAO_S = 240.0
_TAMANHO_DA_DATA = len("AAAA-MM-DD")


def _medido_em(item: dict) -> str:
    dados = item.get("dados") if isinstance(item.get("dados"), dict) else {}
    dita_em = str(dados.get("dita_em") or "")
    if len(dita_em) >= _TAMANHO_DA_DATA:
        return dita_em[:_TAMANHO_DA_DATA]
    return datetime.now(timezone.utc).date().isoformat()


def carregar(prazo_s: float) -> dict[str, int]:
    """Corta as falas sem frase até o prazo e devolve a conta da rodada; levanta `SemBalde`."""
    fim = time.monotonic() + prazo_s
    eventos = Eventos()
    ja_cortadas = eventos.falas_ja_cortadas() | eventos.falas_em_espera()
    falas = eventos.itens(ROTA_FALAS, parte="fala")
    conta = {
        "lidas": len(falas), "cortadas": 0, "estacionadas": 0, "ja_cortadas": 0, "sem_oracao": 0,
        "recusadas": 0, "sem_laudo": 0, "nao_alcancadas": 0, "frases_novas": 0,
    }
    for item in falas:
        chave, texto = str(item.get("chave") or ""), item.get("texto")
        if chave in ja_cortadas:
            conta["ja_cortadas"] += 1
            continue
        if time.monotonic() >= fim:
            conta["nao_alcancadas"] += 1
            continue
        if not chave or not isinstance(texto, str) or not texto.strip():
            conta["sem_oracao"] += 1
            continue
        try:
            oracoes, novas, motivo = cortar_ou_estacionar(eventos, chave, texto, _medido_em(item))
        except laudo_por_soquete.PedidoRecusado:
            conta["recusadas"] += 1
            sys.stderr.write(f"frases-da-pratica: o meta-motor recusou a fala {chave}\n")
            continue
        except laudo_por_soquete.SemLaudo as exc:
            conta["sem_laudo"] += 1
            sys.stderr.write(f"frases-da-pratica: sem laudo para a fala {chave}: {exc}\n")
            continue
        except Recusada:
            conta["recusadas"] += 1
            sys.stderr.write(f"frases-da-pratica: o balde recusou as frases da fala {chave}\n")
            continue
        if oracoes == 0:
            conta["sem_oracao"] += 1
        elif motivo is not None:
            conta["estacionadas"] += 1
        else:
            conta["cortadas"] += 1
            conta["frases_novas"] += novas
    return conta


def _carregar_bateria() -> int:
    try:
        conta = bateria.carregar(Eventos())
    except (SemBalde, Recusada, laudo_por_soquete.SemLaudo, laudo_por_soquete.PedidoRecusado) as exc:
        sys.stderr.write(f"frases-da-pratica: casos da bateria parados ({type(exc).__name__}: {exc})\n")
        return 3
    print(json.dumps(conta, ensure_ascii=False))
    return 0 if conta["com_fala"] + conta["sem_fala"] == conta["casos"] else 5


def _carregar_coladas(verificar: bool) -> int:
    try:
        conta = coladas.carregar(Eventos(), verificar=verificar)
    except (SemBalde, Recusada, laudo_por_soquete.SemLaudo, laudo_por_soquete.PedidoRecusado) as exc:
        sys.stderr.write(f"frases-da-pratica: coladas paradas ({type(exc).__name__}: {exc})\n")
        return 3
    print(json.dumps(conta, ensure_ascii=False))
    return 0 if not conta["erros"] else 5


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="frases_da_pratica", description=__doc__.splitlines()[0])
    parser.add_argument("--prazo-s", type=float, default=PRAZO_PADRAO_S)
    parser.add_argument("--bateria", action="store_true", help="leva os casos da bateria da fala ao balde")
    parser.add_argument("--coladas", action="store_true", help="carrega as frases recuperadas das falas coladas (#5530)")
    parser.add_argument("--verificar", action="store_true", help="confere âncoras e recorte sem gravar no balde")
    args = parser.parse_args(argv)
    if args.bateria:
        return _carregar_bateria()
    if args.coladas:
        return _carregar_coladas(args.verificar)
    try:
        conta = carregar(args.prazo_s)
    except SemBalde as exc:
        sys.stderr.write(f"frases-da-pratica: {exc}\n")
        return 3
    print(json.dumps(conta, ensure_ascii=False))
    partes = sum(v for k, v in conta.items() if k not in ("lidas", "frases_novas"))
    if partes != conta["lidas"]:
        sys.stderr.write("frases-da-pratica: a conta da rodada não fecha\n")
        return 5
    return 0


if __name__ == "__main__":
    sys.exit(main())
