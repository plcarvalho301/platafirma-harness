# componente: componente:verbo-repo
"""Testes do saneamento e da trava de pacotes do verbo `dev` (#4499.t3)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

_DIR_TESTES = Path(__file__).resolve().parent
if str(_DIR_TESTES) not in sys.path:
    sys.path.insert(0, str(_DIR_TESTES))

from _apoio_dev import (
    RAIZ,
    SAIDA_INDETERMINAVEL,
    SAIDA_USO,
    TIMEOUT_GIT_TESTE_S,
    criar_ambiente,
    criar_forge_local,
    erro_json,
    git_teste,
)

_DATA_ANTIGA_GIT = "2020-01-01T00:00:00+00:00"


def test_caracterizacao_sanear_relatar_repo_e_dev(tmp_path: Path) -> None:
    """`bin/repo sanear` sai 2 apontando `dev sanear` e `dev sanear --relatar` relata a bancada viva."""
    bare, _, _ = criar_forge_local(tmp_path)
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)})

    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "101"])[0] == 0
    wt_viva = amb.bancada_dir / "wt" / "platafirma-demo" / "engenharia" / "101"
    (wt_viva / "ativo.txt").write_text("em curso\n", encoding="utf-8")
    assert amb.rodar(["commitar", "bancada", "platafirma-demo", "101", "ativo.txt"], stdin_texto="feat: ativo")[0] == 0

    env_repo = {**os.environ, "PLATAFIRMA_BANCADA": str(amb.bancada_dir), "PF_CADEIRA": "engenharia"}
    proc_repo = subprocess.run(
        [str(RAIZ / "bin" / "repo"), "sanear", "platafirma-demo", "--relatar"],
        capture_output=True,
        text=True,
        check=False,
        env=env_repo,
        timeout=TIMEOUT_GIT_TESTE_S,
    )
    assert proc_repo.returncode == SAIDA_USO
    corpo_repo = erro_json(proc_repo.stderr)
    assert corpo_repo["codigo"] == "variante-em-escrita"
    assert corpo_repo["proximo"].startswith("dev sanear")
    assert wt_viva.exists()

    rc_dev, out_dev, err_dev = amb.rodar(["sanear", "platafirma-demo", "--relatar"])
    assert rc_dev == 0, err_dev
    assert "viva" in out_dev
    assert wt_viva.exists()


def test_sanear_preserva_viva_recolhe_entregue_com_resgate_destaca_cache_e_limpa_remoto(tmp_path: Path) -> None:
    bare, semente, _ = criar_forge_local(tmp_path)
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)})

    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "100"])[0] == 0
    wt_viva = amb.bancada_dir / "wt" / "platafirma-demo" / "engenharia" / "100"
    (wt_viva / "viva.txt").write_text("trabalho ativo\n", encoding="utf-8")
    assert amb.rodar(["commitar", "bancada", "platafirma-demo", "100", "viva.txt"], stdin_texto="feat: viva")[0] == 0

    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "200"])[0] == 0
    wt_entregue = amb.bancada_dir / "wt" / "platafirma-demo" / "engenharia" / "200"
    (wt_entregue / "entregue.txt").write_text("ok\n", encoding="utf-8")
    assert amb.rodar(["commitar", "bancada", "platafirma-demo", "200", "entregue.txt"], stdin_texto="feat: entregue")[0] == 0
    sha_200 = git_teste(wt_entregue, "rev-parse", "HEAD")
    git_teste(wt_entregue, "push", "--no-verify", str(bare), f"{sha_200}:refs/heads/main")
    (wt_entregue / "sobra-200.txt").write_text("nao perder\n", encoding="utf-8")

    base = amb.bancada_dir / "platafirma-demo"
    git_teste(base, "checkout", "-b", "preso-no-cache")

    git_teste(semente, "checkout", "-b", "engenharia/velho")
    (semente / "velho.txt").write_text("antigo\n", encoding="utf-8")
    git_teste(semente, "add", "velho.txt")
    git_teste(
        semente,
        "commit",
        "-m",
        "chore: velho",
        env_extra={"GIT_AUTHOR_DATE": _DATA_ANTIGA_GIT, "GIT_COMMITTER_DATE": _DATA_ANTIGA_GIT},
    )
    git_teste(semente, "push", "origin", "engenharia/velho")

    rc, out_rel, err = amb.rodar(["sanear", "platafirma-demo", "--relatar"])
    assert rc == 0, err
    assert out_rel.splitlines()[0].startswith("relato:")
    assert wt_entregue.exists()

    rc, out, err = amb.rodar(["sanear", "platafirma-demo", "--json"])
    assert rc == 0, err
    dados = json.loads(out)
    assert dados["removidas"] == 1
    assert dados["caches_destacados"] == 1
    assert dados["remotos_apagados"] == 1
    assert wt_viva.exists()
    assert not wt_entregue.exists()
    refs_forge = git_teste(bare, "for-each-ref", "--format=%(refname:short)", "refs/heads/").splitlines()
    assert any(r.startswith("wip/engenharia/200-") for r in refs_forge)
    assert "engenharia/velho" not in refs_forge
    assert "main" in refs_forge


def test_sanear_move_orfa_e_sinaliza_corrompido(tmp_path: Path) -> None:
    bare, _, _ = criar_forge_local(tmp_path)
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)})

    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "300"])[0] == 0
    orfa = amb.bancada_dir / "wt" / "platafirma-demo" / "engenharia" / "999-orfa"
    orfa.mkdir(parents=True)
    (orfa / ".git").write_text("gitdir: /caminho/que/nao/existe\n", encoding="utf-8")
    (orfa / "nota.txt").write_text("precioso\n", encoding="utf-8")

    rc, out, err = amb.rodar(["sanear", "platafirma-demo", "--json"])
    assert rc == 0, err
    assert json.loads(out)["orfas_movidas"] == 1
    salvas = list((amb.bancada_dir / "wt" / ".orfas").glob("platafirma-demo-engenharia-999-orfa-*"))
    assert len(salvas) == 1
    assert (salvas[0] / "nota.txt").read_text(encoding="utf-8") == "precioso\n"

    corrompido = amb.bancada_dir / "repo-quebrado"
    corrompido.mkdir(parents=True)
    (corrompido / ".git").write_text("lixo\n", encoding="utf-8")
    rc, _, err = amb.rodar(["sanear", "repo-quebrado"])
    assert rc == SAIDA_INDETERMINAVEL
    assert erro_json(err)["codigo"] == "indeterminavel"


def test_travar_conferir_e_validacao_de_pacote(tmp_path: Path) -> None:
    bare, _, _ = criar_forge_local(tmp_path)
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)})

    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])[0] == 0
    wt = amb.bancada_dir / "wt" / "platafirma-demo" / "engenharia" / "4499"

    rc, _, err = amb.rodar(["travar", "bancada", "platafirma-demo", "4499", "proj", "--atualizar", "pacote invalido!!"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "forma-invalida"

    rc, _, err = amb.rodar(["travar", "bancada", "platafirma-demo", "4499", "proj", "--conferir", "--atualizar-tudo"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "forma-invalida"

    proj = wt / "exemplo"
    proj.mkdir()
    (proj / "pyproject.toml").write_text(
        '[project]\nname = "exemplo"\nversion = "0.1.0"\nrequires-python = ">=3.11"\ndependencies = []\n',
        encoding="utf-8",
    )
    rc, out, err = amb.rodar(["travar", "bancada", "platafirma-demo", "4499", "exemplo"])
    assert rc == 0, err
    assert out.splitlines()[0] == "travado: exemplo/uv.lock"
    assert (proj / "uv.lock").is_file()

    rc, out, err = amb.rodar(["travar", "bancada", "platafirma-demo", "4499", "exemplo", "--conferir"])
    assert rc == 0, err
    assert out.splitlines()[0] == "em dia: exemplo/uv.lock"
