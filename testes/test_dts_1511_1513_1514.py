# componente: componente:verbo-tarefas
"""Regressão dos DTs 1511, 1513 e 1514: paridade entre ajuda e parser em tarefas ler, editar e comentar."""
from __future__ import annotations

import json
import os
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import yaml

RAIZ = Path(__file__).resolve().parents[1]
BIN_TAREFAS = RAIZ / "bin" / "tarefas"
TAREFAS_YAML = RAIZ / "registro" / "verbos" / "tarefas.yaml"


def _subir_rastreador_duble():
    recebidos: list[tuple[str, str, dict]] = []
    item_4517 = {
        "id": 4517,
        "titulo": "Card 4517",
        "nivel": 2,
        "nivel_nome": "story",
        "estado": "em-execucao",
        "estado_nome": "Em execução",
        "estado_fase": "execucao",
        "cadeira": "engenharia",
        "descricao": "<p>Corpo atual</p>",
        "ancestrais": [],
        "filhas": [],
        "bloqueia": [],
        "bloqueado_por": [],
        "sign_offs": [],
    }

    class _SrvHandler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def _responder(self, payload: dict, status: int = 200) -> None:
            corpo = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def _ler_json(self) -> dict:
            tam = int(self.headers.get("Content-Length", "0"))
            bruto = self.rfile.read(tam).decode("utf-8") if tam else ""
            return json.loads(bruto) if bruto.strip() else {}

        def do_GET(self):
            caminho = self.path.split("?", 1)[0]
            if caminho == "/api/itens/4517":
                self._responder(item_4517)
                return
            if caminho == "/api/registro":
                self._responder({"estados": [{"estado": "entregue", "fase": "terminal"}]})
                return
            self.send_error(404)

        def do_POST(self):
            caminho = self.path.split("?", 1)[0]
            dados = self._ler_json()
            recebidos.append(("POST", caminho, dados))
            if caminho == "/api/para-html":
                self._responder({"html": f"<p>{dados.get('texto', '')}</p>"})
                return
            if caminho == "/api/itens/4517/comentarios":
                self._responder({"id": 99, "corpo": dados.get("corpo", "")}, status=201)
                return
            if caminho == "/api/itens/4517/comentarios/12/fecho":
                self._responder(
                    {
                        "id": 12,
                        "fecho_resultado": dados.get("resultado", ""),
                        "fecho_destino": dados.get("destino", ""),
                    }
                )
                return
            self.send_error(404)

        def do_PATCH(self):
            caminho = self.path.split("?", 1)[0]
            dados = self._ler_json()
            recebidos.append(("PATCH", caminho, dados))
            if caminho == "/api/itens/4517":
                self._responder({**item_4517, **dados})
                return
            if caminho == "/api/itens/4517/comentarios/12":
                self._responder({"id": 12, "corpo": dados.get("corpo", "")})
                return
            self.send_error(404)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _SrvHandler)
    Thread(target=srv.serve_forever, daemon=True).start()
    env = {
        **os.environ,
        "TAREFAS_BASE": f"http://127.0.0.1:{srv.server_address[1]}/api",
        "PF_CADEIRA": "engenharia",
    }
    return srv, env, recebidos


def _flags_declaradas(ato: str) -> list[str]:
    reg = yaml.safe_load(TAREFAS_YAML.read_text(encoding="utf-8"))
    op = next(o for o in reg["operacoes"] if o["nome"] == ato)
    return [f["flag"].split()[0] for f in op.get("flags", [])]


def test_dt1511_tarefas_editar_ajuda_e_opcoes_reais() -> None:
    """DT 1511: ajuda de tarefas editar anuncia --desc/--desc-stdin (não --corpo) e todas as flags são aceitas."""
    res_help = subprocess.run(
        [str(BIN_TAREFAS), "editar", "--help"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert res_help.returncode == 0, res_help.stderr
    assert "--corpo" not in res_help.stdout
    assert "--campo" not in res_help.stdout
    assert "--desc" in res_help.stdout
    assert "--desc-stdin" in res_help.stdout

    declaradas = _flags_declaradas("editar")
    assert "--corpo" not in declaradas
    assert "--desc" in declaradas
    assert "--desc-stdin" in declaradas

    srv, env, recebidos = _subir_rastreador_duble()
    try:
        casos = [
            (["editar", "4517", "--titulo", "Novo"], None),
            (["editar", "4517", "--desc", "Corpo novo"], None),
            (["editar", "4517", "--desc-stdin"], "Corpo via stdin\n"),
            (["editar", "4517", "--cadeira", "engenharia"], None),
            (["editar", "4517", "--sem-cadeira"], None),
            (["editar", "4517", "--nivel", "story"], None),
            (["editar", "4517", "--originacao", "tecnico"], None),
            (["editar", "4517", "--executor", "engenharia"], None),
            (["editar", "4517", "--complexidade", "simples"], None),
            (["editar", "4517", "--pai", "4500", "--titulo", "Com pai"], None),
            (["editar", "4517", "--trecho", "--antes", "atual", "--depois", "novo"], None),
            (["editar", "4517", "--trecho", "--antes", "<p>atual</p>", "--depois", "<p>novo</p>", "--bruto"], None),
        ]
        for args, entrada in casos:
            res = subprocess.run(
                [str(BIN_TAREFAS), *args],
                input=entrada,
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            assert res.returncode == 0, f"{args}: {res.stderr}"
            assert "opção desconhecida" not in res.stderr

        patches_desc = [d for m, c, d in recebidos if m == "PATCH" and c == "/api/itens/4517" and "descricao" in d]
        assert len(patches_desc) == 2
    finally:
        srv.shutdown()
        srv.server_close()


def test_dt1513_e_dt1514_tarefas_comentar_ajuda_sem_tipo_e_opcoes_reais() -> None:
    """DTs 1513/1514: ajuda de tarefas comentar não anuncia --tipo, explica prefixo e lista só flags aceitas."""
    res_help = subprocess.run(
        [str(BIN_TAREFAS), "comentar", "--help"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert res_help.returncode == 0, res_help.stderr
    assert "--tipo" not in res_help.stdout
    assert "prefixo" in res_help.stdout.lower()

    declaradas = _flags_declaradas("comentar")
    assert "--tipo" not in declaradas

    srv, env, _ = _subir_rastreador_duble()
    try:
        casos = [
            (
                [
                    "comentar",
                    "4517",
                    "--ato",
                    "parecer",
                    "--destinatario",
                    "produto",
                    "--alvo",
                    "4517",
                    "--apoio",
                    "repo:platafirma-harness",
                    "--etiqueta",
                    "interfaces",
                    "--cita",
                    "trecho",
                    "--responde-a",
                    "10",
                    "--revisa",
                    "11",
                    "--relacao",
                    "corrige",
                    "parecer: corpo válido",
                ],
                None,
            ),
            (["comentar", "4517", "--stdin"], "parecer: corpo por stdin\n"),
            (["comentar", "4517", "--fecha", "12", "atendido — card #4517"], None),
            (["comentar", "4517", "--edita", "12", "parecer: corpo editado"], None),
        ]
        for args, entrada in casos:
            res = subprocess.run(
                [str(BIN_TAREFAS), *args],
                input=entrada,
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            assert res.returncode == 0, f"{args}: {res.stderr}"
            assert "opção desconhecida" not in res.stderr
    finally:
        srv.shutdown()
        srv.server_close()


def test_dt1514_tarefas_ler_aceita_json_e_todas_flags_da_ajuda() -> None:
    """DT 1514: tarefas ler aceita --json e todas as flags declaradas em sua ajuda."""
    res_help = subprocess.run(
        [str(BIN_TAREFAS), "ler", "--help"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert res_help.returncode == 0, res_help.stderr
    assert "--json" in res_help.stdout
    assert "--cabecalho" in res_help.stdout

    declaradas = _flags_declaradas("ler")
    assert "--json" in declaradas

    srv, env, _ = _subir_rastreador_duble()
    try:
        for args in (["ler", "4517", "--json"], ["ler", "--json", "4517"]):
            res = subprocess.run(
                [str(BIN_TAREFAS), *args],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            assert res.returncode == 0, f"{args}: {res.stderr}"
            dados = json.loads(res.stdout)
            assert dados["id"] == 4517
            assert dados["titulo"] == "Card 4517"

        valores_por_flag = {
            "--cabecalho": [],
            "--direto": [],
            "--todas-filhas": [],
            "--linhas": ["1-5"],
            "--offset": ["0"],
            "--max-bytes": ["200"],
            "--inteiro": [],
            "--numerar": [],
            "--json": [],
        }
        for flag in declaradas:
            assert flag in valores_por_flag, f"flag declarada sem cobertura de teste: {flag}"
            res = subprocess.run(
                [str(BIN_TAREFAS), "ler", "4517", flag, *valores_por_flag[flag]],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            assert res.returncode == 0, f"tarefas ler 4517 {flag}: {res.stderr}"
            assert "argumento desconhecido" not in res.stderr
    finally:
        srv.shutdown()
        srv.server_close()
