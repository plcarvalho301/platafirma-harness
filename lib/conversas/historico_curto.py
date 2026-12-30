"""Tradução do que um programa deixou fora das conversas: o histórico curto e os outros arquivos.

O histórico curto guarda o que o dono digitou, a hora e a conversa, sem o número do envio. A linha cuja
conversa já tem o mesmo envio conta como repetida, o comando com barra não interessa, e o resto é fala que
só existe ali. O inventário traz uma linha por arquivo que não é conversa, só para a conta.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from conversas.comum import SOBRE_POSTO, Fala, Linha, Sinal, Traducao, separar_linhas

PROGRAMA = "fonte-antiga"
_HISTORICO = "history.jsonl"
_SEM_CONVERSA = "sem-conversa"
_FOLGA = timedelta(minutes=2)
# Tão perto assim, é o mesmo envio mesmo que o programa tenha reescrito o texto.
_MESMO_INSTANTE = timedelta(seconds=2)
_RE_COMANDO = re.compile(r"/[a-z][\w:-]*(?:\s|$)")
_RE_ESPACO = re.compile(r"\s+")
_SO_NO_HISTORICO = "a fala só está no histórico curto do programa, que não traz o turno nem a sessão da casa"
_EM_DUVIDA = _SO_NO_HISTORICO + "; há envio próximo na mesma conversa, com texto diferente"


@dataclass(frozen=True, slots=True)
class _Formato:
    """Os nomes que o programa dá aos campos do histórico, e quantos do instante dele cabem num segundo."""

    cliente: str
    texto: str
    instante: str
    conversa: str
    por_segundo: int

    @property
    def instrumento(self) -> str:
        return f"instrumento:{self.cliente}-envio"


# A pasta do histórico leva o nome do programa seguido da conta: `codex-megafone`.
_FORMATOS = (
    _Formato("claude-code", "display", "timestamp", "sessionId", 1000),
    _Formato("antigravity", "display", "timestamp", "conversationId", 1000),
    _Formato("codex", "text", "ts", "session_id", 1),
)


@dataclass(frozen=True, slots=True)
class Envio:
    """Um envio que a telemetria já tem, com a chave da fala no balde."""

    conversa: str
    ts: datetime
    origem: str
    chave_da_fala: str | None


BuscarEnvios = Callable[[str, datetime, datetime], list[Envio]]
LerFala = Callable[[str], str | None]


@dataclass(frozen=True, slots=True)
class _Digitado:
    n: int
    ts: datetime
    # Vazia quando o programa não a escreveu; a linha então se compara com os envios de qualquer conversa.
    conversa: str | None
    texto: str
    colagens: tuple[str, ...]


def _digitado(n: int, linha: Linha, formato: _Formato) -> _Digitado | None:
    obj = linha.obj or {}
    texto, instante, conversa = obj.get(formato.texto), obj.get(formato.instante), obj.get(formato.conversa)
    if not isinstance(texto, str) or not isinstance(instante, int):
        return None
    if not texto.strip() or _RE_COMANDO.match(texto):
        return None
    colados = obj.get("pastedContents")
    itens = colados.values() if isinstance(colados, dict) else ()
    colagens = tuple(
        c["content"] for c in itens if isinstance(c, dict) and isinstance(c.get("content"), str) and c["content"].strip()
    )
    ms = instante * 1000 // formato.por_segundo
    ts = datetime.fromtimestamp(ms // 1000, UTC).replace(microsecond=ms % 1000 * 1000)
    return _Digitado(n, ts, conversa if isinstance(conversa, str) else None, texto.strip(), colagens)


def _igualar(texto: str) -> str:
    return _RE_ESPACO.sub(" ", texto).strip()


def _mesmo_envio(digitado: _Digitado, perto: list[Envio], ler_fala: LerFala) -> Envio | None:
    """O envio que é esta linha, o mais próximo entre os de texto igual."""
    por_hora = sorted(perto, key=lambda e: abs(e.ts - digitado.ts))
    texto = _igualar(digitado.texto)
    for envio in por_hora:
        fala = ler_fala(envio.chave_da_fala) if envio.chave_da_fala else None
        if fala is not None and _igualar(fala) == texto:
            return envio
    # Sem a conversa, a hora sozinha não basta: o dono usa duas ao mesmo tempo.
    if digitado.conversa and por_hora and abs(por_hora[0].ts - digitado.ts) <= _MESMO_INSTANTE:
        return por_hora[0]
    return None


def _sinal(
    digitado: _Digitado, envio: Envio | None, motivo: str, lugar: str, release: str, formato: _Formato
) -> Sinal:
    instante = digitado.ts.isoformat(timespec="milliseconds")
    conversa = envio.conversa if envio else digitado.conversa or _SEM_CONVERSA
    fala = Fala(
        cliente=formato.cliente, conversa=conversa, envio=instante, texto=digitado.texto,
        colagens=digitado.colagens, lugar=lugar, motivo_da_falta=motivo,
    )
    return Sinal(
        instrumento=formato.instrumento, tipo="envio", ts=envio.ts if envio else digitado.ts,
        origem=envio.origem if envio else f"{conversa}:{instante}", sobre=SOBRE_POSTO,
        payload={"release": release}, conversa=conversa, linhas=(digitado.n,), fala=fala,
    )


def traduzir(
    dados: bytes, inicio: int, buscar_envios: BuscarEnvios, ler_fala: LerFala, *, pasta: str, nome: str, lugar: str,
    release: str,
) -> Traducao:
    """Traduz a parte inteira: nenhuma linha depende da seguinte."""
    linhas = separar_linhas(dados, inicio, "timestamp")
    formato = next((f for f in _FORMATOS if pasta.startswith(f"{f.cliente}-")), None)
    if nome != _HISTORICO or formato is None:
        return Traducao(linhas, len(linhas))
    digitados = [d for n, linha in enumerate(linhas) if (d := _digitado(n, linha, formato))]
    if not digitados:
        return Traducao(linhas, len(linhas))
    horas = [d.ts for d in digitados]
    envios = buscar_envios(formato.instrumento, min(horas) - _FOLGA, max(horas) + _FOLGA)
    sinais: list[Sinal] = []
    for digitado in digitados:
        perto = [
            e for e in envios
            if digitado.conversa in (None, e.conversa) and abs(e.ts - digitado.ts) <= _FOLGA
        ]
        envio = _mesmo_envio(digitado, perto, ler_fala)
        motivo = _EM_DUVIDA if perto and digitado.conversa else _SO_NO_HISTORICO
        sinais.append(_sinal(digitado, envio, motivo, f"{lugar}@{linhas[digitado.n].inicio}", release, formato))
    return Traducao(linhas, len(linhas), sinais)
