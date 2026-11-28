# componente: componente:verbo-acervo
"""Ajuda do ato custa só o catálogo pertinente (#2856 linha 502; régua #4485)."""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2]


def test_help_do_balde_e_curto_e_ajuda_continua_completa():
    def run(*args):
        return subprocess.run(
            ["bash", str(ROOT / "bin/acervo"), *args],
            text=True,
            capture_output=True,
            check=False,
        )

    curto = run("balde", "--help")
    completo = run("--ajuda")
    assert curto.returncode == completo.returncode == 0
    assert "acervo balde" in curto.stdout
    assert "espelhar" not in curto.stdout
    assert "espelhar" in completo.stdout
    assert len(curto.stdout.encode()) < len(completo.stdout.encode()) / 4
