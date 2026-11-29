"""Isolamento da suíte: teste não lê nem escreve estado real (lib/teste_isolado.py).

E guarda de SIGPIPE (#3274): `bin/_acervo/registrar` e irmãos faziam
`signal(SIGPIPE, SIG_DFL)` ao serem importados (agora só na execução direta, test_guarda_sigpipe.py), e o fixture `acervo` dos testes de automação restaura
esse valor ao terminar. Com SIG_DFL, uma thread de servidor falso que ainda escreve num
socket fechado pelo cliente mata o pytest inteiro (exit 141) em vez de dar BrokenPipeError;
sob carga, no pre-push, isso virou "suite nao medida" e o push passou. A suíte roda com
SIGPIPE ignorado, antes e depois de cada teste; quem precisa de SIG_DFL o põe dentro do
próprio teste e o devolve.
"""
from __future__ import annotations

import os
import signal
import socketserver
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
import teste_isolado  # noqa: E402

# A política do escritor mora em platafirma-leitor-escritor desde a #4515; a suíte isolada não
# enxerga a release servida, e o cliente dos verbos lê a cópia da fixture. Liga-se depois do
# isolamento, que limpa o ambiente.
_POLITICA_FIXTURE = Path(__file__).resolve().parents[2] / "testes" / "fixtures" / "escrita.yaml"

_RAIZ = None
_ORIG_SERVE_FOREVER = socketserver.BaseServer.serve_forever


def _serve_forever_rapido(self, poll_interval=0.01):
    # O padrão da stdlib (0.5 s) faz cada server.shutdown() em teste esperar até 0.5 s.
    return _ORIG_SERVE_FOREVER(self, poll_interval=poll_interval)


def pytest_configure(config):
    global _RAIZ
    socketserver.BaseServer.serve_forever = _serve_forever_rapido
    _RAIZ = teste_isolado.isolar(config)
    os.environ.setdefault("PF_ESCRITA_CONFIG", str(_POLITICA_FIXTURE))


def pytest_unconfigure(config):
    teste_isolado.desfazer(_RAIZ)


@pytest.fixture(autouse=True)
def _sigpipe_ignorado():
    signal.signal(signal.SIGPIPE, signal.SIG_IGN)
    yield
    signal.signal(signal.SIGPIPE, signal.SIG_IGN)
