# componente: componente:verbo-tarefas
"""Provas de contrato do DT #1631: `tarefas comentar --stdin` com prefixo `insumo:` e corpo grande."""
from __future__ import annotations

import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Self

RAIZ = Path(__file__).resolve().parents[1]
TAREFAS_BIN = RAIZ / "bin" / "tarefas"


class _ServidorComentarFalso:
    """Servidor HTTP local mínimo para simular `POST /api/para-html` e recusa 400 em `/comentarios`."""

    def __init__(self) -> None:
        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                tamanho = int(self.headers.get("Content-Length", "0"))
                corpo_bruto = self.rfile.read(tamanho).decode("utf-8") if tamanho else "{}"
                corpo = json.loads(corpo_bruto)
                if self.path.endswith("/para-html"):
                    resposta = {"html": f"<p>{corpo.get('texto', '')}</p>"}
                    payload = json.dumps(resposta).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return

                resposta = {
                    "erro": "insumo não é tipo de comentário: crie como rascunho de documento em POST /itens/{id}/insumos (`tarefas insumo criar`)",
                    "codigo": "tipo-comentario-invalido",
                    "regra": "verbo:tarefas §comentar (insumo nasce em `tarefas insumo criar`, não como comentário)",
                    "cura": "Crie o insumo com `tarefas insumo criar 3952 --vira <classe> --titulo \"<título>\" --desc-stdin`",
                    "proximo": "tarefas insumo criar 3952 --vira <classe> --titulo \"<título>\" --desc-stdin",
                }
                payload = json.dumps(resposta).encode("utf-8")
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self._srv = HTTPServer(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self._srv.server_address[1]}/api"
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._srv.shutdown()
        self._srv.server_close()


def _rodar_comentar(url: str, stdin_txt: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "TAREFAS_BASE": url,
        "PF_SUJEITO": "dono",
        "PF_HARNESS_DIR": str(RAIZ),
    }
    return subprocess.run(
        [str(TAREFAS_BIN), "comentar", "3952", "--stdin"],
        input=stdin_txt,
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
        check=False,
    )


def test_dt1631_comentar_stdin_grande_com_insumo_recusa_saida_2_sem_sigpipe() -> None:
    """Corpo grande (> 150 KiB) em --stdin não cai em SIGPIPE/ARG_MAX (exit 5 mudo)."""
    corpo_grande = "insumo: estudo longo do card 3952\n" + ("linha de conteudo de insumo " * 6000) + "\n"
    assert len(corpo_grande.encode("utf-8")) > 150 * 1024

    with _ServidorComentarFalso() as srv:
        proc = _rodar_comentar(srv.url, corpo_grande)

    assert proc.returncode == 2, f"esperava saída 2, veio {proc.returncode}; stderr={proc.stderr!r}"
    assert proc.stderr.strip(), "stderr não pode sair vazio na recusa"
    bloco = json.loads(proc.stderr.strip().splitlines()[-1])["erro"]
    assert bloco["codigo"] == "tipo-comentario-invalido"
    assert "tarefas insumo criar 3952 --vira <classe> --titulo" in bloco["proximo"]
    assert bloco["recebido"] == "insumo: estudo longo do card 3952"


def test_dt1631_comentar_stdin_com_hifen_inicial_nao_quebra_ajuda_recusar_uso() -> None:
    """Primeira linha iniciando com hífen não confunde argparse em ajuda_recusar_uso."""
    with _ServidorComentarFalso() as srv:
        proc = _rodar_comentar(srv.url, "-- insumo com traco no inicio\nsegunda linha\n")

    assert proc.returncode == 2, f"esperava saída 2, veio {proc.returncode}; stderr={proc.stderr!r}"
    bloco = json.loads(proc.stderr.strip().splitlines()[-1])["erro"]
    assert bloco["codigo"] == "tipo-comentario-invalido"
    assert bloco["recebido"] == "-- insumo com traco no inicio"
