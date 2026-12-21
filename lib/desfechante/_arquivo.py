"""Gravação atômica do desfecho no arquivo privado da chamada."""

import json
import os
import tempfile
from collections.abc import Mapping


def _descongelar(valor):
    """Cópia em dict e list: json, asdict e deepcopy não aceitam mapa somente leitura."""
    if isinstance(valor, Mapping):
        return {chave: _descongelar(item) for chave, item in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [_descongelar(item) for item in valor]
    return valor


def _gravar(documento, caminho):
    caminho = os.path.abspath(caminho)
    # Na pasta do destino, porque a troca só é atômica no mesmo sistema de arquivos;
    # mkstemp já cria com permissão 0600.
    descritor, temporario = tempfile.mkstemp(prefix=".desfecho-", dir=os.path.dirname(caminho))
    try:
        with os.fdopen(descritor, "w", encoding="utf-8") as arquivo:
            json.dump(documento, arquivo, ensure_ascii=False)
        os.replace(temporario, caminho)
    except BaseException:
        os.unlink(temporario)
        raise
