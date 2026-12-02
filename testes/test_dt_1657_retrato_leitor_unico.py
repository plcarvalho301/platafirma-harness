# componente: componente:busca-api
"""Contratos do DT 1657: cliente_io.retrato lê casa-db pelo leitor único (AF_UNIX), sem docker nem psql."""
from __future__ import annotations

import ast
import inspect
import socket
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

HARNESS_ROOT = Path(__file__).resolve().parents[1]
LIB_DIR = HARNESS_ROOT / "lib"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

from cliente_io import retrato as cliente_retrato  # noqa: E402
from cliente_io.quadro import enviar_quadro_json, receber_quadro_json  # noqa: E402
from cliente_io.recusa import Recusa  # noqa: E402


def _iterar_literais_executaveis(arvore: ast.AST) -> list[str]:
    docstrings: set[int] = set()
    for no in ast.walk(arvore):
        if isinstance(no, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and no.body:
            prim = no.body[0]
            if isinstance(prim, ast.Expr) and isinstance(prim.value, ast.Constant) and isinstance(prim.value.value, str):
                docstrings.add(id(prim.value))
    return [
        no.value
        for no in ast.walk(arvore)
        if isinstance(no, ast.Constant) and isinstance(no.value, str) and id(no) not in docstrings
    ]


def test_dt1657_sem_docker_psql_subprocess_nem_analise_leitura() -> None:
    """DT 1657: cliente_io.retrato não abre subprocesso docker/psql nem usa analise_leitura."""
    fonte = inspect.getsource(cliente_retrato)
    arvore = ast.parse(fonte)
    imports = {
        alias.name.split(".", 1)[0]
        for no in ast.walk(arvore)
        if isinstance(no, ast.Import)
        for alias in no.names
    } | {
        no.module.split(".", 1)[0]
        for no in ast.walk(arvore)
        if isinstance(no, ast.ImportFrom) and no.module
    }
    literais = "\n".join(_iterar_literais_executaveis(arvore)).lower()

    assert cliente_retrato.ROLE_LEITURA == "pf_leitor_ro"
    assert "subprocess" not in imports
    assert "selectors" not in imports
    assert "analise_leitura" not in literais
    assert "docker" not in literais
    assert "psql" not in literais
    assert not hasattr(cliente_retrato, "comando_padrao")


def test_dt1657_retrato_abre_sessao_af_unix_consulta_e_fecha(tmp_path: Path) -> None:
    """DT 1657: Retrato conversa sobre AF_UNIX na forma retrato mantendo sessão única até fechar."""
    sock_path = tmp_path / "leitor.sock"
    recebidos: list[dict[str, Any]] = []
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(2)

    def _atender() -> None:
        conn, _ = srv.accept()
        try:
            abrir = receber_quadro_json(conn)
            recebidos.append(abrir)
            enviar_quadro_json(conn, {"ok": True, "exit_code": 0, "operacao": "abrir"})
            while True:
                msg = receber_quadro_json(conn)
                recebidos.append(msg)
                if msg.get("operacao") == "fechar":
                    enviar_quadro_json(conn, {"ok": True, "exit_code": 0, "operacao": "fechar"})
                    break
                enviar_quadro_json(
                    conn,
                    {"ok": True, "exit_code": 0, "linhas": [{"n": len(recebidos) - 1, "params": msg["parametros"]}]},
                )
        finally:
            conn.close()

    t = threading.Thread(target=_atender, daemon=True)
    t.start()
    try:
        with cliente_retrato.Retrato(prazo=5.0, socket_path=sock_path) as ret:
            r1 = ret.consultar("SELECT $1, $2", "verbo:busca", None)
            r2 = ret.consultar("SELECT $1", ["a", "b"])
    finally:
        t.join(timeout=2)
        srv.close()

    assert r1 == [{"n": 1, "params": ["verbo:busca", None]}]
    assert r2 == [{"n": 2, "params": [["a", "b"]]}]
    assert recebidos[0]["forma"] == "retrato"
    assert recebidos[0]["operacao"] == "abrir"
    assert recebidos[0]["contexto"]["verbo"] == "busca"
    assert recebidos[-1]["operacao"] == "fechar"


def test_dt1657_retrato_falha_fechado_com_leitor_ausente_ou_recusa(tmp_path: Path) -> None:
    """DT 1657: leitor ausente sai 3 nomeando leitor; recusa do leitor e prazo esgotado preservam código."""
    ausente = tmp_path / "sem-leitor.sock"
    with pytest.raises(Recusa) as exc_off, cliente_retrato.Retrato(prazo=1.0, socket_path=ausente):
        pass
    assert exc_off.value.saida == 3
    assert exc_off.value.codigo == "banco-indisponivel"
    assert "leitor" in exc_off.value.cura.lower()

    sock_err = tmp_path / "recusa.sock"
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sock_err))
    srv.listen(2)

    def _atender_recusa() -> None:
        conn, _ = srv.accept()
        try:
            _ = receber_quadro_json(conn)
            enviar_quadro_json(
                conn,
                {
                    "ok": False,
                    "exit_code": 4,
                    "recusa": {
                        "codigo": "acesso-negado",
                        "onde": "banco casa",
                        "recebido": "",
                        "regra": "verbo:busca",
                        "cura": "o papel pf_leitor_ro não alcança a tabela",
                        "proximo": "",
                    },
                },
            )
        finally:
            conn.close()

    t = threading.Thread(target=_atender_recusa, daemon=True)
    t.start()
    try:
        with pytest.raises(Recusa) as exc_neg, cliente_retrato.Retrato(prazo=1.0, socket_path=sock_err):
            pass
    finally:
        t.join(timeout=2)
        srv.close()
    assert exc_neg.value.saida == 4
    assert exc_neg.value.codigo == "acesso-negado"

    ret_fechado = cliente_retrato.Retrato(prazo=0.0, socket_path=ausente)
    with pytest.raises(RuntimeError, match="retrato fechado"):
        ret_fechado.consultar("SELECT 1")
