# componente: componente:verbo-tarefas
"""Provas de contrato do DT #1607 em `platafirma-harness`: `tarefas dt matar --como resolvida --fornada <uuid7>`."""
from __future__ import annotations

import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

RAIZ = Path(__file__).resolve().parents[1]
TAREFAS_BIN = RAIZ / "bin" / "tarefas"
UUID7_VALIDO = "01a22ec8-f5f5-7f34-830e-7e742fd7313a"
UUID4_INVALIDO = "01a22ec8-f5f5-4f34-830e-7e742fd7313a"
TETO_ATO_BYTES = 2048


class _ServidorBaldeFalso:
    """Servidor HTTP local mínimo para capturar chamadas `POST /api/balde/<n>/saida`."""

    def __init__(self) -> None:
        self.chamadas: list[tuple[str, dict[str, Any]]] = []
        chamadas = self.chamadas

        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                tamanho = int(self.headers.get("Content-Length", "0"))
                corpo_bruto = self.rfile.read(tamanho).decode("utf-8") if tamanho else "{}"
                corpo = json.loads(corpo_bruto)
                chamadas.append((self.path, corpo))
                numero = int(self.path.split("/")[3])
                resposta = {
                    "numero": numero,
                    "tipo": "debito-tecnico",
                    "saida_jeito": corpo["jeito"],
                    "saida_ancora": corpo["ancora"],
                    "saida_em": "2026-12-01T12:00:00Z",
                }
                payload = json.dumps(resposta).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                del format, args

        self._srv = HTTPServer(("127.0.0.1", 0), _Handler)
        self.porta = self._srv.server_address[1]
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def __enter__(self) -> _ServidorBaldeFalso:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._srv.shutdown()
        self._srv.server_close()
        self._thread.join(timeout=5)


def _env(tmp_path: Path, porta: int) -> dict[str, str]:
    env = dict(os.environ)
    env["PF_HARNESS_DIR"] = str(RAIZ)
    env["PF_PROJECOES_DIR"] = str(tmp_path / "sem-projecoes")
    env["TAREFAS_BASE"] = f"http://127.0.0.1:{porta}/api"
    env["PF_SUJEITO"] = "engenharia"
    env["PF_CADEIRA"] = "engenharia"
    return env


def _rodar(args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(TAREFAS_BIN), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
        check=False,
    )


def _extrair_recusa(stderr: str) -> dict[str, Any]:
    linhas = [ln for ln in stderr.splitlines() if ln.strip()]
    assert linhas, f"stderr vazio: {stderr!r}"
    doc = json.loads(linhas[-1])
    erro = doc["erro"]
    for campo in ("codigo", "onde", "recebido", "regra", "cura", "proximo"):
        assert campo in erro and erro[campo], f"campo {campo} ausente em {erro}"
    assert "corrija e tente novamente" in erro["cura"]
    return erro


def test_dt1607_ajuda_dt_matar_expoe_fornada_e_commit(tmp_path: Path) -> None:
    r = _rodar(["dt", "matar", "--help"], _env(tmp_path, 1))
    assert r.returncode == 0, r.stderr
    assert "--fornada <uuid7>" in r.stdout
    assert "--commit <sha>" in r.stdout
    assert len(r.stdout.encode("utf-8")) <= TETO_ATO_BYTES


def test_dt1607_dt_matar_aceita_fornada_uuid7_e_commit_sha(tmp_path: Path) -> None:
    with _ServidorBaldeFalso() as srv:
        env = _env(tmp_path, srv.porta)

        r_fornada = _rodar(["dt", "matar", "1600", "--como", "resolvida", "--fornada", UUID7_VALIDO], env)
        assert r_fornada.returncode == 0, r_fornada.stderr
        assert UUID7_VALIDO in r_fornada.stdout

        r_commit = _rodar(["dt", "matar", "1595", "--como", "resolvida", "--commit", "ab12cd3"], env)
        assert r_commit.returncode == 0, r_commit.stderr
        assert "ab12cd3" in r_commit.stdout

        assert srv.chamadas == [
            ("/api/balde/1600/saida", {"jeito": "resolvida", "ancora": UUID7_VALIDO}),
            ("/api/balde/1595/saida", {"jeito": "resolvida", "ancora": "ab12cd3"}),
        ]


@pytest.mark.parametrize(
    ("args", "codigo_esperado", "proximo_esperado"),
    [
        (
            ["dt", "matar", "1600", "--como", "resolvida", "--commit", UUID7_VALIDO],
            "commit-invalido",
            f"tarefas dt matar 1600 --como resolvida --fornada {UUID7_VALIDO}",
        ),
        (
            ["dt", "matar", "1600", "--como", "resolvida", "--fornada", "ab12cd3"],
            "fornada-invalida",
            "tarefas dt matar 1600 --como resolvida --commit ab12cd3",
        ),
        (
            ["dt", "matar", "1600", "--como", "resolvida", "--fornada", UUID4_INVALIDO],
            "fornada-invalida",
            "tarefas dt matar --help",
        ),
        (
            ["dt", "matar", "1600", "--como", "resolvida", "--commit", "ab12cd3", "--fornada", UUID7_VALIDO],
            "ancoras-conflitantes",
            "tarefas dt matar --help",
        ),
        (
            ["dt", "matar", "1600", "--como", "resolvida"],
            "ancora-ausente",
            "tarefas dt matar --help",
        ),
    ],
)
def test_dt1607_dt_matar_recusa_borda_com_saida_2_e_seis_campos(
    tmp_path: Path,
    args: list[str],
    codigo_esperado: str,
    proximo_esperado: str,
) -> None:
    with _ServidorBaldeFalso() as srv:
        r = _rodar(args, _env(tmp_path, srv.porta))
        assert r.returncode == 2, f"esperava 2, veio {r.returncode}: {r.stderr}"
        erro = _extrair_recusa(r.stderr)
        assert erro["codigo"] == codigo_esperado
        assert erro["proximo"] == proximo_esperado
        assert srv.chamadas == []
