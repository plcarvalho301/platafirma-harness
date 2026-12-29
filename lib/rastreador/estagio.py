"""estagio — em que estágio do fluxo um card está, lido do serviço do rastreador.

Fonte única da pergunta «este card já chegou à execução?» para a conferência da casa: a guarda
da subida, a conferência de commit, a trava de testes e o verificador leem daqui.

O nome, a ordem e o papel de cada estágio vêm de `GET /api/fluxos`; o estado do card vem de
`GET /api/chaves/<chave>`. O módulo conhece só o papel que o serviço dá ao estágio, nunca o
nome dele, e por isso serve ao card planejado e ao incidente sem lista escrita à mão.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .cliente import ClienteRastreador, ErroAPI

PAPEL_EXECUCAO = "execucao"
PAPEL_ENTREGA = "entrega"
SELO_INCIDENTE = "incidente"
STATUS_SEM_CARD = frozenset({404, 410})

_RE_CARD = re.compile(
    r"^(?:card:)?#?(?:[sfe](?=\d))?((?:(?:\d{4}|\d{2})\.)?\d+(?:\.pe)?|pe-\d+)(?:\.t\d+)?$",
    re.IGNORECASE,
)


class FluxoSemEstagio(ValueError):
    """O serviço devolveu um estado que os fluxos dele não declaram."""


@dataclass(frozen=True, slots=True)
class SituacaoCard:
    """O que `GET /api/chaves/<chave>` diz de um card."""

    chave: str
    nivel: str
    fluxo: str
    estado: str
    papel: str
    aberto: bool


@dataclass(frozen=True, slots=True)
class EstagiosDosFluxos:
    """Estágios declarados por `GET /api/fluxos`, na ordem de cada fluxo."""

    por_fluxo: Mapping[str, Mapping[str, Mapping[str, Any]]]

    @classmethod
    def ler(cls, cliente: ClienteRastreador) -> EstagiosDosFluxos:
        dados = cliente.obter_fluxos().dados
        itens = dados.get("itens") if isinstance(dados, Mapping) else None
        return cls.de_lista(itens if isinstance(itens, list) else [])

    @classmethod
    def de_lista(cls, fluxos: Sequence[Mapping[str, Any]]) -> EstagiosDosFluxos:
        return cls(
            {
                str(f.get("fluxo") or ""): {str(e.get("id") or ""): e for e in f.get("estagios") or ()}
                for f in fluxos
                if isinstance(f, Mapping)
            }
        )

    def estagio(self, fluxo: str, estado: str) -> Mapping[str, Any]:
        achado = self.por_fluxo.get(fluxo, {}).get(estado)
        if achado is None:
            raise FluxoSemEstagio(f"o rastreador não declara o estágio «{estado}» no fluxo «{fluxo}»")
        return achado

    def estagio_de_execucao(self, fluxo: str) -> Mapping[str, Any]:
        for estagio in self.por_fluxo.get(fluxo, {}).values():
            if estagio.get("papel") == PAPEL_EXECUCAO:
                return estagio
        raise FluxoSemEstagio(f"o rastreador não declara estágio de execução no fluxo «{fluxo}»")

    def chegou_a_execucao(self, situacao: SituacaoCard) -> bool:
        """O card está no estágio de execução do fluxo dele, ou num estágio depois desse?"""
        atual = self.estagio(situacao.fluxo, situacao.estado)
        return int(atual["ordem"]) >= int(self.estagio_de_execucao(situacao.fluxo)["ordem"])

    def rotulo(self, fluxo: str, estado: str, nivel: str) -> str:
        """`estado (nome no nível)`, como `tarefas ler` imprime; só o estado quando os dois coincidem."""
        nomes = self.estagio(fluxo, estado).get("nomes") or {}
        nome = str((nomes.get(nivel) or {}).get("nome") or "").strip()
        return f"{estado} ({nome})" if nome and nome != estado else estado


def referencia_de_card(chave: str) -> str | None:
    """A chave do card como o serviço a aceita, ou `None` quando a chave não é de card.

    Chave de balde (`2026.1962.dt`, `dt-1962`) e chave própria da bancada não são de card. A
    task responde pela story dela.
    """
    achado = _RE_CARD.match((chave or "").strip())
    return achado.group(1).lower() if achado else None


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


def motivo_fora_de_execucao(
    cliente: ClienteRastreador,
    ref: str,
    *,
    estagios: EstagiosDosFluxos | None = None,
) -> str | None:
    """Por que o card ainda não sustenta mudança de código, ou `None` quando ele sustenta."""
    situacao = ler_situacao(cliente, ref)
    if situacao is None:
        return f"o rastreador não tem card com a chave {ref}"
    if not situacao.fluxo:
        return f"{situacao.chave} não corre num fluxo de card, e por isso nunca chega à execução"
    lidos = estagios or EstagiosDosFluxos.ler(cliente)
    if lidos.chegou_a_execucao(situacao):
        return None
    alvo = str(lidos.estagio_de_execucao(situacao.fluxo)["id"])
    return (
        f"o card {situacao.chave} está em {lidos.rotulo(situacao.fluxo, situacao.estado, situacao.nivel)} "
        f"e ainda não chegou a {lidos.rotulo(situacao.fluxo, alvo, situacao.nivel)}"
    )
