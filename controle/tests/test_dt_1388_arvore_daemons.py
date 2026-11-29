"""Regressões do DT #1388: árvore root:root imutável dos daemons leitor e escritor."""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
DEPLOY_DIR = RAIZ / "deploy-harness"
SCRIPT = DEPLOY_DIR / "setup-arvore-daemons.py"


def _carregar_setup():
    spec = importlib.util.spec_from_file_location("setup_arvore_daemons", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["setup_arvore_daemons"] = mod
    spec.loader.exec_module(mod)
    return mod


def _montar_arvore_valida(tmp_path: Path, raiz_padrao: str) -> tuple[Path, Path]:
    daemons = tmp_path / "daemons"
    systemd = tmp_path / "systemd"
    systemd.mkdir()

    cur_h = daemons / "current" / "harness"
    (cur_h / "lib" / "escrita").mkdir(parents=True)
    (cur_h / "lib" / "leitura").mkdir(parents=True)
    (cur_h / "registro").mkdir(parents=True)
    (cur_h / "registro" / "escrita.yaml").write_text("versao: 1\n", encoding="utf-8")
    (cur_h / "registro" / "vista-alcance.yaml").write_text("versao: 1\n", encoding="utf-8")

    cur_c = daemons / "current" / "core"
    (cur_c / "acesso").mkdir(parents=True)

    py_bin = daemons / "current" / "venv" / "harness" / "bin" / "python"
    py_bin.parent.mkdir(parents=True)
    py_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    py_bin.chmod(0o555)

    for nome in ("escritor.service", "leitor.service", "leitor-extrator@.service"):
        texto = (DEPLOY_DIR / nome).read_text(encoding="utf-8").replace(raiz_padrao, str(daemons))
        (systemd / nome).write_text(texto, encoding="utf-8")

    for p in [daemons, *daemons.rglob("*")]:
        if p.is_dir():
            p.chmod(0o755)
        elif p.name != "python":
            p.chmod(0o444)
    return daemons, systemd


def _criar_espelho_com_ramo_fora(tmp_path: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "trabalho"
    esp = tmp_path / "espelho.git"
    repo.mkdir()
    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Teste",
        "GIT_AUTHOR_EMAIL": "teste@local",
        "GIT_COMMITTER_NAME": "Teste",
        "GIT_COMMITTER_EMAIL": "teste@local",
    }

    def _git(*args: str, cwd: Path = repo) -> str:
        r = subprocess.run(["git", *args], cwd=cwd, env=git_env, capture_output=True, text=True, timeout=30, check=True)
        return r.stdout.strip()

    _git("init", "-b", "main")
    (repo / "a.txt").write_text("v1\n", encoding="utf-8")
    _git("add", "a.txt")
    _git("commit", "-m", "base")
    sha_main = _git("rev-parse", "HEAD")

    _git("checkout", "-b", "ramo-fora")
    (repo / "b.txt").write_text("fora\n", encoding="utf-8")
    _git("add", "b.txt")
    _git("commit", "-m", "nao mesclado")
    sha_fora = _git("rev-parse", "HEAD")

    _git("clone", "--bare", str(repo), str(esp), cwd=tmp_path)
    return esp, sha_main, sha_fora


def test_dt1388_unidades_da_release_apontam_para_arvore_root_de_daemons() -> None:
    mod = _carregar_setup()
    raiz = mod._DAEMONS_RAIZ_PADRAO
    for nome in ("escritor.service", "leitor.service", "leitor-extrator@.service"):
        texto = (DEPLOY_DIR / nome).read_text(encoding="utf-8")
        assert f"Environment=PYTHONPATH={raiz}/current/harness/lib" in texto, nome
        assert f"ExecStart={raiz}/current/venv/harness/bin/python " in texto, nome
    esc = (DEPLOY_DIR / "escritor.service").read_text(encoding="utf-8")
    assert f"Environment=PF_PDP_DIR={raiz}/current/core/acesso" in esc
    assert f"Environment=PF_RELEASE_CURRENT={raiz}/current" in esc


def test_dt1388_instalacao_recusa_sem_root(tmp_path: Path, monkeypatch, capsys) -> None:
    mod = _carregar_setup()
    monkeypatch.setattr(os, "geteuid", lambda: 1001)
    cfg = mod.ConfigDaemons(
        daemons_raiz=tmp_path / "daemons",
        systemd_dir=tmp_path / "systemd",
        remote_base="https://invalido.local",
    )
    rc = mod.rodar_instalar(cfg, harness_sha="", core_sha="", venv_origem="")
    assert rc == 4
    assert "root" in capsys.readouterr().err.lower()
    assert not (tmp_path / "daemons").exists()


def test_dt1388_verificar_ancestral_recusa_commit_fora_de_main(tmp_path: Path) -> None:
    mod = _carregar_setup()
    esp, sha_main, sha_fora = _criar_espelho_com_ramo_fora(tmp_path)

    rc_ok, sha_ok, err_ok = mod.verificar_ancestral_main(esp, sha_main)
    assert rc_ok == 0
    assert sha_ok == sha_main
    assert err_ok == ""

    rc_bad, _, err_bad = mod.verificar_ancestral_main(esp, sha_fora)
    assert rc_bad == 4
    assert "não descende" in err_bad


def test_dt1388_check_detecta_arvore_conforme_e_divergencias(tmp_path: Path) -> None:
    mod = _carregar_setup()
    daemons, systemd = _montar_arvore_valida(tmp_path, mod._DAEMONS_RAIZ_PADRAO)
    env = {
        **os.environ,
        "PF_DAEMONS_RAIZ": str(daemons),
        "PF_SYSTEMD_DIR": str(systemd),
        "PF_CHECK_SEM_DONO": "1",
    }

    r_ok = subprocess.run(
        [sys.executable, str(SCRIPT), "--check"],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert r_ok.returncode == 0, r_ok.stdout + r_ok.stderr
    assert "conforme:" in r_ok.stdout

    cfg_arq = daemons / "current" / "harness" / "registro" / "escrita.yaml"
    cfg_arq.chmod(0o664)
    r_grav = subprocess.run(
        [sys.executable, str(SCRIPT), "--check"],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert r_grav.returncode == 1
    assert "escrita.yaml" in r_grav.stdout
    cfg_arq.chmod(0o444)

    esc = systemd / "escritor.service"
    esc.write_text(
        esc.read_text(encoding="utf-8").replace(str(daemons), str(tmp_path / "release-claudinho")),
        encoding="utf-8",
    )
    r_unit = subprocess.run(
        [sys.executable, str(SCRIPT), "--check"],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert r_unit.returncode == 1
    assert "escritor.service" in r_unit.stdout
