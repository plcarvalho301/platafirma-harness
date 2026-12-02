# componente: componente:verbo-ops
"""Provas de contrato dos DTs 1552, 1568, 1569 e 1570 (Políticas 0004 e 0007)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

RAIZ = Path(__file__).resolve().parents[1]
for p in (RAIZ / "lib", RAIZ / "bin", RAIZ / "testes"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from _apoio_dev import (  # noqa: E402
    SAIDA_USO,
    TAM_SHA,
    DubleMudancas,
    DublePasses,
    criar_ambiente,
    criar_forge_local,
    erro_json,
    git_teste,
)
from dev.adaptadores import AdaptadorPasses, ConfigAdaptadorPasses  # noqa: E402
from dev.forge import ConfigForge, Forge  # noqa: E402
from dev.portas import ErroDev  # noqa: E402
from suite.portao import escapar_do_portao, gravar_escape_guarda  # noqa: E402

OPS_BIN = RAIZ / "bin" / "ops"
SAIDA_DEPENDENCIA = 3


def test_dt1552_forge_destino_proibido_sai_3_citando_politica_0009(tmp_path: Path) -> None:
    bare, outro, sha = criar_forge_local(tmp_path)
    forge = Forge(ConfigForge(urls_familias={"platafirma-demo": str(bare)}))

    with pytest.raises(ErroDev) as exc_push:
        forge.empurrar_sha(outro, "platafirma-demo", sha, "main", forcar=True)
    assert exc_push.value.saida == SAIDA_DEPENDENCIA
    assert exc_push.value.codigo == "destino-proibido"
    assert "politica:0009" in exc_push.value.regra

    with pytest.raises(ErroDev) as exc_del:
        forge.apagar_ramo_remoto(outro, "platafirma-demo", "main")
    assert exc_del.value.saida == SAIDA_DEPENDENCIA
    assert exc_del.value.codigo == "destino-proibido"
    assert "politica:0009" in exc_del.value.regra


def test_dt1552_registros_ops_e_dev_alinhados_a_saida_3() -> None:
    ops_reg = yaml.safe_load((RAIZ / "registro" / "verbos" / "ops.yaml").read_text(encoding="utf-8"))
    cods_ops = {c["codigo"]: c for c in ops_reg["codigos"]}
    assert cods_ops["guarda-inconclusiva"]["saida"] == SAIDA_DEPENDENCIA
    assert "ops escapar" in cods_ops["guarda-inconclusiva"]["proximo"]

    dev_reg = yaml.safe_load((RAIZ / "registro" / "verbos" / "dev.yaml").read_text(encoding="utf-8"))
    cods_dev = {c["codigo"]: c for c in dev_reg["codigos"]}
    assert cods_dev["destino-proibido"]["saida"] == SAIDA_DEPENDENCIA
    assert "politica:0009" in cods_dev["destino-proibido"]["regra"]
    for legado in ("veredito-ausente", "guarda-recusou", "guarda-inconclusiva"):
        assert legado not in cods_dev


def test_dt1568_ops_escapar_grava_evento_aceito_por_adaptador_e_guarda_release(tmp_path: Path) -> None:
    arq_escape = tmp_path / "escapes-do-dono.jsonl"
    bin_py_dir = str(Path(sys.executable).parent)
    path_atual = os.environ.get("PATH", "/usr/bin:/bin")
    env = {
        "PATH": f"{bin_py_dir}:{path_atual}" if path_atual else bin_py_dir,
        "HOME": str(tmp_path),
        "PF_HARNESS_DIR": str(RAIZ),
        "PF_ESCAPE_REGISTRO": str(arq_escape),
        "PF_OPS_PYTHON": sys.executable,
        "PF_AJUDA_PYTHON": sys.executable,
        "PF_SUJEITO": "dono",
        "PF_CADEIRA": "ti",
        "PF_SESSAO": "sessao-1568",
    }

    # Sem motivo: recusa com saída 2 motivo-ausente
    r_sem = subprocess.run(
        [str(OPS_BIN), "escapar", "sincronizacao", "platafirma-leitor-escritor", "327ae3d09b17"],
        env=env,
        input="",
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_sem.returncode == SAIDA_USO
    err_sem = erro_json(r_sem.stderr)
    assert err_sem["codigo"] == "motivo-ausente"

    # Com motivo: grava evento JSONL aceito pelo AdaptadorPasses e pela guarda da release
    sha = "327ae3d09b170f4713d95c04077e772666f1ebae"
    r_ok = subprocess.run(
        [
            str(OPS_BIN),
            "escapar",
            "sincronizacao",
            "repositorio:platafirma-leitor-escritor",
            sha,
            "--motivo",
            "executor fora do ar na rodada",
            "--json",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_ok.returncode == 0, r_ok.stderr
    ev = json.loads(r_ok.stdout)
    assert ev["evento"] == "escape-do-dono"
    assert ev["guarda"] == "sincronizacao"
    assert ev["repositorio"] == "platafirma-leitor-escritor"
    assert ev["familia"] == "platafirma-leitor-escritor"
    assert ev["sha"] == sha
    assert arq_escape.is_file()

    # 1) AdaptadorPasses (dev) lê o escape gravado
    adapt = AdaptadorPasses(ConfigAdaptadorPasses(env=env, caminho_escape=arq_escape))
    passe = adapt.passe("sincronizacao", "platafirma-leitor-escritor", sha)
    assert passe.resultado == "escape"
    assert passe.aprovado() is True

    # 2) Guarda da release (bin/_lint/servico.py) lê o escape gravado
    from _lint.servico import _LeitorFicharioReal  # noqa: PLC0415

    leitor_f = _LeitorFicharioReal(arquivo_escapes=arq_escape)
    decisoes = leitor_f.decisoes_do_dono("platafirma-leitor-escritor", sha)
    assert len(decisoes) == 1
    assert decisoes[0]["guarda"] == "sincronizacao"
    assert decisoes[0]["tipo"] == "escape-do-dono"


def test_dt1568_portao_escapar_inclui_guarda_e_sha(tmp_path: Path) -> None:
    arq_escape = tmp_path / "escapes-portao.jsonl"
    ev = escapar_do_portao(
        "platafirma-leitor-escritor",
        motivo="escape via portao",
        guarda="subida",
        sha="abcdef1234567890",
        registro=arq_escape,
    )
    assert ev["guarda"] == "subida"
    assert ev["sha"] == "abcdef1234567890"
    assert ev["familia"] == "platafirma-leitor-escritor"

    ev2 = gravar_escape_guarda(
        "release",
        "platafirma-harness",
        "1234567abcdef",
        motivo="escape release",
        registro=arq_escape,
    )
    assert ev2["guarda"] == "release"
    assert ev2["sha"] == "1234567abcdef"


def test_dt1570_conflito_rebase_retoma_apos_dev_gravar_e_dev_retirar_sem_git_add(tmp_path: Path) -> None:
    bare, outro, _ = criar_forge_local(tmp_path, arquivo_inicial="notas.txt", conteudo_inicial="linha 1\n")
    mud, passes = DubleMudancas(), DublePasses()
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)}, mudancas=mud, passes=passes)

    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4511"])[0] == 0
    wt = amb.bancada_dir / "wt" / "platafirma-demo" / "4511"
    (wt / "notas.txt").write_text("linha 1\nlinha card\n", encoding="utf-8")
    assert amb.rodar(["commitar", "bancada", "platafirma-demo", "4511", "notas.txt"], stdin_texto="feat: card")[0] == 0

    (outro / "notas.txt").write_text("linha 1\nlinha main\n", encoding="utf-8")
    git_teste(outro, "add", "notas.txt")
    git_teste(outro, "commit", "-m", "chore: main")
    git_teste(outro, "push", "origin", "main")

    # Entra em conflito
    rc_c, _, err_c = amb.rodar(["sincronizar", "bancada", "platafirma-demo", "4511"])
    assert rc_c == SAIDA_USO
    assert erro_json(err_c)["codigo"] == "conflito"

    # Editar mantendo marcador ainda recusa em dev sincronizar
    assert amb.rodar(
        ["gravar", "bancada", "platafirma-demo", "4511", "notas.txt"],
        stdin_texto="<<<<<<< HEAD\nlinha main\n=======\nlinha card\n>>>>>>> card\n",
    )[0] == 0
    rc_m, _, err_m = amb.rodar(["sincronizar", "bancada", "platafirma-demo", "4511"])
    assert rc_m == SAIDA_USO
    assert erro_json(err_m)["codigo"] == "conflito"

    # Remover marcadores via dev gravar (sem git add manual!) destrava dev sincronizar
    assert amb.rodar(
        ["gravar", "bancada", "platafirma-demo", "4511", "notas.txt"],
        stdin_texto="linha 1\nlinha main\nlinha card\n",
    )[0] == 0
    rc_ok, out_ok, err_ok = amb.rodar(["sincronizar", "bancada", "platafirma-demo", "4511"])
    assert rc_ok == 0, err_ok
    assert len(out_ok.splitlines()[0]) == TAM_SHA
    assert (wt / "notas.txt").read_text(encoding="utf-8") == "linha 1\nlinha main\nlinha card\n"


def test_dt1609_venv_de_teste_aceita_projeto_sem_grupo_dev(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Projeto sem `[dependency-groups].dev` (como `testes/analise`) sincroniza sem `--group dev`."""
    from suite import esteira as esteira_mod

    proj_sem_dev = tmp_path / "analise"
    proj_sem_dev.mkdir()
    (proj_sem_dev / "pyproject.toml").write_text(
        '[project]\nname = "testes-analise"\nversion = "1"\ndependencies = ["pytest>=8"]\n',
        encoding="utf-8",
    )
    (proj_sem_dev / "uv.lock").write_text("version = 1\n", encoding="utf-8")

    proj_com_dev = tmp_path / "harness"
    proj_com_dev.mkdir()
    (proj_com_dev / "pyproject.toml").write_text(
        '[project]\nname = "venv-harness"\nversion = "0"\n[dependency-groups]\ndev = ["pytest>=8"]\n',
        encoding="utf-8",
    )
    (proj_com_dev / "uv.lock").write_text("version = 1\n", encoding="utf-8")

    cache_venvs = tmp_path / "venvs-cache"
    monkeypatch.setenv("PF_ESTEIRA_VENVS", str(cache_venvs))
    monkeypatch.setattr(esteira_mod.shutil, "which", lambda _n: "/usr/local/bin/uv")

    cmds: list[list[str]] = []

    def _fake_run(cmd: list[str], *, env: dict[str, str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        cmds.append(list(cmd))
        venv_tmp = Path(env["UV_PROJECT_ENVIRONMENT"])
        (venv_tmp / "bin").mkdir(parents=True, exist_ok=True)
        (venv_tmp / "bin" / "pytest").write_text("#!/bin/sh\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(esteira_mod.subprocess, "run", _fake_run)

    dest_sem = esteira_mod.venv_de_teste(proj_sem_dev)
    assert (dest_sem / "bin" / "pytest").exists()
    assert "--group" not in cmds[0]

    dest_com = esteira_mod.venv_de_teste(proj_com_dev)
    assert (dest_com / "bin" / "pytest").exists()
    assert "--group" in cmds[1] and "dev" in cmds[1]

    # Projeto sem grupo dev cujo venv sincronizado nao produz pytest ainda falha como nao medido.
    proj_sem_pytest = tmp_path / "sem-pytest"
    proj_sem_pytest.mkdir()
    (proj_sem_pytest / "pyproject.toml").write_text(
        '[project]\nname = "sem-pytest"\nversion = "1"\ndependencies = []\n',
        encoding="utf-8",
    )
    (proj_sem_pytest / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    monkeypatch.setattr(
        esteira_mod.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, "", ""),
    )
    with pytest.raises(esteira_mod.FalhaUnidade, match="venv-de-teste:sem-pytest"):
        esteira_mod.venv_de_teste(proj_sem_pytest)
