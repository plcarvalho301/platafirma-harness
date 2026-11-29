"""quadro.py — enquadramento AF_UNIX de 4 bytes big-endian com versão de protocolo (stdlib pura)."""
from __future__ import annotations

import json
import socket
import struct
from collections.abc import Mapping
from typing import Any

VERSAO_PROTOCOLO = 1
_CABECA_QUADRO = struct.Struct(">I")
_BLOCO_SOCKET = 65_536
MAX_QUADRO_PEDIDO = 2 * 1024 * 1024
MAX_QUADRO_RESPOSTA = 32 * 1024 * 1024


def ler_exato(sock: socket.socket, tamanho: int) -> bytes:
    """Lê exatamente `tamanho` bytes do soquete ou levanta EOFError."""
    buf = bytearray()
    while len(buf) < tamanho:
        bloco = sock.recv(min(tamanho - len(buf), _BLOCO_SOCKET))
        if not bloco:
            raise EOFError("conexão encerrada antes do fim do quadro")
        buf.extend(bloco)
    return bytes(buf)


def enviar_quadro_json(
    sock: socket.socket,
    dados: Mapping[str, Any],
    *,
    max_bytes: int = MAX_QUADRO_RESPOSTA,
    incluir_versao: bool = True,
) -> None:
    """Serializa e envia quadro JSON precedido por 4 bytes big-endian (`versao=1`)."""
    payload = dict(dados)
    if incluir_versao and "versao" not in payload:
        payload["versao"] = VERSAO_PROTOCOLO
    corpo = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(corpo) > max_bytes:
        raise ValueError(f"quadro excede o teto de enquadramento ({len(corpo)} > {max_bytes})")
    sock.sendall(_CABECA_QUADRO.pack(len(corpo)) + corpo)


def receber_quadro_json(
    sock: socket.socket,
    *,
    max_bytes: int = MAX_QUADRO_RESPOSTA,
) -> dict[str, Any]:
    """Recebe um quadro JSON com prefixo de 4 bytes big-endian."""
    cabeca = ler_exato(sock, _CABECA_QUADRO.size)
    (tamanho,) = _CABECA_QUADRO.unpack(cabeca)
    if tamanho <= 0 or tamanho > max_bytes:
        raise ValueError(f"tamanho de quadro fora do teto: {tamanho} (max {max_bytes})")
    corpo = ler_exato(sock, tamanho)
    obj = json.loads(corpo.decode("utf-8", errors="strict"))
    if not isinstance(obj, dict):
        raise TypeError("quadro JSON deve ser um objeto")
    return obj
