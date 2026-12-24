"""Golden da release: o arquivo que declara o que está no ar, com uma linha por stack.

Mora em `<raiz da release>/release/<slug>.json`. A promoção é quem grava; a conferência de
produção lê. Cada linha traz a revisão de cada repositório de que a stack é feita (`fontes`) e
as imagens por digest.
"""
from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import raizes

CHAVE_RELEASE_DA_CASA = "release:casa"
PASTA_DO_GOLDEN = "release"
_MODO_ARQUIVO = 0o644
_MODO_PASTA = 0o755

Linhas = dict[str, dict[str, Any]]


class ErroGoldenDaRelease(RuntimeError):
    """O golden existe e não se deixa ler, ou não se deixa gravar."""


def caminho_do_golden(chave: str = CHAVE_RELEASE_DA_CASA, raiz: Path | None = None) -> Path:
    """Arquivo do golden da release `chave` sob a raiz da release."""
    slug = chave.removeprefix("release:")
    return (raiz or raizes.release_raiz()) / PASTA_DO_GOLDEN / f"{slug}.json"


def ler_linhas(chave: str = CHAVE_RELEASE_DA_CASA, raiz: Path | None = None) -> Linhas:
    """Linhas do golden por slug de stack; vazio quando a release ainda não tem golden.

    Levanta `ErroGoldenDaRelease` quando o arquivo existe e está ilegível, para que ninguém
    tome a declaração estragada por uma release sem stacks.
    """
    arquivo = caminho_do_golden(chave, raiz)
    try:
        documento = json.loads(arquivo.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ErroGoldenDaRelease(f"golden de {chave} ilegível em {arquivo}: {exc}") from exc
    linhas = documento.get("stacks") if isinstance(documento, Mapping) else None
    if not isinstance(linhas, Mapping):
        raise ErroGoldenDaRelease(f"golden de {chave} sem o mapa `stacks` em {arquivo}")
    return {str(slug): dict(linha) for slug, linha in linhas.items() if isinstance(linha, Mapping)}


@contextmanager
def _trava(arquivo: Path) -> Iterator[None]:
    with arquivo.with_name(f".{arquivo.name}.lock").open("a") as trava:
        fcntl.flock(trava, fcntl.LOCK_EX)
        yield


def trocar_linhas(
    trocar: Callable[[Linhas], Linhas],
    chave: str = CHAVE_RELEASE_DA_CASA,
    raiz: Path | None = None,
) -> Linhas:
    """Grava o que `trocar` devolve a partir das linhas vigentes e devolve o que gravou.

    A leitura e a gravação correm sob a mesma trava, para que duas promoções próximas não
    apaguem a linha uma da outra. O arquivo troca de uma vez: quem lê vê o antigo ou o novo.
    """
    arquivo = caminho_do_golden(chave, raiz)
    temporario = arquivo.with_name(f".{arquivo.name}.{os.getpid()}.tmp")
    try:
        arquivo.parent.mkdir(mode=_MODO_PASTA, parents=True, exist_ok=True)
        with _trava(arquivo):
            linhas = trocar(ler_linhas(chave, raiz))
            documento = {"release": chave, "stacks": dict(sorted(linhas.items()))}
            temporario.write_text(
                json.dumps(documento, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            temporario.chmod(_MODO_ARQUIVO)
            temporario.replace(arquivo)
    except OSError as exc:
        raise ErroGoldenDaRelease(f"golden de {chave} não gravado em {arquivo}: {exc}") from exc
    return linhas
