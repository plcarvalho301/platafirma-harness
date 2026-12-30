"""Abre o agente de modelo externo na conta em que este programa roda, a `claudinho`.

O motor de delegação roda em outra conta e não alcança o agente por sinal nem por arquivo. Os dois
se falam só pela entrada padrão deste programa, uma linha JSON por vez:

- a primeira traz `argv`, `env`, `arquivos`, `tarefa` e `prazo_s`;
- cada linha seguinte traz um arquivo a regravar, que é como a credencial renovada chega.

Quando a entrada fecha, por qualquer motivo, o agente é encerrado e a pasta dele some. A credencial
nunca passa por argumento, porque a lista de processos é legível por toda conta da máquina.

Só biblioteca padrão: roda com `python -I`, sem o caminho de importação da casa.
"""
from __future__ import annotations

import json
import os
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

MARCA_PASTA = "@PASTA_DO_AGENTE@"
AVISO_PRAZO = "lancador: agente encerrado no prazo"
AVISO_NAO_ABRIU = "lancador: agente não abriu"
SUBPASTAS = ("home", "cwd", "tmp")

# O maior teto de tempo de uma delegação é de 20 minutos; pasta mais velha é sobra de queda.
_IDADE_DA_SOBRA_S = 2 * 60 * 60
# Somadas, cabem na folga de 5 s que o adaptador deixa antes do teto da unidade.
_ENCERRAMENTO = ((signal.SIGINT, 3.0), (signal.SIGTERM, 2.0))
_BLOCO = 64 * 1024
_SAIDA_USO = 2
_SAIDA_DEPENDENCIA = 3
_SAIDA_POR_SINAL = 128


class _Canal:
    """Entrada padrão lida por linha, sem retenção escondida, para conviver com `select`."""

    def __init__(self, fd: int) -> None:
        self.fd = fd
        self.aberto = True
        self._resto = b""

    def ler(self) -> list[dict[str, Any]]:
        """Lê o que chegou e devolve as linhas completas; no fim da entrada, marca o canal fechado."""
        bloco = os.read(self.fd, _BLOCO)
        if not bloco:
            self.aberto = False
            return []
        *linhas, self._resto = (self._resto + bloco).split(b"\n")
        return [json.loads(linha) for linha in linhas if linha.strip()]


def _apagar_sobras(base: Path) -> None:
    limite = time.time() - _IDADE_DA_SOBRA_S
    for pasta in base.iterdir():
        try:
            velha = pasta.stat().st_mtime < limite
        except FileNotFoundError:  # outro lançador apagou primeiro
            continue
        if velha:
            shutil.rmtree(pasta, ignore_errors=True)


def _gravar(pasta: Path, arquivo: Mapping[str, Any]) -> None:
    """Grava por troca atômica: o agente pode estar lendo a credencial neste instante."""
    destino = pasta / arquivo["caminho"]
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, provisorio = tempfile.mkstemp(dir=destino.parent, prefix=f".{destino.name}.")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        os.fchmod(fd, arquivo["modo"])
        fh.write(arquivo["conteudo"])
    os.replace(provisorio, destino)


def _abrir(pasta: Path, pedido: Mapping[str, Any]) -> subprocess.Popen[bytes]:
    def no_lugar(texto: str) -> str:
        return texto.replace(MARCA_PASTA, str(pasta))

    # A tarefa entra por arquivo sem nome: num pipe, texto grande travaria quem escreve.
    with tempfile.TemporaryFile(dir=pasta) as tarefa:
        tarefa.write(pedido["tarefa"].encode("utf-8"))
        tarefa.seek(0)
        return subprocess.Popen(
            [no_lugar(a) for a in pedido["argv"]],
            stdin=tarefa,
            cwd=pasta / "cwd",
            env={k: no_lugar(v) for k, v in pedido["env"].items()},
            start_new_session=True,
        )


def _sinalizar(proc: subprocess.Popen[bytes], sinal: signal.Signals) -> None:
    try:
        os.killpg(proc.pid, sinal)
    except ProcessLookupError:
        pass


def _encerrar(proc: subprocess.Popen[bytes], vida: int) -> None:
    """Interrompe, pede o fim e força. O SIGKILL final sempre vai, para levar os filhos do agente."""
    for sinal, espera in _ENCERRAMENTO:
        if select.select([vida], [], [], 0)[0]:
            break
        _sinalizar(proc, sinal)
        select.select([vida], [], [], espera)
    # Antes do wait: enquanto o agente não é colhido, o número do grupo não passa a outro processo.
    _sinalizar(proc, signal.SIGKILL)
    proc.wait()


def _acompanhar(proc: subprocess.Popen[bytes], canal: _Canal, pasta: Path, prazo_s: float) -> int:
    """Espera o fim do agente, o prazo ou o fechamento do canal, o que vier primeiro."""
    fim = time.monotonic() + prazo_s
    vida = os.pidfd_open(proc.pid)
    try:
        while canal.aberto:
            prontos = select.select([vida, canal.fd], [], [], max(0.0, fim - time.monotonic()))[0]
            if not prontos:
                print(AVISO_PRAZO, file=sys.stderr, flush=True)
                break
            if vida in prontos:
                break
            for arquivo in canal.ler():
                _gravar(pasta, arquivo)
    finally:
        # Um segundo pedido de parada não pode cortar a limpeza no meio.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        _encerrar(proc, vida)
        os.close(vida)
    return proc.returncode if proc.returncode >= 0 else _SAIDA_POR_SINAL - proc.returncode


def main() -> int:
    """Lê o pedido, abre o agente e devolve a saída dele."""
    os.umask(0o077)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(_SAIDA_POR_SINAL + signal.SIGTERM))
    canal = _Canal(sys.stdin.fileno())
    linhas: list[dict[str, Any]] = []
    while canal.aberto and not linhas:
        linhas = canal.ler()
    if not linhas:
        print(f"{AVISO_NAO_ABRIU}: a entrada fechou sem pedido", file=sys.stderr)
        return _SAIDA_USO
    pedido, *renovados = linhas

    base = Path.home() / ".cache" / "platafirma" / "delegacoes"
    base.mkdir(parents=True, exist_ok=True)
    _apagar_sobras(base)
    pasta = Path(tempfile.mkdtemp(prefix="del-", dir=base))
    try:
        for nome in SUBPASTAS:
            (pasta / nome).mkdir()
        for arquivo in (*pedido["arquivos"], *renovados):
            _gravar(pasta, arquivo)
        try:
            proc = _abrir(pasta, pedido)
        except OSError as exc:
            print(f"{AVISO_NAO_ABRIU}: {exc}", file=sys.stderr)
            return _SAIDA_DEPENDENCIA
        return _acompanhar(proc, canal, pasta, float(pedido["prazo_s"]))
    finally:
        shutil.rmtree(pasta, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
