"""Gestor do depósito isolado de trabalhos custodiados (#4849 t4).

Opera estritamente confinado a `raiz_deposito` via descritor de diretório aberto
com `O_RDONLY | O_DIRECTORY | O_NOFOLLOW` e verificações por `lstat(..., dir_fd=...)`,
evitando travessia fora do depósito e recusa segura de links simbólicos.
"""

from __future__ import annotations

import contextlib
import errno
import os
import re
import stat
import tempfile
import uuid
from collections.abc import Callable, Collection
from contextlib import AbstractContextManager
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .envelope import FalhaFonte, UsoInvalido

if TYPE_CHECKING:
    from .memoria import MemoriaTrabalhos

_RE_SLUG_DEPOSITO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_ENTRADAS_IGNORADAS = frozenset({"lost+found"})
_FLAGS_DIR_SEGURO = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_PREFIXO_DESCARTE = ".descartando."


def gravar_bytes_atomico(destino: Path, conteudo: bytes, *, modo: int | None = None) -> None:
    """Grava arquivo de estado atomicamente via `mkstemp` + `fsync` + `os.replace` (L1)."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_nome = tempfile.mkstemp(prefix=f".{destino.name}.", dir=str(destino.parent))
    try:
        if modo is not None:
            os.fchmod(fd, modo)
        with os.fdopen(fd, "wb") as fh:
            fh.write(conteudo)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_nome, destino)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_nome)
        raise


def validar_slug_deposito(slug: str | None) -> str:
    """Valida um slug de trabalho no depósito sem permitir ponto inicial nem travessia."""
    if not isinstance(slug, str):
        raise UsoInvalido("trabalho-invalido")
    limpo = slug.strip()
    if (
        not limpo
        or limpo.startswith(".")
        or limpo in _ENTRADAS_IGNORADAS
        or ".." in limpo
        or "/" in limpo
        or "\\" in limpo
        or "\x00" in limpo
        or not _RE_SLUG_DEPOSITO.fullmatch(limpo)
    ):
        raise UsoInvalido("trabalho-invalido")
    return limpo


def _iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _abrir_dir_seguro(caminho: str | os.PathLike[str], *, dir_fd: int | None = None) -> int:
    if dir_fd is None:
        return os.open(caminho, _FLAGS_DIR_SEGURO)
    return os.open(caminho, _FLAGS_DIR_SEGURO, dir_fd=dir_fd)


def _medir_arvore_dir_fd(dir_fd: int, st_raiz: os.stat_result) -> tuple[int, int, float, float]:
    """Mede bytes, contagem de arquivos regulares e timestamps sem seguir symlinks."""
    tamanho_bytes = 0
    arquivos = 0
    min_ts = st_raiz.st_mtime
    max_ts = st_raiz.st_mtime

    for nome in os.listdir(dir_fd):
        try:
            st = os.lstat(nome, dir_fd=dir_fd)
        except FileNotFoundError:
            continue
        min_ts = min(min_ts, st.st_mtime)
        max_ts = max(max_ts, st.st_mtime)
        if stat.S_ISREG(st.st_mode):
            tamanho_bytes += st.st_size
            arquivos += 1
        elif stat.S_ISDIR(st.st_mode):
            try:
                sub_fd = _abrir_dir_seguro(nome, dir_fd=dir_fd)
            except OSError:
                continue
            try:
                sub_bytes, sub_arqs, sub_min, sub_max = _medir_arvore_dir_fd(sub_fd, st)
            finally:
                os.close(sub_fd)
            tamanho_bytes += sub_bytes
            arquivos += sub_arqs
            min_ts = min(min_ts, sub_min)
            max_ts = max(max_ts, sub_max)
    return tamanho_bytes, arquivos, min_ts, max_ts


def _eh_arquivo_regular(dir_fd: int, nome: str) -> bool:
    try:
        st = os.lstat(nome, dir_fd=dir_fd)
    except FileNotFoundError:
        return False
    return stat.S_ISREG(st.st_mode)


def _resolver_atividade(
    slug: str,
    tarefas_ativas: Callable[[str], bool] | Collection[str] | None,
) -> bool:
    if tarefas_ativas is None:
        return False
    if callable(tarefas_ativas):
        return bool(tarefas_ativas(slug))
    return slug in tarefas_ativas


def _remover_arvore_dir_fd(dir_fd: int) -> int:
    """Remove recursivamente o conteúdo de `dir_fd` sem seguir symlinks; devolve bytes liberados."""
    bytes_liberados = 0
    for nome in os.listdir(dir_fd):
        try:
            st = os.lstat(nome, dir_fd=dir_fd)
        except FileNotFoundError:
            continue
        if stat.S_ISDIR(st.st_mode):
            sub_fd = _abrir_dir_seguro(nome, dir_fd=dir_fd)
            try:
                bytes_liberados += _remover_arvore_dir_fd(sub_fd)
            finally:
                os.close(sub_fd)
            os.rmdir(nome, dir_fd=dir_fd)
        else:
            if stat.S_ISREG(st.st_mode):
                bytes_liberados += st.st_size
            os.unlink(nome, dir_fd=dir_fd)
    return bytes_liberados


def listar_trabalhos(
    raiz_deposito: Path,
    *,
    tarefas_ativas: Callable[[str], bool] | Collection[str] | None = None,
) -> dict[str, Any]:
    """Lista trabalhos custodiados não ocultos em `raiz_deposito` sem alterar arquivos."""
    try:
        raiz_fd = _abrir_dir_seguro(raiz_deposito)
    except FileNotFoundError:
        return {"trabalhos": [], "total": 0, "tamanho_total_bytes": 0}
    except OSError as exc:
        raise FalhaFonte("deposito-indisponivel", detalhe=str(exc)) from exc

    itens: list[dict[str, Any]] = []
    try:
        for nome in sorted(os.listdir(raiz_fd)):
            if nome.startswith(".") or nome in _ENTRADAS_IGNORADAS:
                continue
            try:
                st = os.lstat(nome, dir_fd=raiz_fd)
            except FileNotFoundError:
                continue
            if not stat.S_ISDIR(st.st_mode):
                continue
            try:
                trab_fd = _abrir_dir_seguro(nome, dir_fd=raiz_fd)
            except OSError:
                continue
            try:
                tamanho_bytes, arquivos, min_ts, max_ts = _medir_arvore_dir_fd(trab_fd, st)
                tem_manifesto = _eh_arquivo_regular(trab_fd, "MANIFESTO.jsonl")
                tem_grafo = _eh_arquivo_regular(trab_fd, "grafo.jsonl")
            finally:
                os.close(trab_fd)
            itens.append(
                {
                    "trabalho": nome,
                    "criado_em": _iso_utc(min_ts),
                    "atualizado_em": _iso_utc(max_ts),
                    "tamanho_bytes": tamanho_bytes,
                    "arquivos": arquivos,
                    "tem_manifesto": tem_manifesto,
                    "tem_grafo": tem_grafo,
                    "tarefa_ativa": _resolver_atividade(nome, tarefas_ativas),
                }
            )
    finally:
        os.close(raiz_fd)

    itens.sort(key=lambda item: (item["atualizado_em"], item["trabalho"]), reverse=True)
    return {
        "trabalhos": itens,
        "total": len(itens),
        "tamanho_total_bytes": sum(int(i["tamanho_bytes"]) for i in itens),
    }


def _reservar_descarte_atomico(
    raiz_fd: int,
    slug: str,
    *,
    tem_tarefa_ativa: Callable[[str], bool] | None,
    memoria: MemoriaTrabalhos | None,
) -> str:
    if tem_tarefa_ativa is not None and tem_tarefa_ativa(slug):
        raise FalhaFonte("trabalho-em-uso", trabalho=slug)
    try:
        st = os.lstat(slug, dir_fd=raiz_fd)
    except FileNotFoundError as exc:
        raise FalhaFonte("trabalho-inexistente", trabalho=slug) from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise UsoInvalido("trabalho-invalido")

    nome_staging = f"{_PREFIXO_DESCARTE}{slug}.{uuid.uuid4().hex[:8]}"
    try:
        os.rename(slug, nome_staging, src_dir_fd=raiz_fd, dst_dir_fd=raiz_fd)
    except FileNotFoundError as exc:
        raise FalhaFonte("trabalho-inexistente", trabalho=slug) from exc
    except OSError as exc:
        if exc.errno in (errno.ENOTDIR, errno.ELOOP):
            raise UsoInvalido("trabalho-invalido") from exc
        raise FalhaFonte("falha-descarte-trabalho", trabalho=slug, detalhe=str(exc)) from exc

    if memoria is not None:
        memoria.esquecer(slug)
    return nome_staging


def descartar_trabalho(
    raiz_deposito: Path,
    slug: str,
    *,
    tem_tarefa_ativa: Callable[[str], bool] | None = None,
    trava: AbstractContextManager[Any] | None = None,
    memoria: MemoriaTrabalhos | None = None,
) -> dict[str, Any]:
    """Remove recursivamente apenas o diretório do trabalho confinado à raiz do depósito."""
    slug_limpo = validar_slug_deposito(slug)
    try:
        raiz_fd = _abrir_dir_seguro(raiz_deposito)
    except FileNotFoundError as exc:
        raise FalhaFonte("trabalho-inexistente", trabalho=slug_limpo) from exc
    except OSError as exc:
        if exc.errno in (errno.ENOTDIR, errno.ELOOP):
            raise UsoInvalido("trabalho-invalido") from exc
        raise FalhaFonte("deposito-indisponivel", detalhe=str(exc)) from exc

    ctx_trava = trava if trava is not None else contextlib.nullcontext()
    try:
        with ctx_trava:
            nome_staging = _reservar_descarte_atomico(
                raiz_fd,
                slug_limpo,
                tem_tarefa_ativa=tem_tarefa_ativa,
                memoria=memoria,
            )
        staging_fd = _abrir_dir_seguro(nome_staging, dir_fd=raiz_fd)
        try:
            bytes_liberados = _remover_arvore_dir_fd(staging_fd)
        finally:
            os.close(staging_fd)
        os.rmdir(nome_staging, dir_fd=raiz_fd)
    finally:
        os.close(raiz_fd)

    return {
        "trabalho": slug_limpo,
        "removido": True,
        "bytes_liberados": bytes_liberados,
    }
