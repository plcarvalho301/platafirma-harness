# componente: componente:verbo-repo
"""Testes do saneamento e da trava de pacotes do verbo `dev` (#4499.t3).

Inclui caracterização contra `bin/repo sanear --relatar` antes de provar a mesma
decisão no `dev sanear`, além de todos os estados de bancada, clone, ramo e trava.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
LIB = RAIZ / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

from dev.borda import ContextoChamadaDev, executar_chamada
from dev.forge import ConfigForge, Forge

_TIMEOUT_GIT_TESTE_S = 30
_SAIDA_USO = 2
_SAIDA_INDETERMINAVEL = 5
_DIAS_ANTIGO = 15
_SEGUNDOS_DIA = 86400
_ENV_GIT_TESTE = {
    "GIT_AUTHOR_NAME": "Teste Dev",
    "GIT_AUTHOR_EMAIL": "teste@platafirma.interno",
    "GIT_COMMITTER_NAME": "Teste Dev",
    "GIT_COMMITTER_EMAIL": "teste@platafirma.interno",
}


def _git(cwd: Path, *args: str, env_extra: dict[str, str] | None = None) -> str:
    env = {**os.environ, **_ENV_GIT_TESTE}
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
        env=env,
        timeout=_TIMEOUT_GIT_TESTE_S,
    )
    return proc.stdout.strip()


def _criar_forge(tmp_path: Path) -> tuple[Path, Path, str]:
    bare = tmp_path / "forge" / "platafirma-demo.git"
    bare.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "--bare", "--initial-branch=main", str(bare)], check=True, capture_output=True, timeout=_TIMEOUT_GIT_TESTE_S)
    semente = tmp_path / "semente"
    subprocess.run(["git", "clone", str(bare), str(semente)], check=True, capture_output=True, timeout=_TIMEOUT_GIT_TESTE_S)
    _git(semente, "checkout", "-b", "main")
    (semente / "README.md").write_text("# demo\n", encoding="utf-8")
    _git(semente, "add", "README.md")
    _git(semente, "commit", "-m", "chore: base")
    _git(semente, "push", "-u", "origin", "main")
    return bare, semente, _git(semente, "rev-parse", "HEAD")


def _rodar(
    argv: list[str],
    *,
    bdir: Path,
    forge: Forge,
    stdin_texto: str = "",
    env_extra: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    env = {**os.environ, **_ENV_GIT_TESTE, "PLATAFIRMA_BANCADA": str(bdir), "PF_CADEIRA": "engenharia"}
    if env_extra:
        env.update(env_extra)
    rc = executar_chamada(
        argv,
        ContextoChamadaDev(
            stdin=io.StringIO(stdin_texto),
            stdout=out,
            stderr=err,
            env=env,
            forge=forge,
            arvore=RAIZ,
        ),
    )
    return rc, out.getvalue(), err.getvalue()


def _erro_json(stderr: str) -> dict[str, str]:
    linhas = [ln for ln in stderr.splitlines() if ln.strip()]
    return json.loads(linhas[-1])["erro"]


def test_caracterizacao_sanear_relatar_repo_e_dev(tmp_path: Path) -> None:
    """Caracteriza o `bin/repo sanear --relatar` de hoje e comprova paridade no `dev sanear --relatar`."""
    bare, _, _ = _criar_forge(tmp_path)
    forge = Forge(ConfigForge(urls_familias={"platafirma-demo": str(bare)}))
    bdir = tmp_path / "bancada"

    assert _rodar(["abrir", "bancada", "platafirma-demo", "101"], bdir=bdir, forge=forge)[0] == 0
    wt_viva = bdir / "wt" / "platafirma-demo" / "engenharia" / "101"
    (wt_viva / "ativo.txt").write_text("em curso\n", encoding="utf-8")
    assert _rodar(["commitar", "bancada", "platafirma-demo", "101", "ativo.txt"], bdir=bdir, forge=forge, stdin_texto="feat: ativo")[0] == 0

    env_repo = {**os.environ, "PLATAFIRMA_BANCADA": str(bdir), "PF_CADEIRA": "engenharia"}
    proc_repo = subprocess.run(
        [str(RAIZ / "bin" / "repo"), "sanear", "platafirma-demo", "--relatar"],
        capture_output=True,
        text=True,
        check=False,
        env=env_repo,
        timeout=_TIMEOUT_GIT_TESTE_S,
    )
    assert proc_repo.returncode == 0
    assert "viva" in proc_repo.stdout
    assert wt_viva.exists()

    rc_dev, out_dev, err_dev = _rodar(["sanear", "platafirma-demo", "--relatar"], bdir=bdir, forge=forge)
    assert rc_dev == 0, err_dev
    assert "viva" in out_dev
    assert wt_viva.exists()


def test_sanear_preserva_viva_recolhe_entregue_com_resgate_destaca_cache_e_limpa_remoto(tmp_path: Path) -> None:
    bare, semente, _ = _criar_forge(tmp_path)
    forge = Forge(ConfigForge(urls_familias={"platafirma-demo": str(bare)}))
    bdir = tmp_path / "bancada"

    assert _rodar(["abrir", "bancada", "platafirma-demo", "100"], bdir=bdir, forge=forge)[0] == 0
    wt_viva = bdir / "wt" / "platafirma-demo" / "engenharia" / "100"
    (wt_viva / "viva.txt").write_text("trabalho ativo\n", encoding="utf-8")
    assert _rodar(["commitar", "bancada", "platafirma-demo", "100", "viva.txt"], bdir=bdir, forge=forge, stdin_texto="feat: viva")[0] == 0

    assert _rodar(["abrir", "bancada", "platafirma-demo", "200"], bdir=bdir, forge=forge)[0] == 0
    wt_entregue = bdir / "wt" / "platafirma-demo" / "engenharia" / "200"
    (wt_entregue / "entregue.txt").write_text("ok\n", encoding="utf-8")
    assert _rodar(["commitar", "bancada", "platafirma-demo", "200", "entregue.txt"], bdir=bdir, forge=forge, stdin_texto="feat: entregue")[0] == 0
    sha_200 = _git(wt_entregue, "rev-parse", "HEAD")
    _git(wt_entregue, "push", "--no-verify", str(bare), f"{sha_200}:refs/heads/main")
    (wt_entregue / "sobra-200.txt").write_text("nao perder\n", encoding="utf-8")

    base = bdir / "platafirma-demo"
    _git(base, "checkout", "-b", "preso-no-cache")

    _git(semente, "checkout", "-b", "engenharia/velho")
    (semente / "velho.txt").write_text("antigo\n", encoding="utf-8")
    _git(semente, "add", "velho.txt")
    antigo_ts = str(int(time.time()) - _DIAS_ANTIGO * _SEGUNDOS_DIA)
    _git(semente, "commit", "-m", "chore: velho", env_extra={"GIT_AUTHOR_DATE": f"{antigo_ts} +0000", "GIT_COMMITTER_DATE": f"{antigo_ts} +0000"})
    _git(semente, "push", "origin", "engenharia/velho")

    rc, out_rel, err = _rodar(["sanear", "platafirma-demo", "--relatar"], bdir=bdir, forge=forge)
    assert rc == 0, err
    assert out_rel.splitlines()[0].startswith("relato:")
    assert wt_entregue.exists()

    rc, out, err = _rodar(["sanear", "platafirma-demo", "--json"], bdir=bdir, forge=forge)
    assert rc == 0, err
    dados = json.loads(out)
    assert dados["removidas"] == 1
    assert dados["caches_destacados"] == 1
    assert dados["remotos_apagados"] == 1
    assert wt_viva.exists()
    assert not wt_entregue.exists()
    refs_forge = _git(bare, "for-each-ref", "--format=%(refname:short)", "refs/heads/").splitlines()
    assert any(r.startswith("wip/engenharia/200-") for r in refs_forge)
    assert "engenharia/velho" not in refs_forge
    assert "main" in refs_forge


def test_sanear_move_orfa_e_sinaliza_corrompido(tmp_path: Path) -> None:
    bare, _, _ = _criar_forge(tmp_path)
    forge = Forge(ConfigForge(urls_familias={"platafirma-demo": str(bare)}))
    bdir = tmp_path / "bancada"

    assert _rodar(["abrir", "bancada", "platafirma-demo", "300"], bdir=bdir, forge=forge)[0] == 0
    orfa = bdir / "wt" / "platafirma-demo" / "engenharia" / "999-orfa"
    orfa.mkdir(parents=True)
    (orfa / ".git").write_text("gitdir: /caminho/que/nao/existe\n", encoding="utf-8")
    (orfa / "nota.txt").write_text("precioso\n", encoding="utf-8")

    rc, out, err = _rodar(["sanear", "platafirma-demo", "--json"], bdir=bdir, forge=forge)
    assert rc == 0, err
    assert json.loads(out)["orfas_movidas"] == 1
    salvas = list((bdir / "wt" / ".orfas").glob("platafirma-demo-engenharia-999-orfa-*"))
    assert len(salvas) == 1
    assert (salvas[0] / "nota.txt").read_text(encoding="utf-8") == "precioso\n"

    # Clone com .git corrompido -> sai 5 indeterminavel sem alterar nada
    corrompido = bdir / "repo-quebrado"
    corrompido.mkdir(parents=True)
    (corrompido / ".git").write_text("lixo\n", encoding="utf-8")
    rc, _, err = _rodar(["sanear", "repo-quebrado"], bdir=bdir, forge=forge)
    assert rc == _SAIDA_INDETERMINAVEL
    assert _erro_json(err)["codigo"] == "indeterminavel"


def test_travar_conferir_e_validacao_de_pacote(tmp_path: Path) -> None:
    bare, _, _ = _criar_forge(tmp_path)
    forge = Forge(ConfigForge(urls_familias={"platafirma-demo": str(bare)}))
    bdir = tmp_path / "bancada"

    assert _rodar(["abrir", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge)[0] == 0
    wt = bdir / "wt" / "platafirma-demo" / "engenharia" / "4499"

    rc, _, err = _rodar(["travar", "bancada", "platafirma-demo", "4499", "proj", "--atualizar", "pacote invalido!!"], bdir=bdir, forge=forge)
    assert rc == _SAIDA_USO
    assert _erro_json(err)["codigo"] == "forma-invalida"

    rc, _, err = _rodar(["travar", "bancada", "platafirma-demo", "4499", "proj", "--conferir", "--atualizar-tudo"], bdir=bdir, forge=forge)
    assert rc == _SAIDA_USO
    assert _erro_json(err)["codigo"] == "forma-invalida"

    proj = wt / "exemplo"
    proj.mkdir()
    (proj / "pyproject.toml").write_text(
        '[project]\nname = "exemplo"\nversion = "0.1.0"\nrequires-python = ">=3.11"\ndependencies = []\n',
        encoding="utf-8",
    )
    rc, out, err = _rodar(["travar", "bancada", "platafirma-demo", "4499", "exemplo"], bdir=bdir, forge=forge)
    assert rc == 0, err
    assert out.splitlines()[0] == "travado: exemplo/uv.lock"
    assert (proj / "uv.lock").is_file()

    rc, out, err = _rodar(["travar", "bancada", "platafirma-demo", "4499", "exemplo", "--conferir"], bdir=bdir, forge=forge)
    assert rc == 0, err
    assert out.splitlines()[0] == "em dia: exemplo/uv.lock"
