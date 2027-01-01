"""Corta as falas do dono em frases por `biblioteca:meta-motor` e as guarda em `frases-da-pratica`.

A frase é a oração que o meta-motor cortou em memória, apontando a fala pela chave e pela posição:
o texto da fala continua só no balde `falas-do-dono`. Não aplica rotulagem automática de eixos
antigos (`exploracao` ou `grau`), e nada do texto das falas vai para o registro.
"""
from __future__ import annotations

import json
import os
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import meta_motor_loader
import raizes

_MOTOR = Path(__file__).resolve().parents[2] / "bin" / "_motor"
if str(_MOTOR) not in sys.path:
    sys.path.insert(0, str(_MOTOR))

import laudo_por_soquete

from .filtro import motivo_de_espera

API_PADRAO = "http://127.0.0.1:8111"
BALDE = "frases-da-pratica"
ROTA = f"/eventos/baldes/{BALDE}"
ROTA_FALAS = "/eventos/baldes/falas-do-dono"
ROTA_EM_ESPERA = "/eventos/frases-em-espera"
TIPO = "mensageria.transicao.servico:eventos:eventos-api"
QUEM = "componente:carga-das-frases-da-pratica"
REMETENTE = "ente:dono"
SCHEMA_V = 1
TIMEOUT_S = 60.0
LOTE_MAXIMO = 1000
PROCEDENCIA_MAX = 1000

_PRAZO_LAUDO_S = 1.0
_RECUSADA = 422


class Recusada(Exception):
    """O balde leu o lote e não o aceitou na forma mandada."""


class SemBalde(Exception):
    """O serviço de eventos não respondeu, ou respondeu fora do contrato."""


def _uuid_v7(ts: datetime) -> str:
    ms = int(ts.timestamp() * 1000)
    return str(uuid.UUID(
        int=((ms & ((1 << 48) - 1)) << 80) | (0x7 << 76) | (secrets.randbits(12) << 64)
        | (0x2 << 62) | secrets.randbits(62)
    ))


def _ler_token() -> str:
    token = os.environ.get("EVENTOS_NEGOCIO_TOKEN", "").strip()
    if token:
        return token
    caminho = raizes.instancia() / "segredos" / "eventos" / "EVENTOS_NEGOCIO_TOKEN"
    try:
        return caminho.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise SemBalde(f"credencial do balde ilegível: {exc.strerror}") from None


class Eventos:
    """Cliente das rotas dos dois baldes que a carga lê e escreve."""

    def __init__(self) -> None:
        self._url = (os.environ.get("EVENTOS_API_URL") or API_PADRAO).strip().rstrip("/")
        self._token = _ler_token()

    def _chamar(self, caminho: str, corpo: dict[str, Any] | None, metodo: str = "POST") -> dict[str, Any]:
        dados = None if corpo is None else json.dumps(corpo, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{self._url}{caminho}",
            data=b"" if metodo == "POST" and dados is None else dados,
            headers={"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"},
            method=metodo,
        )
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
                obj = json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            if exc.code == _RECUSADA:
                raise Recusada from None
            raise SemBalde(f"balde respondeu {exc.code} em {caminho.split('?')[0]}") from None
        except (OSError, ValueError) as exc:
            raise SemBalde(f"balde fora ({type(exc).__name__}) em {caminho.split('?')[0]}") from None
        return obj if isinstance(obj, dict) else {}

    def itens(self, rota: str, **filtros: str) -> list[dict[str, Any]]:
        consulta = urllib.parse.urlencode({"situacao": "todas", **filtros})
        itens = self._chamar(f"{rota}?{consulta}", None, "GET").get("itens") or []
        return [i for i in itens if isinstance(i, dict)]

    def falas_ja_cortadas(self) -> set[str]:
        """As chaves das falas que já têm frase no balde."""
        return {
            str(i["dados"]["fala"])
            for i in self.itens(ROTA, origem="fala-do-dono")
            if isinstance(i.get("dados"), dict) and i["dados"].get("fala")
        }

    def falas_em_espera(self) -> set[str]:
        """As chaves das falas estacionadas na tabela provisória `negocio.frase_em_espera`."""
        falas = self._chamar(f"{ROTA_EM_ESPERA}?apenas_falas=true", None, "GET").get("falas") or []
        return {str(fala) for fala in falas if fala}

    def admitir(self, eventos: list[dict[str, Any]]) -> int:
        """Grava o lote e devolve quantas frases eram novas."""
        resultado = self._chamar(ROTA, {"eventos": eventos})
        return sum(1 for r in resultado.get("itens") or [] if r.get("situacao") == "inserido")

    def estacionar(self, frases: list[dict[str, Any]]) -> int:
        """Grava o lote em `negocio.frase_em_espera` e devolve quantas frases eram novas."""
        resultado = self._chamar(ROTA_EM_ESPERA, {"frases": frases})
        return int(resultado.get("inseridas") or 0)

    def proximas_chaves(self, quantidade: int) -> list[str]:
        """Reserva `quantidade` chaves seguidas numa chamada; levanta `SemBalde` se vierem menos."""
        resposta = self._chamar(f"{ROTA}/proxima-chave?quantidade={quantidade}", None)
        chaves = [str(c) for c in resposta.get("chaves") or [] if c]
        if len(chaves) != quantidade:
            raise SemBalde(f"balde das frases deu {len(chaves)} de {quantidade} chaves")
        return chaves


def pedir_laudo(texto: str) -> dict[str, Any]:
    """Lê a fala via `biblioteca:meta-motor` em memória (sem sintonia) para recortar orações."""
    try:
        bib = meta_motor_loader.carregar_meta_motor()
    except (FileNotFoundError, RuntimeError, OSError) as erro:
        raise laudo_por_soquete.SemLaudo(f"biblioteca:meta-motor indisponível: {erro}") from erro
    try:
        pedido = bib.Pedido(fala=texto, remetente=REMETENTE)
    except (TypeError, ValueError) as erro:
        raise laudo_por_soquete.PedidoRecusado(str(erro), [("", str(erro))]) from erro
    resultado = bib.ler_fala(pedido, prazo_s=_PRAZO_LAUDO_S, usar_sintonia=False)
    if not resultado.ok or resultado.laudo is None:
        motivo = resultado.causa or resultado.codigo or "sem-laudo"
        raise laudo_por_soquete.SemLaudo(motivo)
    laudo = resultado.como_dict().get("laudo")
    if not isinstance(laudo, dict):
        raise laudo_por_soquete.SemLaudo("o meta-motor respondeu fora do contrato")
    return laudo


@dataclass
class Frase:
    """Uma oração da fala recortada por `biblioteca:meta-motor`."""

    texto: str
    inicio: int
    fim: int
    negada: bool
    rotulos: list[str] = field(default_factory=list)
    procedencia: list[str] = field(default_factory=list)


def frases_do_laudo(laudo: dict[str, Any], dia: str) -> tuple[list[Frase], str]:
    """As frases recortadas de `material.fala.oracoes` e a geração da lista que leu a fala.

    Não aplica rotulagem automática de `exploracao` nem de `grau`; cada oração entra aguardando
    rotulagem curada em triplas.
    """
    del dia
    material = laudo.get("material") if isinstance(laudo.get("material"), dict) else {}
    versao = str((material.get("versoes") or {}).get("lista") or "")
    frases: list[Frase] = []
    for oracao in (material.get("fala") or {}).get("oracoes") or []:
        trecho = oracao.get("trecho") if isinstance(oracao, dict) else None
        if not isinstance(trecho, dict) or not str(trecho.get("texto") or "").strip():
            continue
        frases.append(Frase(
            texto=str(trecho["texto"]),
            inicio=int(trecho["inicio"]),
            fim=int(trecho["fim"]),
            negada=bool(oracao.get("negada")),
        ))
    return frases, versao


@dataclass(frozen=True)
class Leitura:
    """O que vale para todas as frases de um texto: de onde ele veio, a lista que o leu e as datas."""

    fala: str | None
    versao: str
    medido_em: str
    agora: datetime
    origem: str = "fala-do-dono"
    uso: str = "ensina"
    caso: str | None = None
    descricao_da_colagem: str | None = None
    procedencia_da_colagem: str | None = None


def _evento(chave: str, frase: Frase, leitura: Leitura) -> dict[str, Any]:
    fala, versao, medido_em, agora = leitura.fala, leitura.versao, leitura.medido_em, leitura.agora
    evento_id = _uuid_v7(agora)
    dados: dict[str, Any] = {
        "origem": leitura.origem,
        "espera": "nada" if frase.rotulos else "rotulo",
        "fala": fala,
        "inicio": str(frase.inicio),
        "fim": str(frase.fim),
        "uso": leitura.uso,
        "caso": leitura.caso,
        "negada": "sim" if frase.negada else "nao",
        "rotulos": frase.rotulos,
        "procedencia_dos_rotulos": frase.procedencia,
        "versao_da_lista": versao or None,
        "descricao_da_colagem": leitura.descricao_da_colagem,
        "procedencia_da_colagem": leitura.procedencia_da_colagem,
    }
    onde = f"balde:falas-do-dono:{fala}" if fala else f"bateria:traducao-da-fala#{leitura.caso}"
    return {
        "evento_id": evento_id,
        "ts": agora.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "tipo": TIPO,
        "classe": "transicao",
        "schema_v": SCHEMA_V,
        "origem": f"balde:{BALDE}:admitir:{chave}:{evento_id}",
        "quem": QUEM,
        "sobre": f"balde:{BALDE}:{chave}",
        "correlacao": fala or str(leitura.caso),
        "payload": {
            "ato": "admitir", "balde": BALDE, "chave": chave, "de": None, "para": "aberta",
            "texto": frase.texto,
            "medido_em": medido_em, "onde": onde,
            "esperado": "oração da fala como o meta-motor a cortou",
            "dados": {k: v for k, v in dados.items() if v not in (None, [])},
        },
    }


def _frase_em_espera(frase: Frase, leitura: Leitura, motivo: str) -> dict[str, Any]:
    return {
        "chave_original": None,
        "fala": leitura.fala,
        "inicio": frase.inicio,
        "fim": frase.fim,
        "texto": frase.texto,
        "origem": leitura.origem,
        "uso": leitura.uso,
        "espera": "nada" if frase.rotulos else "rotulo",
        "negada": "sim" if frase.negada else "nao",
        "rotulos": frase.rotulos,
        "procedencia_dos_rotulos": frase.procedencia,
        "versao_da_lista": leitura.versao or None,
        "medido_em": leitura.medido_em,
        "motivo": motivo,
    }


def gravar(eventos: Eventos, frases: list[Frase], leitura: Leitura) -> int:
    """Grava as frases de um texto e devolve quantas eram novas; levanta `Recusada` ou `SemBalde`."""
    novas = 0
    for comeco in range(0, len(frases), LOTE_MAXIMO):
        pedaco = frases[comeco:comeco + LOTE_MAXIMO]
        chaves = eventos.proximas_chaves(len(pedaco))
        lote = [_evento(chave, frase, leitura) for chave, frase in zip(chaves, pedaco, strict=True)]
        novas += eventos.admitir(lote)
    return novas


def estacionar(eventos: Eventos, frases: list[Frase], leitura: Leitura, motivo: str) -> int:
    """Grava as frases de uma fala em `negocio.frase_em_espera` e devolve quantas eram novas."""
    novas = 0
    for comeco in range(0, len(frases), LOTE_MAXIMO):
        pedaco = frases[comeco:comeco + LOTE_MAXIMO]
        lote = [_frase_em_espera(frase, leitura, motivo) for frase in pedaco]
        novas += eventos.estacionar(lote)
    return novas


def cortar_ou_estacionar(eventos: Eventos, fala: str, texto: str, medido_em: str) -> tuple[int, int, str | None]:
    """Corta uma fala e grava no balde ou em espera; devolve (orações, frases novas no balde, motivo)."""
    agora = datetime.now(timezone.utc)
    frases, versao = frases_do_laudo(pedir_laudo(texto), agora.date().isoformat())
    if not frases:
        return 0, 0, None
    leitura = Leitura(fala=fala, versao=versao, medido_em=medido_em, agora=agora)
    motivo = motivo_de_espera(fala, texto, len(frases))
    if motivo is not None:
        estacionar(eventos, frases, leitura, motivo)
        return len(frases), 0, motivo
    return len(frases), gravar(eventos, frases, leitura), None


def cortar(eventos: Eventos, fala: str, texto: str, medido_em: str) -> tuple[int, int]:
    """Corta uma fala e grava no balde ou em espera; devolve (orações, frases novas no balde)."""
    oracoes, novas, _ = cortar_ou_estacionar(eventos, fala, texto, medido_em)
    return oracoes, novas
