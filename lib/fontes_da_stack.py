"""De que repositório é a revisão pedida para uma stack, e de que revisão ela roda.

Uma stack pode ser feita de mais de um repositório. Quem promove diz a stack e a revisão, e o
repositório sai daqui: é a fonte da stack cujo espelho tem aquela revisão.

Uso na casca: `python3 -m fontes_da_stack <stack> [<revisão>]`, com a projeção de stacks na
entrada padrão. Imprime o repositório; sai 1, sem imprimir, quando a stack não existe.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import raizes

_ESPELHO = ".repo.git"
_PRAZO_GIT_S = 60.0
_RE_SHA = re.compile(r"[0-9a-fA-F]{7,40}")


def fontes_da_stack(stack: Mapping[str, Any]) -> tuple[str, ...]:
    """Repositórios de que a stack é feita, o da composição primeiro."""
    return tuple(str(repo) for repo in stack.get("fontes") or (stack.get("repo"),) if repo)


def _git(espelho: Path, *args: str) -> bool:
    try:
        saida = subprocess.run(
            ["git", f"--git-dir={espelho}", *args],
            capture_output=True,
            check=False,
            timeout=_PRAZO_GIT_S,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return saida.returncode == 0


def repositorio_da_revisao(fontes: Sequence[str], revisao: str, raiz: Path | None = None) -> str:
    """A fonte cujo espelho tem `revisao`; a da composição quando nenhuma tem ou só há uma.

    Tag e ramo existem em todos os repositórios com o mesmo nome e valem para o da composição.
    A revisão recém-empurrada ainda não está no espelho, e por isso há busca na origem antes de
    desistir.
    """
    if len(fontes) == 1 or not _RE_SHA.fullmatch(revisao):
        return fontes[0]
    espelhos = {repo: (raiz or raizes.release_raiz()) / repo / _ESPELHO for repo in fontes}
    for buscar_na_origem in (False, True):
        for repo, espelho in espelhos.items():
            if buscar_na_origem and not _git(espelho, "fetch", "-q", "origin"):
                continue
            if _git(espelho, "cat-file", "-e", f"{revisao}^{{commit}}"):
                return repo
    return fontes[0]


def revisao_dos_conteineres(conteineres: Iterable[Mapping[str, Any]], repo: str) -> str:
    """Revisão da árvore de `repo` de que rodam os contêineres de pé; vazia quando nenhum a mostra.

    Subir de novo só recria o contêiner que mudou, e por isso vale o criado por último. O parado não
    conta: a stack sob demanda sobe da imagem da release, e não do contêiner que ficou.
    """
    na_arvore = re.compile(rf"/{re.escape(repo)}/([0-9a-f]{{40}})/")
    de_pe = [c for c in conteineres if c.get("ativo")]
    for conteiner in sorted(de_pe, key=lambda c: str(c.get("criado_em") or ""), reverse=True):
        achado = na_arvore.search(str(conteiner.get("config_files") or ""))
        if achado:
            return achado.group(1)
    return ""


def main(argv: Sequence[str]) -> int:
    """Resolve a stack da linha de comando contra a projeção lida da entrada padrão."""
    slug, revisao = argv[0], argv[1] if len(argv) > 1 else ""
    try:
        projecao = json.load(sys.stdin)
    except ValueError:
        return 1
    stacks = projecao.get("stacks", [projecao]) if isinstance(projecao, Mapping) else projecao
    for stack in stacks:
        if stack.get("slug") == slug and (fontes := fontes_da_stack(stack)):
            print(repositorio_da_revisao(fontes, revisao))
            return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
