"""Leva uma fala ao meta-motor e traz o laudo dela (contrato: api:meta-motor)."""
from __future__ import annotations

import http.client
import json
import socket

import raizes

SOQUETE = "var/run/meta-motor/meta-motor.sock"
# O serviço desiste da leitura aos 3 s; o resto é folga para a resposta chegar.
PRAZO_S = 5.0
_STATUS_DE_ENTRADA_ERRADA = (
    http.client.BAD_REQUEST,
    http.client.REQUEST_ENTITY_TOO_LARGE,
    http.client.UNPROCESSABLE_ENTITY,
)


class FalaRecusada(Exception):
    """A API não aceitou a entrada; `erros` traz o ponteiro de cada campo errado e o que há com ele."""

    def __init__(self, detalhe: str, erros: list[tuple[str, str]]) -> None:
        super().__init__(detalhe)
        self.erros = erros


class SemLaudo(Exception):
    """O serviço não atendeu, falhou ou passou do prazo; o texto diz qual dos três."""


class _ConexaoPorSoquete(http.client.HTTPConnection):
    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(raizes.instancia() / SOQUETE))


def pedir_laudo(entrada: bytes) -> bytes:
    """Devolve o laudo em JSON, byte a byte como a API o deu; levanta `FalaRecusada` ou `SemLaudo`."""
    conexao = _ConexaoPorSoquete("localhost", timeout=PRAZO_S)
    try:
        conexao.request("POST", "/falas/consulta", entrada, {"Content-Type": "application/json"})
        resposta = conexao.getresponse()
        corpo = resposta.read()
        if resposta.status == http.client.OK:
            return corpo
        problema = json.loads(corpo)
        detalhe = str(problema["detail"])
        erros = [(str(erro["pointer"]), str(erro["detail"])) for erro in problema.get("errors") or ()]
    except TimeoutError as erro:
        raise SemLaudo(f"o serviço não respondeu em {PRAZO_S:.0f} s") from erro
    except OSError as erro:
        raise SemLaudo(f"o serviço não atende no soquete: {erro.strerror or erro}") from erro
    except (http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError) as erro:
        raise SemLaudo("o serviço respondeu fora do contrato") from erro
    finally:
        conexao.close()
    if resposta.status in _STATUS_DE_ENTRADA_ERRADA:
        raise FalaRecusada(detalhe, erros)
    raise SemLaudo(detalhe)
