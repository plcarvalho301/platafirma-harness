# -*- coding: utf-8 -*-
"""Contrato do estágio 4 de `release promover` (DT 1517).

A entrega vai direto à main sem PR no GitHub; o estágio 4 não busca PR via `gh`
nem tenta comentar ou mover story para `entregue`. O fechamento da story fica
explícito por `tarefas mover <story> entregue` pela cadeira executora.
O estágio 5 (registro do deploy via `tarefas api-corpo POST /deploys`) segue ativo.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "bin" / "ops"

LOCK_SEM_DEP = "# fixture: venv vazio, sem dependência\n"
URL_FAKE = "https://github.com/exemplo/fixture.git"


def _python_de_sistema() -> str:
    casa = str(Path.home())
    for candidato in ("/usr/bin/python3.12", "/usr/bin/python3", sys.executable):
        if candidato and os.path.isabs(candidato) and os.access(candidato, os.X_OK) \
                and not candidato.startswith(casa):
            return candidato
    pytest.skip("nenhum python de sistema fora do HOME para construir venv de fixture")


def _git(cwd: Path, *args: str, env=None) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True, env=env)


def _escreve(base: Path, rel: str, texto: str) -> None:
    caminho = base / rel
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(texto, encoding="utf-8", newline="\n")


def _commit(wt: Path, msg: str, env=None) -> str:
    _git(wt, "add", "-A", env=env)
    _git(wt, "commit", "-q", "-m", msg, env=env)
    r = subprocess.run(["git", "-C", str(wt), "rev-parse", "HEAD"],
                        capture_output=True, text=True, check=True, env=env)
    return r.stdout.strip()


class Ambiente:
    def __init__(self, tmp_path: Path, python_exe: str):
        self.tmp = tmp_path
        self.wt = tmp_path / "wt" / "fixture"
        self.forge = tmp_path / "forge" / "fixture.git"
        self.wt.mkdir(parents=True)
        self.forge.parent.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "--bare", str(self.forge)],
                        check=True, capture_output=True)

        gitconfig = tmp_path / "gitconfig"
        gitconfig.write_text(
            f'[url "{self.forge}"]\n    insteadOf = {URL_FAKE}\n', encoding="utf-8")

        stub_bin = tmp_path / "stub-bin"
        stub_bin.mkdir()
        self.tarefas_log = tmp_path / "tarefas.log"
        self.gh_log = tmp_path / "gh.log"

        acervo_stub = stub_bin / "acervo"
        acervo_stub.write_text(
            "#!/usr/bin/env bash\n"
            "if [ \"$1\" = ler ] && [ \"$2\" = casa ] && [ \"$3\" = stack ]; then echo '[]'; exit 0; fi\n"
            "exit 1\n", encoding="utf-8")
        acervo_stub.chmod(0o755)

        gh_stub = stub_bin / "gh"
        gh_stub.write_text(
            "#!/usr/bin/env bash\n"
            "printf 'GH: %s\\n' \"$*\" >> \"$GH_LOG\"\n"
            "exit 1\n", encoding="utf-8")
        gh_stub.chmod(0o755)

        tarefas_stub = stub_bin / "tarefas"
        tarefas_stub.write_text(
            "#!/usr/bin/env bash\n"
            "{\n"
            "  printf 'ARGS: %s\\n' \"$*\"\n"
            "  printf -- '---\\n'\n"
            "} >> \"$TAREFAS_LOG\"\n"
            "exit \"${TAREFAS_RC:-0}\"\n", encoding="utf-8")
        tarefas_stub.chmod(0o755)

        _git(self.wt, "init", "-q", "-b", "main")
        _git(self.wt, "config", "user.name", "fixture")
        _git(self.wt, "config", "user.email", "fixture@test.local")
        _escreve(self.wt, "lock.txt", LOCK_SEM_DEP)
        self.sha1 = _commit(self.wt, "fixture inicial")
        _git(self.wt, "remote", "add", "origin", str(self.forge))
        _git(self.wt, "push", "-q", "-u", "origin", "main")

        self.env = dict(os.environ)
        self.env["PF_RELEASE_RAIZ"] = str(tmp_path / "opt")
        self.env["PLATAFIRMA_INSTANCIA"] = str(tmp_path / "srv")
        self.env["PLATAFIRMA_FAMILIAS"] = str(tmp_path / "familias.json")
        from _olaria_local import subir_olaria_local

        self._srv_olaria, env_olaria = subir_olaria_local()
        self.env.update(env_olaria)
        self.env["PLATAFIRMA_VENVS"] = str(tmp_path / "venvs.json")
        self.env["PLATAFIRMA_PYTHON"] = python_exe
        self.env["PF_RELEASE_PORTA"] = "0"
        self.env["GIT_CONFIG_GLOBAL"] = str(gitconfig)
        self.env["TAREFAS_LOG"] = str(self.tarefas_log)
        self.env["GH_LOG"] = str(self.gh_log)
        Path(self.env["PLATAFIRMA_FAMILIAS"]).write_text(
            json.dumps({"fixture": URL_FAKE}), encoding="utf-8")
        Path(self.env["PLATAFIRMA_VENVS"]).write_text(
            json.dumps({"fx": {"familia": "fixture", "lock": "lock.txt"}}), encoding="utf-8")
        self.env["PATH"] = f"{stub_bin}{os.pathsep}" + self.env.get("PATH", "")

    def run(self, *args: str, tarefas_rc: int = 0) -> subprocess.CompletedProcess:
        env = dict(self.env)
        env["TAREFAS_RC"] = str(tarefas_rc)
        return subprocess.run([str(SCRIPT), *args], env=env,
                               capture_output=True, text=True, timeout=90)


@pytest.fixture()
def amb(tmp_path):
    return Ambiente(tmp_path, _python_de_sistema())


def test_dt1517_estagio_card_nao_busca_pr_nem_move_story(amb):
    r = amb.run("promover", "fixture")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "tarefas mover <story> entregue" in r.stdout
    assert "ramo do PR" not in r.stdout
    assert not amb.gh_log.exists(), f"promover não deve chamar gh: {amb.gh_log.read_text()}"
    log = amb.tarefas_log.read_text(encoding="utf-8")
    assert "ARGS: ler " not in log
    assert "ARGS: comentar " not in log
    assert "ARGS: mover " not in log
    assert "ARGS: api-corpo POST /deploys" in log
    assert r.stdout.strip().splitlines()[-1] == amb.sha1


def test_promover_registra_deploy_no_rastreador(amb):
    # DT 129: release promover registra o deploy via tarefas api-corpo POST /deploys; falha nao trava
    r = amb.run("promover", "fixture", tarefas_rc=1)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "deploy:    AVISO" in (r.stdout + r.stderr), f"STDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}"
    assert "ARGS: api-corpo POST /deploys" in amb.tarefas_log.read_text(encoding="utf-8")
