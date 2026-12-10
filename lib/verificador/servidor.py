"""servidor — daemon AF_UNIX sem estado do verificador único (card #4941).

Atende quadros JSON de 4 bytes big-endian (`VERSAO_PROTOCOLO = 1`, `lib/cliente_io/quadro.py`)
no soquete UNIX `/run/platafirma/verificador/verificador.sock` (pronto para ativação por
soquete via `systemd` ou bind direto). Valida `SO_PEERCRED` e JWT do sujeito junto ao
validador de acesso (PDP), executa os sete passos em memória sem cache e devolve o quadro
JSON do veredito ou a recusa de seis campos.
"""
from __future__ import annotations

import base64
import json
import os
import pwd
import signal
import socket
import struct
import sys
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cliente_io.leitor import sanitizar_recebido
from cliente_io.quadro import (
    MAX_QUADRO_PEDIDO,
    MAX_QUADRO_RESPOSTA,
    VERSAO_PROTOCOLO,
    enviar_quadro_json,
    receber_quadro_json,
)
from cliente_io.recusa import Recusa

from . import verificar_pedido
from .borda import converter_chamada
from .emissao import resolver_versao_servico_real
from .tipos import AmbienteVerificacao, ErroVerificacaoParcial

SOCKET_VERIFICADOR_PADRAO = Path("/run/platafirma/verificador/verificador.sock")
_REGRA_SERVIDOR = "ato:verificar §Como o serviço se isola e opera na produção e no gancho git?"
_SO_PEERCRED_FMT = "3i"
_SO_PEERCRED_SIZE = struct.calcsize(_SO_PEERCRED_FMT)
_FD_LISTEN_START = 3


@dataclass(frozen=True, slots=True)
class CredencialPeer:
    """Credencial de processo obtida via `SO_PEERCRED` no soquete UNIX."""

    pid: int
    uid: int
    gid: int
    conta: str


ValidadorAcesso = Callable[[CredencialPeer, bytes | None, str], None]


def ler_peercred(sock: socket.socket) -> CredencialPeer:
    """Extrai PID, UID, GID e nome de conta via `SO_PEERCRED` no soquete UNIX."""
    so_peercred = getattr(socket, "SO_PEERCRED", None)
    if so_peercred is None:
        raise Recusa(
            4,
            "acesso-negado",
            onde="soquete",
            recebido="SO_PEERCRED",
            regra=_REGRA_SERVIDOR,
            cura="plataforma sem suporte a SO_PEERCRED para autenticar chamador",
        )
    try:
        bruto = sock.getsockopt(socket.SOL_SOCKET, so_peercred, _SO_PEERCRED_SIZE)
        pid, uid, gid = struct.unpack(_SO_PEERCRED_FMT, bruto)
    except (OSError, struct.error) as exc:
        raise Recusa(
            4,
            "acesso-negado",
            onde="soquete",
            recebido=sanitizar_recebido(exc),
            regra=_REGRA_SERVIDOR,
            cura="falha ao ler SO_PEERCRED no soquete do verificador",
        ) from exc
    if pid <= 0:
        raise Recusa(
            4,
            "acesso-negado",
            onde="soquete",
            recebido=f"pid={pid}",
            regra=_REGRA_SERVIDOR,
            cura="credencial SO_PEERCRED inválida (PID não positivo)",
        )
    try:
        conta = pwd.getpwuid(uid).pw_name
    except KeyError:
        conta = str(uid)
    return CredencialPeer(pid=pid, uid=uid, gid=gid, conta=conta)


def _validar_acesso_padrao(
    peer: CredencialPeer,
    sujeito_jwt: bytes | None,
    verbo: str,
) -> None:
    """Valida credencial de peer e exigência opcional de JWT quando configurada no host."""
    exigir_jwt = (os.environ.get("PF_VERIFICADOR_EXIGIR_JWT") or "").strip().lower() in {
        "1",
        "true",
        "sim",
    }
    uids_raw = (os.environ.get("PF_VERIFICADOR_UIDS_PERMITIDOS") or "").strip()
    if uids_raw:
        permitidos = {int(x.strip()) for x in uids_raw.split(",") if x.strip().isdigit()}
        if peer.uid not in permitidos:
            raise Recusa(
                4,
                "acesso-negado",
                onde="acesso",
                recebido=f"uid={peer.uid} ({peer.conta})",
                regra=_REGRA_SERVIDOR,
                cura=f"conta '{peer.conta}' sem permissão para chamar o verificador em '{verbo}'",
            )
    if exigir_jwt and not sujeito_jwt:
        raise Recusa(
            4,
            "acesso-negado",
            onde="jwt",
            recebido=sanitizar_recebido(verbo),
            regra=_REGRA_SERVIDOR,
            cura="token JWT do sujeito ausente na chamada ao verificador",
        )


def _extrair_bytes_b64(valor: object, *, onde: str) -> bytes | None:
    if valor is None:
        return None
    if isinstance(valor, str):
        try:
            return base64.b64decode(valor.encode("ascii"), validate=True)
        except (ValueError, UnicodeEncodeError) as exc:
            raise Recusa(
                2,
                "chave-invalida",
                onde=onde,
                recebido="(base64-invalido)",
                regra=_REGRA_SERVIDOR,
                cura=f"campo '{onde}' deve ser base64 válido",
            ) from exc
    raise Recusa(
        2,
        "chave-invalida",
        onde=onde,
        recebido=type(valor).__name__,
        regra=_REGRA_SERVIDOR,
        cura=f"campo '{onde}' deve ser string base64 ou nulo",
    )


def processar_quadro(
    quadro: Mapping[str, Any],
    peer: CredencialPeer,
    *,
    ambiente: AmbienteVerificacao | None = None,
    validador_acesso: ValidadorAcesso | None = None,
) -> dict[str, Any]:
    """Processa um quadro JSON (`versao=1`) em memória sem cache e devolve a resposta."""
    versao = quadro.get("versao")
    if versao != VERSAO_PROTOCOLO:
        rec = Recusa(
            2,
            "chave-invalida",
            onde="versao",
            recebido=sanitizar_recebido(versao),
            regra=_REGRA_SERVIDOR,
            cura=f"versão de protocolo não suportada; esperado {VERSAO_PROTOCOLO}",
        )
        return {"versao": VERSAO_PROTOCOLO, "ok": False, "saida": rec.saida, "recusa": rec.campos()}

    tipo = str(quadro.get("tipo") or "verificar").strip().lower()
    if tipo == "saude":
        sha = resolver_versao_servico_real()
        return {
            "versao": VERSAO_PROTOCOLO,
            "ok": True,
            "servico": "verificador",
            "sha": sha,
            "release": sha,
        }

    if tipo != "verificar":
        rec = Recusa(
            2,
            "chave-invalida",
            onde="tipo",
            recebido=sanitizar_recebido(tipo),
            regra=_REGRA_SERVIDOR,
            cura="tipos aceitos no soquete do verificador: 'saude' ou 'verificar'",
        )
        return {"versao": VERSAO_PROTOCOLO, "ok": False, "saida": rec.saida, "recusa": rec.campos()}

    verbo = str(quadro.get("verbo") or "").strip().lower()
    argv_raw = quadro.get("argv")
    if not verbo or not isinstance(argv_raw, list) or not all(isinstance(x, str) for x in argv_raw):
        rec = Recusa(
            2,
            "chave-invalida",
            onde="pedido",
            recebido=sanitizar_recebido(verbo or "(vazio)"),
            regra=_REGRA_SERVIDOR,
            cura="quadro 'verificar' exige 'verbo' (str) e 'argv' (lista de strings)",
        )
        return {"versao": VERSAO_PROTOCOLO, "ok": False, "saida": rec.saida, "recusa": rec.campos()}

    try:
        sujeito_jwt = _extrair_bytes_b64(quadro.get("sujeito_jwt_b64"), onde="sujeito_jwt_b64")
        conteudo_ensaio = _extrair_bytes_b64(quadro.get("conteudo_ensaio_b64"), onde="conteudo_ensaio_b64")
        validador = validador_acesso or _validar_acesso_padrao
        validador(peer, sujeito_jwt, verbo)

        prazo_ms_raw = quadro.get("prazo_ms")
        prazo_s = (
            max(0.1, int(prazo_ms_raw) / 1000.0)
            if isinstance(prazo_ms_raw, int) and prazo_ms_raw > 0
            else (ambiente.prazo_s if ambiente is not None else 60.0)
        )
        env_ctx: dict[str, str] = {}
        if quadro.get("sujeito"):
            env_ctx["PF_SUJEITO"] = str(quadro["sujeito"])
        if quadro.get("sessao_id"):
            env_ctx["PF_SESSAO_ID"] = str(quadro["sessao_id"])
        pedido_id = str(quadro.get("pedido_id") or "") or None

        pedido = converter_chamada(
            verbo,
            argv_raw,
            prazo_s=prazo_s,
            conteudo_ensaio=conteudo_ensaio,
            permitir_multiplos_alvos=False,
            env=env_ctx,
            pedido_id=pedido_id,
            sujeito_jwt=sujeito_jwt,
        )
        veredito = verificar_pedido(pedido, ambiente)
        return {
            "versao": VERSAO_PROTOCOLO,
            "ok": True,
            "saida": 0,
            "resultado": veredito.como_dict(),
        }
    except ErroVerificacaoParcial as parcial:
        return {
            "versao": VERSAO_PROTOCOLO,
            "ok": False,
            "saida": parcial.recusa.saida,
            "recusa": parcial.recusa.campos(),
            "parciais": [i.como_dict() for i in parcial.itens],
        }
    except Recusa as recusa:
        return {
            "versao": VERSAO_PROTOCOLO,
            "ok": False,
            "saida": recusa.saida,
            "recusa": recusa.campos(),
        }
    except Exception as exc:  # noqa: BLE001 — falha inesperada nunca vira conforme
        rec = Recusa(
            5,
            "falha-interna",
            onde="servidor",
            recebido=sanitizar_recebido(f"{type(exc).__name__}: {exc}"),
            regra=_REGRA_SERVIDOR,
            cura="erro interno inesperado no servidor do verificador",
        )
        return {"versao": VERSAO_PROTOCOLO, "ok": False, "saida": rec.saida, "recusa": rec.campos()}


def _obter_soquete_systemd() -> socket.socket | None:
    """Reaproveita descritor passado pelo `systemd` (socket activation) quando presente."""
    listen_pid = (os.environ.get("LISTEN_PID") or "").strip()
    listen_fds = (os.environ.get("LISTEN_FDS") or "").strip()
    if not listen_pid.isdigit() or not listen_fds.isdigit():
        return None
    if int(listen_pid) != os.getpid() or int(listen_fds) < 1:
        return None
    return socket.fromfd(_FD_LISTEN_START, socket.AF_UNIX, socket.SOCK_STREAM)


class ServidorVerificador:
    """Servidor AF_UNIX multithread sem estado para o componente verificador."""

    def __init__(
        self,
        socket_path: Path | str | None = None,
        *,
        ambiente: AmbienteVerificacao | None = None,
        validador_acesso: ValidadorAcesso | None = None,
        modo_permissao: int = 0o660,
    ) -> None:
        env_sock = (os.environ.get("PF_VERIFICADOR_SOCKET") or "").strip()
        if socket_path is not None:
            self._socket_path = Path(socket_path)
        elif env_sock:
            self._socket_path = Path(env_sock)
        else:
            self._socket_path = SOCKET_VERIFICADOR_PADRAO
        self._ambiente = ambiente
        self._validador_acesso = validador_acesso
        self._modo_permissao = modo_permissao
        self._parar = threading.Event()
        self._sock: socket.socket | None = None
        self._criou_soquete = False

    @property
    def socket_path(self) -> Path:
        return self._socket_path

    def _abrir_soquete(self) -> socket.socket:
        sd_sock = _obter_soquete_systemd()
        if sd_sock is not None:
            self._criou_soquete = False
            sd_sock.settimeout(0.5)
            return sd_sock
        self._socket_path.parent.mkdir(parents=True, exist_ok=True)
        if self._socket_path.exists():
            self._socket_path.unlink()
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(str(self._socket_path))
        os.chmod(self._socket_path, self._modo_permissao)
        sock.listen(64)
        sock.settimeout(0.5)
        self._criou_soquete = True
        return sock

    def _atender_conexao(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(10.0)
            peer = ler_peercred(conn)
            quadro = receber_quadro_json(conn, max_bytes=MAX_QUADRO_PEDIDO)
            resp = processar_quadro(
                quadro,
                peer,
                ambiente=self._ambiente,
                validador_acesso=self._validador_acesso,
            )
            enviar_quadro_json(conn, resp, max_bytes=MAX_QUADRO_RESPOSTA)
        except Recusa as rec:
            try:
                enviar_quadro_json(
                    conn,
                    {"versao": VERSAO_PROTOCOLO, "ok": False, "saida": rec.saida, "recusa": rec.campos()},
                    max_bytes=MAX_QUADRO_RESPOSTA,
                )
            except OSError:
                pass
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            rec = Recusa(
                2,
                "chave-invalida",
                onde="quadro",
                recebido=sanitizar_recebido(exc),
                regra=_REGRA_SERVIDOR,
                cura="quadro JSON malformado ou acima do teto permitido",
            )
            try:
                enviar_quadro_json(
                    conn,
                    {"versao": VERSAO_PROTOCOLO, "ok": False, "saida": rec.saida, "recusa": rec.campos()},
                    max_bytes=MAX_QUADRO_RESPOSTA,
                )
            except OSError:
                pass
        except (EOFError, OSError):
            pass
        finally:
            conn.close()

    def iniciar(self) -> None:
        """Abre o soquete AF_UNIX e entra no laço de atendimento até `parar()`."""
        self._sock = self._abrir_soquete()
        try:
            while not self._parar.is_set():
                try:
                    conn, _ = self._sock.accept()
                except TimeoutError:
                    continue
                except OSError:
                    if self._parar.is_set():
                        break
                    raise
                t = threading.Thread(target=self._atender_conexao, args=(conn,), daemon=True)
                t.start()
        finally:
            self.fechar()

    def parar(self) -> None:
        self._parar.set()

    def fechar(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._criou_soquete and self._socket_path.exists():
            try:
                self._socket_path.unlink()
            except OSError:
                pass


def main() -> int:
    srv = ServidorVerificador()

    def _tratar_sinal(_sig: int, _frame: Any) -> None:
        srv.parar()

    signal.signal(signal.SIGTERM, _tratar_sinal)
    signal.signal(signal.SIGINT, _tratar_sinal)
    srv.iniciar()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
