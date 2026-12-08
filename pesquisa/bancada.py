"""Executor da bancada de comando livre na conta isolada (2026.4473.p12, r23, r24; #4849 t5).

Daemon de socket Unix (`ServidorBancada`) rodando como `pf-bancada` dentro de
`/run/netns/pf-coleta` sem saída de rede, e clientes internos (`executar_comando`,
`listar_saida`, `ler_saida_chunk`) chamados por `pesquisa/servico.py` e
`pesquisa/lote.py` sob `pf-coleta` pelo socket `0660`, sem sudo.

A passagem de derivados gerados em `<raiz_trabalho>/<slug>/saida` (`PF_BANCADA_SAIDA`)
corre exclusivamente pelo socket Unix em blocos de até 4 MiB, preservando modo 0700
e `UMask=0077` da conta `pf-bancada` e o depósito original somente leitura.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import errno
import hashlib
import json
import math
import os
import re
import signal
import socket
import socketserver
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from .envelope import FalhaFonte, UsoInvalido
from .manifesto import slug_trabalho

SOCK_PADRAO = "/run/pf-coleta-bancada/bancada.sock"
TRABALHO_RAIZ_PADRAO = "/srv/platafirma/coleta-bancada/trabalho"
DEPOSITO_PADRAO = "/srv/platafirma/coleta/deposito"
SAIDA_SUBPASTA = "saida"

TIMEOUT_PADRAO_S = 25.0
TIMEOUT_MIN_S = 1.0
TIMEOUT_MAX_S = 35.0
TIMEOUT_IO_SAIDA_S = 30.0

MAX_BYTES_PADRAO = 65536
MAX_BYTES_MIN = 256
MAX_BYTES_MAX = 262144
MAX_CHUNK_SAIDA_BYTES = 4 * 1024 * 1024
MAX_PROFUNDIDADE_SAIDA = 8

CODIGO_TEMPO_ESGOTADO = 124
_MARGEM_SOCKET_S = 5.0
_ESPERA_KILL_S = 1.0
_ESPERA_THREAD_S = 1.0
_CHUNK_PIPE = 4096
_CHUNK_HASH = 65536
_MAX_REQ_BYTES = 1024 * 1024
_MODO_SOCKET = 0o660
_UMASK_SOCKET = 0o117
_PATH_LIMPO = "/usr/local/bin:/usr/bin:/bin"
_RE_TRABALHO_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_FLAGS_DIR_SEGURO = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FLAGS_ARQ_SEGURO = os.O_RDONLY | os.O_NOFOLLOW


@dataclass(frozen=True, slots=True)
class RaizesBancada:
    """Diretórios de trabalho e depósito usados na execução local da bancada."""

    trabalho: Path
    deposito: Path


def _validar_slug(trabalho: str | None) -> str:
    slug = slug_trabalho(trabalho)
    if not _RE_TRABALHO_OK.fullmatch(slug) or ".." in slug:
        raise UsoInvalido("trabalho-invalido")
    return slug


def _validar_timeout(timeout_s: Any) -> float:
    if timeout_s is None:
        return TIMEOUT_PADRAO_S
    if isinstance(timeout_s, bool):
        raise UsoInvalido("parametro-bancada-invalido")
    try:
        prazo = float(timeout_s)
    except (TypeError, ValueError) as exc:
        raise UsoInvalido("parametro-bancada-invalido") from exc
    if not math.isfinite(prazo) or prazo < TIMEOUT_MIN_S or prazo > TIMEOUT_MAX_S:
        raise UsoInvalido("parametro-bancada-invalido")
    return prazo


def _validar_max_bytes(max_bytes: Any) -> int:
    if max_bytes is None:
        return MAX_BYTES_PADRAO
    if isinstance(max_bytes, bool):
        raise UsoInvalido("parametro-bancada-invalido")
    try:
        teto_f = float(max_bytes)
        teto = int(max_bytes)
    except (TypeError, ValueError) as exc:
        raise UsoInvalido("parametro-bancada-invalido") from exc
    if not math.isfinite(teto_f) or float(teto) != teto_f or teto < MAX_BYTES_MIN or teto > MAX_BYTES_MAX:
        raise UsoInvalido("parametro-bancada-invalido")
    return teto


def _validar_caminho_rel_saida(caminho_rel: Any) -> tuple[str, ...]:
    if not isinstance(caminho_rel, str):
        raise UsoInvalido("caminho-fora-da-saida-bancada")
    bruto = caminho_rel.strip()
    if not bruto or bruto.startswith("/") or "\\" in bruto or "\x00" in bruto:
        raise UsoInvalido("caminho-fora-da-saida-bancada")
    partes = PurePosixPath(bruto).parts
    if (
        not partes
        or len(partes) > MAX_PROFUNDIDADE_SAIDA
        or any(p in ("", ".", "..") or p.startswith(".") for p in partes)
    ):
        raise UsoInvalido("caminho-fora-da-saida-bancada")
    return partes


def _validar_offset_e_tamanho(offset: Any, tamanho: Any) -> tuple[int, int]:
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise UsoInvalido("parametro-bancada-invalido")
    if isinstance(tamanho, bool) or not isinstance(tamanho, int) or tamanho < 1 or tamanho > MAX_CHUNK_SAIDA_BYTES:
        raise UsoInvalido("parametro-bancada-invalido")
    return offset, tamanho


def validar_parametros(
    comando: Any,
    trabalho: str | None = None,
    timeout_s: Any = None,
    max_bytes: Any = None,
) -> tuple[str, str, float, int]:
    """Valida comando, slug de trabalho, prazo e teto de bytes da bancada."""
    if not isinstance(comando, str) or not comando.strip():
        raise UsoInvalido("comando-ausente")
    return comando, _validar_slug(trabalho), _validar_timeout(timeout_s), _validar_max_bytes(max_bytes)


def _preparar_area_trabalho(raiz_trabalho: Path, slug: str) -> tuple[Path, Path]:
    base = raiz_trabalho.resolve()
    base.mkdir(parents=True, exist_ok=True)
    alvo = (base / slug).resolve()
    try:
        alvo.relative_to(base)
    except ValueError as exc:
        raise UsoInvalido("trabalho-invalido") from exc
    alvo.mkdir(parents=True, exist_ok=True)
    dir_saida = alvo / SAIDA_SUBPASTA
    if dir_saida.is_symlink():
        raise UsoInvalido("caminho-fora-da-saida-bancada")
    dir_saida.mkdir(parents=True, exist_ok=True)
    return alvo, dir_saida


def _abrir_saida_dir_fd(raiz_trabalho: Path, slug: str) -> int | None:
    try:
        raiz_fd = os.open(raiz_trabalho, _FLAGS_DIR_SEGURO)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise FalhaFonte("arquivo-invalido-na-bancada", detalhe=str(exc)) from exc

    try:
        try:
            trab_fd = os.open(slug, _FLAGS_DIR_SEGURO, dir_fd=raiz_fd)
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise UsoInvalido("caminho-fora-da-saida-bancada") from exc
            raise FalhaFonte("arquivo-invalido-na-bancada", detalhe=str(exc)) from exc
    finally:
        os.close(raiz_fd)

    try:
        try:
            return os.open(SAIDA_SUBPASTA, _FLAGS_DIR_SEGURO, dir_fd=trab_fd)
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise UsoInvalido("caminho-fora-da-saida-bancada") from exc
            raise FalhaFonte("arquivo-invalido-na-bancada", detalhe=str(exc)) from exc
    finally:
        os.close(trab_fd)


def _medir_arquivo_saida_fd(dir_fd: int, nome: str) -> tuple[int, str]:
    try:
        arq_fd = os.open(nome, _FLAGS_ARQ_SEGURO, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise UsoInvalido("caminho-fora-da-saida-bancada") from exc
        raise FalhaFonte("arquivo-invalido-na-bancada", detalhe=f"{nome}: {exc.strerror or exc}") from exc
    try:
        st = os.fstat(arq_fd)
        if not stat.S_ISREG(st.st_mode):
            raise FalhaFonte("arquivo-invalido-na-bancada", detalhe=f"{nome}: nao e arquivo regular")
        hasher = hashlib.sha256()
        total = 0
        while True:
            bloco = os.read(arq_fd, _CHUNK_HASH)
            if not bloco:
                break
            total += len(bloco)
            hasher.update(bloco)
        return total, hasher.hexdigest()
    except OSError as exc:
        raise FalhaFonte("arquivo-invalido-na-bancada", detalhe=f"{nome}: {exc.strerror or exc}") from exc
    finally:
        os.close(arq_fd)


def _percorrer_saida_fd(
    dir_fd: int,
    prefixo: tuple[str, ...],
    itens: list[dict[str, Any]],
) -> None:
    for nome in sorted(os.listdir(dir_fd)):
        if nome.startswith("."):
            continue
        try:
            st = os.lstat(nome, dir_fd=dir_fd)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode):
            continue
        prox = (*prefixo, nome)
        if stat.S_ISDIR(st.st_mode):
            if len(prox) >= MAX_PROFUNDIDADE_SAIDA:
                continue
            try:
                sub_fd = os.open(nome, _FLAGS_DIR_SEGURO, dir_fd=dir_fd)
            except OSError:
                continue
            try:
                _percorrer_saida_fd(sub_fd, prox, itens)
            finally:
                os.close(sub_fd)
        elif stat.S_ISREG(st.st_mode):
            tamanho, sha256 = _medir_arquivo_saida_fd(dir_fd, nome)
            itens.append({"caminho_rel": "/".join(prox), "tamanho": tamanho, "sha256": sha256})


def listar_saida_local(
    trabalho: str | None,
    *,
    raiz_trabalho: Path | None = None,
) -> dict[str, Any]:
    """Lista arquivos regulares sob `<raiz_trabalho>/<slug>/saida` sem seguir symlinks."""
    slug = _validar_slug(trabalho)
    base_trab = raiz_trabalho or Path(os.environ.get("PF_BANCADA_TRABALHO_DIR", TRABALHO_RAIZ_PADRAO))
    saida_fd = _abrir_saida_dir_fd(base_trab, slug)
    if saida_fd is None:
        return {"trabalho": slug, "arquivos": [], "total": 0, "tamanho_total": 0}
    itens: list[dict[str, Any]] = []
    try:
        _percorrer_saida_fd(saida_fd, (), itens)
    finally:
        os.close(saida_fd)
    itens.sort(key=lambda item: str(item["caminho_rel"]))
    return {
        "trabalho": slug,
        "arquivos": itens,
        "total": len(itens),
        "tamanho_total": sum(int(i["tamanho"]) for i in itens),
    }


def _abrir_arquivo_saida_fd(saida_fd: int, partes: tuple[str, ...]) -> int:
    atual_fd = saida_fd
    fechar_atual = False
    try:
        for seg in partes[:-1]:
            try:
                prox_fd = os.open(seg, _FLAGS_DIR_SEGURO, dir_fd=atual_fd)
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise UsoInvalido("caminho-fora-da-saida-bancada") from exc
                raise FalhaFonte("arquivo-invalido-na-bancada", detalhe=f"{seg}: {exc.strerror or exc}") from exc
            if fechar_atual:
                os.close(atual_fd)
            atual_fd = prox_fd
            fechar_atual = True

        try:
            arq_fd = os.open(partes[-1], _FLAGS_ARQ_SEGURO, dir_fd=atual_fd)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise UsoInvalido("caminho-fora-da-saida-bancada") from exc
            raise FalhaFonte("arquivo-invalido-na-bancada", detalhe=f"{partes[-1]}: {exc.strerror or exc}") from exc
        return arq_fd
    finally:
        if fechar_atual:
            os.close(atual_fd)


def ler_saida_chunk_local(
    trabalho: str | None,
    caminho_rel: str,
    *,
    offset: int = 0,
    tamanho: int = MAX_CHUNK_SAIDA_BYTES,
    raiz_trabalho: Path | None = None,
) -> dict[str, Any]:
    """Lê fatia de até 4 MiB de um arquivo regular em `saida/` validando cada segmento."""
    slug = _validar_slug(trabalho)
    partes = _validar_caminho_rel_saida(caminho_rel)
    off, tam = _validar_offset_e_tamanho(offset, tamanho)
    base_trab = raiz_trabalho or Path(os.environ.get("PF_BANCADA_TRABALHO_DIR", TRABALHO_RAIZ_PADRAO))

    saida_fd = _abrir_saida_dir_fd(base_trab, slug)
    if saida_fd is None:
        raise FalhaFonte("arquivo-invalido-na-bancada", detalhe="saida-inexistente")
    try:
        arq_fd = _abrir_arquivo_saida_fd(saida_fd, partes)
    finally:
        os.close(saida_fd)

    try:
        st = os.fstat(arq_fd)
        if not stat.S_ISREG(st.st_mode):
            raise FalhaFonte("arquivo-invalido-na-bancada", detalhe="nao e arquivo regular")
        pedacos: list[bytes] = []
        restante = tam
        pos = off
        while restante > 0:
            bloco = os.pread(arq_fd, min(restante, _CHUNK_HASH), pos)
            if not bloco:
                break
            pedacos.append(bloco)
            pos += len(bloco)
            restante -= len(bloco)
        dados = b"".join(pedacos)
        return {
            "trabalho": slug,
            "caminho_rel": "/".join(partes),
            "offset": off,
            "tamanho": len(dados),
            "tamanho_arquivo": st.st_size,
            "eof": (off + len(dados)) >= st.st_size,
            "conteudo_b64": base64.b64encode(dados).decode("ascii"),
        }
    except OSError as exc:
        raise FalhaFonte("arquivo-invalido-na-bancada", detalhe=str(exc)) from exc
    finally:
        os.close(arq_fd)


def _sinalizar_grupo(pid: int, sig: int) -> None:
    if pid <= 0:
        return
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(pid, sig)


def _encerrar_grupo(pid: int, *, com_sigkill: bool = True) -> None:
    _sinalizar_grupo(pid, signal.SIGTERM)
    if not com_sigkill:
        return
    time.sleep(_ESPERA_KILL_S)
    _sinalizar_grupo(pid, signal.SIGKILL)


def _drenar_stream(
    stream: Any,
    destino: bytearray,
    estado: dict[str, Any],
    trava: threading.Lock,
) -> None:
    try:
        while True:
            bloco = stream.read(_CHUNK_PIPE)
            if not bloco:
                break
            with trava:
                restante = int(estado["restante"])
                if restante > 0:
                    fatia = bloco[:restante]
                    destino.extend(fatia)
                    estado["restante"] = restante - len(fatia)
                    if len(bloco) > len(fatia):
                        estado["truncado"] = True
                else:
                    estado["truncado"] = True
    except (OSError, ValueError):
        pass
    finally:
        with contextlib.suppress(OSError):
            stream.close()


def _montar_ambiente(raiz_trabalho: Path, raiz_deposito: Path, slug: str, dir_saida: Path) -> dict[str, str]:
    return {
        "PATH": _PATH_LIMPO,
        "HOME": str(raiz_trabalho.parent),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TERM": "dumb",
        "PF_DEPOSITO": str(raiz_deposito),
        "PF_TRABALHO": slug,
        "PF_DEPOSITO_TRABALHO": str(raiz_deposito / slug),
        "PF_BANCADA_SAIDA": str(dir_saida),
    }


def _esperar_termino_e_dreno(
    proc: subprocess.Popen[bytes],
    fios: tuple[threading.Thread, threading.Thread],
    prazo_limite: float,
) -> bool:
    """Aguarda o processo e o dreno dos pipes até `prazo_limite`, matando o grupo no estouro."""
    t_out, t_err = fios
    tempo_esgotado = False
    while proc.poll() is None:
        resta = prazo_limite - time.monotonic()
        if resta <= 0.0:
            tempo_esgotado = True
            _encerrar_grupo(proc.pid, com_sigkill=True)
            break
        time.sleep(min(0.05, resta))

    if not tempo_esgotado:
        for fio in (t_out, t_err):
            resta = max(0.05, prazo_limite - time.monotonic())
            fio.join(timeout=resta)
        if t_out.is_alive() or t_err.is_alive():
            tempo_esgotado = True
            _encerrar_grupo(proc.pid, com_sigkill=True)
            t_out.join(timeout=_ESPERA_THREAD_S)
            t_err.join(timeout=_ESPERA_THREAD_S)
    else:
        t_out.join(timeout=_ESPERA_THREAD_S)
        t_err.join(timeout=_ESPERA_THREAD_S)

    if proc.poll() is None:
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.communicate(timeout=_ESPERA_KILL_S)
    return tempo_esgotado


def executar_local(
    comando: str,
    *,
    trabalho: str | None = None,
    timeout_s: float = TIMEOUT_PADRAO_S,
    max_bytes: int = MAX_BYTES_PADRAO,
    raizes: RaizesBancada | None = None,
) -> dict[str, Any]:
    """Executa `/bin/bash -c <comando>` no processo local da bancada com teto de tempo e saída."""
    cmd, slug, prazo, teto = validar_parametros(comando, trabalho, timeout_s, max_bytes)
    base_trab = raizes.trabalho if raizes is not None else Path(
        os.environ.get("PF_BANCADA_TRABALHO_DIR", TRABALHO_RAIZ_PADRAO)
    )
    base_dep = raizes.deposito if raizes is not None else Path(
        os.environ.get("PF_PESQUISA_DIR", DEPOSITO_PADRAO)
    )
    cwd, dir_saida = _preparar_area_trabalho(base_trab, slug)
    env = _montar_ambiente(base_trab.resolve(), base_dep, slug, dir_saida)

    t0 = time.monotonic()
    prazo_limite = t0 + prazo
    proc = subprocess.Popen(
        ["/bin/bash", "-c", cmd],
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )

    buf_out = bytearray()
    buf_err = bytearray()
    estado: dict[str, Any] = {"restante": teto, "truncado": False}
    trava = threading.Lock()

    t_out = threading.Thread(
        target=_drenar_stream,
        args=(proc.stdout, buf_out, estado, trava),
        name="bancada-stdout",
        daemon=True,
    )
    t_err = threading.Thread(
        target=_drenar_stream,
        args=(proc.stderr, buf_err, estado, trava),
        name="bancada-stderr",
        daemon=True,
    )
    t_out.start()
    t_err.start()

    try:
        tempo_esgotado = _esperar_termino_e_dreno(proc, (t_out, t_err), prazo_limite)
    finally:
        _encerrar_grupo(proc.pid, com_sigkill=False)

    duracao_ms = int((time.monotonic() - t0) * 1000)
    codigo_saida = (
        CODIGO_TEMPO_ESGOTADO
        if tempo_esgotado
        else int(proc.returncode if proc.returncode is not None else 1)
    )
    return {
        "saida": buf_out.decode("utf-8", errors="replace"),
        "erro": buf_err.decode("utf-8", errors="replace"),
        "codigo_saida": codigo_saida,
        "tempo_esgotado": tempo_esgotado,
        "truncado": bool(estado["truncado"]),
        "duracao_ms": duracao_ms,
        "cwd": str(cwd),
        "saida_dir": str(dir_saida),
    }


def _chamar_socket_bancada(
    req: dict[str, Any],
    *,
    timeout_s: float,
    sock_path: str | Path | None = None,
) -> dict[str, Any]:
    caminho = str(sock_path or os.environ.get("PF_BANCADA_SOCK", SOCK_PADRAO))
    raw_req = (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8")

    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
            cli.settimeout(timeout_s + _MARGEM_SOCKET_S)
            cli.connect(caminho)
            cli.sendall(raw_req)
            cli.shutdown(socket.SHUT_WR)
            partes: list[bytes] = []
            while True:
                chunk = cli.recv(_CHUNK_HASH)
                if not chunk:
                    break
                partes.append(chunk)
    except OSError as exc:
        raise FalhaFonte(
            "bancada-indisponivel",
            detalhe=f"{type(exc).__name__}: {str(exc)[:180]}",
        ) from exc

    bruto = b"".join(partes).decode("utf-8", errors="replace").strip()
    if not bruto:
        raise FalhaFonte("bancada-indisponivel", detalhe="resposta-vazia")
    try:
        resp = json.loads(bruto)
    except ValueError as exc:
        raise FalhaFonte("bancada-indisponivel", detalhe="resposta-invalida") from exc
    if not isinstance(resp, dict):
        raise FalhaFonte("bancada-indisponivel", detalhe="resposta-invalida")
    if not resp.get("ok"):
        causa = str(resp.get("causa") or "bancada-indisponivel")
        if resp.get("erro_tipo") == "uso":
            raise UsoInvalido(causa)
        detalhe = str(resp.get("detalhe") or "")
        raise FalhaFonte(causa, **({"detalhe": detalhe} if detalhe else {}))
    resultado = resp.get("resultado")
    if not isinstance(resultado, dict):
        raise FalhaFonte("bancada-indisponivel", detalhe="resultado-invalido")
    return resultado


def executar_comando(
    comando: str,
    *,
    trabalho: str | None = None,
    timeout_s: float = TIMEOUT_PADRAO_S,
    max_bytes: int = MAX_BYTES_PADRAO,
    sock_path: str | Path | None = None,
) -> dict[str, Any]:
    """Cliente interno chamado pelo serviço de pesquisa para rodar comando via socket Unix."""
    cmd, slug, prazo, teto = validar_parametros(comando, trabalho, timeout_s, max_bytes)
    req = {
        "acao": "executar",
        "comando": cmd,
        "trabalho": slug,
        "timeout_s": prazo,
        "max_bytes": teto,
    }
    return _chamar_socket_bancada(req, timeout_s=prazo, sock_path=sock_path)


def listar_saida(
    trabalho: str | None,
    *,
    sock_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Lista arquivos regulares de `saida/` do trabalho pela interface confinada do socket Unix."""
    slug = _validar_slug(trabalho)
    res = _chamar_socket_bancada(
        {"acao": "listar-saida", "trabalho": slug},
        timeout_s=TIMEOUT_IO_SAIDA_S,
        sock_path=sock_path,
    )
    arquivos = res.get("arquivos")
    if not isinstance(arquivos, list):
        raise FalhaFonte("arquivo-invalido-na-bancada", detalhe="listagem-invalida")
    return [dict(item) for item in arquivos if isinstance(item, dict)]


def ler_saida_chunk(
    trabalho: str | None,
    caminho_rel: str,
    *,
    offset: int = 0,
    tamanho: int = MAX_CHUNK_SAIDA_BYTES,
    sock_path: str | Path | None = None,
) -> bytes:
    """Lê uma fatia de até 4 MiB de um arquivo em `saida/` pela interface do socket Unix."""
    slug = _validar_slug(trabalho)
    partes = _validar_caminho_rel_saida(caminho_rel)
    off, tam = _validar_offset_e_tamanho(offset, tamanho)
    res = _chamar_socket_bancada(
        {
            "acao": "ler-saida",
            "trabalho": slug,
            "caminho_rel": "/".join(partes),
            "offset": off,
            "tamanho": tam,
        },
        timeout_s=TIMEOUT_IO_SAIDA_S,
        sock_path=sock_path,
    )
    b64 = res.get("conteudo_b64")
    if not isinstance(b64, str):
        raise FalhaFonte("arquivo-invalido-na-bancada", detalhe="chunk-sem-base64")
    try:
        return base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise FalhaFonte("arquivo-invalido-na-bancada", detalhe=f"base64-invalido: {exc}") from exc


def _despachar_acao_local(srv: ServidorBancada, dados: dict[str, Any]) -> dict[str, Any]:
    acao = str(dados.get("acao") or "executar").strip().lower()
    if acao == "executar":
        return executar_local(
            dados.get("comando"),  # type: ignore[arg-type]
            trabalho=dados.get("trabalho"),
            timeout_s=dados.get("timeout_s", TIMEOUT_PADRAO_S),
            max_bytes=dados.get("max_bytes", MAX_BYTES_PADRAO),
            raizes=RaizesBancada(trabalho=srv.raiz_trabalho, deposito=srv.raiz_deposito),
        )
    if acao == "listar-saida":
        return listar_saida_local(dados.get("trabalho"), raiz_trabalho=srv.raiz_trabalho)
    if acao == "ler-saida":
        return ler_saida_chunk_local(
            dados.get("trabalho"),
            dados.get("caminho_rel"),  # type: ignore[arg-type]
            offset=dados.get("offset", 0),
            tamanho=dados.get("tamanho", MAX_CHUNK_SAIDA_BYTES),
            raiz_trabalho=srv.raiz_trabalho,
        )
    raise UsoInvalido(f"acao-bancada-desconhecida:{acao}")


class _HandlerBancada(socketserver.StreamRequestHandler):
    def _enviar(self, payload: dict[str, Any]) -> None:
        raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        self.wfile.write(raw)
        self.wfile.flush()

    def handle(self) -> None:
        srv: ServidorBancada = self.server  # type: ignore[assignment]
        linha = self.rfile.readline(_MAX_REQ_BYTES + 1)
        if not linha:
            return
        if len(linha) > _MAX_REQ_BYTES:
            self._enviar({"ok": False, "erro_tipo": "uso", "causa": "requisicao-acima-do-teto"})
            return
        try:
            dados = json.loads(linha.decode("utf-8"))
        except (ValueError, UnicodeError):
            self._enviar({"ok": False, "erro_tipo": "uso", "causa": "json-invalido"})
            return
        if not isinstance(dados, dict):
            self._enviar({"ok": False, "erro_tipo": "uso", "causa": "json-invalido"})
            return
        try:
            res = _despachar_acao_local(srv, dados)
            self._enviar({"ok": True, "resultado": res})
        except UsoInvalido as exc:
            self._enviar({"ok": False, "erro_tipo": "uso", "causa": exc.causa})
        except FalhaFonte as exc:
            det = str(exc.extra.get("detalhe") or "")
            self._enviar(
                {
                    "ok": False,
                    "erro_tipo": "fonte",
                    "causa": exc.causa,
                    **({"detalhe": det} if det else {}),
                }
            )
        except Exception as exc:  # noqa: BLE001 — devolve erro estruturado sem derrubar o daemon
            self._enviar(
                {
                    "ok": False,
                    "erro_tipo": "fonte",
                    "causa": f"erro-interno:{type(exc).__name__}",
                    "detalhe": str(exc)[:200],
                }
            )


class ServidorBancada(socketserver.ThreadingUnixStreamServer):
    """Servidor Unix multi-thread da bancada em `pf-bancada`."""

    daemon_threads = True

    def __init__(
        self,
        sock_path: str | Path,
        *,
        raiz_trabalho: Path | None = None,
        raiz_deposito: Path | None = None,
    ) -> None:
        self.sock_path = Path(sock_path)
        self.raiz_trabalho = Path(raiz_trabalho or os.environ.get("PF_BANCADA_TRABALHO_DIR", TRABALHO_RAIZ_PADRAO))
        self.raiz_deposito = Path(raiz_deposito or os.environ.get("PF_PESQUISA_DIR", DEPOSITO_PADRAO))
        self.sock_path.parent.mkdir(parents=True, exist_ok=True)
        self.sock_path.unlink(missing_ok=True)
        umask_ant = os.umask(_UMASK_SOCKET)
        try:
            super().__init__(str(self.sock_path), _HandlerBancada)
            os.chmod(self.sock_path, _MODO_SOCKET)
        finally:
            os.umask(umask_ant)

    def fechar(self) -> None:
        self.shutdown()
        self.server_close()
        self.sock_path.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    del argv
    sock_path = Path(os.environ.get("PF_BANCADA_SOCK", SOCK_PADRAO))
    srv = ServidorBancada(sock_path)

    def _parar(_signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _parar)
    signal.signal(signal.SIGINT, _parar)
    sys.stderr.write(
        f"[pf-coleta-bancada] ouvindo em unix://{srv.sock_path} "
        f"(trabalho={srv.raiz_trabalho}, deposito={srv.raiz_deposito})\n"
    )
    sys.stderr.flush()
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        srv.sock_path.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
