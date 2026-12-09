"""Testes de regressão do incidente #4907 (dt-1995): expurgo, ativação e bootstrap de projeções."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_RAIZ_REPO = Path(__file__).resolve().parents[1]
_LIB_DIR = _RAIZ_REPO / "lib"
if str(_LIB_DIR) not in sys.path:
    sys.path.insert(0, str(_LIB_DIR))

from projecoes.compilador import ErroCompilacaoProjecao, ativar_projecao

_SCRIPT_LIB = _RAIZ_REPO / "bin" / "_ops" / "_release_lib.sh"


def _gravar_json(caminho: Path, dados: object) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")


def _criar_projecao(
    raiz: Path,
    digest: str,
    *,
    incluir_stacks: bool = True,
) -> Path:
    pasta = raiz / digest
    pasta.mkdir(parents=True, exist_ok=True)
    _gravar_json(
        pasta / "familias.json",
        {"versao_formato": 1, "familias": {"platafirma-harness": "https://exemplo/harness.git"}},
    )
    if incluir_stacks:
        _gravar_json(pasta / "stacks.json", {"versao_formato": 1, "stacks": []})
    _gravar_json(
        pasta / "manifesto.json",
        {
            "versao_formato": 1,
            "digest": digest,
            "fornada": "01a25bf3-4cec-78e0-b752-40e88b98c114",
            "revisao": "198235ad52da3bf7c36b3a3211a3f786c23dff2e",
            "compilado_em": "2026-12-09T19:00:00Z",
            "projecoes": {
                "familias": {"arquivo": "familias.json", "digest": "a" * 64, "ficha": []},
                "stacks": {"arquivo": "stacks.json", "digest": "b" * 64, "ficha": []},
            },
        },
    )
    return pasta


def _rodar_bash(codigo: str, *, env_extra: dict[str, str]) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.update(env_extra)
    return subprocess.run(
        ["bash", "-c", codigo],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=30,
    )


def _montar_arvore_expurgo(tmp_path: Path) -> tuple[Path, Path, Path, Path, dict[str, str]]:
    opt_dir = tmp_path / "opt"
    srv_dir = tmp_path / "srv"
    proj_dir = opt_dir / "projecoes"
    _criar_projecao(proj_dir, "digest_atual")
    _criar_projecao(proj_dir, "digest_anterior")
    (proj_dir / "current").symlink_to("digest_atual")
    (proj_dir / "anterior").symlink_to("digest_anterior")

    ferr_arq = opt_dir / "ferramentas" / "aux" / "ok.txt"
    ferr_arq.parent.mkdir(parents=True, exist_ok=True)
    ferr_arq.write_text("ativo\n", encoding="utf-8")

    fam_atual = opt_dir / "platafirma-demo" / "aaaa1111aaaa1111"
    fam_velho = opt_dir / "platafirma-demo" / "bbbb2222bbbb2222"
    fam_atual.mkdir(parents=True, exist_ok=True)
    fam_velho.mkdir(parents=True, exist_ok=True)
    (opt_dir / "platafirma-demo" / "current").symlink_to(fam_atual.name)

    venvs_reg = tmp_path / "venvs.json"
    _gravar_json(venvs_reg, {"repositorios": {}})
    env_extra = {
        "AQUI": str(_RAIZ_REPO / "bin"),
        "PF_RELEASE_RAIZ": str(opt_dir),
        "PLATAFIRMA_RELEASE": str(opt_dir / "current"),
        "PLATAFIRMA_INSTANCIA": str(srv_dir),
        "PF_PROJECOES_DIR": str(proj_dir),
        "PLATAFIRMA_VENVS": str(venvs_reg),
        "PF_RELEASE_EXPURGO_DOCKER": "0",
    }
    return proj_dir, ferr_arq, fam_atual, fam_velho, env_extra


def test_expurgar_fosseis_preserva_projecoes_e_ferramentas(tmp_path: Path) -> None:
    """expurgar_fosseis não remove /opt/platafirma/projecoes nem ferramentas e limpa fósseis reais."""
    proj_dir, ferr_arq, fam_atual, fam_velho, env_extra = _montar_arvore_expurgo(tmp_path)

    res = _rodar_bash(f'source "{_SCRIPT_LIB}" && expurgar_fosseis 0', env_extra=env_extra)

    assert res.returncode == 0, res.stderr
    assert "anterior:projecoes" not in res.stdout
    assert "arvore:projecoes/" not in res.stdout
    assert (proj_dir / "current").is_symlink()
    assert (proj_dir / "anterior").is_symlink()
    assert (proj_dir / "digest_atual" / "familias.json").is_file()
    assert (proj_dir / "digest_anterior" / "stacks.json").is_file()
    assert ferr_arq.is_file()
    assert fam_atual.is_dir()
    assert not fam_velho.exists()


def test_ativar_projecao_recusa_diretorio_incompleto_e_preserva_current(tmp_path: Path) -> None:
    """ativar_projecao recusa projeção sem artefato do manifesto mantendo current anterior intacto."""
    _criar_projecao(tmp_path, "digest_integro", incluir_stacks=True)
    ativar_projecao("digest_integro", raiz=tmp_path)
    assert os.readlink(tmp_path / "current") == "digest_integro"

    pasta_quebrada = _criar_projecao(tmp_path, "digest_incompleto", incluir_stacks=False)
    with pytest.raises(ErroCompilacaoProjecao, match=r"stacks \(stacks\.json\)"):
        ativar_projecao("digest_incompleto", raiz=tmp_path)

    assert os.readlink(tmp_path / "current") == "digest_integro"
    assert not (tmp_path / "anterior").exists()

    _gravar_json(pasta_quebrada / "stacks.json", {"versao_formato": 1, "stacks": []})
    ativar_projecao("digest_incompleto", raiz=tmp_path)
    assert os.readlink(tmp_path / "current") == "digest_incompleto"
    assert os.readlink(tmp_path / "anterior") == "digest_integro"


def test_cmd_promover_recompila_stacks_ausente_sem_deadlock(tmp_path: Path) -> None:
    """cmd_promover destrava bootstrap quando stacks.json está ausente e mantém recusa em --ensaio."""
    opt_dir = tmp_path / "opt"
    srv_dir = tmp_path / "srv"
    proj_dir = opt_dir / "projecoes"
    proj_dir.mkdir(parents=True, exist_ok=True)
    marca = tmp_path / "bootstrap.ok"

    script_real = f"""
source "{_SCRIPT_LIB}"
validar_repo_ou_sair() {{ :; }}
abrir_log_promover() {{ :; }}
achar_verbo() {{ return 1; }}
compilar_projecoes_release() {{
  mkdir -p "{proj_dir}/dig_boot"
  printf '{{"versao_formato": 1, "stacks": []}}\\n' > "{proj_dir}/dig_boot/stacks.json"
  PROJECAO_PENDENTE_DIGEST="dig_boot"
  return 0
}}
ativar_projecao_release() {{
  ln -sfn "dig_boot" "{proj_dir}/current"
  return 0
}}
garantir_espelho() {{
  printf 'destravou\\n' > "{marca}"
  exit 0
}}
cmd_promover platafirma-harness deadbeef
"""
    env_comum = {
        "AQUI": str(_RAIZ_REPO / "bin"),
        "PF_RELEASE_RAIZ": str(opt_dir),
        "PLATAFIRMA_RELEASE": str(opt_dir / "current"),
        "PLATAFIRMA_INSTANCIA": str(srv_dir),
        "PF_PROJECOES_DIR": str(proj_dir),
        "PF_RELEASE_EXPURGO_DOCKER": "0",
    }

    res_real = _rodar_bash(script_real, env_extra=env_comum)
    assert res_real.returncode == 0, res_real.stderr
    assert marca.read_text(encoding="utf-8").strip() == "destravou"
    assert (proj_dir / "current" / "stacks.json").is_file()

    proj_ensaio = tmp_path / "opt_ensaio" / "projecoes"
    proj_ensaio.mkdir(parents=True, exist_ok=True)
    script_ensaio = f"""
source "{_SCRIPT_LIB}"
validar_repo_ou_sair() {{ :; }}
abrir_log_promover() {{ :; }}
achar_verbo() {{ return 1; }}
cmd_promover --ensaio platafirma-harness deadbeef
"""
    res_ensaio = _rodar_bash(
        script_ensaio,
        env_extra={
            **env_comum,
            "PF_RELEASE_RAIZ": str(tmp_path / "opt_ensaio"),
            "PLATAFIRMA_RELEASE": str(tmp_path / "opt_ensaio" / "current"),
            "PF_PROJECOES_DIR": str(proj_ensaio),
        },
    )
    assert res_ensaio.returncode == 3
    assert "projeção de stacks indisponível" in res_ensaio.stderr
