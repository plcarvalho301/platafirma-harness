# componente: componente:verbo-conferir
"""Regressões do DT #1525: conferência do ar lê o sha dos daemons leitor e escritor."""
from __future__ import annotations

import importlib.util
import json
import socket
import struct
import sys
import threading
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
CONFERIR_DIR = RAIZ / "bin" / "_release" / "conferir"


def _carregar_conferir():
    if str(CONFERIR_DIR) not in sys.path:
        sys.path.insert(0, str(CONFERIR_DIR))
    spec = importlib.util.spec_from_file_location("conferir_dt1525", CONFERIR_DIR / "conferir.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["conferir_dt1525"] = mod
    spec.loader.exec_module(mod)
    return mod


def _subir_daemon_falso(sock_path: Path, resposta: dict) -> tuple[socket.socket, threading.Thread]:
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(4)
    srv.settimeout(3.0)

    def _servir() -> None:
        try:
            conn, _ = srv.accept()
            with conn:
                cab = conn.recv(4)
                (tam,) = struct.unpack("!I", cab)
                _ = conn.recv(tam)
                corpo = json.dumps(resposta).encode("utf-8")
                conn.sendall(struct.pack("!I", len(corpo)) + corpo)
        except OSError:
            pass
        finally:
            srv.close()

    t = threading.Thread(target=_servir, daemon=True)
    t.start()
    return srv, t


def test_dt1525_conferir_daemons_conforme_quando_sha_bate_com_release(tmp_path: Path) -> None:
    mod = _carregar_conferir()
    sha = "234d39f8c6a62fcffea68b62d19230f648a5082d"
    s_leitor = tmp_path / "leitor.sock"
    s_escritor = tmp_path / "escritor.sock"
    _, t1 = _subir_daemon_falso(s_leitor, {"ok": True, "servico": "leitor", "versao": 1, "sha": sha})
    _, t2 = _subir_daemon_falso(s_escritor, {"ok": True, "servico": "escritor", "versao": 1, "sha": sha})

    itens = mod.conferir_daemons_leitor_escritor(
        "leitor-escritor",
        sockets={"leitor": str(s_leitor), "escritor": str(s_escritor)},
        sha_esperado=sha,
    )
    t1.join(timeout=2)
    t2.join(timeout=2)
    assert len(itens) == 2
    assert all(ver.estado == "conforme" for _, ver in itens), itens


def test_dt1525_conferir_daemons_acusa_deriva_quando_sha_difere(tmp_path: Path) -> None:
    mod = _carregar_conferir()
    sha_velho = "d8884ef000000000000000000000000000000000"
    sha_novo = "234d39f8c6a62fcffea68b62d19230f648a5082d"
    s_leitor = tmp_path / "leitor.sock"
    _, t1 = _subir_daemon_falso(s_leitor, {"ok": True, "servico": "leitor", "versao": 1, "sha": sha_velho})

    itens = mod.conferir_daemons_leitor_escritor(
        "leitor",
        sockets={"leitor": str(s_leitor)},
        sha_esperado=sha_novo,
    )
    t1.join(timeout=2)
    assert len(itens) == 1
    assert itens[0][1].estado == "divergente"
    assert "d8884ef" in itens[0][1].motivo
    assert "234d39f" in itens[0][1].motivo


def test_dt1525_conferir_daemons_acusa_divergencia_sem_sha(tmp_path: Path) -> None:
    mod = _carregar_conferir()
    s_escritor = tmp_path / "escritor.sock"
    _, t1 = _subir_daemon_falso(
        s_escritor,
        {"ok": True, "servico": "escritor", "versao": 1, "release": "local"},
    )

    itens = mod.conferir_daemons_leitor_escritor(
        "escritor",
        sockets={"escritor": str(s_escritor)},
        sha_esperado="234d39f8c6a62fcffea68b62d19230f648a5082d",
    )
    t1.join(timeout=2)
    assert len(itens) == 1
    assert itens[0][1].estado == "divergente"
    assert "nao declarou sha" in itens[0][1].motivo
