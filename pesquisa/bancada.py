"""Executor da bancada de comando livre na conta isolada (2026.4473.p12, r23, r24).

Daemon de socket Unix (`ServidorBancada`) rodando como `pf-bancada` dentro de
`/run/netns/pf-coleta` sem saída de rede, e cliente interno (`executar_comando`)
chamado por `pesquisa/servico.py` sob `pf-coleta` pelo socket `0660`, sem sudo.

Não há lista de comandos permitidos ou proibidos: a trava mora na borda da conta
(`pf-bancada`, nftables por skuid no namespace, depósito somente leitura e
`InaccessiblePaths` para curl e wget).
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .envelope import FalhaFonte, UsoInvalido
from .manifesto import slug_trabalho

SOCK_PADRAO = "/run/pf-coleta-bancada/bancada.sock"
TRABALHO_RAIZ_PADRAO = "/srv/platafirma/coleta-bancada/trabalho"
DEPOSITO_PADRAO = "/srv/platafirma/coleta/deposito"

TIMEOUT_PADRAO_S = 25.0
TIMEOUT_MIN_S = 1.0
TIMEOUT_MAX_S = 35.0

MAX_BYTES_PADRAO = 65536
MAX_BYTES_MIN = 256
MAX_BYTES_MAX = 262144

CODIGO_TEMPO_ESGOTADO = 124
_MARGEM_SOCKET_S = 5.0
_ESPERA_KILL_S = 1.0
_ESPERA_THREAD_S = 1.0
_CHUNK_PIPE = 4096
_MAX_REQ_BYTES = 1024 * 1024
_MODO_SOCKET = 0o660
_UMASK_SOCKET = 0o117
_PATH_LIMPO = "/usr/local/bin:/usr/bin:/bin"
_RE_TRABALHO_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


@dataclass(frozen=True, slots=True)
class RaizesBancada:
    """Diretórios de trabalho e depósito usados na execução local da bancada."""

    trabalho: Path
    deposito: Path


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


def validar_parametros(
    comando: Any,
    trabalho: str | None = None,
    timeout_s: Any = None,
    max_bytes: Any = None,
) -> tuple[str, str, float, int]:
    """Valida comando, slug de trabalho, prazo e teto de bytes da bancada."""
    if not isinstance(comando, str) or not comando.strip():
        raise UsoInvalido("comando-ausente")
    slug = slug_trabalho(trabalho)
    if not _RE_TRABALHO_OK.fullmatch(slug) or ".." in slug:
        raise UsoInvalido("trabalho-invalido")
    return comando, slug, _validar_timeout(timeout_s), _validar_max_bytes(max_bytes)


def _preparar_area_trabalho(raiz_trabalho: Path, slug: str) -> Path:
    base = raiz_trabalho.resolve()
    base.mkdir(parents=True, exist_ok=True)
    alvo = (base / slug).resolve()
    try:
        alvo.relative_to(base)
    except ValueError as exc:
        raise UsoInvalido("trabalho-invalido") from exc
    alvo.mkdir(parents=True, exist_ok=True)
    return alvo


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


def _montar_ambiente(raiz_trabalho: Path, raiz_deposito: Path, slug: str) -> dict[str, str]:
    return {
        "PATH": _PATH_LIMPO,
        "HOME": str(raiz_trabalho.parent),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TERM": "dumb",
        "PF_DEPOSITO": str(raiz_deposito),
        "PF_TRABALHO": slug,
        "PF_DEPOSITO_TRABALHO": str(raiz_deposito / slug),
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
    cwd = _preparar_area_trabalho(base_trab, slug)
    env = _montar_ambiente(base_trab.resolve(), base_dep, slug)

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
    }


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
    caminho = str(sock_path or os.environ.get("PF_BANCADA_SOCK", SOCK_PADRAO))
    req = {
        "comando": cmd,
        "trabalho": slug,
        "timeout_s": prazo,
        "max_bytes": teto,
    }
    raw_req = (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8")

    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
            cli.settimeout(prazo + _MARGEM_SOCKET_S)
            cli.connect(caminho)
            cli.sendall(raw_req)
            cli.shutdown(socket.SHUT_WR)
            partes: list[bytes] = []
            while True:
                chunk = cli.recv(_CHUNK_PIPE)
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
            res = executar_local(
                dados.get("comando"),  # type: ignore[arg-type]
                trabalho=dados.get("trabalho"),
                timeout_s=dados.get("timeout_s", TIMEOUT_PADRAO_S),
                max_bytes=dados.get("max_bytes", MAX_BYTES_PADRAO),
                raizes=RaizesBancada(trabalho=srv.raiz_trabalho, deposito=srv.raiz_deposito),
            )
            self._enviar({"ok": True, "resultado": res})
        except UsoInvalido as exc:
            self._enviar({"ok": False, "erro_tipo": "uso", "causa": exc.causa})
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
