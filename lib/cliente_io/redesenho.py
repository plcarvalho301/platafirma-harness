"""Cliente do serviço que redesenha a imagem de um diagrama do draw.io (contrato: api:redesenho-da-imagem)."""
from __future__ import annotations

import http.client
import json
import os
import socket
from dataclasses import dataclass

SOQUETE_PADRAO = "/srv/platafirma/casa/var/redesenho-da-imagem/redesenho.sock"
# Fila incluída. Passa dos 25 s do serviço, para a recusa dele chegar aqui, e deixa ao escritor, que
# se limita ao que resta, ao menos 4,5 s dos 45 s que a porta espera.
PRAZO_S = 28.0
_PRIMEIRO_STATUS_DE_FALHA_DO_SERVICO = 500


class DesenhoRecusado(Exception):
    """O serviço leu o desenho e não o aceitou; o texto é o motivo que ele deu."""


class RedesenhoSemResposta(Exception):
    """O serviço não atendeu, falhou ou passou do prazo; o texto diz qual dos três."""


@dataclass(frozen=True, slots=True)
class ImagemRedesenhada:
    """Imagem SVG com o diagrama dentro, e os identificadores das setas com ponta sem caixa."""

    svg: bytes
    setas_soltas: tuple[str, ...]


class _ConexaoPorSoquete(http.client.HTTPConnection):
    def __init__(self, caminho: str, prazo_s: float) -> None:
        super().__init__("localhost", timeout=prazo_s)
        self._caminho = caminho

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._caminho)


def pedir_imagem(mxfile: bytes) -> ImagemRedesenhada:
    """Devolve a imagem do `<mxfile>`; levanta `DesenhoRecusado` ou `RedesenhoSemResposta`."""
    caminho = (os.environ.get("PF_REDESENHO_SOCKET") or "").strip() or SOQUETE_PADRAO
    conexao = _ConexaoPorSoquete(caminho, PRAZO_S)
    try:
        conexao.request("POST", "/imagem", mxfile, {"Content-Type": "application/xml"})
        resposta = conexao.getresponse()
        dados = json.loads(resposta.read())
        if resposta.status == http.client.OK:
            return ImagemRedesenhada(dados["imagem"].encode(), tuple(dados["setas_soltas"]))
        motivo = str(dados.get("detail") or dados.get("codigo") or f"status {resposta.status}")
    except TimeoutError as erro:
        raise RedesenhoSemResposta(f"não respondeu em {PRAZO_S:.0f} s") from erro
    except OSError as erro:
        raise RedesenhoSemResposta(f"não atende no soquete: {erro.strerror or erro}") from erro
    except (http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError) as erro:
        raise RedesenhoSemResposta("respondeu fora do contrato") from erro
    finally:
        conexao.close()
    if resposta.status >= _PRIMEIRO_STATUS_DE_FALHA_DO_SERVICO:
        raise RedesenhoSemResposta(motivo)
    raise DesenhoRecusado(motivo)
