# componente: componente:verbo-repo
"""Portas (`typing.Protocol`), tipos de retorno e exceções do verbo `dev`.

Isolam o núcleo do verbo (`bancada`, `caminho`, `saneamento`) do fichário e da busca,
permitindo injetar dublês em teste e adaptadores reais na borda.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Literal, Protocol

from cliente_io.recusa import Recusa

EstadoMudanca = Literal["escrita", "julgada", "juntada", "descartada", "fechada"]
VereditoPasse = Literal[
    "sim",
    "nao",
    "nao-sei",
    "nao-sei-na-catraca",
    "escape",
    "ausente",
]


@dataclass(frozen=True, slots=True)
class PasseGuarda:
    """Resultado da consulta pela chave de um veredito de guarda (ou escape do dono)."""

    guarda: str
    resultado: VereditoPasse
    catraca_fim: str | None = None
    motivo: str = ""

    def aprovado(self, *, hoje: date | None = None) -> bool:
        """Indica se o passe libera a transição sem converter `escape` em `sim` (regra 4420.r21)."""
        if self.resultado in ("sim", "escape"):
            return True
        if self.resultado == "nao-sei-na-catraca":
            if not self.catraca_fim:
                return False
            limite = date.fromisoformat(self.catraca_fim)
            ref = hoje if hoje is not None else datetime.now(timezone.utc).date()
            return limite >= ref
        return False


class Mudancas(Protocol):
    """Porta de leitura e transição de estado da ficha `mudanca` no fichário.

    Um card é uma mudança, em quantos repositórios ele mexer. O estado é do card inteiro, e o que vale
    para um repositório só, como já ter chegado à `main` dele, se lê no git.
    """

    def estado(self, card: str) -> EstadoMudanca | None:
        """Devolve o estado vigente da mudança do card, ou `None` se ela ainda não tem passagem gravada."""
        ...

    def ja_juntada(self, card: str) -> bool:
        """Diz se a mudança já passou por `juntada`, mesmo que tenha voltado à escrita."""
        ...

    def transitar(self, card: str, para: EstadoMudanca, pedido: str | None = None) -> None:
        """Leva a mudança a `para`, com um evento por passagem; já estando nele, não grava nada."""
        ...

    def ligar_componentes(
        self, card: str, componentes: frozenset[str], pedido: str | None = None
    ) -> frozenset[str]:
        """Soma componentes à ligação `altera` da mudança e devolve o conjunto gravado."""
        ...


class Passes(Protocol):
    """Porta de leitura pela chave dos passes de guarda e decisões de escape na busca."""

    def passe(self, guarda: str, repositorio: str, sha: str) -> PasseGuarda:
        """Consulta o veredito gravado para a guarda sobre `repositorio:<repositorio>@<sha>`.

        A chave de julgamento vigente (`lib/verificador/contexto.py:montar_chave_julgamento`
        e a shape `veredito`) exige o alvo completo, e não só o sha; devolve também a
        decisão de `escape` do dono quando ela substitui o veredito.
        """
        ...


class MoradaSemResposta(RuntimeError):
    """O fichário (morada) não respondeu dentro do prazo antes de efetivar mutação."""


class BuscaIndisponivel(RuntimeError):
    """O verbo/serviço de busca não respondeu antes de efetivar mutação."""


class ForgeIndisponivel(RuntimeError):
    """O forge (servidor git remoto ou API de webhooks) não respondeu."""


class MainAndou(RuntimeError):
    """A ponta da `main` no forge avançou em relação à base esperada."""


class ErroForgeServidor(RuntimeError):
    """O servidor do forge recusou a operação fora dos casos conhecidos."""


@dataclass(frozen=True, slots=True)
class DetalheErro:
    """Campos complementares da recusa canônica de 6 campos."""

    onde: str = ""
    recebido: str = ""
    regra: str = ""
    cura: str = ""
    proximo: str = ""
    fatos: Mapping[str, str] = field(default_factory=dict)


class ErroDev(Exception):
    """Recusa estruturada do verbo `dev`, convertível para `Recusa` (6 campos canônicos)."""

    def __init__(
        self,
        saida: int,
        codigo: str,
        detalhe: DetalheErro | None = None,
    ) -> None:
        super().__init__(codigo)
        det = detalhe if detalhe is not None else DetalheErro()
        self.saida = saida
        self.codigo = codigo
        self.onde = det.onde
        self.recebido = det.recebido
        self.regra = det.regra
        self.cura = det.cura
        self.proximo = det.proximo
        self.fatos = det.fatos

    def para_recusa(self) -> Recusa:
        """Converte a exceção para `Recusa` canônica de seis campos."""
        return Recusa(
            saida=self.saida,
            codigo=self.codigo,
            onde=self.onde,
            recebido=self.recebido,
            regra=self.regra,
            cura=self.cura,
            proximo=self.proximo,
            fatos=self.fatos,
        )
