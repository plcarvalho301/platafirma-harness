"""Ajudantes compartilhados dos testes do verbo `ops` e das variantes (story #4500)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

HARNESS_ROOT = Path(__file__).resolve().parents[1]
BIN_OPS = HARNESS_ROOT / "bin" / "ops"
BIN_RELEASE = HARNESS_ROOT / "bin" / "release"
BIN_INFRA = HARNESS_ROOT / "bin" / "infra"

SAIDA_OK = 0
SAIDA_INEXISTENTE = 1
SAIDA_USO = 2
SAIDA_DEPENDENCIA = 3
SAIDA_NEGADA = 4
CAMPOS_RECUSA = ("codigo", "onde", "recebido", "regra", "cura", "proximo")


def env_variante(*, com_porta: bool, extras: dict[str, str] | None = None) -> dict[str, str]:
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


def rodar_bin(
    binario: Path,
    *args: str,
    com_porta: bool = False,
    extras: dict[str, str] | None = None,
    stdin_texto: str = "",
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(binario), *args],
        input=stdin_texto,
        capture_output=True,
        text=True,
        env=env_variante(com_porta=com_porta, extras=extras),
        timeout=20,
        check=False,
    )


def extrair_recusa(stderr: str) -> dict[str, Any]:
    linhas = [ln for ln in stderr.splitlines() if ln.strip()]
    assert linhas, f"stderr vazio: {stderr!r}"
    envelope = json.loads(linhas[-1])
    assert isinstance(envelope, dict), envelope
    erro = envelope["erro"] if isinstance(envelope.get("erro"), dict) else envelope
    for campo in CAMPOS_RECUSA:
        assert campo in erro, f"campo {campo!r} ausente em {erro!r}"
    return erro
