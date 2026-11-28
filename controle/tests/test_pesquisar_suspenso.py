# componente: componente:verbo-pesquisar
"""O verbo pesquisar fica fora do ar por ordem do dono (27/11/2026).

Todo ato válido recusa com exit 4 e causa `verbo-suspenso`, antes de carregar o pacote `pesquisa`,
tocar a rede ou criar pasta de trabalho. Pedidos de ajuda (`--help`) saem 0 e recusas de forma
(`ato-desconhecido`, `flag-desconhecida`) saem 2 pelo despachante comum, também sem tocar rede nem
criar pasta de trabalho.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[2]
VERBO = RAIZ / "bin" / "pesquisar"
ATOS = (
    "consultar",
    "resolver",
    "ler",
    "percorrer",
    "coletar",
    "historico",
    "manifesto",
    "exportar",
    "citacoes",
    "saude",
)


@pytest.mark.parametrize("ato", ATOS)
def test_todo_ato_recusa_antes_de_rede_e_disco(ato, tmp_path):
    pasta = tmp_path / "pesquisa"
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "PF_PESQUISA_DIR": str(pasta)}
    r = subprocess.run([sys.executable, str(VERBO), ato, "https://example.org"],
                       capture_output=True, text=True, env=env, timeout=30)
    assert r.returncode == 4, r.stderr
    saida = json.loads(r.stdout)
    assert saida["ok"] is False
    assert saida["causa"] == "verbo-suspenso"
    assert saida["tipo"] == "dado"
    assert "fora do ar" in r.stderr
    assert not pasta.exists()


def test_ajuda_e_recusa_de_uso_nao_tocam_rede_nem_disco(tmp_path):
    pasta = tmp_path / "pesquisa"
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "PF_PESQUISA_DIR": str(pasta)}

    r_help = subprocess.run([sys.executable, str(VERBO), "--help"],
                            capture_output=True, text=True, env=env, timeout=30)
    assert r_help.returncode == 0, r_help.stderr
    assert "uso: pesquisar <ato>" in r_help.stdout
    assert not pasta.exists()

    r_ato_help = subprocess.run([sys.executable, str(VERBO), "consultar", "--help"],
                                capture_output=True, text=True, env=env, timeout=30)
    assert r_ato_help.returncode == 0, r_ato_help.stderr
    assert "uso: pesquisar consultar" in r_ato_help.stdout
    assert not pasta.exists()

    r_ver = subprocess.run([sys.executable, str(VERBO), "verificar", "relatorio.md"],
                           capture_output=True, text=True, env=env, timeout=30)
    assert r_ver.returncode == 2
    assert r_ver.stdout == ""
    erro_ver = json.loads(r_ver.stderr.strip().splitlines()[-1])["erro"]
    assert erro_ver["codigo"] == "ato-desconhecido"
    assert erro_ver["proximo"] == "pesquisar citacoes relatorio.md"
    assert not pasta.exists()
