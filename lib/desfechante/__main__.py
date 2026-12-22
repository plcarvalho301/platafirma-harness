"""Linha de comando para verbos em shell: `python3 -m desfechante`, com os fatos em JSON na entrada."""

# homologação do 5231: mudança descartável para ler o alcance
import json
import os
import sys

from . import Fatos, resolver
from ._moldes import _em_uma_linha

_SAIDA_DE_FALHA = 3


def _principal():
    try:
        entrada = json.loads(sys.stdin.buffer.read())
        if not isinstance(entrada, dict):
            raise ValueError("a entrada deve ser um objeto JSON")
        if entrada.get("lote_estado") is not None:
            raise ValueError("item de lote não entra pela linha de comando")
        desfecho = resolver(Fatos(**entrada))
        if caminho := os.environ.get("PF_DESFECHO_ARQUIVO"):
            desfecho.gravar(caminho)
    except (OSError, TypeError, ValueError, RecursionError) as exc:
        print(f"desfechante: {' '.join(str(exc).split())}", file=sys.stderr)
        return _SAIDA_DE_FALHA
    falha = desfecho.fita.get("falha") or {}
    campos = [falha.get(nome, "") for nome in ("frase", "cura", "proximo")]
    if linha := desfecho.fita.get("aviso") or _em_uma_linha(*campos):
        print(linha, file=sys.stderr)
    return desfecho.saida


if __name__ == "__main__":
    sys.exit(_principal())
