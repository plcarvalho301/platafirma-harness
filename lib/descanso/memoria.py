"""Adaptador fino de memória da sessão sobre o cliente único `lib/cliente_io/lousa.py` (#4632).

Preserva o protocolo `MemoriaSessao` consumido por `bin/expediente` e `bin/descansar`
delegando toda leitura e escrita no Valkey e na fixtura JSON ao cliente único da lousa
(`Lousa` e `LousaFixtura`), sob prazo único de 48 horas e chave `sessao:<id>` em HASH
com leitura aditiva de chaves STRING legadas.
"""
from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

_LIB = Path(__file__).resolve().parents[1]
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

from cliente_io.lousa import (
    PRAZO_SESSAO_S,
    Fora,
    Lousa,
    LousaFixtura,
    LousaUnificada,
    TipoIncompativel,
    chave_da_sessao,
    chave_roteiro,
    chave_secao_sessao,
)

__all__ = [
    "PRAZO_SESSAO_S",
    "Fixtura",
    "Fora",
    "MemoriaSessao",
    "TipoIncompativel",
    "Valkey",
    "chave_da_sessao",
    "chave_roteiro",
    "chave_secao_sessao",
    "memoria_do_ambiente",
]


@runtime_checkable
class MemoriaSessao(Protocol):
    """Protocolo tipado de leitura e escrita das seções de sessão na lousa."""

    def existe(self, sessao_id: str) -> bool: ...

    def gravar_abertura(
        self,
        sessao_id: str,
        *,
        roteiro: Mapping[str, Any],
        sessao: Mapping[str, Any],
    ) -> None: ...

    def ler_sessao(self, sessao_id: str) -> dict[str, Any] | None: ...

    def atualizar_roteiro(
        self,
        sessao_id: str,
        *,
        chapeu: str | None,
        conteudo_delta: str = "",
    ) -> dict[str, Any]: ...

    def apagar(self, sessao_id: str) -> bool: ...


def _normalizar_sid(sessao_id: str) -> str:
    return (sessao_id or "").strip()


class _AdaptadorLousa:
    """Traduz `MemoriaSessao` para o cliente único de lousa (`Lousa` ou `LousaFixtura`)."""

    def __init__(self, lousa: LousaUnificada) -> None:
        self._lousa = lousa

    def existe(self, sessao_id: str) -> bool:
        sid = _normalizar_sid(sessao_id)
        return self._lousa.existe_sessao(sid) if sid else False

    def gravar_abertura(
        self,
        sessao_id: str,
        *,
        roteiro: Mapping[str, Any],
        sessao: Mapping[str, Any],
    ) -> None:
        sid = _normalizar_sid(sessao_id)
        if not sid:
            raise ValueError("sessao_id não pode ser vazio")
        self._lousa.gravar_abertura_sessao(sid, roteiro=roteiro, sessao=sessao)

    def ler_sessao(self, sessao_id: str) -> dict[str, Any] | None:
        sid = _normalizar_sid(sessao_id)
        return self._lousa.ler_sessao_completa(sid) if sid else None

    def atualizar_roteiro(
        self,
        sessao_id: str,
        *,
        chapeu: str | None,
        conteudo_delta: str = "",
    ) -> dict[str, Any]:
        sid = _normalizar_sid(sessao_id)
        atual = self._lousa.ler_roteiro(sid) if sid else None
        if atual is None:
            raise KeyError(sessao_id)
        chapeu_anterior = atual.chapeu
        novo = self._lousa.atualizar_roteiro(
            sid,
            chapeu=chapeu,
            conteudo_delta=conteudo_delta,
        )
        return {
            "chapeu_anterior": chapeu_anterior,
            "chapeu_efetivo": novo.chapeu,
            "revisao_roteiro": novo.revisao,
        }

    def apagar(self, sessao_id: str) -> bool:
        sid = _normalizar_sid(sessao_id)
        return self._lousa.limpar_sessao(sid) if sid else False


class Valkey(_AdaptadorLousa):
    """Adaptador `MemoriaSessao` sobre `Lousa` (Valkey msg-mem, prazo único de 48 h)."""

    def __init__(self, lousa: Lousa | None = None) -> None:
        super().__init__(lousa or Lousa())


class Fixtura(_AdaptadorLousa):
    """Adaptador `MemoriaSessao` sobre `LousaFixtura` (`PF_VALKEY_FIXTURE`)."""

    def __init__(self, caminho: str | Path) -> None:
        self.caminho = Path(caminho)
        super().__init__(LousaFixtura(self.caminho))


def memoria_do_ambiente() -> MemoriaSessao:
    """Devolve `Fixtura` quando `PF_VALKEY_FIXTURE` está definido, ou `Valkey`."""
    fixtura = (os.environ.get("PF_VALKEY_FIXTURE") or "").strip()
    return Fixtura(fixtura) if fixtura else Valkey()
