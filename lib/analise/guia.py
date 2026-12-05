"""Lê o procedimento de preparação em origin/main na hora da chamada."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from . import Falha

CAMINHO = "instancias/procedimento/escrever-receita-de-preparacao.md"


def ler() -> str:
    from raizes import release

    dev = Path(release()) / "harness/bin/dev"
    try:
        p = subprocess.run(
            [
                str(dev),
                "ler",
                "repositorio:platafirma-casa",
                CAMINHO,
                "--inteiro",
                "--json",
            ],
            capture_output=True,
            check=False,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise Falha(3, "guia-indisponivel", CAMINHO) from None
    if p.returncode:
        raise Falha(3, "guia-indisponivel", CAMINHO)
    try:
        dados = json.loads(p.stdout)
    except ValueError:
        raise Falha(3, "guia-indisponivel", CAMINHO) from None
    conteudo = dados.get("conteudo") if isinstance(dados, dict) else None
    if not isinstance(conteudo, str) or not conteudo:
        raise Falha(3, "guia-indisponivel", CAMINHO)
    return conteudo
