"""Comparação de uma frase preparada com um texto, com a linha e o trecho do que casou."""

import dataclasses
import itertools
import re
from typing import Any

from ._equivalencia import _compilar_frase

_DEGRAU_LITERAL = "literal"
_RETICENCIAS = "…"
_LARGURA_COM_CORTE_DOS_DOIS_LADOS = 3


@dataclasses.dataclass(frozen=True, slots=True)
class Achado:
    """Uma ocorrência da frase: a linha em que começa, o trecho e o degrau que casou."""

    linha: int
    trecho: str
    degrau: str

    def como_dict(self) -> dict[str, Any]:
        """Cópia serializável em JSON."""
        return {"linha": self.linha, "trecho": self.trecho, "degrau": self.degrau}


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

    A frase vazia ou só com espaços é aceita e não casa com texto nenhum.
    """

    texto: str
    _padrao: re.Pattern[str] | None = dataclasses.field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        _exigir_texto(self.texto)
        object.__setattr__(self, "_padrao", _compilar_frase(self.texto))

    def casa(self, texto: str) -> bool:
        """Diz se a frase aparece no texto e para na primeira ocorrência."""
        _exigir_texto(texto)
        return self._padrao is not None and self._padrao.search(texto) is not None

    def comparar(self, texto: str, *, limite: int = 1, largura: int = 160) -> Comparacao:
        """Conta as ocorrências sem sobreposição e descreve as primeiras, até o limite.

        `largura` é o tamanho máximo do trecho, em caracteres. Abaixo de três caracteres não
        cabem a frase e as reticências, e fica só o começo da frase.
        """
        _exigir_texto(texto)
        _exigir_inteiro("limite", limite, minimo=0)
        _exigir_inteiro("largura", largura, minimo=1)
        if self._padrao is None:
            return Comparacao(total=0, achados=())
        ocorrencias = self._padrao.finditer(texto)
        achados = tuple(
            _descrever_ocorrencia(texto, ocorrencia, largura)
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


def _descrever_ocorrencia(texto: str, ocorrencia: re.Match[str], largura: int) -> Achado:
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
        degrau=_DEGRAU_LITERAL,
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
