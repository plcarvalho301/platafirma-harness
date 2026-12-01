"""Admissão exclusiva, reserva e prazo de extração externo ao SQL."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from psycopg import Connection

import fcntl
import shutil
import threading
from contextlib import contextmanager

from . import Falha, exigir


MEM_MIN_BYTES = 6 * 1024**3
DISCO_LIVRE_MIN_BYTES = 2 * 1024**3
DISCO_RESERVA_BYTES = 2 * 1024**3
DISCO_TOTAL_MAX_BYTES = 10 * 1024**3


def _gib(n_bytes: int) -> str:
    return f"{n_bytes / 1024**3:.2f} GiB"


def _memoria_disponivel_bytes(meminfo: Path = Path("/proc/meminfo")) -> int:
    mem = dict(
        linha.split(":", 1)
        for linha in meminfo.read_text(encoding="utf-8").splitlines()
        if ":" in linha
    )
    return int(mem["MemAvailable"].split()[0]) * 1024


@contextmanager
def admitir(raiz: Path, temporarios: Path | None = None) -> Iterator[None]:
    raiz.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(raiz / "admissao.lock", "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Falha(
                5, "fila-ocupada", "tente novamente após a execução ativa"
            ) from None
        mem_disp = _memoria_disponivel_bytes()
        if mem_disp < MEM_MIN_BYTES:
            falta = MEM_MIN_BYTES - mem_disp
            raise Falha(
                5,
                "fila-memoria",
                f"MemAvailable {_gib(mem_disp)} abaixo do mínimo de {_gib(MEM_MIN_BYTES)} "
                f"(faltam {_gib(falta)}); libere memória no host, confira com "
                "`ops ler telemetria hardware` e repita a chamada",
            )
        disco_livre = shutil.disk_usage(raiz).free
        if disco_livre < DISCO_LIVRE_MIN_BYTES:
            raise Falha(
                5,
                "fila-disco",
                f"disco livre {_gib(disco_livre)} abaixo do mínimo de "
                f"{_gib(DISCO_LIVRE_MIN_BYTES)} em {raiz}; libere espaço e repita a chamada",
            )
        total = sum(
            p.stat().st_size
            for p in raiz.rglob("*")
            if p.is_file() and not p.is_symlink()
        )
        if temporarios is not None:
            from .unidade import bytes_regulares
            total += sum(bytes_regulares(p) for p in temporarios.glob("*/analise") if p.is_dir())
        if total + DISCO_RESERVA_BYTES > DISCO_TOTAL_MAX_BYTES:
            raise Falha(
                5,
                "fila-disco-total",
                f"uso analítico {_gib(total)} + reserva {_gib(DISCO_RESERVA_BYTES)} "
                f"excede o teto de {_gib(DISCO_TOTAL_MAX_BYTES)}; descarte bases antigas "
                "com `analise descartar` e repita a chamada",
            )
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


@contextmanager
def prazo_extracao(conn: Connection, segundos: float = 120) -> Iterator[None]:
    venceu = threading.Event()

    def cancelar() -> None:
        venceu.set()
        try:
            conn.cancel()
        finally:
            conn.close()

    timer = threading.Timer(segundos, cancelar)
    timer.daemon = True
    timer.start()
    try:
        yield
        exigir(not venceu.is_set(), "prazo-extracao", 5)
    except Exception:
        if venceu.is_set():
            raise Falha(5, "prazo-extracao") from None
        raise
    finally:
        timer.cancel()
        timer.join(timeout=2)
