"""Regra de contar uma vez: o envio da exportação que outra conversa já trouxe à telemetria.

A exportação do claude.ai repete conversas que outro programa gravou na máquina, e cada fonte dá um número
diferente à mesma conversa. O envio se reconhece pela hora e pelo texto da fala, lido do balde pela chave.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

FOLGA = timedelta(minutes=2)
# Tão perto assim, é o mesmo envio mesmo que o programa tenha reescrito o texto.
_MESMO_INSTANTE = timedelta(seconds=2)
_RE_ESPACO = re.compile(r"\s+")

TEXTO_IGUAL = "texto-igual"
SO_PELA_HORA = "so-pela-hora"
EM_DUVIDA = "em-duvida"
SEM_PAR = "sem-par"

LerFala = Callable[[str], str | None]


@dataclass(frozen=True, slots=True)
class EnvioGravado:
    """Um envio que outro instrumento de conversa já gravou, com a chave da fala no balde."""

    instrumento: str
    conversa: str | None
    sessao: str | None
    turno: str | None
    ts: datetime
    origem: str
    chave_da_fala: str | None


@dataclass(frozen=True, slots=True)
class Par:
    """O que a procura achou: o modo e, quando sobrou um só, o envio que já existe."""

    modo: str
    envio: EnvioGravado | None = None
    # Os instrumentos em disputa, quando sobraram dois ou mais.
    instrumentos: tuple[str, ...] = ()


def sem_espacos(texto: str) -> str:
    """O texto sem espaço nem quebra de linha, que cada programa grava de um jeito."""
    return _RE_ESPACO.sub("", texto)


def procurar(
    ts: datetime, texto: str, sessao: str | None, gravados: list[EnvioGravado], ler_fala: LerFala
) -> Par:
    """Procura entre os envios gravados o que é o mesmo envio da exportação.

    São candidatos os que estão a até dois minutos e, quando os dois lados trazem a sessão da casa, na mesma
    sessão. Vale o de texto igual; sem nenhum, o que está a até dois segundos. Dois ou mais deixam a dúvida.
    """
    candidatos = [
        e for e in gravados
        if abs(e.ts - ts) <= FOLGA and (not sessao or not e.sessao or e.sessao == sessao)
    ]
    igual = sem_espacos(texto)
    achados = [
        e for e in candidatos
        if e.chave_da_fala and (fala := ler_fala(e.chave_da_fala)) is not None and sem_espacos(fala) == igual
    ]
    modo = TEXTO_IGUAL
    if not achados:
        achados = [e for e in candidatos if abs(e.ts - ts) <= _MESMO_INSTANTE]
        modo = SO_PELA_HORA
    if not achados:
        return Par(SEM_PAR)
    if len(achados) > 1:
        return Par(EM_DUVIDA, instrumentos=tuple(sorted({e.instrumento for e in achados})))
    return Par(modo, achados[0])
