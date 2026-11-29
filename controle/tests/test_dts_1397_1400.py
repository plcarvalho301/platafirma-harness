# componente: componente:verbo-repo
"""Regressão do DT 1400 (`repo abrir` sobre sessão viva; DT 1397 migrou para `platafirma-porta`)."""
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
BIN_REPO = RAIZ / "bin" / "repo"


def test_dt1400_recusa_sessao_viva_informa_grupo_e_setgid(tmp_path: Path) -> None:
    bancada = tmp_path / "bancada"
    wt = bancada / "wt" / "platafirma-harness" / "engenharia" / "4442-leitor"
    wt.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(wt)], timeout=15, check=True)
    (wt / ".git" / "pf-sessao-viva").write_text("sessao-antiga\t2026-11-25T10:00:00Z\n", encoding="utf-8")
    os.chmod(wt, 0o700)

    trecho = BIN_REPO.read_text(encoding="utf-8")
    assert "grupo $grupo e setgid já aplicados" in trecho

    script = f"""
set -euo pipefail
BANCADA={str(bancada)!r}
GIT=git
PF_SESSAO=sessao-nova
PF_ESCRITA_GRUPO=grupo-teste-escrita
morre() {{ printf '%s\\n' "$1" >&2; exit "${{2:-1}}"; }}
eval "$(awk '/^prepara_bancada_escritor\\(\\) \\{{/ {{p=1}} p {{print}} p && /^\\}}$/ {{p=0}}' {str(BIN_REPO)!r})"
eval "$(awk '/^_git_dir_de\\(\\) \\{{/ {{p=1}} p {{print}} p && /^\\}}$/ {{p=0}}' {str(BIN_REPO)!r})"
eval "$(awk '/^_marca_sessao_ler\\(\\) \\{{/ {{p=1}} p {{print}} p && /^\\}}$/ {{p=0}}' {str(BIN_REPO)!r})"
eval "$(awk '/^_marca_sessao_escrever\\(\\) \\{{/ {{p=1}} p {{print}} p && /^\\}}$/ {{p=0}}' {str(BIN_REPO)!r})"
eval "$(awk '/^guarda_sessao_viva\\(\\) \\{{/ {{p=1}} p {{print}} p && /^\\}}$/ {{p=0}}' {str(BIN_REPO)!r})"
guarda_sessao_viva {str(wt)!r} 0
"""
    proc = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 4, proc.stderr
    assert "pasta de sessão viva" in proc.stderr
    assert "grupo grupo-teste-escrita e setgid já aplicados" in proc.stderr
    assert "--assumir" in proc.stderr
    assert bool(wt.stat().st_mode & stat.S_ISGID)
