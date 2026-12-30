# componente: componente:verbo-repo
"""O nome que o card dá à bancada, ao ramo e à ficha da mudança.

A contagem de cards recomeça todo ano, e por isso o card nascido a partir de 2027 leva o ano no nome:
`1`, `0001` e `2027.0001` dão `27.0001`, e `inc-1` dá `inc-27.0001`. O card de 2026 segue pelo número que
se escreveu, que é o das bancadas e fichas que já existem.
"""
from __future__ import annotations

import re

from rastreador.cliente import ClienteRastreador, ErroAPI
from rastreador.estagio import ler_situacao, referencia_de_card

_PRIMEIRO_ANO_NO_NOME = 2027
_PRAZO_RASTREADOR_S = 2.0
_RE_PARTES = re.compile(
    r"(?:(?P<antes>pe|inc|ideia)-)?(?:(?:20)?(?P<ano>\d{2})\.)?(?P<numero>\d+)(?:\.(?P<depois>pe|inc|ideia))?"
)


def nome_do_item(item: str) -> str:
    """O item com o ano quando ele é card de 2027 em diante; nos outros casos, como veio.

    Só o rastreador sabe de que ano é o número escrito sem ele. Com o rastreador mudo, o item segue como
    veio, porque a bancada também serve para consertar o próprio rastreador.
    """
    ref = referencia_de_card(item)
    partes = _RE_PARTES.fullmatch(ref) if ref else None
    if partes is not None and partes["ano"] is None:
        try:
            situacao = ler_situacao(ClienteRastreador(prazo_s=_PRAZO_RASTREADOR_S), ref or "")
        except ErroAPI:
            return item
        partes = _RE_PARTES.fullmatch(situacao.chave) if situacao else None
    if partes is None or partes["ano"] is None or 2000 + int(partes["ano"]) < _PRIMEIRO_ANO_NO_NOME:
        return item
    sigla = partes["antes"] or partes["depois"]
    nome = f"{partes['ano']}.{int(partes['numero']):04d}"
    return f"{sigla}-{nome}" if sigla else nome
