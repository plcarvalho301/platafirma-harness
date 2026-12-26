# componente: componente:verbo-seg
"""Oculta a senha na linha da trilha do verbo seg, também na gravada antes de o verbo a ocultar.

A trilha guarda os argumentos do comando juntados por espaço, e a senha com espaço volta partida. Por
isso, quando um valor sai oculto, o que vem depois dele sai junto, até o próximo argumento que começa
por traço.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Sequence

from . import ocultar_do_kcadm, ocultar_do_openssl

LINHA_ILEGIVEL = "<linha fora do formato da trilha, oculta por inteiro>"

_Separar = Callable[[str], list[str]]
_Ocultar = Callable[[Sequence[str]], list[str]]


def _separar_por_espaco(comando: str) -> list[str]:
    return comando.split(" ")


_POR_SUBCOMANDO: dict[str, tuple[_Separar, _Ocultar]] = {
    "keycloak": (ocultar_do_kcadm.separar_argumentos, ocultar_do_kcadm.ocultar_argumentos),
    "openssl": (_separar_por_espaco, ocultar_do_openssl.ocultar_argumentos),
}


def _ocultar_no_comando(comando: str, separar: _Separar, ocultar: _Ocultar) -> str:
    argumentos = separar(comando)
    saida: list[str] = []
    e_resto_do_valor = False
    for gravado, limpo in zip(argumentos, ocultar(argumentos), strict=True):
        if e_resto_do_valor and not gravado.startswith("-"):
            continue
        saida.append(limpo)
        e_resto_do_valor = limpo != gravado
    return " ".join(saida)


def ocultar_na_linha(linha: str) -> str:
    """Devolve a linha da trilha com a senha oculta, e igual quando não há o que ocultar.

    A linha que não se lê como JSON pode trazer senha onde o filtro não a acha: sai só o aviso dela.
    """
    if not linha.strip():
        return linha
    try:
        registro = json.loads(linha)
    except ValueError:
        return LINHA_ILEGIVEL
    if not isinstance(registro, dict) or not isinstance(registro.get("args"), str):
        return linha
    filtro = _POR_SUBCOMANDO.get(str(registro.get("sub")))
    if filtro is None:
        return linha
    comando = registro["args"].removesuffix("\n")
    limpo = _ocultar_no_comando(comando, *filtro)
    if limpo == comando:
        return linha
    registro["args"] = limpo + registro["args"][len(comando) :]
    return json.dumps(registro, ensure_ascii=False, separators=(",", ":"))
