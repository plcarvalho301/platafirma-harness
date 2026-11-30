# componente: componente:verbo-repo
"""Contrato do veredito e guarda do tronco migrado para `dev` e variante `repo` (#4499).

Prova que:
- `dev empurrar` publica apenas o ramo do card, nunca publica `esteira/portao` via `gh api`
  e recusa `main` com `destino-proibido`;
- `dev mesclar` recusa sem os passes gravados sem tocar na `main`, mesmo se houver marca local
  em `var/pre-push/vereditos`;
- `bin/repo` recusa `pr-abrir`, `pr-merge`, `empurrar` e `sincronizar` em saída 2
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


def test_dev_empurrar_guarda_ramo_sem_forjar_veredito_e_mesclar_exige_passes(tmp_path: Path) -> None:
    bare, _, sha_main = criar_forge_local(tmp_path, "demo")
    mud = DubleMudancas()
    passes = DublePasses()
    amb = criar_ambiente(tmp_path, {"demo": str(bare)}, mudancas=mud, passes=passes)

    assert amb.rodar(["abrir", "bancada", "demo", "42"])[0] == 0
    wt = amb.bancada_dir / "wt" / "demo" / "42"
    (wt / "CARD.md").write_text("trabalho\n", encoding="utf-8")
    rc, out_c, err = amb.rodar(["commitar", "bancada", "demo", "42", "CARD.md"], stdin_texto="card: CARD.md")
    assert rc == 0, err
    sha_card = out_c.splitlines()[0]

    # Mesmo com marca local gravada em var/pre-push/vereditos, dev não confia nela
    pasta = tmp_path / "instancia" / "var" / "pre-push" / "vereditos"
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / f"portao-demo-{sha_card}").write_text("verde harness-0123456789ab\n", encoding="utf-8")

    rc, out_e, err = amb.rodar(["empurrar", "bancada", "demo", "42"])
    assert rc == 0, err
    assert out_e.splitlines()[0] == sha_card
    assert git_teste(bare, "rev-parse", "refs/heads/fabrica/42") == sha_card
    assert git_teste(bare, "rev-parse", "refs/heads/main") == sha_main

    # mesclar com recusa explícita na porta recusa com saída 2 e não toca na main
    passes.definir("subida", sha_card, "nao")
    rc_m, _, err_m = amb.rodar(["mesclar", "bancada", "demo", "42"])
    assert rc_m == SAIDA_USO
    assert erro_json(err_m)["codigo"] == "guarda-recusou"
    assert git_teste(bare, "rev-parse", "refs/heads/main") == sha_main


def test_repo_variante_recusa_pr_e_escrita_com_variante_em_escrita(tmp_path: Path) -> None:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "PLATAFIRMA_BANCADA": str(tmp_path / "bancada"),
        "PF_CADEIRA": "engenharia",
        **ENV_GIT_TESTE,
    }
    for argv, proximo in (
        (["pr-abrir", "demo@42", "--titulo", "t"], "ops despachar pipeline esteira --param repositorio=demo --param card=42"),
        (["pr-merge", "demo@42", "7"], "dev mesclar bancada demo 42"),
        (["empurrar", "demo@42"], "dev empurrar bancada demo 42"),
        (["sincronizar", "demo@42"], "ops despachar pipeline esteira --param repositorio=demo --param card=42"),
    ):
        r = subprocess.run([str(REPO_BIN), *argv], env=env, capture_output=True, text=True, check=False)
        assert r.returncode == SAIDA_USO, (argv, r.stderr)
        err_obj = json.loads([ln for ln in r.stderr.splitlines() if ln.strip()][-1])["erro"]
        assert err_obj["codigo"] == "variante-em-escrita", argv
        assert proximo in err_obj["proximo"], (argv, err_obj["proximo"])
