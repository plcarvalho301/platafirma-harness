"""Decide o que a cadeira recebe de um retorno, com a resposta do registro de entregas.

`podar` só calcula. `Poda.registrar` faz a única ida ao registro, com texto e imagens juntos.
"""

import hashlib
import os
from collections.abc import Mapping, Sequence
from dataclasses import KW_ONLY, dataclass, field
from typing import Any, Protocol, runtime_checkable

from ._cabecalho import FORMA_PADRAO, ler_cabecalho, resolver_ato
from ._limpeza import limpar

_SAIDA_DE_ERRO_MIN = 2
_LETRAS_DA_IMPRESSAO = 12


def _exigir(valor: object, tipo: type | tuple[type, ...], nome: str) -> None:
    # bool é int em Python, e uma saída `True` passaria calada.
    if not isinstance(valor, tipo) or (tipo is int and isinstance(valor, bool)):
        raise TypeError(f"{nome} não aceita {type(valor).__name__}")


def _exigir_nao_negativo(valor: int, nome: str) -> None:
    _exigir(valor, int, nome)
    if valor < 0:
        raise ValueError(f"{nome} não pode ser negativo ({valor})")


def _tupla_de_textos(valor: Sequence[str], nome: str) -> tuple[str, ...]:
    _exigir(valor, (tuple, list), nome)
    for item in valor:
        _exigir(item, str, nome)
    return tuple(valor)


def _em_bytes(texto: str) -> bytes:
    return texto.encode("utf-8", "replace")


def _contar_linhas(texto: str) -> int:
    return texto.count("\n") + (1 if texto and not texto.endswith("\n") else 0)


@dataclass(frozen=True, slots=True)
class Retorno:
    """O que o verbo devolveu e a chamada que o produziu."""

    verbo: str
    ato: str
    binario: str | os.PathLike[str]
    texto: str
    saida: int
    _: KW_ONLY
    argv: Sequence[str] = ()
    faces: Mapping[str, Any] | None = None
    imagens: Sequence[str] = ()
    reenviar: bool = False
    parcial: bool = False

    def __post_init__(self) -> None:
        for nome in ("verbo", "ato", "texto"):
            _exigir(getattr(self, nome), str, nome)
        for nome in ("reenviar", "parcial"):
            _exigir(getattr(self, nome), bool, nome)
        _exigir(self.binario, (str, os.PathLike), "binario")
        _exigir(self.saida, int, "saida")
        _exigir(self.faces, (Mapping, type(None)), "faces")
        object.__setattr__(self, "binario", os.fspath(self.binario))
        object.__setattr__(self, "argv", _tupla_de_textos(self.argv, "argv"))
        object.__setattr__(self, "imagens", _tupla_de_textos(self.imagens, "imagens"))


class _Entrega(Protocol):
    @property
    def giro(self) -> int | None: ...
    @property
    def referencias(self) -> Sequence[int | None]: ...


@runtime_checkable
class RegistroDeEntregas(Protocol):
    """O que a poda espera de quem guarda as entregas da sessão ou da execução delegada."""

    def registrar_entrega(
        self, sessao_id: str, impressoes: Sequence[str], *, distancia: int, comparar: bool = True
    ) -> _Entrega:
        """Soma uma chamada e diz qual já entregou cada impressão, até `distancia` atrás."""
        ...

    def numerar(self, sessao_id: str) -> int | None:
        """Soma uma chamada que não passa pela poda."""
        ...

    def esquecer(self, sessao_id: str) -> None:
        """Apaga as impressões digitais e mantém o número da última chamada."""
        ...


@dataclass(frozen=True, slots=True)
class _Imagem:
    sha256: str
    estado: str
    giro_ref: int | None


@dataclass(frozen=True, slots=True)
class Servido:
    """O que a porta entrega à cadeira e o número da chamada."""

    giro: int | None
    texto: str
    modo: str
    giro_ref: int | None
    bytes_servidos: int
    imagens: tuple[_Imagem, ...]

    def como_dict(self) -> dict[str, Any]:
        """Cópia serializável em JSON."""
        return {
            "giro": self.giro,
            "texto": self.texto,
            "modo": self.modo,
            "giro_ref": self.giro_ref,
            "bytes_servidos": self.bytes_servidos,
            "imagens": [
                {"sha256": imagem.sha256, "estado": imagem.estado, "giro_ref": imagem.giro_ref}
                for imagem in self.imagens
            ],
        }


def _decidir_imagens(
    imagens: Sequence[str], referencias: Mapping[str, int | None], giro: int | None
) -> tuple[_Imagem, ...]:
    """`referencias` traz só as imagens que cabem na resposta; as outras ficam de fora dela."""
    decididas: list[_Imagem] = []
    ja_nesta_resposta: set[str] = set()
    for sha in imagens:
        if sha not in referencias:
            decididas.append(_Imagem(sha, "excedente", None))
        elif referencias[sha] is not None:
            decididas.append(_Imagem(sha, "podada", referencias[sha]))
        elif sha in ja_nesta_resposta:
            decididas.append(_Imagem(sha, "podada", giro))
        else:
            ja_nesta_resposta.add(sha)
            decididas.append(_Imagem(sha, "anexada", None))
    return tuple(decididas)


@dataclass(frozen=True, slots=True)
class Poda:
    """O retorno limpo, com o que a porta precisa para registrar, paginar e guardar."""

    texto: str
    sha: str
    lavado: tuple[str, ...]
    escrita: bool
    ato: str
    forma: str
    perfil: str
    bytes_produzidos: int
    linhas_total: int
    falha: str
    _bytes_limpos: int = field(repr=False)
    _comparavel: bool = field(repr=False)
    _imagens: tuple[str, ...] = field(repr=False)
    _reenviar: bool = field(repr=False)

    def registrar(
        self,
        registro: RegistroDeEntregas,
        sessao_id: str,
        *,
        distancia: int = 15,
        max_imagens: int = 4,
    ) -> Servido:
        """Registra a chamada na sessão e devolve o conteúdo ou a linha de igualdade.

        A falha do registro sobe como ele a levanta.
        """
        _exigir(registro, RegistroDeEntregas, "registro")
        _exigir(sessao_id, str, "sessao_id")
        if not sessao_id.strip():
            raise ValueError("sessao_id não pode ser vazio")
        _exigir_nao_negativo(distancia, "distancia")
        _exigir_nao_negativo(max_imagens, "max_imagens")
        do_texto = (self.sha,) if self._comparavel else ()
        das_imagens = tuple(dict.fromkeys(self._imagens))[:max_imagens]
        impressoes = do_texto + das_imagens
        entrega = registro.registrar_entrega(
            sessao_id,
            impressoes,
            distancia=0 if self._reenviar else distancia,
            comparar=bool(impressoes),
        )
        corte = len(do_texto)
        giro_ref = entrega.referencias[0] if do_texto else None
        referencias = dict(zip(das_imagens, entrega.referencias[corte:], strict=True))
        imagens = _decidir_imagens(self._imagens, referencias, entrega.giro)
        if giro_ref is not None:
            linha = (
                f"[igual ao giro {giro_ref} — sha {self.sha[:_LETRAS_DA_IMPRESSAO]}, "
                f"{self._bytes_limpos} bytes não reenviados; inteiro=true reenvia]"
            )
            bytes_da_linha = len(_em_bytes(linha))
            if bytes_da_linha < self._bytes_limpos:
                return Servido(entrega.giro, linha, "igual", giro_ref, bytes_da_linha, imagens)
        return Servido(entrega.giro, self.texto, "inteiro", None, self._bytes_limpos, imagens)


def podar(retorno: Retorno) -> Poda:
    """Limpa o retorno e resolve o ato efetivo pelo cabeçalho do verbo, sem ler nem gravar a sessão."""
    _exigir(retorno, Retorno, "retorno")
    cabecalho = ler_cabecalho(retorno.binario)
    ato = resolver_ato(retorno.ato, retorno.argv, retorno.faces, cabecalho)
    forma = cabecalho.forma if cabecalho else FORMA_PADRAO
    # Sem o cabeçalho não se sabe se o ato escreve, e a linha esconderia uma escrita repetida.
    escrita = cabecalho is None or ato in cabecalho.escrevem
    texto, lavado, falha = retorno.texto, (), ""
    erro = retorno.saida >= _SAIDA_DE_ERRO_MIN
    if not erro:
        try:
            texto, lavado = limpar(retorno.texto, so_cor=ato == "ler" or forma == "json")
        except Exception as exc:  # noqa: BLE001 — a falha da limpeza não pode custar o retorno
            falha = f"{type(exc).__name__}: {exc}"
    limpos = _em_bytes(texto)
    return Poda(
        texto=texto,
        sha=hashlib.sha256(limpos).hexdigest(),
        lavado=lavado,
        escrita=escrita,
        ato=ato,
        forma=forma,
        perfil=cabecalho.perfil(ato) if cabecalho else "",
        bytes_produzidos=len(_em_bytes(retorno.texto)) if lavado else len(limpos),
        linhas_total=_contar_linhas(retorno.texto),
        falha=falha,
        _bytes_limpos=len(limpos),
        _comparavel=bool(texto) and not (escrita or erro or retorno.parcial or falha),
        _imagens=retorno.imagens,
        _reenviar=retorno.reenviar,
    )
