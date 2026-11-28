# componente: componente:verbo-tarefas
"""Regressão do card #4492: --complexidade em criar/editar e exibição no cabeçalho de ler."""
from __future__ import annotations

import json
import os
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

RAIZ = Path(__file__).resolve().parents[1]
BIN_TAREFAS = RAIZ / "bin" / "tarefas"

NOMES_COMPLEXIDADE = {
    "simples": "simples",
    "medio": "médio",
    "complexo": "complexo",
}


def _subir_rastreador_duble():
    estado_srv = {
        "posts": [],
        "patches": [],
        "proximo_id": 300,
        "itens": {
            100: {
                "id": 100,
                "titulo": "Story de prova",
                "nivel": 2,
                "nivel_nome": "story",
                "estado": "priorizada",
                "estado_nome": "Priorizada",
                "estado_fase": "funil",
                "cadeira": "engenharia",
                "tipo_demanda": "tecnico",
                "executor": "engenharia",
                "complexidade": "simples",
                "complexidade_nome": "simples",
                "ancestrais": [],
                "filhas": [],
            },
            200: {
                "id": 200,
                "titulo": "Feature de prova",
                "nivel": 1,
                "nivel_nome": "feature",
                "estado": "captada",
                "estado_nome": "Captada",
                "estado_fase": "funil",
                "cadeira": "engenharia",
                "tipo_demanda": "negocio",
                "executor": "engenharia",
                "complexidade": None,
                "complexidade_nome": None,
                "ancestrais": [],
                "filhas": [],
            },
        },
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def _responder(self, payload: dict, status: int = 200) -> None:
            dados = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(dados)))
            self.end_headers()
            self.wfile.write(dados)

        def _ler_json(self) -> dict:
            tam = int(self.headers.get("Content-Length", "0"))
            bruto = self.rfile.read(tam) if tam else b"{}"
            return json.loads(bruto.decode("utf-8"))

        def do_GET(self):
            caminho = self.path.split("?", 1)[0]
            if caminho == "/api/registro":
                self._responder({"estados": [{"estado": "entregue", "natureza": "terminal"}]})
                return
            if caminho.startswith("/api/itens/"):
                try:
                    item_id = int(caminho.rsplit("/", 1)[-1])
                except ValueError:
                    self._responder({"erro": "id inválido"}, 400)
                    return
                item = estado_srv["itens"].get(item_id)
                if item is None:
                    self._responder({"erro": f"item {item_id} não existe"}, 404)
                    return
                self._responder(item)
                return
            self._responder({"erro": "não encontrado"}, 404)

        def do_POST(self):
            caminho = self.path.split("?", 1)[0]
            if caminho == "/api/itens":
                corpo = self._ler_json()
                estado_srv["posts"].append(corpo)
                nivel = corpo.get("nivel")
                cx = corpo.get("complexidade")
                if cx is not None:
                    if corpo.get("classe") == "incidente" or nivel != 2:
                        self._responder({"erro": "complexidade só vale para story"}, 400)
                        return
                    if cx not in NOMES_COMPLEXIDADE:
                        self._responder(
                            {
                                "erro": f"`complexidade` fora do registro: `{cx}` (válidos: simples, medio, complexo)",
                                "campo": "complexidade",
                                "valor": cx,
                                "validos": ["simples", "medio", "complexo"],
                            },
                            422,
                        )
                        return
                item_id = estado_srv["proximo_id"]
                estado_srv["proximo_id"] += 1
                cx_final = (cx or "simples") if nivel == 2 else None
                item = {
                    "id": item_id,
                    "titulo": corpo["titulo"],
                    "nivel": nivel,
                    "nivel_nome": "story" if nivel == 2 else "feature",
                    "estado": corpo["estado"],
                    "estado_nome": "Priorizada",
                    "estado_fase": "funil",
                    "cadeira": corpo.get("cadeira"),
                    "tipo_demanda": corpo.get("tipo_demanda") or "negocio",
                    "executor": corpo.get("executor") or corpo.get("cadeira"),
                    "complexidade": cx_final,
                    "complexidade_nome": NOMES_COMPLEXIDADE.get(cx_final) if cx_final else None,
                    "ancestrais": [],
                    "filhas": [],
                }
                estado_srv["itens"][item_id] = item
                self._responder(item, 201)
                return
            self._responder({"erro": "não encontrado"}, 404)

        def do_PATCH(self):
            caminho = self.path.split("?", 1)[0]
            if caminho.startswith("/api/itens/"):
                item_id = int(caminho.rsplit("/", 1)[-1])
                corpo = self._ler_json()
                estado_srv["patches"].append((item_id, corpo))
                item = estado_srv["itens"].get(item_id)
                if item is None:
                    self._responder({"erro": f"item {item_id} não existe"}, 404)
                    return
                if "complexidade" in corpo:
                    if item["nivel"] != 2:
                        self._responder({"erro": "complexidade só vale para story"}, 400)
                        return
                    cx = corpo["complexidade"]
                    if cx is None:
                        cx = "medio"
                    if cx not in NOMES_COMPLEXIDADE:
                        self._responder(
                            {
                                "erro": f"`complexidade` fora do registro: `{cx}` (válidos: simples, medio, complexo)",
                                "campo": "complexidade",
                                "valor": cx,
                                "validos": ["simples", "medio", "complexo"],
                            },
                            422,
                        )
                        return
                    item["complexidade"] = cx
                    item["complexidade_nome"] = NOMES_COMPLEXIDADE[cx]
                self._responder(item, 200)
                return
            self._responder({"erro": "não encontrado"}, 404)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    th = Thread(target=srv.serve_forever, daemon=True)
    th.start()
    env = {
        **os.environ,
        "TAREFAS_BASE": f"http://127.0.0.1:{srv.server_address[1]}/api",
        "PF_CADEIRA": "engenharia",
    }
    return srv, env, estado_srv


def _rodar(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(BIN_TAREFAS), *args],
        env=env,
        text=True,
        capture_output=True,
        timeout=15,
        check=False,
    )


def test_criar_story_sem_complexidade_nasce_simples_e_aparece_no_cabecalho() -> None:
    srv, env, estado_srv = _subir_rastreador_duble()
    try:
        r_criar = _rodar(env, "criar", "Story nova de prova", "--registro", "prova")
        assert r_criar.returncode == 0, r_criar.stderr
        assert "complexidade" not in estado_srv["posts"][-1]

        r_cab = _rodar(env, "ler", "300", "--cabecalho")
        assert r_cab.returncode == 0, r_cab.stderr
        assert "complexidade: simples" in r_cab.stdout

        r_full = _rodar(env, "ler", "300")
        assert r_full.returncode == 0, r_full.stderr
        assert "complexidade: simples" in r_full.stdout
    finally:
        srv.shutdown()
        srv.server_close()


def test_editar_e_criar_com_complexidade_medio_exibem_nome_acentuado() -> None:
    srv, env, estado_srv = _subir_rastreador_duble()
    try:
        r_ed = _rodar(env, "editar", "100", "--complexidade", "medio")
        assert r_ed.returncode == 0, r_ed.stderr
        assert estado_srv["patches"][-1] == (100, {"complexidade": "medio"})
        assert "complexidade médio" in r_ed.stdout

        r_cab = _rodar(env, "ler", "100", "--cabecalho")
        assert r_cab.returncode == 0, r_cab.stderr
        assert "complexidade: médio" in r_cab.stdout

        r_criar = _rodar(
            env, "criar", "Story complexa", "--registro", "prova", "--complexidade", "complexo"
        )
        assert r_criar.returncode == 0, r_criar.stderr
        assert estado_srv["posts"][-1]["complexidade"] == "complexo"
    finally:
        srv.shutdown()
        srv.server_close()


def test_complexidade_fora_de_story_e_fora_do_registro_propagam_recusa() -> None:
    srv, env, estado_srv = _subir_rastreador_duble()
    try:
        r_feat = _rodar(env, "editar", "200", "--complexidade", "medio")
        assert r_feat.returncode != 0
        assert "complexidade só vale para story" in r_feat.stderr

        r_inv = _rodar(env, "editar", "100", "--complexidade", "dificil")
        assert r_inv.returncode != 0
        assert "simples, medio, complexo" in r_inv.stderr
        # sem validação duplicada no bash: o valor inválido chegou à API
        assert estado_srv["patches"][-1] == (100, {"complexidade": "dificil"})

        r_feat_cab = _rodar(env, "ler", "200", "--cabecalho")
        assert r_feat_cab.returncode == 0, r_feat_cab.stderr
        assert "complexidade:" not in r_feat_cab.stdout
    finally:
        srv.shutdown()
        srv.server_close()
