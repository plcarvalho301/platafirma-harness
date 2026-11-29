# componente: componente:abertura
"""Regressão dos DTs 1397 (monta-sessao) e 1400 (repo abrir sobre sessão viva)."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
HARNESS_LIB = RAIZ / "lib"
BIN_REPO = RAIZ / "bin" / "repo"


def _criar_casa_minima(tmp_path: Path) -> Path:
    base = tmp_path / "casa"
    (base / "instancias" / "persona").mkdir(parents=True)
    (base / "instancias" / "cultura").mkdir(parents=True)
    (base / "instancias" / "chapeu").mkdir(parents=True)
    (base / "instancias" / "persona" / "engenharia.md").write_text(
        "# Engenharia\n\nEntidade: persona\n\n## Nomes\n\n- cadeira **engenharia**: desenvolvimento\n",
        encoding="utf-8",
    )
    (base / "instancias" / "cultura" / "da-casa.md").write_text(
        "# Cultura\n\nEntidade: cultura\n\n## Premissas\n\nTexto de premissas.\n",
        encoding="utf-8",
    )
    (base / "instancias" / "chapeu" / "back-end.md").write_text(
        "# Back-end\n\nEntidade: chapeu\n",
        encoding="utf-8",
    )
    return base


def _rodar_abertura_abrir(payload: dict, base: Path) -> tuple[dict, int]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(HARNESS_LIB)
    env["PF_CASA_RAIZ"] = str(base)
    proc = subprocess.run(
        [sys.executable, "-m", "abertura", "abrir"],
        input=json.dumps({**payload, "base": str(base), "sem_valkey": True}),
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
        check=False,
    )
    return json.loads(proc.stdout), proc.returncode


# --- DT 1397: resposta de sucesso de monta_sessao omite o campo `cadeiras` ---


def test_dt1397_sucesso_omite_cadeiras(tmp_path: Path) -> None:
    base = _criar_casa_minima(tmp_path)
    saida, rc = _rodar_abertura_abrir({"cadeira": "engenharia", "pergunta": "teste"}, base)
    assert rc == 0, saida
    assert saida["ok"] is True
    assert saida["cadeira"] == "engenharia"
    assert "cadeiras" not in saida


def test_dt1397_cadeira_ausente_mantem_cadeiras(tmp_path: Path) -> None:
    base = _criar_casa_minima(tmp_path)
    saida, rc = _rodar_abertura_abrir({"pergunta": "teste"}, base)
    assert rc == 2
    assert saida["ok"] is False
    assert saida["codigo"] == "cadeira-ausente"
    assert isinstance(saida.get("cadeiras"), list)
    assert any(c.get("cadeira") == "engenharia" for c in saida["cadeiras"])


def test_dt1397_cadeira_desconhecida_mantem_cadeiras(tmp_path: Path) -> None:
    base = _criar_casa_minima(tmp_path)
    saida, rc = _rodar_abertura_abrir({"cadeira": "nao-existe", "pergunta": "teste"}, base)
    assert rc == 2
    assert saida["ok"] is False
    assert saida["codigo"] == "persona-ausente"
    assert isinstance(saida.get("cadeiras"), list)
    assert any(c.get("cadeira") == "engenharia" for c in saida["cadeiras"])


# --- DT 1400: recusa de sessão viva informa que grupo e setgid já foram aplicados ---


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
