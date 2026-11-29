"""porta_cli.py — fronteira de subprocesso com `platafirma-porta` (stdlib pura, #4515.t3).

Invoca `python -m abertura` (JSON stdin/stdout) e `python -m postura.atos` (CLI) sobre a
árvore servida em `/opt/platafirma/current/porta/lib` (`PF_PORTA_DIR` em testes), falhando
fechado em saída 3 quando a release de `platafirma-porta` está ausente ou não responde.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

PRAZO_PADRAO_S = 30.0
SAIDA_DEPENDENCIA_AUSENTE = 3


def porta_dir() -> Path:
    """Resolve a árvore da release servida de `platafirma-porta`."""
    override = (os.environ.get("PF_PORTA_DIR") or "").strip()
    if override:
        return Path(override)
    release = Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"))
    return release / "porta"


def python_porta() -> str:
    """Resolve o interpretador Python do venv da porta (fallback para `sys.executable`)."""
    override = (os.environ.get("PF_PORTA_PYTHON") or "").strip()
    if override:
        return override
    release = Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"))
    cand = release / "venv" / "porta" / "bin" / "python"
    if cand.is_file() and os.access(cand, os.X_OK):
        return str(cand)
    return sys.executable


def _ambiente_porta(pdir: Path, env_extra: Mapping[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    entradas = [str(pdir / "lib"), str(pdir)]
    atual = (env.get("PYTHONPATH") or "").strip()
    if atual:
        entradas.append(atual)
    env["PYTHONPATH"] = ":".join(entradas)
    return env


def _erro_porta_indisponivel(detalhe: str) -> dict[str, object]:
    return {
        "ok": False,
        "codigo": "porta-indisponivel",
        "erro": detalhe,
    }


def chamar_abertura_json(
    ato: str,
    entrada: Mapping[str, object],
    *,
    timeout_s: float = PRAZO_PADRAO_S,
    env_extra: Mapping[str, str] | None = None,
) -> tuple[dict[str, object], int]:
    """Chama `python -m abertura <ato>` por JSON e devolve `(resposta, exit_code)`."""
    pdir = porta_dir()
    lib_abertura = pdir / "lib" / "abertura"
    if not lib_abertura.is_dir():
        return (
            _erro_porta_indisponivel(
                f"release de platafirma-porta indisponível: ausente {lib_abertura}"
            ),
            SAIDA_DEPENDENCIA_AUSENTE,
        )
    try:
        proc = subprocess.run(
            [python_porta(), "-m", "abertura", ato],
            input=json.dumps(dict(entrada), ensure_ascii=False),
            capture_output=True,
            text=True,
            env=_ambiente_porta(pdir, env_extra),
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return (
            _erro_porta_indisponivel(
                f"release de platafirma-porta não respondeu em {timeout_s}s (abertura {ato})"
            ),
            SAIDA_DEPENDENCIA_AUSENTE,
        )
    except OSError as exc:
        return (
            _erro_porta_indisponivel(f"falha ao executar abertura em {pdir}: {exc}"),
            SAIDA_DEPENDENCIA_AUSENTE,
        )

    bruto = (proc.stdout or "").strip()
    if not bruto:
        detalhe = (proc.stderr or "").strip() or f"exit {proc.returncode} sem saída JSON"
        return (
            _erro_porta_indisponivel(f"abertura {ato} em platafirma-porta falhou: {detalhe}"),
            SAIDA_DEPENDENCIA_AUSENTE,
        )
    try:
        dados = json.loads(bruto)
    except ValueError as exc:
        return (
            _erro_porta_indisponivel(f"abertura {ato} devolveu JSON inválido: {exc}"),
            SAIDA_DEPENDENCIA_AUSENTE,
        )
    if not isinstance(dados, dict):
        return (
            _erro_porta_indisponivel(f"abertura {ato} não devolveu objeto JSON"),
            SAIDA_DEPENDENCIA_AUSENTE,
        )
    return dados, proc.returncode


def chamar_postura_cli(
    argv: Sequence[str],
    *,
    timeout_s: float = PRAZO_PADRAO_S,
    env_extra: Mapping[str, str] | None = None,
) -> tuple[int, str, str]:
    """Chama `python -m postura.atos <argv>` em `platafirma-porta` e devolve `(rc, stdout, stderr)`."""
    pdir = porta_dir()
    atos_py = pdir / "lib" / "postura" / "atos.py"
    if not atos_py.is_file():
        return (
            SAIDA_DEPENDENCIA_AUSENTE,
            "",
            f"release de platafirma-porta indisponível: ausente {atos_py}\n",
        )
    try:
        proc = subprocess.run(
            [python_porta(), "-m", "postura.atos", *argv],
            capture_output=True,
            text=True,
            env=_ambiente_porta(pdir, env_extra),
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return (
            SAIDA_DEPENDENCIA_AUSENTE,
            "",
            f"release de platafirma-porta não respondeu em {timeout_s}s (postura.atos)\n",
        )
    except OSError as exc:
        return (
            SAIDA_DEPENDENCIA_AUSENTE,
            "",
            f"falha ao executar postura.atos em {pdir}: {exc}\n",
        )
    return proc.returncode, proc.stdout or "", proc.stderr or ""
