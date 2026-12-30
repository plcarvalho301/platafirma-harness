"""Pede um laudo a um motor que atende HTTP por soquete de arquivo da instância."""
from __future__ import annotations

import http.client
import json
import socket

import raizes

_STATUS_DE_ENTRADA_ERRADA = (
    http.client.BAD_REQUEST,
    http.client.REQUEST_ENTITY_TOO_LARGE,
    http.client.UNPROCESSABLE_ENTITY,
)


class PedidoRecusado(Exception):
    """A API não aceitou a entrada; `erros` traz o ponteiro de cada campo errado e o que há com ele."""

    def __init__(self, detalhe: str, erros: list[tuple[str, str]]) -> None:
        super().__init__(detalhe)
        self.erros = erros


class SemLaudo(Exception):
    """O serviço não atendeu, falhou ou passou do prazo; o texto diz qual dos três."""


class AlvoInexistente(SemLaudo):
    """O serviço atendeu e não tem o que o pedido nomeia."""


class _ConexaoPorSoquete(http.client.HTTPConnection):
    def __init__(self, soquete: str, prazo_s: float) -> None:
        super().__init__("localhost", timeout=prazo_s)
        self._soquete = soquete

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(raizes.instancia() / self._soquete))


def pedir_laudo(soquete: str, rota: str, entrada: bytes, *, prazo_s: float) -> bytes:
    """Devolve o laudo em JSON, byte a byte como a API o deu; `soquete` é relativo à instância.

    Levanta `PedidoRecusado`, `AlvoInexistente` ou `SemLaudo`.
    """
    conexao = _ConexaoPorSoquete(soquete, prazo_s)
    try:
        conexao.request("POST", rota, entrada, {"Content-Type": "application/json"})
        resposta = conexao.getresponse()
        corpo = resposta.read()
        if resposta.status == http.client.OK:
            return corpo
        problema = json.loads(corpo)
        detalhe = str(problema["detail"])
        erros = [(str(erro["pointer"]), str(erro["detail"])) for erro in problema.get("errors") or ()]
    except TimeoutError as erro:
        raise SemLaudo(f"o serviço não respondeu em {prazo_s:.0f} s") from erro
    except OSError as erro:
        raise SemLaudo(f"o serviço não atende no soquete: {erro.strerror or erro}") from erro
    except (http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError) as erro:
        raise SemLaudo("o serviço respondeu fora do contrato") from erro
    finally:
        conexao.close()
    if resposta.status in _STATUS_DE_ENTRADA_ERRADA:
        raise PedidoRecusado(detalhe, erros)
    if resposta.status == http.client.NOT_FOUND:
        raise AlvoInexistente(detalhe)
    raise SemLaudo(detalhe)
