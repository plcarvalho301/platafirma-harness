# componente: componente:verbo-ops
"""Provas de contrato dos DTs 1577, 1579, 1581 e 1585 em `platafirma-harness`."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import yaml

RAIZ = Path(__file__).resolve().parents[1]
LIB = RAIZ / "lib"
for p in (LIB, RAIZ / "bin"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from seg_fichas import main as seg_fichas_main
from suite.esteira import DubleExecutorIsolado
from verificador import (
    AlvoVerificado,
    AmbienteVerificacao,
    VistaVerificar,
)
from verificador import (
    executar as verificador_executar,
)

_UUID7 = "01a222dd-6b2f-7fd9-967b-1a1f8495ad41"


# ==================================================================== DT 1577
def test_dt1577_seg_segredo_fichar_cria_troca_ensaia_e_recusa_valor() -> None:
    yaml_seg = (
        "classe: segredo\n"
        "fichas:\n"
        "- chave: segredo:ntfy:NTFY_FILA_TOKEN\n"
        "  classe: segredo\n"
        "  ligacoes:\n"
        "    pertence-a: stack:ntfy\n"
    )
    chamadas: list[tuple[str, dict[str, Any]]] = []

    class _ClienteOlariaFalso:
        def ensaiar(self, texto: str, ato: str | None = None, versao: str | None = None) -> Any:
            chamadas.append(("ensaiar", {"ato": ato, "versao": versao, "len": len(texto)}))
            return SimpleNamespace(
                status=200,
                corpo={"estado": "ensaio", "fornada": None, "gravadas": ["segredo:ntfy:NTFY_FILA_TOKEN"]},
            )

        def criar(self, texto: str, pedido_id: str, origem: str = "") -> Any:
            chamadas.append(("criar", {"pedido": pedido_id, "origem": origem, "len": len(texto)}))
            return SimpleNamespace(
                status=200,
                corpo={"estado": "fez", "fornada": _UUID7, "gravadas": ["segredo:ntfy:NTFY_FILA_TOKEN"]},
            )

        def trocar(
            self,
            texto: str,
            versao: str | None,
            pedido_id: str,
            origem: str = "",
            **kw: Any,
        ) -> Any:
            del texto
            chamadas.append(
                (
                    "trocar",
                    {
                        "versao": versao,
                        "pedido": pedido_id,
                        "origem": origem,
                        "classe": kw.get("classe"),
                        "chave": kw.get("chave"),
                    },
                )
            )
            return SimpleNamespace(
                status=200,
                corpo={"estado": "fez", "fornada": _UUID7, "gravadas": ["segredo:ntfy:NTFY_FILA_TOKEN"]},
            )

    # 1. Ensaiar criar
    out_e, err_e = io.StringIO(), io.StringIO()
    rc_e = seg_fichas_main(
        ["fichar", "ensaiar", "criar", "-", "--json"],
        saida=out_e,
        erro=err_e,
        abrir_cliente=_ClienteOlariaFalso,
        stdin_texto=yaml_seg,
    )
    assert rc_e == 0, err_e.getvalue()
    doc_e = json.loads(out_e.getvalue())
    assert doc_e["ok"] is True
    assert doc_e["ensaiado"] is True
    assert doc_e["chaves"] == ["segredo:ntfy:NTFY_FILA_TOKEN"]

    # 2. Criar
    out_c, err_c = io.StringIO(), io.StringIO()
    rc_c = seg_fichas_main(
        ["fichar", "criar", "-", "--pedido", _UUID7, "--json"],
        saida=out_c,
        erro=err_c,
        abrir_cliente=_ClienteOlariaFalso,
        stdin_texto=yaml_seg,
    )
    assert rc_c == 0, err_c.getvalue()
    doc_c = json.loads(out_c.getvalue())
    assert doc_c["ok"] is True
    assert doc_c["versao"] == _UUID7
    assert doc_c["pedido"] == _UUID7

    # 3. Trocar
    out_t, err_t = io.StringIO(), io.StringIO()
    rc_t = seg_fichas_main(
        ["fichar", "trocar", _UUID7, "-"],
        saida=out_t,
        erro=err_t,
        abrir_cliente=_ClienteOlariaFalso,
        stdin_texto=yaml_seg,
    )
    assert rc_t == 0, err_t.getvalue()
    assert f"segredo:ntfy:NTFY_FILA_TOKEN · versão {_UUID7} · trocado" in out_t.getvalue()
    assert [c[0] for c in chamadas] == ["ensaiar", "criar", "trocar"]

    # 4. Recusa campo sensível na borda (saída 4, sem vazar valor)
    yaml_com_valor = (
        "classe: segredo\n"
        "fichas:\n"
        "- chave: segredo:ntfy:NTFY_FILA_TOKEN\n"
        "  classe: segredo\n"
        "  dados:\n"
        "    valor: SEGREDO-PROIBIDO-999\n"
    )
    out_s, err_s = io.StringIO(), io.StringIO()
    rc_s = seg_fichas_main(
        ["fichar", "criar", "-"],
        saida=out_s,
        erro=err_s,
        abrir_cliente=_ClienteOlariaFalso,
        stdin_texto=yaml_com_valor,
    )
    assert rc_s == 4
    assert "SEGREDO-PROIBIDO-999" not in err_s.getvalue()
    rec_s = json.loads(err_s.getvalue())
    assert rec_s["codigo"] == "segredo-recusado"

    # 5. Recusa outra classe que não seja segredo (saída 2 apontando casa)
    yaml_outra = "classe: chapeu\nfichas:\n- chave: chapeu:interfaces\n  classe: chapeu\n"
    out_o, err_o = io.StringIO(), io.StringIO()
    rc_o = seg_fichas_main(
        ["fichar", "criar", "-"],
        saida=out_o,
        erro=err_o,
        abrir_cliente=_ClienteOlariaFalso,
        stdin_texto=yaml_outra,
    )
    assert rc_o == 2
    rec_o = json.loads(err_o.getvalue())
    assert rec_o["codigo"] == "classe-fora-do-verbo"
    assert rec_o["proximo"] == "casa criar -"


# ==================================================================== DT 1579
def test_dt1579_repo_sincronizar_e_pr_apontam_dev_sem_esteira_ausente(tmp_path: Path) -> None:
    repo_bin = RAIZ / "bin" / "repo"
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "PLATAFIRMA_BANCADA": str(tmp_path / "bancada"),
        "PF_CADEIRA": "engenharia",
    }
    for argv in (
        ["sincronizar", "platafirma-harness@4500"],
        ["pr-abrir", "platafirma-harness@4500"],
        ["pr-revisar", "platafirma-harness@4500"],
    ):
        proc = subprocess.run(
            [str(repo_bin), *argv],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert proc.returncode == 2, (argv, proc.stderr)
        err_obj = json.loads([ln for ln in proc.stderr.splitlines() if ln.strip()][-1])["erro"]
        assert err_obj["codigo"] == "variante-em-escrita"
        assert err_obj["proximo"] == "dev sincronizar bancada platafirma-harness 4500"
        assert "ops despachar pipeline esteira" not in err_obj["proximo"]


# ==================================================================== DT 1581
class _FicharioVazio:
    def ler_regua(self, _chave: str) -> Any:
        return None

    def regua_padrao(self, _classe: str) -> Any:
        return None

    def ler_alvo(self, _chave: str) -> Any:
        return None

    def linhagem_compativel(self, classe_alvo: str, sobre: Any) -> bool:
        return classe_alvo in sobre


def test_dt1581_ops_verificar_aceita_suite_regressivo_e_devolve_veredito_v1(tmp_path: Path) -> None:
    repo_dir = tmp_path / "demo-repo"
    (repo_dir / "testes").mkdir(parents=True)
    (repo_dir / "testes" / "test_demo.py").write_text(
        "# componente: componente:demo\n\ndef test_ok():\n    assert True\n",
        encoding="utf-8",
    )

    vista = VistaVerificar(
        verbos_aceitam=frozenset({"ops"}),
        alcance_por_verbo={"ops": frozenset({"repositorio", "release"})},
    )
    sha = "a1b2c3d"
    alvo = AlvoVerificado(
        chave="repositorio:demo-repo",
        classe="repositorio",
        slug="demo-repo",
        versao=sha,
        raiz=repo_dir,
        familia="demo-repo",
        sha=sha,
    )
    class _GravadorNulo:
        def gravar(self, *_a: Any, **_kw: Any) -> None:
            return None

    amb = AmbienteVerificacao(
        vista=vista,
        fichario=_FicharioVazio(),
        leitor_arvore=lambda _ch, _sub: alvo,
        executor_isolado=DubleExecutorIsolado({"testes/test_demo.py::test_ok": True}),
        gravador_contexto=_GravadorNulo(),
    )

    out, err = io.StringIO(), io.StringIO()
    rc = verificador_executar(
        "ops",
        ["repositorio:demo-repo", sha, "--regua", "suite:regressivo", "--json"],
        ambiente=amb,
        stdout=out,
        stderr=err,
    )
    assert rc == 0, err.getvalue()
    dados = json.loads(out.getvalue())
    assert dados["versao_contrato"] == 1
    assert dados["veredito"]["resultado"] == "sim"
    assert dados["veredito"]["constatacao"] == "conforme"
    assert dados["veredito"]["quesito"] == "suite:regressivo"
    assert dados["veredito"]["motor"] == "motor:harness:suite-de-testes"
    assert len(dados["itens"]) == 1

    # Caso com falha devolve saída 0 e veredito nao/divergente
    amb_falha = AmbienteVerificacao(
        vista=vista,
        fichario=_FicharioVazio(),
        leitor_arvore=lambda _ch, _sub: alvo,
        executor_isolado=DubleExecutorIsolado({"testes/test_demo.py::test_ok": False}),
        gravador_contexto=_GravadorNulo(),
    )
    out_f, err_f = io.StringIO(), io.StringIO()
    rc_f = verificador_executar(
        "ops",
        ["repositorio:demo-repo", sha, "--regua", "suite:regressivo", "--json"],
        ambiente=amb_falha,
        stdout=out_f,
        stderr=err_f,
    )
    assert rc_f == 0, err_f.getvalue()
    dados_f = json.loads(out_f.getvalue())
    assert dados_f["veredito"]["resultado"] == "nao"
    assert dados_f["veredito"]["constatacao"] == "divergente"

    # Guarda da subida (suite:subida) usa o leitor de fichas sem exigir OLARIA_URL
    class _LeitorSubidaVazio:
        def ler_fichas(self, _classe: str) -> list[dict[str, Any]]:
            return []

    amb_subida = AmbienteVerificacao(
        vista=vista,
        fichario=_FicharioVazio(),
        fichario_lint=_LeitorSubidaVazio(),
        leitor_arvore=lambda _ch, _sub: alvo,
        executor_isolado=DubleExecutorIsolado({"testes/test_demo.py::test_ok": True}),
        gravador_contexto=_GravadorNulo(),
    )
    out_s, err_s = io.StringIO(), io.StringIO()
    rc_s = verificador_executar(
        "ops",
        ["repositorio:demo-repo", sha, "--regua", "suite:subida", "--json"],
        ambiente=amb_subida,
        stdout=out_s,
        stderr=err_s,
    )
    assert rc_s == 0, err_s.getvalue()
    dados_s = json.loads(out_s.getvalue())
    assert dados_s["versao_contrato"] == 1
    assert dados_s["veredito"]["quesito"] == "suite:subida"
    assert dados_s["veredito"]["motor"] == "motor:harness:suite-de-testes"

    # Régua suite desconhecida sai 1 (regua-inexistente)
    out_x, err_x = io.StringIO(), io.StringIO()
    rc_x = verificador_executar(
        "ops",
        ["repositorio:demo-repo", sha, "--regua", "suite:inexistente", "--json"],
        ambiente=amb,
        stdout=out_x,
        stderr=err_x,
    )
    assert rc_x == 1
    assert json.loads(err_x.getvalue())["codigo"] == "regua-inexistente"

    # Misturar duas réguas de suite sai 2 (regua-incompativel)
    out_m, err_m = io.StringIO(), io.StringIO()
    rc_m = verificador_executar(
        "ops",
        ["repositorio:demo-repo", sha, "--regua", "suite:regressivo", "--regua", "suite:subida", "--json"],
        ambiente=amb,
        stdout=out_m,
        stderr=err_m,
    )
    assert rc_m == 2
    assert json.loads(err_m.getvalue())["codigo"] == "regua-incompativel"


# ==================================================================== DT 1585
def test_dt1585_exemplos_declarados_de_tarefas_conferir_e_lint_conformes() -> None:
    tarefas = yaml.safe_load((RAIZ / "registro" / "verbos" / "tarefas.yaml").read_text(encoding="utf-8"))
    conferir = yaml.safe_load((RAIZ / "registro" / "verbos" / "conferir.yaml").read_text(encoding="utf-8"))
    lint = yaml.safe_load((RAIZ / "registro" / "verbos" / "lint.yaml").read_text(encoding="utf-8"))

    ops_tarefas = {op["nome"]: op for op in tarefas["operacoes"]}
    assert ops_tarefas["carteira"]["exemplo"] == "tarefas carteira"
    assert "--desde" in ops_tarefas["carteira"]["uso"][0]
    assert ops_tarefas["inventario"]["exemplo"].startswith("tarefas inventario ler ")
    assert "<ler|" in ops_tarefas["inventario"]["uso"][0]
    for nome in ("ler", "comentarios", "insumo", "sub"):
        assert "4485" not in ops_tarefas[nome]["exemplo"], nome

    ops_conferir = {op["nome"]: op for op in conferir["operacoes"]}
    assert ops_conferir["existe"]["exemplo"] == "conferir existe verbo busca"
    assert "<tipo> <nome>" in ops_conferir["existe"]["uso"][0]
    assert "4485" not in ops_conferir["card"]["exemplo"]

    ops_lint = {op["nome"]: op for op in lint["operacoes"]}
    assert "4485" not in ops_lint["card"]["exemplo"]
    assert "sem detector mecânico" in ops_lint["prosa"]["resumo"]
    assert all("lint prosa" not in ex for ex in lint["exemplos"])
    assert (RAIZ / "controle/tests/test_ajuda_despachante.py").is_file()
    assert ops_lint["testes"]["exemplo"] == "lint testes platafirma-harness controle/tests/test_ajuda_despachante.py"
