"""Reservas de artefatos de promoção em andamento travadas por flock.

Cada promoção ativa mantém um arquivo `$PONTOS/.em-promocao/<familia>.<pid>.json`
gravado atomicamente (arquivo temporário no mesmo diretório + `os.replace`) e
travado com `fcntl.flock(LOCK_EX)` no descritor aberto daquele inode.

O expurgo de árvores, venvs e imagens consulta `coletar_protegidos(pontos_dir)`:
- arquivos cujo `flock(LOCK_EX | LOCK_NB)` falha pertencem a promoções vivas e têm
  suas árvores `<familia>/<sha>`, venvs, shas e imagens preservados;
- arquivos cujo `flock(LOCK_EX | LOCK_NB)` obtém a trava são órfãos de processos
  encerrados (incluindo morte por SIGKILL/OOM) e são ignorados e removidos;
- arquivos travados mas com JSON corrompido ativam o modo seguro para a família
  derivada do nome do arquivo, preservando a família inteira e avisando em stderr.
"""
from __future__ import annotations

import argparse
import contextlib
import errno
import fcntl
import json
import os
import secrets
import signal
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DIR_RESERVAS = ".em-promocao"
TRAVA_IMAGENS = ".imagens.lock"
SAIDA_OK = 0
SAIDA_USO = 2
SAIDA_ERRO_IO = 3
_ERRNOS_TRAVADO = frozenset({errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES})


@dataclass(frozen=True, slots=True)
class ProtegidosEmPromocao:
    """Conjunto de artefatos protegidos por promoções irmãs vivas."""

    arvores: frozenset[str] = frozenset()
    venvs: frozenset[str] = frozenset()
    imagens: frozenset[str] = frozenset()
    shas: frozenset[str] = frozenset()
    familias_seguras: frozenset[str] = frozenset()


class ReservaAtiva:
    """Reserva aberta em disco mantida sob `flock(LOCK_EX)` enquanto viva."""

    def __init__(
        self,
        *,
        pontos_dir: Path,
        caminho: Path,
        familia: str,
        sha: str,
        pid: int,
        fd: int,
        venvs: tuple[str, ...],
        imagens: tuple[str, ...],
    ) -> None:
        self.pontos_dir = pontos_dir
        self.caminho = caminho
        self.familia = familia
        self.sha = sha
        self.pid = pid
        self._fd: int | None = fd
        self._venvs = venvs
        self._imagens = imagens

    @property
    def venvs(self) -> tuple[str, ...]:
        return self._venvs

    @property
    def imagens(self) -> tuple[str, ...]:
        return self._imagens

    @property
    def ativa(self) -> bool:
        return self._fd is not None

    def atualizar(
        self,
        *,
        venvs: Sequence[str] | None = None,
        imagens: Sequence[str] | None = None,
        acrescentar: bool = False,
    ) -> None:
        """Regrava atomicamente a reserva mantendo `LOCK_EX` sem janela destravada."""
        if self._fd is None:
            raise OSError("reserva já fechada")
        if venvs is None:
            novos_venvs = self._venvs
        elif acrescentar:
            novos_venvs = _normalizar_lista([*self._venvs, *venvs])
        else:
            novos_venvs = _normalizar_lista(venvs)

        if imagens is None:
            novas_imagens = self._imagens
        elif acrescentar:
            novas_imagens = _normalizar_lista([*self._imagens, *imagens])
        else:
            novas_imagens = _normalizar_lista(imagens)

        payload = _montar_payload(
            familia=self.familia,
            sha=self.sha,
            pid=self.pid,
            venvs=novos_venvs,
            imagens=novas_imagens,
        )
        novo_fd = _gravar_travado_atomico(self.caminho.parent, self.caminho, payload)
        antigo_fd = self._fd
        self._fd = novo_fd
        self._venvs = novos_venvs
        self._imagens = novas_imagens
        with contextlib.suppress(OSError):
            fcntl.flock(antigo_fd, fcntl.LOCK_UN)
        with contextlib.suppress(OSError):
            os.close(antigo_fd)

    def fechar(self) -> None:
        """Remove o arquivo de reserva (enquanto ainda travado) e libera o descritor."""
        fd = self._fd
        if fd is None:
            return
        self._fd = None
        _desvincular_se_mesmo_inode(self.caminho, fd)
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        with contextlib.suppress(OSError):
            os.close(fd)

    def __enter__(self) -> ReservaAtiva:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.fechar()


def _agora_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _normalizar_lista(itens: Sequence[str]) -> tuple[str, ...]:
    vistos: dict[str, None] = {}
    for item in itens:
        texto = str(item or "").strip()
        if texto:
            vistos.setdefault(texto, None)
    return tuple(vistos)


def _montar_payload(
    *,
    familia: str,
    sha: str,
    pid: int,
    venvs: tuple[str, ...],
    imagens: tuple[str, ...],
) -> dict[str, Any]:
    return {
        "versao": 1,
        "familia": familia,
        "sha": sha,
        "pid": pid,
        "venvs": list(venvs),
        "imagens": list(imagens),
        "criado_em": _agora_iso(),
    }


def _gravar_travado_atomico(
    reservas_dir: Path,
    destino: Path,
    payload: Mapping[str, Any],
) -> int:
    """Cria arquivo temporário no mesmo diretório, trava com LOCK_EX, grava e faz `os.replace`."""
    reservas_dir.mkdir(parents=True, exist_ok=True)
    tmp = reservas_dir / f".tmp.{destino.name}.{os.getpid()}.{secrets.token_hex(4)}"
    fd: int | None = None
    try:
        fd = os.open(tmp, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX)
        dados = (json.dumps(dict(payload), ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
        visao = memoryview(dados)
        total = 0
        while total < len(dados):
            total += os.write(fd, visao[total:])
        os.fsync(fd)
        os.replace(tmp, destino)
        return fd
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        if fd is not None:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
            with contextlib.suppress(OSError):
                os.close(fd)
        raise


def _desvincular_se_mesmo_inode(caminho: Path, fd: int) -> None:
    try:
        st_fd = os.fstat(fd)
        st_path = caminho.stat()
    except OSError:
        return
    if st_fd.st_ino == st_path.st_ino and st_fd.st_dev == st_path.st_dev:
        with contextlib.suppress(OSError):
            caminho.unlink(missing_ok=True)


def _familia_do_nome_arquivo(nome: str) -> str:
    base = nome.removesuffix(".json")
    if "." in base:
        fam, _suf = base.rsplit(".", 1)
        return fam.strip()
    return base.strip()


def _ler_fd_completo(fd: int) -> bytes:
    blocos: list[bytes] = []
    pos = 0
    while True:
        chunk = os.pread(fd, 65536, pos)
        if not chunk:
            break
        blocos.append(chunk)
        pos += len(chunk)
    return b"".join(blocos)


def _parsear_reserva_travada(
    caminho: Path,
    bruto: bytes,
) -> tuple[str, str, tuple[str, ...], tuple[str, ...]] | None:
    try:
        dados = json.loads(bruto.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(dados, Mapping):
        return None
    familia = str(dados.get("familia") or "").strip()
    sha = str(dados.get("sha") or "").strip()
    if not familia or not sha:
        return None
    venvs_raw = dados.get("venvs") or ()
    imagens_raw = dados.get("imagens") or ()
    if not isinstance(venvs_raw, Sequence) or isinstance(venvs_raw, (str, bytes)):
        return None
    if not isinstance(imagens_raw, Sequence) or isinstance(imagens_raw, (str, bytes)):
        return None
    return (
        familia,
        sha,
        _normalizar_lista([str(v) for v in venvs_raw]),
        _normalizar_lista([str(img) for img in imagens_raw]),
    )


def abrir_reserva(
    pontos_dir: Path,
    familia: str,
    sha: str,
    venvs: Sequence[str] = (),
    imagens: Sequence[str] = (),
) -> ReservaAtiva:
    """Abre reserva exclusiva em `$pontos_dir/.em-promocao/<familia>.<pid>.json`."""
    fam = str(familia or "").strip()
    rev = str(sha or "").strip()
    if not fam or not rev:
        raise ValueError("familia e sha são obrigatórios para abrir reserva de promoção")
    venvs_norm = _normalizar_lista(venvs)
    imagens_norm = _normalizar_lista(imagens)
    pid = os.getpid()
    reservas_dir = pontos_dir / DIR_RESERVAS
    destino = reservas_dir / f"{fam}.{pid}.json"
    payload = _montar_payload(
        familia=fam,
        sha=rev,
        pid=pid,
        venvs=venvs_norm,
        imagens=imagens_norm,
    )
    with travar_imagens(pontos_dir):
        fd = _gravar_travado_atomico(reservas_dir, destino, payload)
    return ReservaAtiva(
        pontos_dir=pontos_dir,
        caminho=destino,
        familia=fam,
        sha=rev,
        pid=pid,
        fd=fd,
        venvs=venvs_norm,
        imagens=imagens_norm,
    )


@contextlib.contextmanager
def travar_imagens(pontos_dir: Path) -> Iterator[None]:
    """Separa no tempo a limpeza de imagens e a reserva delas, sob `$pontos_dir/.imagens.lock`.

    A limpeza segura a trava da leitura das reservas até apagar. Quem reserva espera a limpeza em
    curso acabar, grava a reserva e só então confere o disco; a limpeza seguinte já lê a reserva.
    """
    pontos_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(pontos_dir / TRAVA_IMAGENS, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def coletar_protegidos(pontos_dir: Path) -> ProtegidosEmPromocao:
    """Coleta artefatos de reservas travadas vivas e limpa arquivos órfãos destravados."""
    reservas_dir = pontos_dir / DIR_RESERVAS
    if not reservas_dir.is_dir():
        return ProtegidosEmPromocao()

    arvores: set[str] = set()
    venvs: set[str] = set()
    imagens: set[str] = set()
    shas: set[str] = set()
    familias_seguras: set[str] = set()

    for ent in sorted(reservas_dir.iterdir(), key=lambda p: p.name):
        if ent.name.startswith(".") or not ent.name.endswith(".json"):
            continue
        fd: int | None = None
        try:
            fd = os.open(ent, os.O_RDONLY)
        except OSError:
            continue
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                if exc.errno not in _ERRNOS_TRAVADO:
                    continue
                # Arquivo travado por processo vivo: preservar artefatos.
                try:
                    bruto = _ler_fd_completo(fd)
                except OSError:
                    bruto = b""
                lido = _parsear_reserva_travada(ent, bruto)
                if lido is None:
                    fam_segura = _familia_do_nome_arquivo(ent.name)
                    if fam_segura:
                        familias_seguras.add(fam_segura)
                    sys.stderr.write(
                        f"ops_promocao_reservas: aviso: reserva travada ilegível em {ent}; "
                        f"preservando família {fam_segura or '?'} em modo seguro\n"
                    )
                    sys.stderr.flush()
                    continue
                fam, rev, venvs_r, imagens_r = lido
                arvores.add(f"{fam}/{rev}")
                shas.add(rev)
                venvs.update(venvs_r)
                imagens.update(imagens_r)
            else:
                # Lock obtido sem bloqueio: processo dono já morreu (órfão).
                _desvincular_se_mesmo_inode(ent, fd)
                with contextlib.suppress(OSError):
                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            with contextlib.suppress(OSError):
                os.close(fd)

    return ProtegidosEmPromocao(
        arvores=frozenset(arvores),
        venvs=frozenset(venvs),
        imagens=frozenset(imagens),
        shas=frozenset(shas),
        familias_seguras=frozenset(familias_seguras),
    )


def _processar_linha_atualizacao(reserva: ReservaAtiva, linha: str) -> None:
    texto = linha.strip()
    if not texto:
        return
    try:
        msg = json.loads(texto)
    except ValueError:
        return
    if not isinstance(msg, Mapping):
        return
    venvs_raw = msg.get("venvs")
    imagens_raw = msg.get("imagens")
    acrescentar = bool(msg.get("acrescentar", True))
    venvs = [str(v) for v in venvs_raw] if isinstance(venvs_raw, list) else None
    imagens = [str(i) for i in imagens_raw] if isinstance(imagens_raw, list) else None
    if venvs is not None or imagens is not None:
        reserva.atualizar(venvs=venvs, imagens=imagens, acrescentar=acrescentar)


def _cmd_segurar(args: argparse.Namespace) -> int:
    try:
        reserva = abrir_reserva(
            Path(args.pontos),
            args.familia,
            args.sha,
            venvs=args.venv or (),
            imagens=args.imagem or (),
        )
    except OSError as exc:
        sys.stderr.write(f"ops_promocao_reservas: erro ao abrir reserva: {exc}\n")
        return SAIDA_ERRO_IO
    except ValueError as exc:
        sys.stderr.write(f"ops_promocao_reservas: {exc}\n")
        return SAIDA_USO

    encerrar = False

    def _tratar_sinal(_signum: int, _frame: Any) -> None:
        nonlocal encerrar
        encerrar = True

    signal.signal(signal.SIGTERM, _tratar_sinal)
    signal.signal(signal.SIGINT, _tratar_sinal)

    try:
        if args.arquivo_pronto:
            pronto = Path(args.arquivo_pronto)
            tmp = pronto.with_name(f".{pronto.name}.tmp.{os.getpid()}")
            tmp.write_text(f"{reserva.caminho}\n", encoding="utf-8")
            os.replace(tmp, pronto)
        sys.stdout.write(f"{reserva.caminho}\n")
        sys.stdout.flush()

        if args.esperar_stdin:
            while not encerrar:
                linha = sys.stdin.readline()
                if not linha:
                    break
                _processar_linha_atualizacao(reserva, linha)
        else:
            while not encerrar:
                signal.pause()
    finally:
        reserva.fechar()
    return SAIDA_OK


def _cmd_listar(args: argparse.Namespace) -> int:
    protegidos = coletar_protegidos(Path(args.pontos))
    dados = {
        "arvores": sorted(protegidos.arvores),
        "venvs": sorted(protegidos.venvs),
        "imagens": sorted(protegidos.imagens),
        "shas": sorted(protegidos.shas),
        "familias_seguras": sorted(protegidos.familias_seguras),
    }
    sys.stdout.write(json.dumps(dados, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return SAIDA_OK


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ops_promocao_reservas")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_seg = sub.add_parser("segurar", help="Abre e mantém reserva travada até SIGTERM/EOF")
    p_seg.add_argument("--pontos", required=True)
    p_seg.add_argument("--familia", required=True)
    p_seg.add_argument("--sha", required=True)
    p_seg.add_argument("--venv", action="append", default=[])
    p_seg.add_argument("--imagem", action="append", default=[])
    p_seg.add_argument("--arquivo-pronto", default="")
    p_seg.add_argument("--esperar-stdin", action="store_true")

    p_lst = sub.add_parser("listar", help="Lista artefatos protegidos em JSON e limpa órfãos")
    p_lst.add_argument("--pontos", required=True)

    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else SAIDA_USO

    if args.cmd == "segurar":
        return _cmd_segurar(args)
    if args.cmd == "listar":
        return _cmd_listar(args)
    return SAIDA_USO


if __name__ == "__main__":
    sys.exit(main())
