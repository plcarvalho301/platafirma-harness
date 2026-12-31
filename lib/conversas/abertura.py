"""Gravação da fala que abriu a sessão no claude.ai, chamada pela porta logo depois de abrir a sessão.

Lê da entrada padrão um JSON com `sessao_id`, `pergunta`, `dita_em` (ISO-8601 com fuso) e, quando há,
`cadeira`. Roda em processo à parte da abertura, que não espera por ele. O registro de erro leva só o
motivo, nunca o texto da fala.

    python -m conversas.abertura < pedido.json
"""
from __future__ import annotations

import json
import sys
import uuid
from datetime import datetime

from telemetria_porta import Falha

from conversas.falas import BaldeDeFalas

_ONDE = "abertura-no-balde"


def _ler_pedido(bruto: str) -> tuple[str, str, datetime, str | None]:
    pedido = json.loads(bruto)
    if not isinstance(pedido, dict):
        raise TypeError("pedido não é objeto")
    sessao = str(uuid.UUID(str(pedido.get("sessao_id") or "").strip()))
    texto = str(pedido.get("pergunta") or "").strip()
    dita_em = datetime.fromisoformat(str(pedido.get("dita_em") or ""))
    if not sessao or not texto or dita_em.tzinfo is None:
        raise ValueError("pedido sem sessão, sem fala ou sem fuso no instante")
    cadeira = str(pedido.get("cadeira") or "").strip() or None
    return sessao, texto, dita_em, cadeira


def main() -> int:
    """Admite a fala e sai com 0; pedido malformado sai com 2 e balde fora com o código da falha."""
    try:
        sessao, texto, dita_em, cadeira = _ler_pedido(sys.stdin.read())
    except (ValueError, TypeError) as exc:
        sys.stderr.write(f"{_ONDE}: pedido inválido ({type(exc).__name__})\n")
        return 2
    try:
        chave = BaldeDeFalas().guardar_abertura(sessao, texto, dita_em, cadeira)
    except Falha as falha:
        sys.stderr.write(f"{_ONDE}: sessão {sessao} sem fala no balde ({falha})\n")
        return falha.codigo
    if not chave:
        sys.stderr.write(f"{_ONDE}: balde recusou a fala da sessão {sessao}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
