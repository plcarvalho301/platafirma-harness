"""Entrega à porta quantas voltas um motor deu, por um arquivo privado, fora da saída do verbo.

As voltas são telemetria: ficam no registro da chamada, na sessão, e não no laudo que a cadeira lê.
O motor as manda no campo `_motor`, ao lado do laudo, com `chave` e `voltas`.
"""
from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

CAMPO = "_motor"
VARIAVEL_DO_ARQUIVO = "PF_MOTOR_ARQUIVO"


def separar_voltas(laudo: Mapping[str, Any]) -> dict[str, Any]:
    """Devolve o laudo sem o campo do motor e entrega o campo à porta, quando os dois existem."""
    corpo = dict(laudo)
    motor = corpo.pop(CAMPO, None)
    caminho = os.environ.get(VARIAVEL_DO_ARQUIVO, "").strip()
    if isinstance(motor, Mapping) and caminho:
        try:
            Path(caminho).write_text(json.dumps(dict(motor), ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass  # a telemetria perdida não derruba a leitura do laudo
    return corpo


__all__ = ["CAMPO", "VARIAVEL_DO_ARQUIVO", "separar_voltas"]
