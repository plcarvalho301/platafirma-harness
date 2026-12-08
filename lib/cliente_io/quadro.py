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


def _ler_em_buffer(sock: socket.socket, buf: bytearray) -> None:
    """Preenche `buf` inteiro a partir do soquete usando `recv_into`/`memoryview`."""
    total = len(buf)
    if total == 0:
        return
    mv = memoryview(buf)
    recv_into = getattr(sock, "recv_into", None)
    lido = 0
    if callable(recv_into):
        while lido < total:
            n = recv_into(mv[lido:])
            if n == 0:
                raise EOFError("conexão encerrada antes do fim do quadro")
            lido += n
        return
    while lido < total:
        bloco = sock.recv(min(total - lido, _BLOCO_SOCKET))
        if not bloco:
            raise EOFError("conexão encerrada antes do fim do quadro")
        fim = lido + len(bloco)
        mv[lido:fim] = bloco
        lido = fim


def ler_exato(sock: socket.socket, tamanho: int) -> bytes:
    """Lê exatamente `tamanho` bytes do soquete ou levanta EOFError."""
    if tamanho <= 0:
        return b""
    buf = bytearray(tamanho)
    _ler_em_buffer(sock, buf)
    return bytes(buf)


def _enviar_vetorial(sock: socket.socket, cabeca: bytes, corpo: bytes) -> None:
    """Envia cabeça e corpo sem concatenação via `sendmsg`, com loop de escrita parcial."""
    sendmsg = getattr(sock, "sendmsg", None)
    if not callable(sendmsg):
        sock.sendall(cabeca)
        if corpo:
            sock.sendall(corpo)
        return
    mv_cab = memoryview(cabeca)
    mv_cor = memoryview(corpo)
    tam_cab = len(mv_cab)
    total = tam_cab + len(mv_cor)
    enviado = 0
    while enviado < total:
        if enviado < tam_cab:
            buffers = [mv_cab[enviado:], mv_cor] if len(mv_cor) else [mv_cab[enviado:]]
        else:
            buffers = [mv_cor[enviado - tam_cab :]]
        n = sendmsg(buffers)
        if n <= 0:
            raise OSError("escrita zerada no soquete do quadro")
        enviado += n


def enviar_quadro_json(
    sock: socket.socket,
    dados: Mapping[str, Any],
    *,
    max_bytes: int = MAX_QUADRO_RESPOSTA,
    incluir_versao: bool = True,
) -> None:
    """Serializa e envia quadro JSON precedido por 4 bytes big-endian (`versao=1`)."""
    if isinstance(dados, dict) and (not incluir_versao or "versao" in dados):
        payload: dict[str, Any] = dados
    else:
        payload = dict(dados)
        if incluir_versao and "versao" not in payload:
            payload["versao"] = VERSAO_PROTOCOLO
    corpo = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(corpo) > max_bytes:
        raise ValueError(f"quadro excede o teto de enquadramento ({len(corpo)} > {max_bytes})")
    _enviar_vetorial(sock, _CABECA_QUADRO.pack(len(corpo)), corpo)


def receber_quadro_json(
    sock: socket.socket,
    *,
    max_bytes: int = MAX_QUADRO_RESPOSTA,
) -> dict[str, Any]:
    """Recebe um quadro JSON com prefixo de 4 bytes big-endian."""
    cabeca = bytearray(_CABECA_QUADRO.size)
    _ler_em_buffer(sock, cabeca)
    (tamanho,) = _CABECA_QUADRO.unpack(cabeca)
    if tamanho <= 0 or tamanho > max_bytes:
        raise ValueError(f"tamanho de quadro fora do teto: {tamanho} (max {max_bytes})")
    buf = bytearray(tamanho)
    _ler_em_buffer(sock, buf)
    obj = json.loads(buf)
    if not isinstance(obj, dict):
        raise TypeError("quadro JSON deve ser um objeto")
    return obj
