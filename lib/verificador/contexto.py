"""contexto — gravador de vereditos no contexto efêmero (Valkey) por sujeito (card #4501).

Usado pelo serviço de lint, pelo executor de testes e pela suíte de testes para publicar
cada veredito assim que ele fecha, sob a chave `veredito:<chave do julgamento>` no
contexto efêmero de quem chamou, com expiração declarada.

O serviço que julga apenas escreve aqui e nunca lê; o reuso entre execuções pertence
exclusivamente à esteira.
"""
from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from .tipos import Apontamento, MarcaCatraca

# Expiração do passe no contexto efêmero (4 horas): cobre a execução inteira da esteira,
# incluindo a promoção da release, sem virar memória permanente.
EXPIRACAO_CONTEXTO_S: int = 14400

CONTEXTO_GRAVADO = "gravado"
CONTEXTO_NAO_GRAVADO = "nao-gravado"

_PREFIXO_VEREDITO = "veredito:"
_TIMEOUT_VALKEY_S = 0.5
_TIMEOUT_CONEXAO_VALKEY_S = 0.1


class ErroContextoVeredito(Exception):
    """Falha ao gravar o veredito no contexto efêmero (Valkey indisponível ou erro de escrita)."""


class GravadorContexto(Protocol):
    """Interface injetável de gravação de veredito no contexto efêmero por sujeito."""

    def gravar(
        self,
        chave: str,
        valor: Mapping[str, Any],
        *,
        sujeito: str,
        expiracao_s: int = EXPIRACAO_CONTEXTO_S,
    ) -> None: ...


class ClienteValkeyEscrita(Protocol):
    """Subconjunto mínimo de escrita no Valkey/Redis."""

    def set(self, name: str, value: str, *, ex: int | None = None) -> Any: ...


def sujeito_atual(env: Mapping[str, str] | None = None) -> str:
    """Resolve o sujeito em curso a partir de PLATAFIRMA_SUJEITO ou PF_SUJEITO."""
    fonte = os.environ if env is None else env
    for var in ("PLATAFIRMA_SUJEITO", "PF_SUJEITO"):
        val = (fonte.get(var) or "").strip()
        if val:
            return val
    return ""


def sessao_atual() -> str:
    """Resolve o identificador da sessão em curso a partir do ambiente."""
    for var in ("PLATAFIRMA_SESSAO_ID", "PF_SESSAO_ID", "PF_SESSAO"):
        val = os.environ.get(var, "").strip()
        if val:
            return val
    return ""


def montar_chave_julgamento(
    alvo: tuple[str, str],
    servico: tuple[str, str],
    reguas: Sequence[str],
    ambiente: str,
) -> str:
    """Monta a chave inteira do julgamento: alvo@v | serviço@v | réguas@v | host/stack."""
    alvo_chave, versao_alvo = alvo
    serv_chave, versao_servico = servico
    alvo_ref = f"{alvo_chave}@{versao_alvo}" if versao_alvo else alvo_chave
    servico_ref = f"{serv_chave}@{versao_servico}" if versao_servico else serv_chave
    reguas_ref = "+".join(reguas)
    return f"{alvo_ref}|{servico_ref}|{reguas_ref}|{ambiente}"


def chave_contexto_veredito(chave_julgamento: str) -> str:
    """Devolve a chave lógica de veredito no contexto efêmero (`veredito:<chave>`)."""
    if chave_julgamento.startswith(_PREFIXO_VEREDITO):
        return chave_julgamento
    return f"{_PREFIXO_VEREDITO}{chave_julgamento}"


def montar_registro_veredito(  # noqa: PLR0913 -- payload contratual de todos os campos do veredito
    *,
    chave: str,
    alvo: str,
    resultado: str,
    constatacao: str,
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
    """Constrói o valor serializável gravado no contexto efêmero para um veredito."""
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


def _conectar_valkey(host: str, porta: int, timeout_s: float) -> Any:
    try:
        import redis
    except ImportError as exc:
        raise ErroContextoVeredito(f"cliente redis/valkey ausente: {exc}") from exc
    return redis.Redis(
        host=host,
        port=porta,
        decode_responses=True,
        socket_timeout=timeout_s,
        socket_connect_timeout=min(_TIMEOUT_CONEXAO_VALKEY_S, timeout_s),
    )


class GravadorValkey:
    """Grava vereditos no Valkey sob o sujeito chamador com expiração declarada."""

    def __init__(
        self,
        *,
        cliente: ClienteValkeyEscrita | None = None,
        host: str | None = None,
        porta: int | None = None,
        timeout_s: float = _TIMEOUT_VALKEY_S,
    ) -> None:
        self._cliente = cliente
        self._host = host or os.environ.get("FILA_REDIS_HOST", "127.0.0.1")
        self._porta = int(porta or os.environ.get("FILA_REDIS_PORT", "6379"))
        self._timeout_s = float(timeout_s)

    def _obter_cliente(self) -> Any:
        if self._cliente is not None:
            return self._cliente
        return _conectar_valkey(self._host, self._porta, self._timeout_s)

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
        chave_norm = self.chave_armazenada(chave, sujeito)
        payload = json.dumps(dict(valor), ensure_ascii=False, sort_keys=True)
        try:
            cli = self._obter_cliente()
            cli.set(chave_norm, payload, ex=int(expiracao_s))
        except ErroContextoVeredito:
            raise
        except Exception as exc:
            raise ErroContextoVeredito(f"falha ao gravar '{chave_norm}' no Valkey: {exc}") from exc
