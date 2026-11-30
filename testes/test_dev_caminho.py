# componente: componente:verbo-repo
"""Testes do caminho até a `main` (`sincronizar`, `base` e `mesclar`) (#4499.t4)."""
from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

_DIR_TESTES = Path(__file__).resolve().parent
if str(_DIR_TESTES) not in sys.path:
    sys.path.insert(0, str(_DIR_TESTES))

from _apoio_dev import (
    SAIDA_INDETERMINAVEL,
    SAIDA_USO,
    TAM_SHA,
    DubleMudancas,
    DublePasses,
    criar_ambiente,
    criar_forge_local,
    erro_json,
    git_teste,
)


def _avancar_main_remota(outro: Path, arquivo: str, conteudo: str, msg: str) -> str:
    (outro / arquivo).write_text(conteudo, encoding="utf-8")
    git_teste(outro, "add", arquivo)
    git_teste(outro, "commit", "-m", msg)
    git_teste(outro, "push", "origin", "main")
    return git_teste(outro, "rev-parse", "HEAD")


def test_sincronizar_recusa_arvore_suja_passes_invalidos_e_catraca_vencida(tmp_path: Path) -> None:
    bare, outro, _ = criar_forge_local(tmp_path, arquivo_inicial="app.txt", conteudo_inicial="linha 1\n")
    mud, passes = DubleMudancas(), DublePasses()
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)}, mudancas=mud, passes=passes)

    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])[0] == 0
    wt = amb.bancada_dir / "wt" / "platafirma-demo" / "4499"
    (wt / "feat.txt").write_text("novo\n", encoding="utf-8")
    rc, out, _ = amb.rodar(["commitar", "bancada", "platafirma-demo", "4499", "feat.txt"], stdin_texto="feat: novo")
    assert rc == 0
    sha_ramo = out.splitlines()[0]

    _avancar_main_remota(outro, "outro.txt", "main andou\n", "chore: main avancou")

    (wt / "feat.txt").write_text("editado sem commit\n", encoding="utf-8")
    rc, _, err = amb.rodar(["sincronizar", "bancada", "platafirma-demo", "4499"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "arvore-suja"
    assert git_teste(wt, "rev-parse", "HEAD") == sha_ramo
    (wt / "feat.txt").write_text("novo\n", encoding="utf-8")

    passes.definir("admissao", sha_ramo, "nao")
    rc, _, err = amb.rodar(["sincronizar", "bancada", "platafirma-demo", "4499"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "guarda-recusou"
    assert erro_json(err)["onde"] == "admissao"

    passes.definir("admissao", sha_ramo, "nao-sei-na-catraca", catraca_fim="2020-01-01")
    rc, _, err = amb.rodar(["sincronizar", "bancada", "platafirma-demo", "4499"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "guarda-inconclusiva"

    (wt / "rascunho-solto.txt").write_text("fora do commit\n", encoding="utf-8")
    passes.definir("admissao", sha_ramo, "nao-sei-na-catraca", catraca_fim="2099-12-31")
    rc, out, err = amb.rodar(["sincronizar", "bancada", "platafirma-demo", "4499", "--json"])
    assert rc == 0, err
    sha_cand = json.loads(out)["sha"]
    assert sha_cand != sha_ramo
    assert "rascunho-solto.txt" not in git_teste(wt, "ls-tree", "-r", "--name-only", sha_cand)


def test_sincronizar_julgada_e_base_com_main_andada_e_idempotencia(tmp_path: Path) -> None:
    bare, outro, _ = criar_forge_local(tmp_path, arquivo_inicial="app.txt", conteudo_inicial="linha 1\n")
    mud, passes = DubleMudancas(), DublePasses()
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)}, mudancas=mud, passes=passes)

    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])[0] == 0
    wt = amb.bancada_dir / "wt" / "platafirma-demo" / "4499"
    (wt / "modulo.py").write_text("x = 1\n", encoding="utf-8")
    _, out, _ = amb.rodar(["commitar", "bancada", "platafirma-demo", "4499", "modulo.py"], stdin_texto="feat: modulo")
    sha_v1 = out.splitlines()[0]

    mud.estados[("platafirma-demo", "4499")] = "julgada"
    passes.definir("admissao", sha_v1, "sim")
    rc, out, err = amb.rodar(["sincronizar", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err
    sha_cand = out.splitlines()[0]
    assert mud.estado("platafirma-demo", "4499") == "escrita"

    passes.definir("sincronizacao", sha_cand, "nao")
    rc, _, err = amb.rodar(["base", "bancada", "platafirma-demo", "4499"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "guarda-recusou"

    passes.definir("sincronizacao", sha_cand, "sim")
    _avancar_main_remota(outro, "paralelo.txt", "concorrente\n", "chore: concorrente")
    rc, _, err = amb.rodar(["base", "bancada", "platafirma-demo", "4499"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "main-andou"
    assert mud.estado("platafirma-demo", "4499") == "escrita"

    passes.definir("admissao", sha_cand, "sim")
    _, out, _ = amb.rodar(["sincronizar", "bancada", "platafirma-demo", "4499"])
    sha_cand2 = out.splitlines()[0]
    passes.definir("sincronizacao", sha_cand2, "sim")

    rc, out, err = amb.rodar(["base", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err
    assert out.splitlines()[0] == sha_cand2
    assert mud.estado("platafirma-demo", "4499") == "julgada"
    n_hist = len(mud.historico)
    assert amb.rodar(["base", "bancada", "platafirma-demo", "4499"])[0] == 0
    assert len(mud.historico) == n_hist


def test_mesclar_recusa_sem_subida_e_atravessa_pre_push_hostil(tmp_path: Path) -> None:
    bare, _, _ = criar_forge_local(tmp_path, arquivo_inicial="app.txt", conteudo_inicial="linha 1\n")
    mud, passes = DubleMudancas(), DublePasses()
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)}, mudancas=mud, passes=passes)

    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])[0] == 0
    wt = amb.bancada_dir / "wt" / "platafirma-demo" / "4499"

    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    pre_push = hooks_dir / "pre-push"
    pre_push.write_text("#!/bin/sh\necho 'gancho hostil' >&2\nexit 1\n", encoding="utf-8")
    pre_push.chmod(pre_push.stat().st_mode | stat.S_IXUSR)
    git_teste(wt, "config", "core.hooksPath", str(hooks_dir))

    (wt / "m.py").write_text("y = 2\n", encoding="utf-8")
    _, out, _ = amb.rodar(["commitar", "bancada", "platafirma-demo", "4499", "m.py"], stdin_texto="feat: m")
    sha_cand = out.splitlines()[0]
    passes.definir("sincronizacao", sha_cand, "sim")

    main_antes = git_teste(bare, "rev-parse", "refs/heads/main")
    passes.definir("subida", sha_cand, "nao")
    rc, _, err = amb.rodar(["mesclar", "bancada", "platafirma-demo", "4499"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "guarda-recusou"
    assert git_teste(bare, "rev-parse", "refs/heads/main") == main_antes

    passes.definir("subida", sha_cand, "sim")
    rc, out, err = amb.rodar(["mesclar", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err
    assert out.splitlines()[0] == sha_cand
    assert git_teste(bare, "rev-parse", "refs/heads/main") == sha_cand
    assert mud.estado("platafirma-demo", "4499") == "juntada"
    assert not wt.exists()


def test_conflito_e_retomada_no_sincronizar(tmp_path: Path) -> None:
    bare, outro, _ = criar_forge_local(tmp_path, arquivo_inicial="app.txt", conteudo_inicial="linha 1\n")
    mud, passes = DubleMudancas(), DublePasses()
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)}, mudancas=mud, passes=passes)

    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])[0] == 0
    wt = amb.bancada_dir / "wt" / "platafirma-demo" / "4499"

    (wt / "app.txt").write_text("versao da bancada\n", encoding="utf-8")
    _, out, _ = amb.rodar(["commitar", "bancada", "platafirma-demo", "4499", "app.txt"], stdin_texto="feat: bancada")
    sha_ramo = out.splitlines()[0]

    sha_main_nova = _avancar_main_remota(outro, "app.txt", "versao da main\n", "chore: main")
    passes.definir("admissao", sha_ramo, "sim")

    rc, _, err = amb.rodar(["sincronizar", "bancada", "platafirma-demo", "4499"])
    assert rc == SAIDA_USO
    erro = erro_json(err)
    assert erro["codigo"] == "conflito"
    assert "app.txt" in erro["recebido"]
    assert git_teste(bare, "rev-parse", "refs/heads/main") == sha_main_nova

    (wt / "app.txt").write_text("versao combinada\n", encoding="utf-8")
    git_teste(wt, "add", "app.txt")
    rc, out, err = amb.rodar(["sincronizar", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err
    assert len(out.splitlines()[0]) == TAM_SHA


def test_mesclar_corrida_commit_extra_e_repeticao_pos_push(tmp_path: Path) -> None:
    bare, outro, _ = criar_forge_local(tmp_path, arquivo_inicial="app.txt", conteudo_inicial="linha 1\n")
    mud = DubleMudancas(falhar_em_juntada=True)
    passes = DublePasses()
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)}, mudancas=mud, passes=passes)

    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])[0] == 0
    wt = amb.bancada_dir / "wt" / "platafirma-demo" / "4499"
    (wt / "x.txt").write_text("v1\n", encoding="utf-8")
    _, out, _ = amb.rodar(["commitar", "bancada", "platafirma-demo", "4499", "x.txt"], stdin_texto="feat: x")
    sha1 = out.splitlines()[0]
    passes.definir("admissao", sha1, "sim")
    _, out, _ = amb.rodar(["sincronizar", "bancada", "platafirma-demo", "4499"])
    sha_cand = out.splitlines()[0]
    passes.definir("sincronizacao", sha_cand, "sim")
    passes.definir("subida", sha_cand, "sim")

    (wt / "y.txt").write_text("extra\n", encoding="utf-8")
    _, out_y, _ = amb.rodar(["commitar", "bancada", "platafirma-demo", "4499", "y.txt"], stdin_texto="feat: extra")
    sha_extra = out_y.splitlines()[0]
    passes.definir("sincronizacao", sha_extra, "nao")
    rc, _, err = amb.rodar(["mesclar", "bancada", "platafirma-demo", "4499"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "guarda-recusou"

    passes.definir("sincronizacao", sha_extra, "sim")
    passes.definir("subida", sha_extra, "sim")
    _avancar_main_remota(outro, "corrida.txt", "ganhou\n", "chore: corrida")
    rc, _, err = amb.rodar(["mesclar", "bancada", "platafirma-demo", "4499"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "main-andou"

    passes.definir("admissao", sha_extra, "sim")
    _, out, _ = amb.rodar(["sincronizar", "bancada", "platafirma-demo", "4499"])
    sha_final = out.splitlines()[0]
    passes.definir("sincronizacao", sha_final, "sim")
    passes.definir("subida", sha_final, "escape")
    (wt / "sobra-final.txt").write_text("guardar no resgate\n", encoding="utf-8")

    rc, _, err = amb.rodar(["mesclar", "bancada", "platafirma-demo", "4499", "--pedido", "p1"])
    assert rc == SAIDA_INDETERMINAVEL
    assert erro_json(err)["codigo"] == "juncao-incompleta"
    assert git_teste(bare, "rev-parse", "refs/heads/main") == sha_final

    mud.falhar_em_juntada = False
    rc, out, err = amb.rodar(["mesclar", "bancada", "platafirma-demo", "4499", "--pedido", "p1"])
    assert rc == 0, err
    assert "já juntada" in out.splitlines()[0]
    assert sha_final in out.splitlines()[0]
    assert mud.estado("platafirma-demo", "4499") == "juntada"
    assert not wt.exists()
    refs_forge = git_teste(bare, "for-each-ref", "--format=%(refname:short)", "refs/heads/").splitlines()
    assert any(r.startswith("wip/4499-") for r in refs_forge)


def test_mesclar_bancada_sem_trabalho_com_recusa_nao_converge(tmp_path: Path) -> None:
    bare, _, _ = criar_forge_local(tmp_path, arquivo_inicial="app.txt", conteudo_inicial="linha 1\n")
    mud, passes = DubleMudancas(), DublePasses()
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)}, mudancas=mud, passes=passes)
    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])[0] == 0
    wt = amb.bancada_dir / "wt" / "platafirma-demo" / "4499"

    head = git_teste(wt, "rev-parse", "HEAD")
    passes.definir("sincronizacao", head, "nao")
    rc, _, err = amb.rodar(["mesclar", "bancada", "platafirma-demo", "4499"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "guarda-recusou"
    assert wt.exists()
    assert mud.estado("platafirma-demo", "4499") == "escrita"
    assert ("sincronizacao", "platafirma-demo", head) in passes.consultas


def test_mesclar_repetido_converge_quando_outra_cadeira_andou_a_main(tmp_path: Path) -> None:
    bare, outro, _ = criar_forge_local(tmp_path, arquivo_inicial="app.txt", conteudo_inicial="linha 1\n")
    mud = DubleMudancas(falhar_em_juntada=True)
    passes = DublePasses()
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)}, mudancas=mud, passes=passes)
    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])[0] == 0
    wt = amb.bancada_dir / "wt" / "platafirma-demo" / "4499"
    (wt / "x.txt").write_text("v1\n", encoding="utf-8")
    _, out, _ = amb.rodar(["commitar", "bancada", "platafirma-demo", "4499", "x.txt"], stdin_texto="feat: x")
    passes.definir("admissao", out.splitlines()[0], "sim", repositorio="platafirma-demo")
    _, out, _ = amb.rodar(["sincronizar", "bancada", "platafirma-demo", "4499"])
    sha_cand = out.splitlines()[0]
    passes.definir("sincronizacao", sha_cand, "sim", repositorio="platafirma-demo")
    passes.definir("subida", sha_cand, "sim", repositorio="platafirma-demo")
    rc, _, err = amb.rodar(["base", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err

    rc, _, err = amb.rodar(["mesclar", "bancada", "platafirma-demo", "4499", "--pedido", "p1"])
    assert rc == SAIDA_INDETERMINAVEL
    assert erro_json(err)["codigo"] == "juncao-incompleta"

    git_teste(outro, "pull", "--ff-only", "origin", "main")
    sha_outra = _avancar_main_remota(outro, "outra.txt", "outra cadeira\n", "chore: outra cadeira")
    mud.falhar_em_juntada = False
    rc, out, err = amb.rodar(["mesclar", "bancada", "platafirma-demo", "4499", "--pedido", "p1"])
    assert rc == 0, err
    assert "já juntada" in out.splitlines()[0]
    assert sha_outra in out.splitlines()[0]
    assert mud.estado("platafirma-demo", "4499") == "juntada"


def test_passe_ausente_nao_bloqueia_e_passe_de_outro_repositorio_nao_libera_recusa(tmp_path: Path) -> None:
    bare, _, _ = criar_forge_local(tmp_path, arquivo_inicial="app.txt", conteudo_inicial="linha 1\n")
    mud, passes = DubleMudancas(), DublePasses()
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)}, mudancas=mud, passes=passes)
    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])[0] == 0
    wt = amb.bancada_dir / "wt" / "platafirma-demo" / "4499"
    (wt / "x.txt").write_text("v1\n", encoding="utf-8")
    _, out, _ = amb.rodar(["commitar", "bancada", "platafirma-demo", "4499", "x.txt"], stdin_texto="feat: x")
    sha = out.splitlines()[0]
    passes.definir("admissao", sha, "nao", repositorio="platafirma-demo")
    passes.definir("admissao", sha, "sim", repositorio="platafirma-outro")

    rc, _, err = amb.rodar(["sincronizar", "bancada", "platafirma-demo", "4499"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "guarda-recusou"

    passes.definir("admissao", sha, "ausente", repositorio="platafirma-demo")
    rc, _, err = amb.rodar(["sincronizar", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err
