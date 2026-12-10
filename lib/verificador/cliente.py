"""cliente — fachada AF_UNIX com fallback embarcado para a migração expandir-e-contrair (card #4941).

Envia pedidos de verificação ao soquete `/run/platafirma/verificador/verificador.sock`
quando o daemon `verificador.service` está ativo. Durante a janela expandir-e-contrair
(ou quando o gancho git exigir execução local por latência), executa os mesmos sete passos
no núcleo embarcado. Quando `modo="servico"` for obrigatório e o soquete estiver ausente
ou sem resposta, recusa na saída 3 (`dependencia-sem-resposta`).
"""
from __future__ import annotations

import base64
import json
import os
import socket
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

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
from .servidor import SOCKET_VERIFICADOR_PADRAO
from .tipos import AmbienteVerificacao, ErroVerificacaoParcial, VereditoItem

ModoCliente = Literal["auto", "servico", "embarcado"]
_REGRA_CLIENTE = "ato:verificar §Como o serviço se isola e opera na produção e no gancho git?"


def _recusa_de_mapa(saida: int, mapa: Mapping[str, Any]) -> Recusa:
    return Recusa(
        saida=saida,
        codigo=str(mapa.get("codigo") or "dependencia-sem-resposta"),
        onde=str(mapa.get("onde") or "verificador"),
        recebido=sanitizar_recebido(mapa.get("recebido") or ""),
        regra=str(mapa.get("regra") or _REGRA_CLIENTE),
        cura=str(mapa.get("cura") or "verificador recusou o pedido"),
        proximo=str(mapa.get("proximo") or ""),
    )


def _parciais_de_lista(brutos: object) -> tuple[VereditoItem, ...]:
    if not isinstance(brutos, list):
        return ()
    itens: list[VereditoItem] = []
    for item in brutos:
        if not isinstance(item, Mapping):
            continue
        itens.append(
            VereditoItem(
                alvo=str(item.get("alvo") or ""),
                resultado=str(item.get("resultado") or "nao-sei"),
                constatacao=item.get("constatacao"),  # type: ignore[arg-type]
                chave=str(item.get("chave") or ""),
                retrato_colhido=str(item.get("retrato_colhido") or ""),
            )
        )
    return tuple(itens)


class ClienteVerificador:
    """Fachada única de chamada ao verificador (soquete AF_UNIX ou núcleo embarcado)."""

    def __init__(
        self,
        socket_path: Path | str | None = None,
        *,
        modo: ModoCliente | None = None,
        ambiente: AmbienteVerificacao | None = None,
    ) -> None:
        env_sock = (os.environ.get("PF_VERIFICADOR_SOCKET") or "").strip()
        if socket_path is not None:
            self._socket_path = Path(socket_path)
        elif env_sock:
            self._socket_path = Path(env_sock)
        else:
            self._socket_path = SOCKET_VERIFICADOR_PADRAO

        if modo is not None:
            self._modo: ModoCliente = modo
        else:
            env_modo = (os.environ.get("PF_VERIFICADOR_MODO") or "auto").strip().lower()
            self._modo = env_modo if env_modo in ("auto", "servico", "embarcado") else "auto"  # type: ignore[assignment]
        self._ambiente = ambiente

    @property
    def socket_path(self) -> Path:
        return self._socket_path

    @property
    def modo(self) -> ModoCliente:
        return self._modo

    def _enviar_soquete(self, payload: Mapping[str, Any], timeout_s: float) -> dict[str, Any]:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(max(0.1, float(timeout_s)))
            sock.connect(str(self._socket_path))
            enviar_quadro_json(sock, payload, max_bytes=MAX_QUADRO_PEDIDO)
            return receber_quadro_json(sock, max_bytes=MAX_QUADRO_RESPOSTA)
        finally:
            sock.close()

    def saude(self, *, timeout_s: float = 2.0) -> dict[str, Any]:
        """Consulta o quadro `saude` do daemon do verificador no soquete UNIX."""
        try:
            return self._enviar_soquete({"versao": VERSAO_PROTOCOLO, "tipo": "saude"}, timeout_s)
        except OSError as exc:
            raise Recusa(
                3,
                "dependencia-sem-resposta",
                onde="verificador",
                recebido=sanitizar_recebido(self._socket_path),
                regra=_REGRA_CLIENTE,
                cura=f"soquete do verificador indisponível em {self._socket_path}: {exc}",
            ) from exc

    def _executar_embarcado(
        self,
        verbo: str,
        argv: Sequence[str],
        *,
        prazo_ms: int,
        conteudo_ensaio: bytes | None,
        sujeito_jwt: bytes | None,
        pedido_id: str | None,
    ) -> dict[str, Any]:
        pedido = converter_chamada(
            verbo,
            argv,
            prazo_s=max(0.1, prazo_ms / 1000.0),
            conteudo_ensaio=conteudo_ensaio,
            permitir_multiplos_alvos=False,
            pedido_id=pedido_id,
            sujeito_jwt=sujeito_jwt,
        )
        veredito = verificar_pedido(pedido, self._ambiente)
        return veredito.como_dict()

    def verificar(
        self,
        verbo: str,
        argv: Sequence[str],
        *,
        prazo_ms: int = 60_000,
        conteudo_ensaio: bytes | None = None,
        sujeito: str | None = None,
        sessao_id: str | None = None,
        sujeito_jwt: bytes | None = None,
        pedido_id: str | None = None,
    ) -> dict[str, Any]:
        """Executa uma chamada singular ao verificador via soquete AF_UNIX ou modo embarcado."""
        if self._modo == "embarcado":
            return self._executar_embarcado(
                verbo,
                argv,
                prazo_ms=prazo_ms,
                conteudo_ensaio=conteudo_ensaio,
                sujeito_jwt=sujeito_jwt,
                pedido_id=pedido_id,
            )

        soquete_existe = self._socket_path.exists()
        if not soquete_existe:
            if self._modo == "servico":
                raise Recusa(
                    3,
                    "dependencia-sem-resposta",
                    onde="verificador",
                    recebido=sanitizar_recebido(self._socket_path),
                    regra=_REGRA_CLIENTE,
                    cura=f"soquete do verificador ausente em {self._socket_path}",
                )
            return self._executar_embarcado(
                verbo,
                argv,
                prazo_ms=prazo_ms,
                conteudo_ensaio=conteudo_ensaio,
                sujeito_jwt=sujeito_jwt,
                pedido_id=pedido_id,
            )

        payload: dict[str, Any] = {
            "versao": VERSAO_PROTOCOLO,
            "tipo": "verificar",
            "verbo": verbo,
            "argv": list(argv),
            "prazo_ms": max(50, int(prazo_ms)),
            "sujeito": sujeito,
            "sessao_id": sessao_id,
            "pedido_id": pedido_id,
        }
        if conteudo_ensaio is not None:
            payload["conteudo_ensaio_b64"] = base64.b64encode(conteudo_ensaio).decode("ascii")
        if sujeito_jwt is not None:
            payload["sujeito_jwt_b64"] = base64.b64encode(sujeito_jwt).decode("ascii")

        inicio = time.monotonic()
        try:
            resp = self._enviar_soquete(payload, max(0.1, prazo_ms / 1000.0))
        except PermissionError as exc:
            raise Recusa(
                4,
                "acesso-negado",
                onde="verificador",
                recebido=sanitizar_recebido(self._socket_path),
                regra=_REGRA_CLIENTE,
                cura=f"sem permissão de acesso ao soquete {self._socket_path}: {exc}",
            ) from exc
        except TimeoutError as exc:
            elapsed_ms = int((time.monotonic() - inicio) * 1000)
            raise Recusa(
                5,
                "tempo-esgotado",
                onde="verificador",
                recebido=sanitizar_recebido(self._socket_path),
                regra=_REGRA_CLIENTE,
                cura=f"tempo esgotado aguardando o verificador ({elapsed_ms} ms): {exc}",
            ) from exc
        except (OSError, EOFError, ValueError, TypeError, json.JSONDecodeError) as exc:
            if self._modo == "auto":
                return self._executar_embarcado(
                    verbo,
                    argv,
                    prazo_ms=prazo_ms,
                    conteudo_ensaio=conteudo_ensaio,
                    sujeito_jwt=sujeito_jwt,
                    pedido_id=pedido_id,
                )
            raise Recusa(
                3,
                "dependencia-sem-resposta",
                onde="verificador",
                recebido=sanitizar_recebido(self._socket_path),
                regra=_REGRA_CLIENTE,
                cura=f"verificador não respondeu em {self._socket_path}: {exc}",
            ) from exc

        if resp.get("ok") is True and isinstance(resp.get("resultado"), Mapping):
            return dict(resp["resultado"])
        saida = int(resp.get("saida") or 3)
        recusa_map = resp.get("recusa") if isinstance(resp.get("recusa"), Mapping) else {}
        rec = _recusa_de_mapa(saida, recusa_map)
        if saida == 5 and resp.get("parciais"):
            raise ErroVerificacaoParcial(rec, _parciais_de_lista(resp["parciais"]))
        raise rec
