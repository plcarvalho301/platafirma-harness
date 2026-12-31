"""Tradução das conversas do Codex e do OpenClaw, de que só interessa a fala do dono.

O uso dos dois acabou antes de a telemetria existir, e a chave do envio é a conversa com a posição da linha.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from conversas.comum import SOBRE_POSTO, Fala, Linha, Sinal, Traducao, separar_linhas
from telemetria_porta import Falha

# O nome do arquivo diz o formato; o valor traz o programa e o cliente como o balde das falas o chama.
FORMATOS = {"codex.jsonl": ("codex", "codex"), "openclaw.jsonl": ("openclaw", "outro")}
# O Codex comprime a conversa antiga, que só se abre com o arquivo inteiro.
COMPRIMIDO = ".zst"
_PRAZO_PARA_ABRIR_S = 60
# O Codex manda como do usuário o ambiente, as instruções do repositório e o pedido automático de revisão.
_NAO_E_FALA = ("<", "# AGENTS.md", "The following is the Codex agent history")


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


def abrir(comprimido: Path) -> bytes | None:
    """O texto da conversa comprimida, com a última linha fechada; None no arquivo danificado."""
    try:
        res = subprocess.run(
            ["zstd", "-dcq", "--", str(comprimido)], capture_output=True, timeout=_PRAZO_PARA_ABRIR_S, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        # Sem o programa não se sabe do arquivo, e ele não pode contar como perdido.
        raise Falha(3, f"o zstd não respondeu ({type(exc).__name__})") from None
    if res.returncode != 0:
        return None
    return res.stdout if res.stdout.endswith(b"\n") else res.stdout + b"\n"


def traduzir(dados: bytes, inicio: int, *, conversa: str, nome: str, lugar: str, release: str) -> Traducao:
    """Um envio por fala; as outras linhas contam como sem interesse."""
    programa, cliente = FORMATOS[nome.removesuffix(COMPRIMIDO)]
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
