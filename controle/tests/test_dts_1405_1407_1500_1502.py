# componente: componente:escrita
"""Regressões dos DTs 1405, 1407 e 1502 (citacoes via stdin, trecho indentação, ajuda tarefas criar)."""
from __future__ import annotations

import io
import subprocess
import sys
from pathlib import Path

import pytest

HARNESS = Path(__file__).resolve().parents[2]
LIB = HARNESS / "lib"
for _p in (str(HARNESS), str(LIB)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# ------------------------------------------------------------------ DT 1405


def test_dt1405_pesquisar_citacoes_aceita_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pesquisa import atos, citacoes, manifesto

    trab = manifesto.Trabalho("teste-dt1405", raiz=tmp_path)
    conteudo_bruto = b"<p>conteudo verificado na fonte primaria</p>"
    bruto = trab.guarda_bruto(1, conteudo_bruto, ext="html")
    trab.guarda_derivado(1, "conteudo verificado na fonte primaria\n", ext="md")
    trab.grava_linha(
        {
            "n": 1,
            "ato": "ler",
            "url": "https://exemplo.test/doc",
            "status": 200,
            "sha256": manifesto.sha256_bytes(conteudo_bruto),
            "bruto": str(bruto),
        }
    )

    relatorio = "Afirmação ancorada [m:1 «conteudo verificado»].\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO(relatorio))
    env = atos.citacoes("-", trab=trab)
    assert env["ok"] is True
    assert env["relatorio"] == "<stdin>"
    assert env["reprovou"] is False

    monkeypatch.setattr(sys, "stdin", io.StringIO("Relatório sem marcador.\n"))
    res_sem = citacoes.citacoes("-", trab)
    assert res_sem["reprovou"] is True
    assert res_sem["sem_marcador"] is True


def test_dt1405_skill_pesquisa_aponta_citacoes_e_morada_gravavel() -> None:
    skill = (HARNESS / "skills" / "pesquisa" / "SKILL.md").read_text(encoding="utf-8")
    assert "var/tmp/<ordem_id>/relatorio.md" not in skill
    assert "pesquisar verificar" not in skill
    assert "pesquisar citacoes -" in skill


# ------------------------------------------------------------------ DT 1407


def test_dt1407_trecho_preserva_indentacao_de_linhas_menos_recuadas() -> None:
    from escrita.edicao import aplicar_trecho
    from escrita.tipos import TrocaTrecho

    cabecalho = "def extrair():\n    if True:\n"
    antes = "        a = 1\n        b = 2"
    depois = (
        "        a = 1\n"
        "        b = 2\n"
        "    if False:\n"
        "        c = 3\n"
        "\n"
        "TIPOS = (1, 2)\n"
        "\n"
        "def resumo_da_rede():\n"
        "    return TIPOS\n"
    )
    res = aplicar_trecho(cabecalho + antes + "\n", TrocaTrecho(antes=antes, depois=depois))
    assert res.texto == cabecalho + depois
    assert res.ocorrencias == 1


def test_dt1407_trecho_reindenta_quando_antes_vem_sem_recuo() -> None:
    from escrita.edicao import aplicar_trecho
    from escrita.tipos import TrocaTrecho

    atual = "def f():\n    x = 1\n    y = 2\n"
    trecho = TrocaTrecho(antes="x = 1\ny = 2", depois="x = 10\ny = 20")
    res = aplicar_trecho(atual, trecho)
    assert res.texto == "def f():\n    x = 10\n    y = 20\n"


# ------------------------------------------------------------------ DT 1502


def test_dt1502_tarefas_criar_help_bate_com_parser() -> None:
    proc = subprocess.run(
        [str(HARNESS / "bin" / "tarefas"), "criar", "--help"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    saida = proc.stdout
    assert 'tarefas criar "<título>"' in saida
    assert "--desc" in saida
    assert "--desc-stdin" in saida
    assert "ideia" in saida
    assert "--registro" in saida
    assert "--incidente" in saida
    assert "--titulo" not in saida
    assert "--corpo" not in saida
