"""Leva os casos da bateria da fala ao balde de frases, separados entre o que ensina e o que prova.

Cada caso se procura no balde das falas do dono pelo texto. Achada a fala, as orações dela entram
com a chave da fala; sem a fala, as orações do próprio caso entram sem ela. O rótulo de todas as
orações de um caso é o esperado do caso, dado pela cadeira que montou a bateria. O caso da fatia
de ajuste ensina, e o da fatia de avaliação prova.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from rodador_de_bateria.fala import carregar_bateria_fala

from . import (
    PROCEDENCIA_MAX,
    ROTA_FALAS,
    Eventos,
    Leitura,
    frases_do_laudo,
    gravar,
    pedir_laudo,
)

BATERIA = "bateria:motor-da-fala"
QUEM_ROTULA_CASO = "cadeira:ia"
ROTULO_SEM_PEDIDO = "nenhum-pedido"
_USO_POR_FATIA = {"ajuste": "ensina", "avaliacao": "prova"}
_RE_ESPACO = re.compile(r"\s+")


def _normalizar(texto: str) -> str:
    return _RE_ESPACO.sub(" ", texto).strip()


def rotulo_do_caso(esperado: str) -> str:
    """O valor da lista de rótulos que o esperado do caso nomeia."""
    return ROTULO_SEM_PEDIDO if esperado == "nenhuma" else esperado


def carregar(eventos: Eventos) -> dict[str, int]:
    """Grava as frases de cada caso e devolve a conta; levanta `SemLaudo`, `Recusada` ou `SemBalde`.

    A conta fecha em casos = com fala + sem fala.
    """
    agora = datetime.now(timezone.utc)
    dia = agora.date().isoformat()
    falas = {
        _normalizar(str(item.get("texto") or "")): (str(item["chave"]), str(item["texto"]))
        for item in eventos.itens(ROTA_FALAS, parte="fala")
        if item.get("chave") and item.get("texto")
    }
    casos = carregar_bateria_fala(BATERIA).casos
    conta = {"casos": len(casos), "com_fala": 0, "sem_fala": 0, "frases_novas": 0}
    for caso in casos:
        # Achada a fala, as posições se contam no texto dela, e não no do caso.
        fala, texto = falas.get(_normalizar(caso.fala), (None, caso.fala))
        conta["com_fala" if fala else "sem_fala"] += 1
        frases, versao = frases_do_laudo(pedir_laudo(texto), dia)
        rotulo = rotulo_do_caso(caso.esperado)
        procedencia = f"{rotulo} · {QUEM_ROTULA_CASO} · {BATERIA}#{caso.id} · {dia}"[:PROCEDENCIA_MAX]
        for frase in frases:
            frase.rotulos, frase.procedencia = [rotulo], [procedencia]
        leitura = Leitura(
            fala=fala, versao=versao, medido_em=dia, agora=agora,
            origem="bateria", uso=_USO_POR_FATIA[caso.fatia], caso=caso.id,
        )
        conta["frases_novas"] += gravar(eventos, frases, leitura)
    return conta
