# componente: componente:verbo-release
"""Contrato de transição de `release` como variante de `ops` (story #4500, t2).

Cobre:
- `release` em atos de escrita (`promover`, `expurgar`, `migrar`, `despachar`) sai 2 com
  `variante-em-escrita` e a chamada canônica de `ops` em `proximo`, com e sem ambiente de porta;
- `release` em atos de leitura executa com saída 0, stdout limpo e aviso do sucessor em stderr;
- `ops promover` recusa `--ensaio` (saída 2), remove `conferencia_no_ar` da sequência e mantém
  o portão `gate_suite_verdes` até a story #4512;
- `ops expurgar` e `ops migrar` atendem pelo verbo `ops`, e `conferir-ar.yaml` entra por `ops`.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

HARNESS_ROOT = Path(__file__).resolve().parents[1]
BIN_OPS = HARNESS_ROOT / "bin" / "ops"
BIN_RELEASE = HARNESS_ROOT / "bin" / "release"

if str(HARNESS_ROOT / "lib") not in sys.path:
    sys.path.insert(0, str(HARNESS_ROOT / "lib"))

from ajuda.degraus import gravar_texto_atomico

SAIDA_OK = 0
SAIDA_USO = 2
CAMPOS_RECUSA = ("codigo", "onde", "recebido", "regra", "cura", "proximo")


def _env_base(*, com_porta: bool, extras: dict[str, str] | None = None) -> dict[str, str]:
    bin_py_dir = str(Path(sys.executable).parent)
    path_atual = os.environ.get("PATH", "")
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("PF_CADEIRA", "PF_SESSAO", "PF_PORTA_YAML", "PF_SUJEITO")
    }
    env.update(
        {
            "PATH": f"{bin_py_dir}:{path_atual}" if path_atual else bin_py_dir,
            "PF_HARNESS_DIR": str(HARNESS_ROOT),
            "PF_AJUDA_PYTHON": sys.executable,
            "PF_OPS_PYTHON": sys.executable,
        }
    )
    if com_porta:
        env.update(
            {
                "PF_CADEIRA": "ti",
                "PF_SESSAO": "sessao-variante-4500",
                "PF_PORTA_YAML": str(HARNESS_ROOT / "registro" / "porta.yaml"),
                "PF_SUJEITO": "sujeito-ti-4500",
            }
        )
    if extras:
        env.update(extras)
    return env


def _rodar(binario: Path, *args: str, com_porta: bool = False, extras: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(binario), *args],
        capture_output=True,
        text=True,
        env=_env_base(com_porta=com_porta, extras=extras),
        timeout=20,
        check=False,
    )


def _extrair_recusa(stderr: str) -> dict[str, Any]:
    linhas = [ln for ln in stderr.splitlines() if ln.strip()]
    assert linhas, f"stderr vazio: {stderr!r}"
    envelope = json.loads(linhas[-1])
    assert isinstance(envelope, dict) and isinstance(envelope.get("erro"), dict)
    erro = envelope["erro"]
    for campo in CAMPOS_RECUSA:
        assert campo in erro
    return erro


@pytest.mark.parametrize("com_porta", [False, True])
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
    com_porta: bool,
    args_release: tuple[str, ...],
    prefixo_proximo: str,
) -> None:
    """Escrita pela variante `release` sai 2 apontando `ops` em `proximo`, com ou sem porta."""
    r = _rodar(BIN_RELEASE, *args_release, com_porta=com_porta)
    assert r.returncode == SAIDA_USO, f"esperado 2, veio {r.returncode}: {r.stderr}"
    assert r.stdout == ""
    erro = _extrair_recusa(r.stderr)
    assert erro["codigo"] == "variante-em-escrita"
    assert erro["proximo"].startswith(prefixo_proximo)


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
        subprocess.run(["git", "-C", str(tmp_repo), *gcmd], check=True, capture_output=True, text=True, env=git_env)
    sha_real = subprocess.run(["git", "-C", str(tmp_repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    sha_dir = rel_raiz / "platafirma-harness" / sha_real
    tmp_repo.rename(sha_dir)
    subprocess.run(["chmod", "-R", "a-w", str(sha_dir)], check=True)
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
        subprocess.run(["chmod", "-R", "u+w", str(sha_dir)], check=False)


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


def test_ops_expurgar_e_migrar_e_conferir_ar_entra_por_ops(tmp_path: Path) -> None:
    """`ops expurgar`, `ops migrar` e `conferir-ar.yaml` (entra_por: ops) funcionam."""
    rel_raiz = tmp_path / "opt"
    inst_dir = tmp_path / "srv"
    rel_raiz.mkdir()
    (inst_dir / "var" / "release").mkdir(parents=True)
    venvs_json = tmp_path / "venvs.json"
    gravar_texto_atomico(venvs_json, "{}\n")
    bancos_json = tmp_path / "bancos.json"
    gravar_texto_atomico(bancos_json, json.dumps({"bancos": {}}))
    extras = {
        "PF_RELEASE_RAIZ": str(rel_raiz),
        "PLATAFIRMA_INSTANCIA": str(inst_dir),
        "PLATAFIRMA_VENVS": str(venvs_json),
        "PF_BANCOS": str(bancos_json),
    }

    r_exp = _rodar(BIN_OPS, "expurgar", "--ver", extras=extras)
    assert r_exp.returncode == SAIDA_OK, r_exp.stderr

    r_mig = _rodar(BIN_OPS, "migrar", "bancos", extras=extras)
    assert r_mig.returncode == SAIDA_OK, r_mig.stderr

    cfg_ar = yaml.safe_load((HARNESS_ROOT / "registro" / "pipelines" / "fontes" / "conferir-ar.yaml").read_text(encoding="utf-8"))
    assert cfg_ar["entra_por"] == "ops"
