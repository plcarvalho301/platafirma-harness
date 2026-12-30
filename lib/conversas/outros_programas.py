"""Tradução das conversas do Codex e do OpenClaw, de que só interessa a fala do dono.

O uso dos dois acabou antes de a telemetria existir, e a chave do envio é a conversa com a posição da linha.
"""
from __future__ import annotations

from typing import Any

from conversas.comum import SOBRE_POSTO, Fala, Linha, Sinal, Traducao, separar_linhas

# O nome do arquivo diz o formato; o valor traz o programa e o cliente como o balde das falas o chama.
FORMATOS = {"codex.jsonl": ("codex", "codex"), "openclaw.jsonl": ("openclaw", "outro")}
# O Codex manda como do usuário o ambiente e as instruções do repositório.
_NAO_E_FALA = ("<", "# AGENTS.md")


def _texto(conteudo: Any) -> str:
    if isinstance(conteudo, str):
        return conteudo.strip()
    blocos = conteudo if isinstance(conteudo, list) else []
    return "\n".join(str(b["text"]) for b in blocos if isinstance(b, dict) and isinstance(b.get("text"), str)).strip()


def _fala_do_dono(linha: Linha) -> str | None:
    obj = linha.obj or {}
    # No Codex a mensagem é o conteúdo da linha, e no OpenClaw fica num campo próprio.
    mensagem = obj.get("message") if obj.get("type") == "message" else obj.get("payload")
    if obj.get("type") not in ("message", "response_item") or not isinstance(mensagem, dict):
        return None
    if mensagem.get("role") != "user":
        return None
    texto = _texto(mensagem.get("content"))
    return texto if texto and not texto.startswith(_NAO_E_FALA) else None


def traduzir(dados: bytes, inicio: int, *, conversa: str, nome: str, lugar: str, release: str) -> Traducao:
    """Um envio por fala; as outras linhas contam como sem interesse."""
    programa, cliente = FORMATOS[nome]
    linhas = separar_linhas(dados, inicio, "timestamp")
    sinais: list[Sinal] = []
    for n, linha in enumerate(linhas):
        texto = _fala_do_dono(linha)
        if texto is None or linha.ts is None:
            continue
        posicao = str(linha.inicio)
        fala = Fala(
            cliente=cliente, conversa=conversa, envio=posicao, texto=texto, colagens=(), lugar=f"{lugar}@{posicao}"
        )
        sinais.append(
            Sinal(
                instrumento=f"instrumento:{programa}-envio", tipo="envio", ts=linha.ts,
                origem=f"{conversa}:{posicao}", sobre=SOBRE_POSTO, payload={"release": release}, conversa=conversa,
                linhas=(n,), fala=fala,
            )
        )
    return Traducao(linhas, len(linhas), sinais)
