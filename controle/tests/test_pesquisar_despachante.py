# componente: componente:verbo-pesquisar
"""O despachante do pesquisar atende ajuda e recusa de forma sem tocar rede nem disco.

O verbo voltou ao ar por ordem do dono (29/11/2026, card 4523), com o risco da coleta sem
isolamento aceito. Pedidos de ajuda (`--help`) saem 0 e recusas de forma (`ato-desconhecido`,
`flag-desconhecida`) saem 2 pelo despachante comum, antes de carregar o pacote `pesquisa`, tocar
a rede ou criar pasta de trabalho. Nenhum ato recusa mais com a causa `verbo-suspenso`.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
VERBO = RAIZ / "bin" / "pesquisar"


def test_ato_nao_recusa_por_suspensao(tmp_path):
    pasta = tmp_path / "pesquisa"
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "PF_PESQUISA_DIR": str(pasta)}
    r = subprocess.run([sys.executable, str(VERBO), "consultar", "--flag-que-nao-existe"],
                       capture_output=True, text=True, env=env, timeout=30)
    assert r.returncode == 2, r.stderr
    assert "verbo-suspenso" not in r.stdout
    assert "verbo-suspenso" not in r.stderr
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
