"""Entrada da fala do dono no balde `falas-do-dono`, único lugar em que o texto dela fica."""
from __future__ import annotations

import json
import os
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import raizes
from conversas.comum import Fala, Sinal
from telemetria_porta import Falha

API_PADRAO = "http://127.0.0.1:8111"
ROTA = "/eventos/baldes/falas-do-dono"
TIPO = "mensageria.transicao.servico:eventos:eventos-api"
TIPO_PONTUAL = "mensageria.pontual.servico:eventos:eventos-api"
QUEM = "componente:carga-de-conversas"
TIMEOUT_S = 20.0
TEXTO_MAX = 200_000
SCHEMA_V = 2
_FUSO = timezone(timedelta(hours=-3))
_RECUSADA = 422
# A fala que abre a sessão no claude.ai, gravada pela porta na hora: o cliente não manda a conversa à casa,
# e a abertura é o único envio que passa por ela. A exportação traz a mesma fala depois, com outro número.
CLIENTE_DA_ABERTURA = "claude-ai"
TURNO_DA_ABERTURA = "T1"
LUGAR_DA_ABERTURA = "porta/abertura/"
INSTRUMENTO_DA_ABERTURA = "instrumento:porta-abertura"
# A regra do balde: toda fala sem sessão da casa diz por quê. A tradução que sabe o motivo o manda; a que
# não sabe deixa a fala com o motivo comum, porque a fonte não escreveu a sessão.
MOTIVO_SEM_SESSAO = "a conversa não traz a sessão da casa"
CLIENTES = ("claude-code", "claude-ai", "antigravity", "codex", "gemini", "outro")
REMEDICOES_POR_ENVIO = 200


class _Recusada(Exception):
    """O balde leu a fala e não a aceitou na forma mandada."""


def _uuid_v7(ts: datetime) -> str:
    ms = int(ts.timestamp() * 1000)
    return str(uuid.UUID(
        int=((ms & ((1 << 48) - 1)) << 80) | (0x7 << 76) | (secrets.randbits(12) << 64)
        | (0x2 << 62) | secrets.randbits(62)
    ))


def _remedicao(chave: str, patch: dict[str, Any], ts: datetime, correlacao: str | None) -> dict[str, Any]:
    """O evento que troca campos de uma fala já guardada, sem tocar no texto."""
    evento_id = _uuid_v7(ts)
    return {
        "evento_id": evento_id,
        "ts": ts.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "tipo": TIPO_PONTUAL,
        "classe": "pontual",
        "schema_v": SCHEMA_V,
        "origem": f"balde:falas-do-dono:remedir:{chave}:{evento_id}",
        "quem": QUEM,
        "sobre": f"balde:falas-do-dono:{chave}",
        "correlacao": correlacao,
        "payload": {"ato": "remedir", "balde": "falas-do-dono", "chave": chave, "dados_patch": patch},
    }


class BaldeDeFalas:
    """Cliente da rota do balde; a fala já admitida devolve a chave que tem."""

    def __init__(self) -> None:
        self._url = (os.environ.get("EVENTOS_API_URL") or API_PADRAO).strip().rstrip("/")
        self._token = self._ler_token()

    @staticmethod
    def _ler_token() -> str:
        token = os.environ.get("EVENTOS_NEGOCIO_TOKEN", "").strip()
        if token:
            return token
        caminho = raizes.instancia() / "segredos" / "eventos" / "EVENTOS_NEGOCIO_TOKEN"
        try:
            return caminho.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise Falha(3, f"credencial do balde ilegível: {exc.strerror}") from None

    def _chamar(self, caminho: str, corpo: dict[str, Any] | None, metodo: str = "POST") -> dict[str, Any]:
        dados = b"" if corpo is None else json.dumps(corpo, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{self._url}{caminho}",
            data=None if metodo == "GET" else dados,
            headers={"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"},
            method=metodo,
        )
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
                obj = json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            if exc.code == _RECUSADA:
                raise _Recusada from None
            raise Falha(3 if exc.code >= 500 else 5, f"balde das falas respondeu {exc.code}") from None
        except (OSError, ValueError) as exc:
            raise Falha(3, f"balde das falas fora ({type(exc).__name__})") from None
        return obj if isinstance(obj, dict) else {}

    def _admitir(self, sinal: Sinal, texto: str, lugar: str, dados: dict[str, Any]) -> str:
        chave = str(self._chamar(f"{ROTA}/proxima-chave", None).get("chave") or "")
        if not chave:
            raise Falha(5, "balde das falas não deu chave")
        evento_id = _uuid_v7(sinal.ts)
        dita_em = sinal.ts.astimezone(_FUSO)
        evento = {
            "evento_id": evento_id,
            "ts": sinal.ts.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "tipo": TIPO,
            "classe": "transicao",
            "schema_v": SCHEMA_V,
            "origem": f"balde:falas-do-dono:admitir:{chave}:{evento_id}",
            "quem": QUEM,
            "sobre": f"balde:falas-do-dono:{chave}",
            "correlacao": sinal.sessao or sinal.conversa,
            "payload": {
                "ato": "admitir", "balde": "falas-do-dono", "chave": chave, "de": None, "para": "aberta",
                "texto": texto.replace("\x00", "\ufffd")[:TEXTO_MAX],
                "medido_em": dita_em.date().isoformat(), "onde": lugar,
                "esperado": "fala guardada como foi dita",
                "dados": {k: v for k, v in dados.items() if v is not None},
            },
        }
        itens = self._chamar(ROTA, {"eventos": [evento]}).get("itens") or []
        recibo = next((r for r in itens if r.get("ato") == "admitir"), {})
        return str(recibo.get("chave") or chave)

    def ler(self, chave: str) -> str | None:
        """O texto de uma fala já guardada."""
        texto = self._chamar(f"{ROTA}/{chave}", None, "GET").get("texto")
        return texto if isinstance(texto, str) else None

    def somar_lugar(self, chave: str, sinal: Sinal, lugar: str) -> None:
        """Acrescenta um novo lugar de origem à fala já guardada, sem repetir o que já consta."""
        item = self._chamar(f"{ROTA}/{chave}", None, "GET")
        dados = item.get("dados") if isinstance(item.get("dados"), dict) else {}
        atuais = [str(v) for v in dados.get("lugares") or [] if isinstance(v, str)]
        if lugar in atuais:
            return
        evento = _remedicao(chave, {"lugares": [*atuais, lugar]}, sinal.ts, sinal.sessao or sinal.conversa)
        self._chamar(ROTA, {"eventos": [evento]})

    def completar_motivos(self) -> dict[str, int]:
        """Dá o motivo comum a cada item guardado sem sessão da casa e sem motivo; devolve quantos, por cliente.

        Repetir não muda nada, porque o item que já tem motivo fica de fora.
        """
        agora = datetime.now(timezone.utc)
        contagem: dict[str, int] = {}
        for cliente in CLIENTES:
            filtros = urllib.parse.urlencode({"situacao": "todas", "cliente": cliente})
            itens = self._chamar(f"{ROTA}?{filtros}", None, "GET").get("itens") or []
            eventos = []
            for item in itens:
                dados = item.get("dados") if isinstance(item, dict) else None
                if not isinstance(dados, dict) or not item.get("chave"):
                    continue
                if dados.get("sessao_da_casa") or dados.get("motivo_da_falta"):
                    continue
                patch = {"motivo_da_falta": MOTIVO_SEM_SESSAO}
                eventos.append(_remedicao(str(item["chave"]), patch, agora, str(dados.get("sessao") or "") or None))
            for inicio in range(0, len(eventos), REMEDICOES_POR_ENVIO):
                self._chamar(ROTA, {"eventos": eventos[inicio:inicio + REMEDICOES_POR_ENVIO]})
            contagem[cliente] = len(eventos)
        return contagem

    def guardar_abertura(self, sessao_da_casa: str, texto: str, dita_em: datetime, cadeira: str | None) -> str | None:
        """Admite a fala que abriu a sessão no claude.ai; repetir com a mesma sessão devolve a mesma chave.

        A conversa do cliente não chega à porta, e a sessão da casa ocupa o lugar dela na identidade.
        """
        lugar = f"{LUGAR_DA_ABERTURA}{sessao_da_casa}"
        sinal = Sinal(
            instrumento=INSTRUMENTO_DA_ABERTURA, tipo="envio", ts=dita_em, origem=lugar,
            sobre="servico:porta:porta", payload={}, conversa=sessao_da_casa,
            sessao=sessao_da_casa, turno=TURNO_DA_ABERTURA, quem=cadeira,
        )
        fala = Fala(
            cliente=CLIENTE_DA_ABERTURA, conversa=sessao_da_casa, envio=TURNO_DA_ABERTURA,
            texto=texto, colagens=(), lugar=lugar,
        )
        return self.guardar(sinal, fala)

    def falas_da_abertura(self, sessao_da_casa: str) -> list[tuple[str, str, datetime]]:
        """Chave, texto e instante de cada fala que a porta gravou na abertura desta sessão da casa."""
        filtros = {
            "situacao": "todas", "cliente": CLIENTE_DA_ABERTURA, "parte": "fala",
            "sessao_da_casa": sessao_da_casa, "turno": TURNO_DA_ABERTURA,
        }
        itens = self._chamar(f"{ROTA}?{urllib.parse.urlencode(filtros)}", None, "GET").get("itens") or []
        achadas: list[tuple[str, str, datetime]] = []
        for item in itens:
            dados = item.get("dados") if isinstance(item, dict) else None
            if not isinstance(dados, dict):
                continue
            lugares = [str(v) for v in dados.get("lugares") or []]
            if not any(v.startswith(LUGAR_DA_ABERTURA) for v in lugares):
                continue
            try:
                dita_em = datetime.fromisoformat(str(dados.get("dita_em")))
            except ValueError:
                continue
            if item.get("chave") and isinstance(item.get("texto"), str) and dita_em.tzinfo is not None:
                achadas.append((str(item["chave"]), item["texto"], dita_em))
        return achadas

    def guardar(self, sinal: Sinal, fala: Fala, *, exigir: bool = False) -> str | None:
        """Admite a fala e cada texto colado nela; devolve a chave da fala.

        Quando `exigir` é verdadeiro, recusa do balde levanta `Falha` em vez de devolver `None`,
        mantendo aberta a conta da fonte na exportação.
        """
        dados: dict[str, Any] = {
            "parte": "fala", "cliente": fala.cliente, "sessao": fala.conversa, "envio": fala.envio,
            "dita_em": sinal.ts.astimezone(_FUSO).isoformat(timespec="seconds"),
            "sessao_da_casa": sinal.sessao, "turno": sinal.turno,
            "ligacao": "escrita" if sinal.sessao else None,
            "motivo_da_falta": fala.motivo_da_falta or (None if sinal.sessao else MOTIVO_SEM_SESSAO),
            "cadeira": f"cadeira:{sinal.quem}" if sinal.quem else None,
            "lugares": [fala.lugar],
        }
        chave = self._admitir_com_ou_sem_cadeira(sinal, fala.texto, fala.lugar, dados, exigir=exigir)
        for ordem, colagem in enumerate(fala.colagens, 1):
            da_colagem = {**dados, "parte": "colagem", "colada_em": chave, "ordem_da_colagem": str(ordem)}
            self._admitir_com_ou_sem_cadeira(sinal, colagem, f"{fala.lugar}#{ordem}", da_colagem, exigir=exigir)
        return chave

    def _admitir_com_ou_sem_cadeira(
        self, sinal: Sinal, texto: str, lugar: str, dados: dict[str, Any], *, exigir: bool = False
    ) -> str | None:
        try:
            return self._admitir(sinal, texto, lugar, dados)
        except _Recusada:
            pass
        # A cadeira que saiu do fichário não pode custar a fala.
        try:
            return self._admitir(sinal, texto, lugar, {**dados, "cadeira": None})
        except _Recusada:
            if exigir:
                raise Falha(1, f"balde recusou a fala de {lugar}") from None
            # Uma fala fora da forma não para a conversa: o envio entra sem a chave, e o lugar fica no registro.
            sys.stderr.write(f"carga-de-conversas: balde recusou a fala de {lugar}\n")
            return None
