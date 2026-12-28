"""contexto — módulo de compatibilidade sem gravação no Valkey (desativado no card #4941).

Por decisão do dono (parecer insumo #190 v3 e ato:verificar), o verificador é sem estado
e nunca grava vereditos ou estado transitório no Valkey da sessão (`mensageria-msg-mem`).
Mantém apenas utilitários de leitura de ambiente, montagem canônica de chave e um
gravador inerte para compatibilidade temporária de importadores durante a migração.
"""
from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from .tipos import Apontamento, MarcaCatraca

EXPIRACAO_CONTEXTO_S: int = 14400

CONTEXTO_GRAVADO = "gravado"
CONTEXTO_NAO_GRAVADO = "nao-gravado"

_PREFIXO_VEREDITO = "veredito:"


class ErroContextoVeredito(Exception):
    """Mantido por compatibilidade de importação; o verificador não grava mais no Valkey."""


class GravadorContexto(Protocol):
    """Interface legada mantida apenas para compatibilidade de assinatura."""

    def gravar(
        self,
        chave: str,
        valor: Mapping[str, Any],
        *,
        sujeito: str,
        expiracao_s: int = EXPIRACAO_CONTEXTO_S,
    ) -> None: ...


class ClienteValkeyEscrita(Protocol):
    """Subconjunto legado mantido apenas para compatibilidade de assinatura."""

    def set(self, name: str, value: str, *, ex: int | None = None) -> Any: ...


def sujeito_atual(env: Mapping[str, str] | None = None) -> str:
    """Resolve o sujeito em curso a partir de PLATAFIRMA_SUJEITO ou PF_SUJEITO."""
    fonte = os.environ if env is None else env
    for var in ("PLATAFIRMA_SUJEITO", "PF_SUJEITO", "PF_CADEIRA"):
        val = (fonte.get(var) or "").strip()
        if val:
            return val
    return ""


def sessao_atual(env: Mapping[str, str] | None = None) -> str:
    """Resolve o identificador opcional de correlação da sessão a partir do ambiente."""
    fonte = os.environ if env is None else env
    for var in ("PLATAFIRMA_SESSAO_ID", "PF_SESSAO_ID", "PF_SESSAO"):
        val = (fonte.get(var) or "").strip()
        if val:
            return val
    return ""


def montar_chave_julgamento(
    alvo: tuple[str, str],
    servico: tuple[str, str],
    reguas: Sequence[str],
    ambiente: str,
) -> str:
    """Monta a chave canônica do julgamento: alvo@retrato | serviço@rev | quesito@v | host/stack."""
    alvo_chave, versao_alvo = alvo
    serv_chave, versao_servico = servico
    alvo_ref = f"{alvo_chave}@{versao_alvo}" if versao_alvo else alvo_chave
    servico_ref = f"{serv_chave}@{versao_servico}" if versao_servico else serv_chave
    reguas_ref = "+".join(reguas)
    return f"{alvo_ref}|{servico_ref}|{reguas_ref}|{ambiente}"


def chave_contexto_veredito(chave_julgamento: str) -> str:
    """Devolve a chave lógica de veredito (`veredito:<chave>`)."""
    if chave_julgamento.startswith(_PREFIXO_VEREDITO):
        return chave_julgamento
    return f"{_PREFIXO_VEREDITO}{chave_julgamento}"


def montar_registro_veredito(  # noqa: PLR0913 -- payload contratual de compatibilidade
    *,
    chave: str,
    alvo: str,
    resultado: str,
    constatacao: str | None,
    modo: str,
    apontamentos: Sequence[Apontamento],
    nao_julgados: Sequence[str],
    marca_catraca: MarcaCatraca | None = None,
    sessao: str = "",
    sujeito: str = "",
    metodo: str = "deterministico",
    reutilizavel: bool | None = None,
    motivo_sem_reuso: str = "",
) -> dict[str, Any]:
    """Constrói o registro serializável do veredito em memória."""
    registro: dict[str, Any] = {
        "chave": chave,
        "alvo": alvo,
        "resultado": resultado,
        "constatacao": constatacao,
        "modo": modo,
        "metodo": metodo,
        "apontamentos": [a.como_dict() for a in apontamentos],
        "nao_julgados": list(nao_julgados),
        "sessao": sessao,
        "sujeito": sujeito,
    }
    if marca_catraca is not None:
        registro["marca_catraca"] = marca_catraca.como_dict()
    if reutilizavel is not None:
        registro["reutilizavel"] = reutilizavel
    if motivo_sem_reuso:
        registro["motivo_sem_reuso"] = motivo_sem_reuso
    return registro


class GravadorValkey:
    """Gravador desativado: o verificador não escreve mais no Valkey (card #4941)."""

    def __init__(
        self,
        *,
        cliente: ClienteValkeyEscrita | None = None,
        host: str | None = None,
        porta: int | None = None,
        timeout_s: float = 0.5,
    ) -> None:
        del cliente, host, porta, timeout_s

    @staticmethod
    def chave_armazenada(chave: str, sujeito: str) -> str:
        chave_norm = chave_contexto_veredito(chave)
        return f"{sujeito}:{chave_norm}" if sujeito else chave_norm

    def gravar(
        self,
        chave: str,
        valor: Mapping[str, Any],
        *,
        sujeito: str,
        expiracao_s: int = EXPIRACAO_CONTEXTO_S,
    ) -> None:
        """No-op intencional: gravação de vereditos no Valkey removida em #4941."""
        del chave, valor, sujeito, expiracao_s
