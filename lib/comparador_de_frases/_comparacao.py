"""Comparação de uma frase ou de um molde com um texto, com a posição e o trecho do que casou."""

import dataclasses
import itertools
import re
from typing import Any

from ._equivalencia import _compilar_frase
from ._molde import _compilar_molde

_DEGRAU_LITERAL = "literal"
_DEGRAU_MOLDE = "molde"
_RETICENCIAS = "…"
_LARGURA_COM_CORTE_DOS_DOIS_LADOS = 3


@dataclasses.dataclass(frozen=True, slots=True)
class Pedaco:
    """O que um pedaço variável do molde casou: o nome, o texto e a posição no texto recebido."""

    nome: str
    texto: str
    inicio: int
    fim: int

    def como_dict(self) -> dict[str, Any]:
        """Cópia serializável em JSON."""
        return {"nome": self.nome, "texto": self.texto, "inicio": self.inicio, "fim": self.fim}


@dataclasses.dataclass(frozen=True, slots=True)
class Achado:
    """Uma ocorrência: a linha em que começa, o trecho em volta, o degrau que casou e a posição.

    `inicio` e `fim` contam pontos de código do texto recebido, e `texto[inicio:fim]` é o que casou.
    `pedacos` só vem preenchido quando quem casou foi um molde com pedaço variável.
    """

    linha: int
    trecho: str
    degrau: str
    inicio: int
    fim: int
    pedacos: tuple[Pedaco, ...] = ()

    def como_dict(self) -> dict[str, Any]:
        """Cópia serializável em JSON."""
        return {
            "linha": self.linha,
            "trecho": self.trecho,
            "degrau": self.degrau,
            "inicio": self.inicio,
            "fim": self.fim,
            "pedacos": [pedaco.como_dict() for pedaco in self.pedacos],
        }


@dataclasses.dataclass(frozen=True, slots=True)
class Comparacao:
    """Todas as ocorrências contadas em `total`; em `achados`, só as que couberam no limite."""

    total: int
    achados: tuple[Achado, ...]

    def como_dict(self) -> dict[str, Any]:
        """Cópia serializável em JSON, na forma do esquema publicado."""
        return {"total": self.total, "achados": [achado.como_dict() for achado in self.achados]}


@dataclasses.dataclass(frozen=True, slots=True)
class Frase:
    """Frase preparada uma vez para ser comparada com muitos textos, em vários fios.

    A frase vazia ou só com espaços é aceita e não casa com texto nenhum. Com `palavra_inteira`,
    ela não casa dentro de outra palavra: «confere» deixa de achar «conferência».
    """

    texto: str
    palavra_inteira: bool = dataclasses.field(default=False, kw_only=True)
    _padrao: re.Pattern[str] | None = dataclasses.field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        _exigir_texto(self.texto)
        if not isinstance(self.palavra_inteira, bool):
            raise TypeError(f"palavra_inteira deve ser bool, e veio {type(self.palavra_inteira).__name__}")
        padrao = _compilar_frase(self.texto, palavra_inteira=self.palavra_inteira)
        object.__setattr__(self, "_padrao", padrao)

    def casa(self, texto: str) -> bool:
        """Diz se a frase aparece no texto e para na primeira ocorrência."""
        _exigir_texto(texto)
        return self._padrao is not None and self._padrao.search(texto) is not None

    def comparar(self, texto: str, *, limite: int = 1, largura: int = 160) -> Comparacao:
        """Conta as ocorrências sem sobreposição e descreve as primeiras, até o limite.

        `largura` é o tamanho máximo do trecho, em caracteres. Abaixo de três caracteres não
        cabem a frase e as reticências, e fica só o começo da frase.
        """
        return _comparar(self._padrao, _DEGRAU_LITERAL, texto, limite, largura)


@dataclasses.dataclass(frozen=True, slots=True)
class Molde:
    """Frase com raiz de palavra, folga e pedaço variável, usada do mesmo jeito que `Frase`.

    `Molde("pesquis* ... fund*")` acha «pesquisa bem funda», e `Molde("card <alvo:numero>")` acha
    «card 5295» e devolve a posição do número. As palavras casam inteiras. O molde vazio ou mal
    escrito levanta ValueError já na construção. A escrita está descrita no contrato publicado.
    """

    texto: str
    _padrao: re.Pattern[str] = dataclasses.field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        _exigir_texto(self.texto)
        object.__setattr__(self, "_padrao", _compilar_molde(self.texto))

    def casa(self, texto: str) -> bool:
        """Diz se o molde aparece no texto e para na primeira ocorrência."""
        _exigir_texto(texto)
        return self._padrao.search(texto) is not None

    def comparar(self, texto: str, *, limite: int = 1, largura: int = 160) -> Comparacao:
        """Como `Frase.comparar`, com o degrau `molde` e os pedaços variáveis em cada achado."""
        return _comparar(self._padrao, _DEGRAU_MOLDE, texto, limite, largura)


def _comparar(padrao: re.Pattern[str] | None, degrau: str, texto: str, limite: int, largura: int) -> Comparacao:
    _exigir_texto(texto)
    _exigir_inteiro("limite", limite, minimo=0)
    _exigir_inteiro("largura", largura, minimo=1)
    if padrao is None:
        return Comparacao(total=0, achados=())
    ocorrencias = padrao.finditer(texto)
    achados = tuple(
        _descrever_ocorrencia(texto, ocorrencia, degrau, largura)
        for ocorrencia in itertools.islice(ocorrencias, limite)
    )
    restantes = sum(1 for _ in ocorrencias)
    return Comparacao(total=len(achados) + restantes, achados=achados)


def _exigir_texto(valor: object) -> None:
    if not isinstance(valor, str):
        raise TypeError(f"texto deve ser str, e veio {type(valor).__name__}")


def _exigir_inteiro(nome: str, valor: object, *, minimo: int) -> None:
    if not isinstance(valor, int) or isinstance(valor, bool):
        raise TypeError(f"{nome} deve ser int, e veio {type(valor).__name__}")
    if valor < minimo:
        raise ValueError(f"{nome} deve ser no mínimo {minimo}, e veio {valor}")


def _descrever_ocorrencia(texto: str, ocorrencia: re.Match[str], degrau: str, largura: int) -> Achado:
    inicio, fim = ocorrencia.span()
    comeco_da_linha = texto.rfind("\n", 0, inicio) + 1
    fim_da_linha = texto.find("\n", fim)
    if fim_da_linha < 0:
        fim_da_linha = len(texto)

    antes = _juntar_espacos(texto[comeco_da_linha:inicio])
    if antes and texto[inicio - 1].isspace():
        antes += " "
    corrido = _juntar_espacos(texto[comeco_da_linha:fim_da_linha])
    tamanho_da_frase = len(_juntar_espacos(ocorrencia.group()))
    return Achado(
        linha=texto.count("\n", 0, inicio) + 1,
        trecho=_recortar_trecho(corrido, len(antes), tamanho_da_frase, largura),
        degrau=degrau,
        inicio=inicio,
        fim=fim,
        pedacos=tuple(
            Pedaco(nome, ocorrencia[nome], *ocorrencia.span(nome)) for nome in ocorrencia.re.groupindex
        ),
    )


def _juntar_espacos(texto: str) -> str:
    return " ".join(texto.split())


def _recortar_trecho(corrido: str, posicao: int, tamanho_da_frase: int, largura: int) -> str:
    """Corta o texto corrido em volta da frase, sem perder o começo dela."""
    if len(corrido) <= largura:
        return corrido
    contexto = max(0, largura - tamanho_da_frase) // 2
    if largura >= _LARGURA_COM_CORTE_DOS_DOIS_LADOS:
        contexto = max(1, contexto)
    inicio = max(0, min(posicao - contexto, len(corrido) - largura))
    fim = inicio + largura
    trecho = corrido[inicio:fim]
    if 0 < inicio < posicao:
        trecho = _RETICENCIAS + trecho[1:]
    if fim < len(corrido) and largura > 1:
        trecho = trecho[:-1] + _RETICENCIAS
    return trecho
