"""Os eventos de mensagem guardados na instância até o banco de eventos os aceitar.

Cada evento mora num arquivo próprio, em `var/eventos/guardados/<evento_id>.json`. Guardar não fala com a rede, e por
isso quem publica não espera o banco nem perde o evento quando ele está fora do ar. Quem entrega é a passada do `sinal`,
a cada minuto.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import raizes


class EventosGuardados:
    """A pasta dos eventos da família `mensagem` que esperam entrega.

    Um arquivo por evento dispensa trava entre os processos que guardam. `ler` e `gravar` têm a forma da fila local da
    sonda (`bin/_metrica/eventos.py`), para a entrega em lote ser a mesma.
    """

    def __init__(self, pasta: Path | None = None) -> None:
        self.pasta = pasta or raizes.instancia() / "var" / "eventos" / "guardados"
        self._lidos: dict[str, Path] = {}

    def guardar(self, evento: Mapping[str, Any]) -> None:
        """Grava o evento em disco e só volta com ele inteiro lá. Levanta `OSError` quando o disco recusa."""
        self.pasta.mkdir(parents=True, exist_ok=True)
        descritor, provisorio = tempfile.mkstemp(dir=self.pasta, prefix=".", suffix=".tmp")
        try:
            with open(descritor, "w", encoding="utf-8") as f:
                json.dump(evento, f, ensure_ascii=False, separators=(",", ":"))
                f.flush()
                os.fsync(f.fileno())
            os.replace(provisorio, self.pasta / f"{evento['evento_id']}.json")
        except BaseException:
            Path(provisorio).unlink(missing_ok=True)
            raise

    def ler(self) -> list[dict[str, Any]]:
        """Os eventos que esperam entrega. O arquivo que não se lê fica na pasta e não prende os outros."""
        self._lidos = {}
        eventos = []
        for arquivo in sorted(self.pasta.glob("*.json")):
            try:
                evento = json.loads(arquivo.read_text(encoding="utf-8"))
                self._lidos[evento["evento_id"]] = arquivo
            except (OSError, ValueError, KeyError, TypeError):
                continue
            eventos.append(evento)
        return eventos

    def gravar(self, restantes: Iterable[Mapping[str, Any]]) -> None:
        """Apaga o que a última leitura devolveu e não está em `restantes`.

        O evento guardado depois dessa leitura fica para a próxima, porque quem entrega ainda não o viu.
        """
        ficam = {evento["evento_id"] for evento in restantes}
        for evento_id, arquivo in self._lidos.items():
            if evento_id not in ficam:
                arquivo.unlink(missing_ok=True)
