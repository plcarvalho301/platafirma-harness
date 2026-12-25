"""retrato.py — sessão de leitura do banco casa pelo leitor único sobre AF_UNIX (stdlib pura, DT 1657; política 0012).

Contrato: toda consulta de catálogo do verbo `busca`, do `verificador`, do `lint` e de `seg`
passa pelo daemon do leitor único (`/run/platafirma/leitor/leitor.sock`), que executa sobre o
banco casa pelo papel `pf_leitor_ro` (sem `BYPASSRLS`) numa única transação
`REPEATABLE READ READ ONLY` por chamada, sem abrir subprocesso nem autenticar direto no banco.
"""
from __future__ import annotations

import contextlib
import json
import os
import socket
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Self

from .leitor import (
    ContextoChamada,
    _contexto_para_dict,
    extrair_contexto,
    ler_config_leitura,
)
from .quadro import MAX_QUADRO_RESPOSTA, VERSAO_PROTOCOLO, enviar_quadro_json, receber_quadro_json
from .recusa import Recusa

ROLE_LEITURA = "pf_leitor_ro"
BANCO = "casa"
PRAZO_CHAMADA = 5.0
FOLGA_LEITURA = 1.0
_TIMEOUT_FECHO_S = 0.5
_MAX_TENTATIVAS_ABERTURA = 2
_ESPERA_REPETICAO_S = 0.15
_MARGEM_REPETICAO_S = 0.05
_SAIDA_DEPENDENCIA = 3
_CODIGOS_ABERTURA_TRANSITORIOS = frozenset(
    {"banco-indisponivel", "conexoes-esgotadas", "morada-sem-resposta"}
)
SQL = Path(__file__).resolve().parents[1] / "busca" / "sql"
_REGRA = "verbo:busca §A conexão e o retrato"


def _caminho_projecao_bancos() -> Path:
    override = (os.getenv("PF_PROJECOES_DIR") or "").strip()
    if override:
        return Path(override) / "current" / "bancos.json"
    prod_raiz = (
        os.getenv("PROD_RAIZ")
        or os.getenv("PF_RELEASE_RAIZ")
        or os.getenv("PLATAFIRMA_RELEASE_RAIZ")
        or "/opt/platafirma"
    ).strip()
    return Path(prod_raiz) / "projecoes" / "current" / "bancos.json"


def registro_do_banco(banco: str = BANCO) -> dict[str, Any]:
    """Lê a entrada do banco na projeção `projecoes/current/bancos.json` (política 0012)."""
    arq = Path(os.getenv("PF_BUSCA_BANCOS") or _caminho_projecao_bancos())
    try:
        bruto = arq.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise Recusa(
            3,
            "projecao-ausente",
            onde="registro de bancos",
            recebido=str(arq),
            regra=_REGRA,
            cura=f"a projeção de bancos não existe em {arq}; reconstrua as projeções da release",
            proximo="ops promover --reconstruir",
        ) from None
    except PermissionError:
        raise Recusa(
            3,
            "projecao-sem-permissao",
            onde="registro de bancos",
            recebido=str(arq),
            regra=_REGRA,
            cura=f"sem permissão para ler a projeção de bancos em {arq}; verifique permissões de projecoes/current",
            proximo="ops verificar instancia release",
        ) from None
    except OSError:
        raise Recusa(
            3,
            "banco-indisponivel",
            onde="registro de bancos",
            recebido=str(arq),
            regra=_REGRA,
            cura=f"a projeção de bancos em {arq} não pôde ser lida; reconstrua as projeções da release",
            proximo="ops promover --reconstruir",
        ) from None
    try:
        dados = json.loads(bruto)
    except json.JSONDecodeError:
        raise Recusa(
            3,
            "projecao-invalida",
            onde="registro de bancos",
            recebido=str(arq),
            regra=_REGRA,
            cura=f"a projeção de bancos em {arq} tem JSON inválido; reconstrua as projeções da release",
            proximo="ops promover --reconstruir",
        ) from None
    if isinstance(dados, dict) and isinstance(dados.get("procedencia"), dict):
        if dados["procedencia"].get("versao_formato") != 1:
            raise Recusa(
                3,
                "projecao-invalida",
                onde="registro de bancos",
                recebido=str(arq),
                regra=_REGRA,
                cura="versao_formato desconhecida na projeção de bancos; reconstrua as projeções da release",
                proximo="ops promover --reconstruir",
            )
    mapa = dados.get("bancos") if isinstance(dados, dict) and isinstance(dados.get("bancos"), dict) else dados
    info = mapa.get(banco) if isinstance(mapa, dict) else None
    if not isinstance(info, dict) or not info.get("conteiner") or not info.get("base"):
        raise Recusa(
            3,
            "banco-indisponivel",
            onde="registro de bancos",
            recebido=banco,
            regra=_REGRA,
            cura=f"o banco {banco} não está na projeção com contêiner e base; reconstrua as projeções da release",
            proximo="ops promover --reconstruir",
        )
    return info


def _resolver_socket(socket_path: Path | str | None) -> Path:
    if socket_path is not None:
        return Path(socket_path)
    env_sock = (os.environ.get("PF_LEITOR_SOCKET") or "").strip()
    if env_sock:
        return Path(env_sock)
    return Path(ler_config_leitura()["socket"])


def _adaptar_parametro(valor: Any) -> Any:
    if valor is None:
        return None
    if isinstance(valor, (list, tuple)):
        return [None if v is None else str(v) for v in valor]
    return str(valor)


def _recusa_de_resposta(resp: Mapping[str, Any], caminho: Path) -> Recusa:
    saida_raw = resp.get("exit_code", 5)
    saida = int(saida_raw) if isinstance(saida_raw, int) and saida_raw in (1, 2, 3, 4, 5) else 5
    rec = resp.get("recusa") if isinstance(resp.get("recusa"), Mapping) else {}
    return Recusa(
        saida,
        str(rec.get("codigo") or "falha-interna"),
        onde=str(rec.get("onde") or "leitor"),
        recebido=str(rec.get("recebido") or str(caminho)),
        regra=str(rec.get("regra") or _REGRA),
        cura=str(rec.get("cura") or "a sessão de leitura no leitor único falhou"),
        proximo=str(rec.get("proximo") or ""),
    )


def _recusa_transporte(exc: Exception, caminho: Path) -> Recusa:
    if isinstance(exc, PermissionError):
        return Recusa(
            4,
            "acesso-negado",
            onde="leitor",
            recebido=str(caminho),
            regra=_REGRA,
            cura=f"sem permissão para acessar o soquete do leitor único em {caminho}",
        )
    if isinstance(exc, TimeoutError):
        return Recusa(
            5,
            "prazo-estourado",
            onde="leitor",
            recebido=str(caminho),
            regra=_REGRA,
            cura="o leitor único não respondeu no prazo da chamada",
        )
    return Recusa(
        3,
        "banco-indisponivel",
        onde="leitor",
        recebido=str(caminho),
        regra=_REGRA,
        cura=f"leitor único indisponível em {caminho}; confira leitor.service",
    )


class Retrato:
    """Sessão de leitura em transação REPEATABLE READ READ ONLY via leitor único (`pf_leitor_ro`)."""

    def __init__(
        self,
        *,
        prazo: float = PRAZO_CHAMADA,
        socket_path: Path | str | None = None,
        contexto: ContextoChamada | None = None,
    ) -> None:
        self._prazo = float(prazo)
        self._socket_path = _resolver_socket(socket_path)
        self._contexto = contexto
        self._inicio = 0.0
        self._sock: socket.socket | None = None

    def _abrir_uma_vez(self, ctx: ContextoChamada, prazo_s: float) -> socket.socket:
        prazo_efetivo = max(0.05, prazo_s)
        prazo_ms = max(50, int(prazo_efetivo * 1000))
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(max(0.05, prazo_efetivo + FOLGA_LEITURA))
            sock.connect(str(self._socket_path))
            enviar_quadro_json(
                sock,
                {
                    "versao": VERSAO_PROTOCOLO,
                    "forma": "retrato",
                    "operacao": "abrir",
                    "prazo_s": prazo_efetivo,
                    "contexto": _contexto_para_dict(ctx, prazo_ms),
                },
            )
            resp = receber_quadro_json(sock, max_bytes=MAX_QUADRO_RESPOSTA)
        except (
            PermissionError,
            TimeoutError,
            EOFError,
            BrokenPipeError,
            ConnectionResetError,
            ConnectionRefusedError,
            FileNotFoundError,
            OSError,
            ValueError,
            TypeError,
            json.JSONDecodeError,
        ) as exc:
            sock.close()
            raise _recusa_transporte(exc, self._socket_path) from None
        if not resp.get("ok"):
            sock.close()
            raise _recusa_de_resposta(resp, self._socket_path)
        return sock

    def __enter__(self) -> Self:
        self._inicio = time.monotonic()
        ctx = self._contexto or extrair_contexto(os.environ, verbo="busca")
        deadline = self._inicio + max(0.05, self._prazo)
        for tentativa in range(_MAX_TENTATIVAS_ABERTURA):
            restante = max(0.05, deadline - time.monotonic())
            try:
                self._sock = self._abrir_uma_vez(ctx, restante)
                return self
            except Recusa as exc:
                pode_repetir = (
                    tentativa + 1 < _MAX_TENTATIVAS_ABERTURA
                    and exc.saida == _SAIDA_DEPENDENCIA
                    and exc.codigo in _CODIGOS_ABERTURA_TRANSITORIOS
                )
                restante_pos = deadline - time.monotonic()
                if not pode_repetir or restante_pos <= _MARGEM_REPETICAO_S:
                    raise
                espera = min(_ESPERA_REPETICAO_S, restante_pos - _MARGEM_REPETICAO_S)
                if espera > 0:
                    time.sleep(espera)
        raise RuntimeError("falha inesperada ao abrir retrato")

    def __exit__(self, *_exc: object) -> None:
        sock, self._sock = self._sock, None
        if sock is None:
            return
        try:
            sock.settimeout(_TIMEOUT_FECHO_S)
            enviar_quadro_json(sock, {"operacao": "fechar"})
            with contextlib.suppress(
                TimeoutError,
                EOFError,
                OSError,
                ValueError,
                TypeError,
                json.JSONDecodeError,
            ):
                receber_quadro_json(sock, max_bytes=MAX_QUADRO_RESPOSTA)
        except OSError:
            pass
        finally:
            sock.close()

    def resta(self) -> float:
        return self._prazo - (time.monotonic() - self._inicio)

    def _pedir(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Envia uma operação na sessão aberta e devolve a resposta aceita pelo leitor."""
        if self._sock is None:
            raise RuntimeError("retrato fechado")
        resta = self.resta()
        if int(resta * 1000) <= 0:
            raise Recusa(
                5,
                "prazo-estourado",
                onde="leitor",
                recebido=str(self._socket_path),
                regra=_REGRA,
                cura="o prazo da chamada acabou antes da consulta",
            )
        try:
            self._sock.settimeout(max(0.05, resta + FOLGA_LEITURA))
            enviar_quadro_json(self._sock, payload)
            resp = receber_quadro_json(self._sock, max_bytes=MAX_QUADRO_RESPOSTA)
        except (
            PermissionError,
            TimeoutError,
            EOFError,
            BrokenPipeError,
            ConnectionResetError,
            ConnectionRefusedError,
            FileNotFoundError,
            OSError,
            ValueError,
            TypeError,
            json.JSONDecodeError,
        ) as exc:
            raise _recusa_transporte(exc, self._socket_path) from None
        if not resp.get("ok"):
            raise _recusa_de_resposta(resp, self._socket_path)
        return resp

    def _lista_da_resposta(self, resp: Mapping[str, Any], campo: str) -> list[dict[str, Any]]:
        lista = resp.get(campo)
        if not isinstance(lista, list):
            raise Recusa(
                5,
                "falha-interna",
                onde="leitor",
                recebido=str(self._socket_path),
                regra=_REGRA,
                cura="a consulta do retrato não voltou em lista JSON; abra incidente",
            )
        return lista

    def consultar(self, sql: str, *parametros: Any) -> list[dict[str, Any]]:
        """Executa `sql` com `$1…$n` ligados a `parametros` na transação aberta do leitor único."""
        resp = self._pedir(
            {
                "operacao": "consultar",
                "sql": sql,
                "parametros": [_adaptar_parametro(p) for p in parametros],
            }
        )
        return self._lista_da_resposta(resp, "linhas")

    def alcance_das_classes(self, classes: Sequence[str]) -> list[dict[str, Any]]:
        """Pergunta ao leitor onde cada classe mora e se o fichário guarda todas as instâncias dela."""
        resp = self._pedir({"operacao": "alcance", "classes": list(classes)})
        return self._lista_da_resposta(resp, "alcance")

    def resolver_nomes(self, termos: Sequence[str]) -> list[dict[str, Any]]:
        """Resolve que fichas cada termo nomeia pela consulta `resolver_nomes.sql`."""
        sql = (SQL / "resolver_nomes.sql").read_text(encoding="utf-8")
        return self.consultar(sql, list(termos))
