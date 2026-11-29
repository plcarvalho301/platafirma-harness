# componente: componente:verbo-tarefas
"""Regressão dos DTs 1403, 1507, 1508 e 1509."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
import yaml

RAIZ = Path(__file__).resolve().parents[1]
BIN_TAREFAS = RAIZ / "bin" / "tarefas"
UUID7_VALIDO = "019a0000-0000-7000-8000-000000000001"
CAMPOS_RECUSA = frozenset({"codigo", "onde", "recebido", "regra", "cura", "proximo"})

if str(RAIZ / "lib") not in sys.path:
    sys.path.insert(0, str(RAIZ / "lib"))
if str(RAIZ / "bin") not in sys.path:
    sys.path.insert(0, str(RAIZ / "bin"))

from leitura import resolvedor


def _carregar_olaria_main():
    spec = importlib.util.spec_from_file_location("olaria_main_dt1508", RAIZ / "bin" / "_olaria" / "__main__.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    mod.__package__ = "_olaria"
    spec.loader.exec_module(mod)
    return mod


# --- DT 1403: prefixo desconhecido em busca ler falha antes de abrir o banco ---


@pytest.mark.parametrize(
    ("chave", "prefixo", "slug"),
    [
        ("classe:lousa", "classe", "lousa"),
        ("xyzinexistente:lousa", "xyzinexistente", "lousa"),
    ],
)
def test_dt1403_prefixo_desconhecido_recusa_como_chave_inexistente(
    chave: str, prefixo: str, slug: str
) -> None:
    with pytest.raises(resolvedor.ErroResolucao) as exc_info:
        resolvedor.resolver_alvo("busca", chave)
    rec = exc_info.value.recusa
    assert rec.saida == 1
    assert rec.codigo == "chave-inexistente"
    assert prefixo in rec.cura
    assert f"busca ler {slug}" in rec.cura
    assert rec.proximo == f"busca consultar {slug}"


def test_dt1403_classes_conhecidas_continuam_resolvendo() -> None:
    for chave in ("verbo:preferencia", "motor:harness:suite-de-testes", "servico:harness:lint", "lousa"):
        alvo, _ = resolvedor.resolver_alvo("busca", chave)
        assert alvo.chave_canonica


# --- DT 1507: tarefas comentarios aceita --json como anunciado na ajuda ---


def _subir_rastreador_comentarios(comentarios: list[dict]):
    rotas = {
        "/api/itens/4420": {"id": 4420, "titulo": "Card 4420", "nivel": 2, "filhas": []},
        "/api/itens/4420/comentarios": {"item": 4420, "comentarios": comentarios, "total": len(comentarios)},
    }

    class _SrvHandler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            payload = rotas.get(self.path.split("?", 1)[0])
            if payload is None:
                self.send_error(404)
                return
            corpo = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _SrvHandler)
    Thread(target=srv.serve_forever, daemon=True).start()
    return srv, {**os.environ, "TAREFAS_BASE": f"http://127.0.0.1:{srv.server_address[1]}/api", "PF_CADEIRA": "engenharia"}


def test_dt1507_tarefas_comentarios_aceita_json() -> None:
    srv, env = _subir_rastreador_comentarios(
        [
            {
                "id": 10,
                "autor": "engenharia",
                "carimbo": "2026-11-28T10:00:00Z",
                "tipo": "parecer",
                "corpo": "Parecer de teste",
            },
            {
                "id": 11,
                "autor": "engenharia",
                "carimbo": "2026-11-28T10:01:00Z",
                "tipo": "insumo",
                "corpo": "Insumo omitido por padrão",
            },
        ]
    )
    try:
        res = subprocess.run(
            [str(BIN_TAREFAS), "comentarios", "4420", "--json"],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert res.returncode == 0, res.stderr
        dados = json.loads(res.stdout)
        assert dados["item"] == 4420
        assert dados["total"] == 1
        assert [c["id"] for c in dados["comentarios"]] == [10]
    finally:
        srv.shutdown()
        srv.server_close()


# --- DT 1508: casa trocar com chave curta em posição resolve para <classe>:<slug> ---


def test_dt1508_chave_posicional_qualifica_classe_de_ficha_e_preserva_catalogo(tmp_path: Path) -> None:
    olaria_main = _carregar_olaria_main()
    arq = tmp_path / "preferencia.yaml"
    arq.write_text("fichas:\n- classe: verbo\n  chave: verbo:preferencia\n", encoding="utf-8")

    argv_ficha, _ = olaria_main._preparar_trocar_escritor(
        ["verbo", "preferencia", UUID7_VALIDO, str(arq)],
        ["verbo", "preferencia", UUID7_VALIDO],
        [str(arq)],
        verbo="casa",
    )
    assert argv_ficha == ["trocar", "verbo", "verbo:preferencia", UUID7_VALIDO]

    argv_completa, _ = olaria_main._preparar_trocar_escritor(
        ["verbo", "verbo:preferencia", UUID7_VALIDO, str(arq)],
        ["verbo", "verbo:preferencia", UUID7_VALIDO],
        [str(arq)],
        verbo="casa",
    )
    assert argv_completa == ["trocar", "verbo", "verbo:preferencia", UUID7_VALIDO]

    argv_cat, _ = olaria_main._preparar_trocar_escritor(
        ["shape", "verbo", UUID7_VALIDO, str(arq)],
        ["shape", "verbo", UUID7_VALIDO],
        [str(arq)],
        verbo="casa",
    )
    assert argv_cat == ["trocar", "shape", "verbo", UUID7_VALIDO]


# --- DT 1509: tarefas dt declara subcomandos reais e recusa inválido em JSON de 6 campos ---


def test_dt1509_registro_tarefas_dt_declara_subcomandos_reais() -> None:
    reg = yaml.safe_load((RAIZ / "registro" / "verbos" / "tarefas.yaml").read_text(encoding="utf-8"))
    ops = {op["nome"]: op for op in reg["operacoes"]}
    dt_op = ops["dt"]
    esperados = ["listar", "ler", "admitir", "matar", "restack", "vencidos", "indicadores", "raio"]
    assert dt_op["subcomandos"] == esperados
    assert "abrir" not in dt_op["uso"][0]
    assert "encerrar" not in dt_op["uso"][0]
    for sub in esperados:
        assert sub in dt_op["uso"][0]


@pytest.mark.parametrize(
    ("args", "codigo_esperado"),
    [
        (["dt", "encerrar", "1503"], "subcomando-desconhecido"),
        (["dt"], "subcomando-ausente"),
        (["dt", "ler", "nao-numero"], "argumento-invalido"),
    ],
)
def test_dt1509_tarefas_dt_invalido_sai_2_com_json_seis_campos(
    args: list[str], codigo_esperado: str
) -> None:
    res = subprocess.run(
        [str(BIN_TAREFAS), *args],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert res.returncode == 2
    assert res.stdout == ""
    dados = json.loads(res.stderr)
    assert set(dados.keys()) == CAMPOS_RECUSA
    assert dados["codigo"] == codigo_esperado
    assert dados["proximo"] == "tarefas dt --help"
