"""Tira do texto o que não informa: cor de terminal, branco sobrando e linha idêntica repetida."""

import json
import re
from itertools import groupby

_REPETICAO_MIN = 4
_COR = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


def _eh_json(texto: str) -> bool:
    if not texto.lstrip().startswith(("{", "[")):
        return False
    try:
        json.loads(texto)
    except ValueError:
        return False
    return True


def _limpar_linhas(texto: str) -> tuple[str, tuple[str, ...]]:
    cruas = texto.split("\n")
    linhas = [linha.rstrip() for linha in cruas]
    branco = linhas != cruas
    repeticao = False
    # A última entrada vazia é o fim da última linha, e não uma linha em branco.
    fim = ""
    if len(linhas) > 1 and not linhas[-1]:
        linhas.pop()
        fim = "\n"
    saida: list[str] = []
    for linha, grupo in groupby(linhas):
        iguais = list(grupo)
        if not linha:
            branco = branco or len(iguais) > 1
            saida.append(linha)
        elif len(iguais) >= _REPETICAO_MIN:
            repeticao = True
            saida += (linha, f"[… {len(iguais) - 1} linhas idênticas omitidas]")
        else:
            saida += iguais
    # A conferência de JSON lê o texto inteiro: só vale a pena quando há o que tirar dele.
    if not (branco or repeticao) or _eh_json(texto):
        return texto, ()
    classes = (("branco",) if branco else ()) + (("repeticao",) if repeticao else ())
    return "\n".join(saida) + fim, classes


def limpar(texto: str, *, so_cor: bool) -> tuple[str, tuple[str, ...]]:
    """Devolve o texto limpo e o que saiu dele; sem ruído, volta o mesmo objeto."""
    classes: tuple[str, ...] = ()
    if "\x1b" in texto:
        sem_cor = _COR.sub("", texto)
        if sem_cor != texto:
            texto, classes = sem_cor, ("ansi",)
    if so_cor or not texto:
        return texto, classes
    texto, das_linhas = _limpar_linhas(texto)
    return texto, classes + das_linhas
