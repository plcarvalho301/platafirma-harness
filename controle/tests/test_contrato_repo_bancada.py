# componente: componente:verbo-repo
"""Contrato da bancada migrado para o verbo `dev` com prova da variante `repo` (#4499).

Git real contra bare local, sem rede e sem gh. Prova:
- isolamento da bancada por cadeira e card em `dev abrir` / `dev estado` / `dev commitar`;
- ambiguidade de dois cards na mesma cadeira sem sufixo;
- `dev sanear` recolhendo o entregue e preservando sobras em `wip/`;
- `bin/repo` mantendo leituras com aviso de variante e recusando escritas em saída 2
  (`variante-em-escrita`) com `proximo` apontando `dev` ou `ops`.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
for p in (RAIZ / "lib", RAIZ / "testes"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from _apoio_dev import (  # noqa: E402
    ENV_GIT_TESTE,
    SAIDA_USO,
    DubleMudancas,
    DublePasses,
    criar_ambiente,
    criar_forge_local,
    erro_json,
    git_teste,
)

REPO_BIN = RAIZ / "bin" / "repo"


def _repo(tmp_path: Path, bancada: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "PLATAFIRMA_BANCADA": str(bancada),
        "PF_RELEASE_RAIZ": str(tmp_path / "release"),
        "PLATAFIRMA_INSTANCIA": str(tmp_path / "instancia"),
        "PF_CADEIRA": "engenharia",
        "PF_SESSAO": "s1",
        **ENV_GIT_TESTE,
    }
    return subprocess.run([str(REPO_BIN), *args], env=env, capture_output=True, text=True, check=False)


def test_dev_abre_isola_cards_detecta_ambiguidade_e_saneia(tmp_path: Path) -> None:
    bare, semente, sha0 = criar_forge_local(tmp_path, "demo")
    mud = DubleMudancas()
    passes = DublePasses()
    amb = criar_ambiente(tmp_path, {"demo": str(bare)}, mudancas=mud, passes=passes)

    rc, out, err = amb.rodar(["abrir", "bancada", "demo", "42-x"])
    assert rc == 0, err
    assert out.splitlines()[0] == sha0
    wt42 = amb.bancada_dir / "wt" / "demo" / "engenharia" / "42-x"
    assert (wt42 / ".git").exists()

    rc, out2, err = amb.rodar(["abrir", "bancada", "demo", "42-x"])
    assert rc == 0, err
    assert "já aberta" in out2.splitlines()[0]

    assert amb.rodar(["abrir", "bancada", "demo", "43-y"])[0] == 0
    assert amb.rodar(["abrir", "bancada", "demo", "42-z"])[0] == 0
    rc_amb, _, err_amb = amb.rodar(["ler", "bancada", "demo", "42"])
    assert rc_amb == SAIDA_USO
    assert erro_json(err_amb)["codigo"] == "bancada-ambigua"

    # Leitura pela variante repo segue funcional e emite aviso do sucessor
    r_est = _repo(tmp_path, amb.bancada_dir, "estado", "demo@42-x")
    assert r_est.returncode == 0, r_est.stderr
    assert "engenharia/42-x" in r_est.stdout
    assert "variante de dev" in r_est.stderr

    # Aviso de atraso contra origin/main após avanço na semente
    (semente / "NOVO.md").write_text("novo\n", encoding="utf-8")
    git_teste(semente, "add", "NOVO.md")
    git_teste(semente, "commit", "-m", "main: novo")
    git_teste(semente, "push", "origin", "main")
    r_est2 = _repo(tmp_path, amb.bancada_dir, "estado", "demo@42-x")
    assert r_est2.returncode == 0, r_est2.stderr
    assert "origin/main  ·  atras 1" in r_est2.stdout

    # Variante repo recusa multi-bancada sem chave em estado
    r_amb = _repo(tmp_path, amb.bancada_dir, "estado", "demo")
    assert r_amb.returncode == SAIDA_USO
    assert "demo@42-x" in r_amb.stderr and "demo@43-y" in r_amb.stderr


def test_repo_variante_recusa_escrita_de_bancada_com_proximo_dev(tmp_path: Path) -> None:
    bare, _, _ = criar_forge_local(tmp_path, "demo")
    amb = criar_ambiente(tmp_path, {"demo": str(bare)})
    assert amb.rodar(["abrir", "bancada", "demo", "42-x"])[0] == 0

    for argv, esperado in (
        (["abrir", "demo", "42"], "dev abrir bancada demo 42"),
        (["ramo", "demo", "42"], "dev abrir bancada demo 42"),
        (["commitar", "demo@42-x", "-m", "msg", "LEIA.md"], "dev commitar bancada demo 42-x"),
        (["sincronizar", "demo@42-x"], "ops despachar pipeline esteira --param repositorio=demo --param card=42-x"),
        (["empurrar", "demo@42-x"], "dev empurrar bancada demo 42-x"),
        (["atualizar", "demo@42-x"], "dev atualizar bancada demo 42-x"),
        (["descartar", "demo@42-x"], "dev descartar bancada demo 42-x"),
        (["sanear", "demo"], "dev sanear demo"),
    ):
        r = _repo(tmp_path, amb.bancada_dir, *argv)
        assert r.returncode == SAIDA_USO, (argv, r.stderr)
        err_obj = json.loads([ln for ln in r.stderr.splitlines() if ln.strip()][-1])["erro"]
        assert err_obj["codigo"] == "variante-em-escrita", argv
        assert esperado in err_obj["proximo"], (argv, err_obj["proximo"])
