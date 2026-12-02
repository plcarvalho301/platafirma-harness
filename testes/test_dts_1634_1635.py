# componente: componente:busca-api
"""Provas de contrato dos DTs 1634 e 1635.

DT 1634: `tarefas inventario ler` (e `tarefas ler <story>`) exibe `escrito_por` em produtos
documentais quando preenchido e omite quando nulo ou vazio.

DT 1635: `busca consultar <termo>` casando shape com `instanciavel: true` emite `proximo`
com `busca consultar --classe <slug>` e contagem de instâncias (sem sugerir para shape
abstrata ou ficha que não é shape); `busca buscar` declara explicitamente na saída que
apenas a partição biblioteca foi varrida, fora fichário e documentos da casa.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Self

RAIZ = Path(__file__).resolve().parents[1]
LIB = RAIZ / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

from busca import catalogo_db  # noqa: E402

TAREFAS_BIN = RAIZ / "bin" / "tarefas"


def _carregar_bin_busca() -> Any:
    caminho = RAIZ / "bin" / "busca"
    loader = importlib.machinery.SourceFileLoader("bin_busca_dts_1634_1635", str(caminho))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


# ============================================================ DT 1634

class _ServidorInventarioFalso:
    """Servidor HTTP mínimo para simular `GET /itens/<id>/inventario`."""

    def __init__(self, payload: dict[str, Any]) -> None:
        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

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


def test_dt1634_inventario_ler_exibe_escrito_por_quando_preenchido() -> None:
    payload = {
        "linha": "Inventário: 0 peças, 0 regras, 3 produtos documentais",
        "itens": {
            "pecas": [],
            "regras": [],
            "documentos": [
                {
                    "chave": "4596.d1",
                    "ato_documental": "muda",
                    "natureza": "golden",
                    "descricao": "Fichas de gatilho",
                    "classe_declarada": "gatilho",
                    "escrito_por": "produto",
                    "sobre": "verbo:busca",
                    "cortada": False,
                },
                {
                    "chave": "4596.d2",
                    "ato_documental": "nasce",
                    "natureza": "referencia",
                    "descricao": "Sem autor declarado",
                    "classe_declarada": "shape",
                    "escrito_por": None,
                    "sobre": None,
                    "cortada": False,
                },
                {
                    "chave": "4596.d3",
                    "ato_documental": "sai",
                    "natureza": "golden",
                    "descricao": "Autor vazio",
                    "classe_declarada": "shape",
                    "escrito_por": "",
                    "sobre": None,
                    "cortada": True,
                },
            ],
        },
    }
    with _ServidorInventarioFalso(payload) as srv:
        env = {
            **os.environ,
            "TAREFAS_BASE": srv.url,
            "PF_SUJEITO": "dono",
            "PF_HARNESS_DIR": str(RAIZ),
        }
        proc = subprocess.run(
            [str(TAREFAS_BIN), "inventario", "ler", "4596", "--lista", "documento"],
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
            check=False,
        )
    assert proc.returncode == 0, proc.stderr
    linhas = proc.stdout.splitlines()
    l1 = next(ln for ln in linhas if "4596.d1" in ln)
    l2 = next(ln for ln in linhas if "4596.d2" in ln)
    l3 = next(ln for ln in linhas if "4596.d3" in ln)
    assert "escrito por: produto" in l1
    assert "sobre: verbo:busca" in l1
    assert "escrito por:" not in l2
    assert "escrito por:" not in l3
    assert "cortada" in l3


# ============================================================ DT 1635

class _ConexaoShapesFalsa:
    """Stub de conexão `Retrato` com shape instanciável, shape abstrata e ficha comum."""

    _DIGEST = "v1:" + "a" * 64

    def __init__(self, contagens: dict[str, int] | None = None) -> None:
        self._contagens = contagens if contagens is not None else {"levantamento": 46, "vazio": 0}
        self._shapes = {
            "levantamento": {"instanciavel": True, "rotulo": "levantamento", "definicao": "Observação datada."},
            "vazio": {"instanciavel": True, "rotulo": "vazio", "definicao": "Shape instanciável sem instâncias."},
            "observacao": {"instanciavel": False, "rotulo": "observação", "definicao": "Shape abstrata."},
        }
        self._instancias = {
            "verbo:busca": {"classe": "verbo", "rotulo": "busca"},
        }

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def contar_instancias(self, slug: str) -> int:
        return self._contagens.get(slug, 0)

    def consultar(self, sql: str, *parametros: Any) -> list[dict[str, Any]]:
        if "SELECT 'v1:'" in sql:
            return [{"digest": self._DIGEST}]
        if "FROM casa.ficha f JOIN casa.shape c ON c.uuid = f.classe" in sql:
            chave = str(parametros[0])
            if chave in self._shapes:
                return [{"uuid": f"uuid-shape-{chave}", "chave": chave, "classe": "shape", "classe_uuid": "uuid-shape"}]
            if chave.startswith("shape:") and chave.removeprefix("shape:") in self._shapes:
                slug = chave.removeprefix("shape:")
                return [{"uuid": f"uuid-shape-{slug}", "chave": slug, "classe": "shape", "classe_uuid": "uuid-shape"}]
            if chave in self._instancias:
                info = self._instancias[chave]
                return [{"uuid": f"uuid-{chave}", "chave": chave, "classe": info["classe"], "classe_uuid": f"uuid-{info['classe']}"}]
            return []
        if sql in (catalogo_db.SQL_FICHA_INTEIRA, catalogo_db.SQL_FICHA_SEM_LIGACOES):
            uid = str(parametros[0])
            if uid.startswith("uuid-shape-"):
                slug = uid.removeprefix("uuid-shape-")
                st = self._shapes[slug]
                return [{
                    "ficha": {
                        "chave": slug,
                        "classe": "shape",
                        "criada_em": "2026-11-14T11:51:02.088352+00:00",
                        "dados": {},
                        "ligacoes": {"saida": {}, "chegada": {}},
                        "declaracao": {
                            "slug": slug,
                            "rotulo": st["rotulo"],
                            "definicao": st["definicao"],
                            "instanciavel": st["instanciavel"],
                        },
                        "golden": None,
                        "referencia": None,
                    }
                }]
            return [{
                "ficha": {
                    "chave": "verbo:busca",
                    "classe": "verbo",
                    "criada_em": "2026-11-14T11:51:02.088352+00:00",
                    "dados": {"rotulo": "busca"},
                    "ligacoes": {"saida": {}, "chegada": {}},
                    "declaracao": None,
                    "golden": None,
                    "referencia": None,
                }
            }]
        if "resolver_nomes" in sql or "WITH termos" in sql:
            termos = list(parametros[0])
            saida: list[dict[str, Any]] = []
            for idx, t in enumerate(termos, start=1):
                norm = t.strip().lower()
                if norm in self._shapes:
                    st = self._shapes[norm]
                    saida.append({
                        "ord": idx,
                        "termo": t,
                        "norm": norm,
                        "chave": norm,
                        "classe": "shape",
                        "rotulo": st["rotulo"],
                        "definicao": st["definicao"],
                        "passo": 1,
                        "e_classe": True,
                    })
                elif norm in self._instancias:
                    info = self._instancias[norm]
                    saida.append({
                        "ord": idx,
                        "termo": t,
                        "norm": norm,
                        "chave": norm,
                        "classe": info["classe"],
                        "rotulo": info["rotulo"],
                        "definicao": None,
                        "passo": 1,
                        "e_classe": False,
                    })
            return saida
        if sql is catalogo_db.SQL_CONTAR_INSTANCIAS:
            return [{"total": self._contagens.get(str(parametros[0]), 0)}]
        return []


def _validar_esquema_proximo(reg: dict[str, Any]) -> None:
    esquema = json.loads((RAIZ / "lib" / "busca" / "retorno.schema.json").read_text(encoding="utf-8"))
    prop_prox = esquema["properties"]["proximo"]["oneOf"][1]["items"]["properties"]
    tipos_ok = set(prop_prox["tipo"]["enum"])
    chaves_ok = set(prop_prox.keys())
    for item in reg["proximo"] or []:
        assert item["tipo"] in tipos_ok
        assert set(item.keys()).issubset(chaves_ok)


def test_dt1635_consultar_shape_instanciavel_emite_proximo_com_contagem_json_e_texto() -> None:
    busca_mod = _carregar_bin_busca()
    con = _ConexaoShapesFalsa({"levantamento": 46})

    out_j, err_j = io.StringIO(), io.StringIO()
    rc_j = busca_mod.main(
        ["consultar", "levantamento", "--json"],
        saida=out_j,
        erro=err_j,
        abrir_retrato=lambda: con,
        resolvedor_conceito=lambda _t: [],
    )
    assert rc_j == 0, err_j.getvalue()
    reg = json.loads(out_j.getvalue())
    _validar_esquema_proximo(reg)
    assert reg["proximo"] == [
        {"tipo": "instancias", "chamada": "busca consultar --classe levantamento", "contagem": 46}
    ]

    out_t, err_t = io.StringIO(), io.StringIO()
    rc_t = busca_mod.main(
        ["consultar", "levantamento"],
        saida=out_t,
        erro=err_t,
        abrir_retrato=lambda: con,
        resolvedor_conceito=lambda _t: [],
    )
    assert rc_t == 0, err_t.getvalue()
    assert "proximo: busca consultar --classe levantamento (46 instâncias)" in out_t.getvalue()


def test_dt1635_consultar_shape_abstrata_e_nao_shape_nao_emitem_proximo() -> None:
    busca_mod = _carregar_bin_busca()
    con = _ConexaoShapesFalsa({"observacao": 133})

    for termo in ("observacao", "verbo:busca"):
        out, err = io.StringIO(), io.StringIO()
        rc = busca_mod.main(
            ["consultar", termo, "--json"],
            saida=out,
            erro=err,
            abrir_retrato=lambda: con,
            resolvedor_conceito=lambda _t: [],
        )
        assert rc == 0, err.getvalue()
        reg = json.loads(out.getvalue())
        assert reg["proximo"] is None, f"{termo} não deveria sugerir --classe: {reg['proximo']!r}"


def test_dt1635_consultar_shape_instanciavel_sem_acesso_a_classe_nao_vaza_contagem() -> None:
    busca_mod = _carregar_bin_busca()
    con = _ConexaoShapesFalsa({"levantamento": 46})

    def _aut(classe: str, _suj: Any) -> bool:
        return classe == "shape"

    out, err = io.StringIO(), io.StringIO()
    rc = busca_mod.main(
        ["consultar", "levantamento", "--json"],
        saida=out,
        erro=err,
        abrir_retrato=lambda: con,
        autorizador=_aut,
        resolvedor_conceito=lambda _t: [],
    )
    assert rc == 0, err.getvalue()
    reg = json.loads(out.getvalue())
    assert reg["proximo"] is None


def test_dt1635_busca_buscar_declara_explicitamente_escopo_da_particao_biblioteca(tmp_path: Path) -> None:
    busca_mod = _carregar_bin_busca()
    motor_falso = tmp_path / "motor_falso.py"
    motor_falso.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "aviso = 'cobertura fraca' if '--com-aviso' in sys.argv else None\n"
        "print(json.dumps({'fontes': [], 'filtro': {'particao': 'biblioteca'}, 'aviso': aviso}))\n",
        encoding="utf-8",
    )
    motor_falso.chmod(motor_falso.stat().st_mode | stat.S_IXUSR)

    out, err = io.StringIO(), io.StringIO()
    rc = busca_mod.ato_buscar(
        ["biblioteca", "montagem de contexto"],
        saida=out,
        erro=err,
        motor=motor_falso,
    )
    assert rc == 0, err.getvalue()
    dados = json.loads(out.getvalue())
    assert dados["filtro"]["particao"] == "biblioteca"
    assert isinstance(dados["aviso"], str)
    assert "biblioteca" in dados["aviso"]
    assert "fichário" in dados["aviso"]
    assert "documentos da casa" in dados["aviso"]

    # Preserva aviso existente do motor sem sobrescrever
    dados_prev = json.loads(
        busca_mod._anotar_aviso_particao_buscar(
            json.dumps({"filtro": {"particao": "biblioteca"}, "aviso": "cobertura fraca"}).encode("utf-8")
        ).decode("utf-8")
    )
    assert "cobertura fraca" in dados_prev["aviso"]
    assert "biblioteca" in dados_prev["aviso"]
