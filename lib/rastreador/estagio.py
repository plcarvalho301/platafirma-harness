"""estagio — em que estágio do fluxo um card está, lido do serviço do rastreador.

Fonte única da situação de um card para a conferência da casa: a conferência de commit, a trava
de testes e o verificador leem daqui. A situação vem de `GET /api/chaves/<chave>`, com o papel
que o serviço dá ao estágio, e por isso serve ao card planejado e ao incidente sem lista escrita
à mão.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from .cliente import ClienteRastreador, ErroAPI

PAPEL_EXECUCAO = "execucao"
PAPEL_ENTREGA = "entrega"
SELO_INCIDENTE = "incidente"
STATUS_SEM_CARD = frozenset({404, 410})

_RE_CARD = re.compile(
    r"^(?:card:)?#?(?:[sfe](?=\d))?((?:(?:\d{4}|\d{2})\.)?\d+(?:\.(?:pe|inc|ideia))?|(?:pe|inc|ideia)-(?:\d{2}\.)?\d+)(?:\.t\d+)?$",
    re.IGNORECASE,
)
_RE_CARD_COM_SIGLA = re.compile(r"(pe|inc|ideia)-(?:(\d{2})\.)?0*(\d+)", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class SituacaoCard:
    """O que `GET /api/chaves/<chave>` diz de um card."""

    chave: str
    nivel: str
    fluxo: str
    estado: str
    papel: str
    aberto: bool


def referencia_de_card(chave: str) -> str | None:
    """A chave do card como o serviço a aceita, ou `None` quando a chave não é de card.

    Chave de balde (`2026.1962.dt`, `dt-1962`) e chave própria da bancada não são de card. A
    tarefa responde pelo card dela.
    """
    achado = _RE_CARD.match((chave or "").strip())
    return achado.group(1).lower() if achado else None


def padrao_de_citacao(chave: str) -> re.Pattern[str] | None:
    """O que uma mensagem escreve para citar card com sigla; `None` quando a chave não tem sigla.

    `inc-27.0001` se cita como `inc-1`, `#inc-0001`, `inc-27.0001` ou `2027.0001.inc`.
    """
    achado = _RE_CARD_COM_SIGLA.fullmatch((chave or "").strip())
    if achado is None:
        return None
    sigla, ano, numero = achado.groups()
    curto = rf"(?:(?:20)?{ano}\.)?" if ano else r"(?:\d{2}\.)?"
    inteiro = rf"(?:20)?{ano}" if ano else r"\d{4}"
    return re.compile(
        rf"(?i)(?:(?<![\w-])#?{sigla}-{curto}0*{numero}\b|\b{inteiro}\.0*{numero}\.{sigla}\b)"
    )


def ler_situacao(cliente: ClienteRastreador, ref: str) -> SituacaoCard | None:
    """Situação do card, ou `None` quando o rastreador não tem card com essa chave."""
    try:
        dados = cliente.resolver_chave(ref).dados
    except ErroAPI as exc:
        if exc.status in STATUS_SEM_CARD:
            return None
        raise
    if not isinstance(dados, Mapping):
        raise ErroAPI(saida=3, codigo="rastreador-indisponivel", detail=f"resposta sem dados para a chave {ref}")
    return SituacaoCard(
        chave=str(dados.get("chave") or ref),
        nivel=str(dados.get("nivel") or ""),
        fluxo=str(dados.get("fluxo") or ""),
        estado=str(dados.get("estado") or ""),
        papel=str(dados.get("papel") or ""),
        aberto=bool(dados.get("aberto")),
    )
