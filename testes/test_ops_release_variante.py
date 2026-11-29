# componente: componente:verbo-release
"""Contrato de transição de `release` como variante de `ops` (story #4500, t2).

Cobre:
- `release` em atos de escrita (`promover`, `expurgar`, `migrar`, `despachar`) sai 2 com
  `variante-em-escrita` e a chamada canônica de `ops` em `proximo`, com e sem ambiente de porta;
- `release` em atos de leitura executa com saída 0, stdout limpo e aviso do sucessor em stderr;
- `ops promover` recusa `--ensaio` (saída 2), remove `conferencia_no_ar` da sequência e mantém
  o portão `gate_suite_verdes` até a story #4512;
- `ops expurgar` e `ops migrar` atendem pelo verbo `ops`.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HARNESS_ROOT = Path(__file__).resolve().parents[1]

for _pasta in (HARNESS_ROOT / "lib", HARNESS_ROOT / "testes"):
    if str(_pasta) not in sys.path:
        sys.path.insert(0, str(_pasta))

from _ops_variante_apoio import (
    BIN_OPS,
    BIN_RELEASE,
    SAIDA_OK,
    SAIDA_USO,
)
from _ops_variante_apoio import (
    extrair_recusa as _extrair_recusa,
)
from _ops_variante_apoio import (
    rodar_bin as _rodar,
)
from ajuda.degraus import gravar_texto_atomico


@pytest.mark.parametrize("modo_porta", ["sem-porta", "com-porta"])
@pytest.mark.parametrize(
    ("args_release", "prefixo_proximo"),
    [
        (("promover", "platafirma-harness", "87debb6"), "ops promover"),
        (("expurgar", "--ver"), "ops expurgar"),
        (("migrar", "bancos"), "ops migrar"),
        (("despachar", "pipeline", "conferir-ar"), "ops despachar"),
    ],
)
def test_release_escritas_saem_2_com_ops_em_proximo_com_e_sem_porta(
    modo_porta: str,
    args_release: tuple[str, ...],
    prefixo_proximo: str,
) -> None:
    """Escrita pela variante `release` sai 2 apontando `ops` em `proximo`, com ou sem porta."""
    r = _rodar(BIN_RELEASE, *args_release, com_porta=(modo_porta == "com-porta"))
    assert r.returncode == SAIDA_USO, f"esperado 2, veio {r.returncode}: {r.stderr}"
    assert r.stdout == ""
    erro = _extrair_recusa(r.stderr)
    assert erro["codigo"] == "variante-em-escrita"
    assert erro["proximo"].startswith(prefixo_proximo)


def test_dt1520_release_promover_ensaio_nao_sugere_flag_inexistente_em_ops() -> None:
    """`release promover ... --ensaio` devolve `ops promover` sem `--ensaio` em `proximo` (DT #1520)."""
    r = _rodar(BIN_RELEASE, "promover", "platafirma-casa", "52acdf6b", "--ensaio")
    assert r.returncode == SAIDA_USO, (r.stdout, r.stderr)
    assert r.stdout == ""
    erro = _extrair_recusa(r.stderr)
    assert erro["codigo"] == "variante-em-escrita"
    assert erro["proximo"] == "ops promover platafirma-casa 52acdf6b"
    assert "--ensaio" not in erro["proximo"]

    r_so_ensaio = _rodar(BIN_RELEASE, "promover", "--ensaio")
    assert r_so_ensaio.returncode == SAIDA_USO
    erro_so = _extrair_recusa(r_so_ensaio.stderr)
    assert erro_so["proximo"] == "ops promover"


def test_release_leitura_executa_com_aviso_do_sucessor_em_stderr(tmp_path: Path) -> None:
    """Leituras pela variante `release` executam com saída 0, stdout íntegro e aviso em stderr."""
    rel_raiz = tmp_path / "opt"
    inst_dir = tmp_path / "srv"
    tmp_repo = rel_raiz / "platafirma-harness" / "_init"
    tmp_repo.mkdir(parents=True)
    gravar_texto_atomico(tmp_repo / "README.md", "ok\n")
    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Teste",
        "GIT_AUTHOR_EMAIL": "teste@platafirma.local",
        "GIT_COMMITTER_NAME": "Teste",
        "GIT_COMMITTER_EMAIL": "teste@platafirma.local",
    }
    for gcmd in (["init", "-q"], ["add", "README.md"], ["commit", "-q", "-m", "init"], ["checkout", "-q", "--detach", "HEAD"]):
        subprocess.run(
            ["git", "-C", str(tmp_repo), *gcmd],
            check=True,
            capture_output=True,
            text=True,
            env=git_env,
            timeout=20,
        )
    sha_real = subprocess.run(
        ["git", "-C", str(tmp_repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    ).stdout.strip()
    sha_dir = rel_raiz / "platafirma-harness" / sha_real
    tmp_repo.rename(sha_dir)
    subprocess.run(["chmod", "-R", "a-w", str(sha_dir)], check=True, timeout=20)
    try:
        (rel_raiz / "platafirma-harness" / "current").symlink_to(sha_dir)
        gravar_texto_atomico(inst_dir / "var" / "release" / "platafirma-harness", "no_ar_desde=2026-11-28T23:36:11Z\n")
        fam_json = tmp_path / "familias.json"
        gravar_texto_atomico(fam_json, json.dumps({"platafirma-harness": "https://example.invalid/h.git"}))
        extras = {
            "PF_RELEASE_RAIZ": str(rel_raiz),
            "PLATAFIRMA_INSTANCIA": str(inst_dir),
            "PLATAFIRMA_FAMILIAS": str(fam_json),
        }

        r_est = _rodar(BIN_RELEASE, "estado", "platafirma-harness", "--json", extras=extras)
        assert r_est.returncode == SAIDA_OK, r_est.stderr
        assert json.loads(r_est.stdout)["familia"] == "platafirma-harness"
        assert "variante de ops" in r_est.stderr

        r_lis = _rodar(BIN_RELEASE, "listar", "platafirma-harness", "--json", extras=extras)
        assert r_lis.returncode == SAIDA_OK, r_lis.stderr
        assert "README.md" in json.loads(r_lis.stdout)["arquivos"]
        assert "variante de ops" in r_lis.stderr
    finally:
        subprocess.run(["chmod", "-R", "u+w", str(sha_dir)], check=False, timeout=20)


def test_ops_promover_recusa_ensaio_e_nao_roda_conferencia_no_ar() -> None:
    """`ops promover` recusa `--ensaio` (saída 2), remove `conferencia_no_ar` e mantém `gate_suite_verdes`."""
    r = _rodar(BIN_OPS, "promover", "platafirma-harness", "--ensaio")
    assert r.returncode == SAIDA_USO
    assert r.stdout == ""
    erro = _extrair_recusa(r.stderr)
    assert erro["codigo"] == "flag-desconhecida"
    assert erro["proximo"] == "ops promover --help"

    lib_txt = (HARNESS_ROOT / "bin" / "_ops" / "_release_lib.sh").read_text(encoding="utf-8")
    ini = lib_txt.index("cmd_promover() {")
    fim = lib_txt.index("cmd_reverter() {", ini)
    corpo_promover = lib_txt[ini:fim]
    assert "gate_suite_verdes" in corpo_promover
    assert "conferencia_no_ar" not in corpo_promover


def _resolver_alvo(alvo: str, tmp_path: Path, topologia: object | None) -> str:
    familias = tmp_path / "familias.json"
    familias.write_text(json.dumps({"platafirma-harness": "x", "platafirma-conhecimento": "y"}), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "PLATAFIRMA_TOPOLOGIA"}
    env["PLATAFIRMA_FAMILIAS"] = str(familias)
    env["AQUI"] = str(tmp_path / "sem-bin")
    if topologia is not None:
        topo = tmp_path / "topologia.json"
        topo.write_text(json.dumps(topologia), encoding="utf-8")
        env["PLATAFIRMA_TOPOLOGIA"] = str(topo)
    script = f'source "{HARNESS_ROOT / "bin" / "_ops" / "_comum.sh"}"; ops_resolver_alvo_release "$1"'
    proc = subprocess.run(
        ["bash", "-c", script, "resolver", alvo],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def test_resolver_alvo_release_acha_familia_pela_topologia(tmp_path: Path) -> None:
    """`release:<stack>:<sha>` com slug fora de familias.json resolve pela topologia de deploy."""
    topologia = [
        {"slug": "olaria", "repo": "platafirma-conhecimento"},
        {"slug": "harness-borda", "repo": "platafirma-harness"},
    ]
    assert _resolver_alvo("release:olaria:abc1234", tmp_path, topologia) == "platafirma-conhecimento|abc1234"
    assert _resolver_alvo("release:harness-borda", tmp_path, topologia) == "platafirma-harness|"
    assert _resolver_alvo("release:harness:abc1234", tmp_path, topologia) == "platafirma-harness|abc1234"


def test_resolver_alvo_release_sem_topologia_mantem_o_slug(tmp_path: Path) -> None:
    """Sem topologia que conheça a stack, o slug segue como veio, e quem chama recusa adiante."""
    assert _resolver_alvo("release:eventos:abc1234", tmp_path, [{"slug": "olaria", "repo": "platafirma-conhecimento"}]) == "eventos|abc1234"
    assert _resolver_alvo("release:eventos:abc1234", tmp_path, None) == "eventos|abc1234"


def test_ops_expurgar_e_migrar_atendem_pelo_ops(tmp_path: Path) -> None:
    """`ops expurgar` e `ops migrar` funcionam.

    `conferir-ar.yaml` saiu do harness pela decisão do dono (4420.d38) e volta na
    homologação da feature; até lá nenhum teste o lê na raiz.
    """
    rel_raiz = tmp_path / "opt"
    inst_dir = tmp_path / "srv"
    rel_raiz.mkdir()
    (inst_dir / "var" / "release").mkdir(parents=True)
    venvs_json = tmp_path / "venvs.json"
    gravar_texto_atomico(venvs_json, "{}\n")
    # Política 0012: `release migrar` lê a allowlist de projecoes/current/bancos.json.
    proj_dir = tmp_path / "projecoes"
    (proj_dir / "current").mkdir(parents=True)
    procedencia = {"versao_formato": 1, "ficha": ["classe:servico"], "fornada": "fornada-teste",
                   "revisao": "abc1234", "digest": "0" * 64}
    banco_rag = {"conteiner": "rag-extractor-pg", "base": "rag", "dono": "rag"}
    gravar_texto_atomico(
        proj_dir / "current" / "bancos.json",
        json.dumps({"procedencia": procedencia, "bancos": {"rag": banco_rag}}, indent=2) + "\n",
    )
    extras = {
        "PF_RELEASE_RAIZ": str(rel_raiz),
        "PLATAFIRMA_INSTANCIA": str(inst_dir),
        "PLATAFIRMA_VENVS": str(venvs_json),
        "PF_PROJECOES_DIR": str(proj_dir),
    }

    r_exp = _rodar(BIN_OPS, "expurgar", "--ver", extras=extras)
    assert r_exp.returncode == SAIDA_OK, r_exp.stderr

    r_mig = _rodar(BIN_OPS, "migrar", "bancos", extras=extras)
    assert r_mig.returncode == SAIDA_OK, r_mig.stderr
