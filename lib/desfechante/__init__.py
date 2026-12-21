"""Desfechante: transforma código e fatos de uma chamada no desfecho da fita e da sessão.

É o único ponto que um verbo ou outra stack importa (biblioteca:desfechante). Todo import
interno fica no topo: a porta tira o pacote de `sys.modules` depois da carga, e o import
feito na hora da chamada não acharia mais os módulos.
"""

# ensaio alcance fita 1 #5240
import dataclasses as _dataclasses
import math as _math
import os as _os
import re as _re
from collections.abc import Mapping as _Mapping
from typing import Any as _Any
from typing import Literal as _Literal

from ._arquivo import _descongelar, _gravar
from ._roteador import _resolver_caso
from ._tabela import _congelar, _ler_tabela

VERSAO_CONTRATO = "1.0.0"
__all__ = ["VERSAO_CONTRATO", "Fatos", "Desfecho", "resolver"]

# As listas e os campos abaixo são os de
# registro/esquemas/desfechante/entrada/v1.schema.json; mudam no mesmo commit.
_EFEITOS = ("nenhum", "parcial", "completo", "desconhecido")
_LOTE_ESTADOS = ("nao_rodou", "omitido_por_teto")
_MOTIVOS_LOTE = ("item-anterior-falhou", "teto-atingido", "janela-cheia", "teto-de-lote")
_CAMPOS_FALHA = ("origem", "sinal", "parte", "detalhe")
_CAMPOS_OCORRENCIA = ("codigo", "onde", "recebido", "fatos", "falha_crua")
_RE_VERBO = _re.compile(r"[a-z][a-z0-9_-]*")


def _exigir_texto(nome, valor, *, opcional=False):
    if not isinstance(valor, str) and not (opcional and valor is None):
        raise TypeError(f"{nome} deve ser texto, e veio {type(valor).__name__}")


def _exigir_da_lista(nome, valor, lista):
    if valor not in lista:
        raise ValueError(f"{nome} deve ser um de {', '.join(lista)}")


def _exigir_mapa(nome, valor, campos=None):
    if not isinstance(valor, _Mapping):
        raise TypeError(f"{nome} deve ser mapa, e veio {type(valor).__name__}")
    for chave in valor:
        _exigir_texto(f"chave de {nome}", chave)
        if campos is not None and chave not in campos:
            raise ValueError(f"{nome} não aceita o campo {chave}")


def _exigir_fatos(nome, fatos):
    _exigir_mapa(nome, fatos)
    for chave, valor in fatos.items():
        for item in valor if isinstance(valor, (list, tuple)) else (valor,):
            if item is not None and not isinstance(item, (str, bool, int, float)):
                raise TypeError(f"{nome}.{chave} deve ser escalar ou lista rasa de escalares")
            if isinstance(item, float) and not _math.isfinite(item):
                raise ValueError(f"{nome}.{chave} deve ser número finito")


def _exigir_falha(nome, falha):
    _exigir_mapa(nome, falha, _CAMPOS_FALHA)
    for campo, valor in falha.items():
        _exigir_texto(f"{nome}.{campo}", valor)
    if not falha.get("origem"):
        raise ValueError(f"{nome} exige origem")


def _exigir_ocorrencia(nome, ocorrencia):
    _exigir_mapa(nome, ocorrencia, _CAMPOS_OCORRENCIA)
    for campo in ("codigo", "onde", "recebido"):
        if campo in ocorrencia:
            _exigir_texto(f"{nome}.{campo}", ocorrencia[campo])
    if "fatos" in ocorrencia:
        _exigir_fatos(f"{nome}.fatos", ocorrencia["fatos"])
    if "falha_crua" in ocorrencia:
        _exigir_falha(f"{nome}.falha_crua", ocorrencia["falha_crua"])
    if not ocorrencia.get("codigo") and not ocorrencia.get("falha_crua"):
        raise ValueError(f"{nome} exige codigo ou falha_crua")


@_dataclasses.dataclass(frozen=True, slots=True)
class Fatos:
    """O que o chamador verificou do caso. Saída, regra, cura e próximo passo não entram."""

    verbo: str
    ato: str
    efeito: _Literal["nenhum", "parcial", "completo", "desconhecido"]
    _: _dataclasses.KW_ONLY
    codigo: str | None = None
    onde: str = ""
    recebido: str = ""
    fatos: _Mapping[str, _Any] = _dataclasses.field(default_factory=dict)
    falha_crua: _Mapping[str, _Any] | None = None
    ocorrencias: tuple[_Mapping[str, _Any], ...] = ()
    args: tuple[str, ...] = ()
    tem_stdin: bool = False
    pedido: str | None = None
    lote_estado: _Literal["nao_rodou", "omitido_por_teto"] | None = None
    motivo_lote: _Literal["item-anterior-falhou", "teto-atingido", "janela-cheia", "teto-de-lote"] | None = None

    def __post_init__(self):
        for nome in ("verbo", "ato", "efeito", "onde", "recebido"):
            _exigir_texto(nome, getattr(self, nome))
        for nome in ("codigo", "pedido"):
            _exigir_texto(nome, getattr(self, nome), opcional=True)
        if not _RE_VERBO.fullmatch(self.verbo):
            raise ValueError("verbo deve ser o slug de um verbo ou porta")
        _exigir_da_lista("efeito", self.efeito, _EFEITOS)
        _exigir_fatos("fatos", self.fatos)
        if self.falha_crua is not None:
            _exigir_falha("falha_crua", self.falha_crua)
        for nome in ("ocorrencias", "args"):
            if not isinstance(getattr(self, nome), (list, tuple)):
                raise TypeError(f"{nome} deve ser lista")
        for indice, ocorrencia in enumerate(self.ocorrencias):
            _exigir_ocorrencia(f"ocorrencias[{indice}]", ocorrencia)
        for indice, arg in enumerate(self.args):
            _exigir_texto(f"args[{indice}]", arg)
        if not isinstance(self.tem_stdin, bool):
            raise TypeError("tem_stdin deve ser booleano")
        if self.lote_estado is not None:
            _exigir_da_lista("lote_estado", self.lote_estado, _LOTE_ESTADOS)
        if self.motivo_lote is not None:
            _exigir_da_lista("motivo_lote", self.motivo_lote, _MOTIVOS_LOTE)
            if self.lote_estado is None:
                raise ValueError("motivo_lote exige lote_estado")
        for nome in ("fatos", "falha_crua", "ocorrencias", "args"):
            object.__setattr__(self, nome, _congelar(getattr(self, nome)))


@_dataclasses.dataclass(frozen=True, slots=True)
class Desfecho:
    """Retorno pronto: `fita` vai à cadeira, e `sessao` fica na seção da sessão."""

    versao_formato: int
    saida: int | None
    resultado: str | None
    codigo: str
    situacao: str | None
    dispara: str | None
    fita: _Mapping[str, _Any]
    sessao: _Mapping[str, _Any]

    def como_dict(self) -> dict[str, _Any]:
        """Cópia serializável em JSON, na forma do arquivo que a porta lê."""
        return {
            "versao_formato": self.versao_formato,
            "fita": _descongelar(self.fita),
            "sessao": _descongelar(self.sessao),
        }

    def gravar(self, caminho: _os.PathLike | str) -> None:
        """Grava de forma atômica; na falha sai OSError, sem arquivo parcial."""
        _gravar(self.como_dict(), caminho)


def resolver(fatos: Fatos, *, caminho_tabela: _os.PathLike | str | None = None) -> Desfecho:
    """Resolve os fatos em memória, sem gravar nada; tabela ruim ou código solto viram desvio."""
    if not isinstance(fatos, Fatos):
        raise TypeError("resolver recebe Fatos")
    tabela, recusa = _ler_tabela(caminho_tabela)
    partes = _resolver_caso(fatos, tabela, recusa)
    return Desfecho(versao_formato=1, **{nome: _congelar(valor) for nome, valor in partes.items()})
