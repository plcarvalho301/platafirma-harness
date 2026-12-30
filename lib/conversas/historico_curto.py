"""Tradução do que o Claude Code deixou fora das conversas: o histórico curto e os outros arquivos.

O histórico curto guarda o que o dono digitou, a hora e a conversa, sem o número do envio. A linha cuja
conversa já tem o mesmo envio conta como repetida, o comando com barra não interessa, e o resto é fala que
só existe ali. O inventário traz uma linha por arquivo que não é conversa, só para a conta.
"""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from conversas.comum import SOBRE_POSTO, Fala, Linha, Sinal, Traducao, separar_linhas

PROGRAMA = "fonte-antiga"
_HISTORICO = "history.jsonl"
_CLIENTE = "claude-code"
_INSTRUMENTO = "instrumento:claude-code-envio"
_FOLGA = timedelta(minutes=2)
# Tão perto assim, é o mesmo envio mesmo que o programa tenha reescrito o texto.
_MESMO_INSTANTE = timedelta(seconds=2)
_RE_COMANDO = re.compile(r"/[a-z][\w:-]*(?:\s|$)")
_RE_ESPACO = re.compile(r"\s+")
_SO_NO_HISTORICO = "a fala só está no histórico curto do programa, que não traz o turno nem a sessão da casa"
_EM_DUVIDA = _SO_NO_HISTORICO + "; há envio próximo na mesma conversa, com texto diferente"


@dataclass(frozen=True, slots=True)
class Envio:
    """Um envio que a telemetria já tem, com a chave da fala no balde."""

    conversa: str
    ts: datetime
    origem: str
    chave_da_fala: str | None


BuscarEnvios = Callable[[list[str]], list[Envio]]
LerFala = Callable[[str], str | None]


@dataclass(frozen=True, slots=True)
class _Digitado:
    n: int
    ts: datetime
    conversa: str
    texto: str
    colagens: tuple[str, ...]


def _digitado(n: int, linha: Linha) -> _Digitado | None:
    obj = linha.obj or {}
    texto, ms, conversa = obj.get("display"), obj.get("timestamp"), obj.get("sessionId")
    if not isinstance(texto, str) or not isinstance(ms, int) or not isinstance(conversa, str):
        return None
    if not texto.strip() or _RE_COMANDO.match(texto):
        return None
    colados = obj.get("pastedContents")
    itens = colados.values() if isinstance(colados, dict) else ()
    colagens = tuple(
        c["content"] for c in itens if isinstance(c, dict) and isinstance(c.get("content"), str) and c["content"].strip()
    )
    ts = datetime.fromtimestamp(ms // 1000, UTC).replace(microsecond=ms % 1000 * 1000)
    return _Digitado(n, ts, conversa, texto.strip(), colagens)


def _igualar(texto: str) -> str:
    return _RE_ESPACO.sub(" ", texto).strip()


def _mesmo_envio(digitado: _Digitado, perto: list[Envio], ler_fala: LerFala) -> Envio | None:
    """O envio da conversa que é esta linha, o mais próximo entre os de texto igual."""
    por_hora = sorted(perto, key=lambda e: abs(e.ts - digitado.ts))
    texto = _igualar(digitado.texto)
    for envio in por_hora:
        fala = ler_fala(envio.chave_da_fala) if envio.chave_da_fala else None
        if fala is not None and _igualar(fala) == texto:
            return envio
    if por_hora and abs(por_hora[0].ts - digitado.ts) <= _MESMO_INSTANTE:
        return por_hora[0]
    return None


def _sinal(digitado: _Digitado, envio: Envio | None, motivo: str, lugar: str, release: str) -> Sinal:
    instante = digitado.ts.isoformat(timespec="milliseconds")
    fala = Fala(
        cliente=_CLIENTE, conversa=digitado.conversa, envio=instante, texto=digitado.texto,
        colagens=digitado.colagens, lugar=lugar, motivo_da_falta=motivo,
    )
    return Sinal(
        instrumento=_INSTRUMENTO, tipo="envio", ts=envio.ts if envio else digitado.ts,
        origem=envio.origem if envio else f"{digitado.conversa}:{instante}", sobre=SOBRE_POSTO,
        payload={"release": release}, conversa=digitado.conversa, linhas=(digitado.n,), fala=fala,
    )


def traduzir(
    dados: bytes, inicio: int, buscar_envios: BuscarEnvios, ler_fala: LerFala, *, nome: str, lugar: str, release: str
) -> Traducao:
    """Traduz a parte inteira: nenhuma linha depende da seguinte."""
    linhas = separar_linhas(dados, inicio, "timestamp")
    if nome != _HISTORICO:
        return Traducao(linhas, len(linhas))
    digitados = [d for n, linha in enumerate(linhas) if (d := _digitado(n, linha))]
    por_conversa: dict[str, list[Envio]] = defaultdict(list)
    for envio in buscar_envios(sorted({d.conversa for d in digitados})):
        por_conversa[envio.conversa].append(envio)
    sinais: list[Sinal] = []
    for digitado in digitados:
        perto = [e for e in por_conversa[digitado.conversa] if abs(e.ts - digitado.ts) <= _FOLGA]
        sinais.append(
            _sinal(
                digitado, _mesmo_envio(digitado, perto, ler_fala), _EM_DUVIDA if perto else _SO_NO_HISTORICO,
                f"{lugar}@{linhas[digitado.n].inicio}", release,
            )
        )
    return Traducao(linhas, len(linhas), sinais)
