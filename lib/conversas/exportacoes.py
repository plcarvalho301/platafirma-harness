"""Tradução das exportações que o dono baixa do claude.ai e do Gemini.

O arquivo chega em partes, é juntado na instância e lido em fluxo, porque a lista de conversas passa de
700 MB. A carga roda em processo próprio: ela dura mais que o prazo de um pedido à porta. Nenhuma das
duas exportações traz contagem de tokens, e o campo fica vazio.
"""
from __future__ import annotations

import fcntl
import hashlib
import html
import io
import json
import os
import re
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

from conversas.comum import (
    SOBRE_CLAUDE,
    SOBRE_GEMINI,
    SOBRE_POSTO,
    Contexto,
    Fala,
    Marcos,
    Original,
    Sinal,
    cadeira_da_abertura,
    desdobrar_chamada,
    ler_instante,
    sem_a_fala,
    sessao_no_texto,
)
from conversas.gravacao import Conta, Gravador

PROGRAMA = "exportacao"
# O banco tem meses a partir deste, e a linha de antes não teria onde entrar.
PRIMEIRO_MES = datetime(2025, 7, 1, tzinfo=UTC)
_PEDACO = 1 << 20
_RE_CONVERSA_GEMINI = re.compile(r"gemini\.google\.com/app/([0-9a-f]+)")
_RE_MARCA = re.compile(r"<[^>]+>")
_RE_BLOCO = re.compile(r"</(?:p|li|h\d|pre|tr)>|<br\s*/?>")
_PEDIDO_GEMINI = "Prompted"
_MOTIVO_SEM_SESSAO_CLAUDE = "a conversa não chamou a casa"
_MOTIVO_SEM_SESSAO_GEMINI = "o Gemini não chama a casa"
_RE_ABRE_OBJETO_LISTA = re.compile(r'^\{\s*"[^"]+"\s*:\s*\[')
# Pasta, no nome do arquivo, do pacote de fonte antiga: a casa o guarda e não o carrega ao chegar.
PASTA_DO_PACOTE_ANTIGO = "antiga/"


def pacote_antigo(nome: str) -> bool:
    """Se o arquivo chegou com a marca de fonte antiga."""
    return nome.startswith(PASTA_DO_PACOTE_ANTIGO)


def posicao_guardada(guardado: int, tamanho: int | None) -> int:
    """Posição da exportação ainda não carregada.

    O último byte só se confirma com a carga terminada: enquanto ele falta, o posto volta a pedir, e a
    carga que caiu no meio recomeça.
    """
    return guardado if tamanho is None else min(guardado, max(0, tamanho - 1))


def soltar(conversa: str, nome: str) -> None:
    """Começa a carga em processo separado do pedido à porta."""
    programa = Path(__file__).resolve().parents[2] / "bin" / "_infra" / "carga-de-conversas"
    subprocess.Popen(
        [sys.executable, str(programa), "carregar", "--programa", PROGRAMA, "--conversa", conversa, "--arquivo", nome],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, start_new_session=True,
    )


@contextmanager
def sem_outra_carga(guardado: Path) -> Iterator[bool]:
    """Diz se nenhuma outra carga lê o mesmo arquivo."""
    fd = os.open(guardado.with_name(guardado.name + ".trava"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        yield False
    else:
        yield True
    finally:
        os.close(fd)


def itens_da_lista(fluxo: IO[bytes]) -> Iterator[dict[str, Any]]:
    """Os objetos de uma lista JSON (ou da lista única de um objeto JSON), um de cada vez."""
    leitor = io.TextIOWrapper(fluxo, encoding="utf-8-sig", errors="replace")
    decodificador = json.JSONDecoder()
    texto = leitor.read(_PEDACO).lstrip()
    if texto.startswith("["):
        texto = texto[1:]
    elif casou := _RE_ABRE_OBJETO_LISTA.match(texto):
        texto = texto[casou.end() :]
    else:
        return
    pedaco = _PEDACO
    while True:
        texto = texto.lstrip(" \t\r\n,")
        if texto.startswith("]"):
            return
        try:
            item, fim = decodificador.raw_decode(texto)
        except ValueError:
            novo = leitor.read(pedaco)
            if not novo:
                return
            texto += novo
            # Conversa longa não cabe num pedaço; dobrar evita reler o começo dela a cada vez.
            pedaco *= 2
            continue
        pedaco = _PEDACO
        texto = texto[fim:]
        if isinstance(item, dict):
            yield item


class _Conversa:
    """Sinais de uma conversa, com a posição de cada linha original na exportação."""

    def __init__(self, fonte: str, lugar: str, release: str, primeira_posicao: int) -> None:
        self._fonte = fonte
        self._lugar = lugar
        self._release = release
        self.posicao = primeira_posicao
        self.lidas = 0
        self.sinais: list[Sinal] = []

    def _original(self, ts: datetime, texto: str, papel: str = "linha") -> Original:
        self.posicao += 1
        return Original(self.posicao, ts, texto, papel)

    def _somar(self, tipo: str, ts: datetime, origem: str, sobre: str, payload: dict[str, Any], **campos: Any) -> None:
        self.sinais.append(
            Sinal(
                instrumento=f"instrumento:exportacao-{self._fonte}-{tipo}", tipo=tipo, ts=ts, origem=origem,
                sobre=sobre, payload={"release": self._release, **payload}, linhas=(self.lidas - 1,), **campos,
            )
        )


class _Anthropic(_Conversa):
    def ler(self, item: dict[str, Any]) -> None:
        """Uma conversa do claude.ai: cada mensagem conta como uma linha lida."""
        conversa = str(item.get("uuid"))
        mensagens = [m for m in item.get("chat_messages") or [] if isinstance(m, dict)]
        marcos = self._achar_sessoes(mensagens)
        metadados_conversa = {
            k: item.get(k)
            for k in ("name", "summary", "created_at", "updated_at")
            if item.get(k) is not None
        }
        primeira_resposta = True
        turno = 0
        for n, mensagem in enumerate(mensagens):
            self.lidas += 1
            do_dono = mensagem.get("sender") == "human"
            turno += do_dono
            ts = ler_instante(mensagem.get("created_at"))
            if ts is None or ts < PRIMEIRO_MES:
                continue
            sessao, quem = marcos.em(n)
            campos = {
                "conversa": conversa, "sessao": sessao, "quem": quem, "turno": f"T{turno}" if turno else None,
            }
            chave = f"{conversa}:{mensagem.get('uuid')}"
            blocos = [b for b in mensagem.get("content") or [] if isinstance(b, dict)]
            texto = "\n".join(str(b.get("text") or "") for b in blocos if b.get("type") == "text").strip()
            if do_dono:
                self._somar_envio(mensagem, ts, chave, texto or str(mensagem.get("text") or "").strip(), campos)
            else:
                self._somar_resposta(
                    mensagem, blocos, ts, chave, texto, campos,
                    metadados=metadados_conversa if primeira_resposta else None,
                )
                primeira_resposta = False

    @staticmethod
    def _achar_sessoes(mensagens: list[dict[str, Any]]) -> Marcos:
        marcos = Marcos(Contexto())
        for n, mensagem in enumerate(mensagens):
            cadeira = None
            for bloco in mensagem.get("content") or []:
                if not isinstance(bloco, dict):
                    continue
                if bloco.get("type") == "tool_use":
                    nome, entrada = str(bloco.get("name")), bloco.get("input")
                    cadeira = cadeira_da_abertura(nome, entrada) or cadeira
                    marcos.marcar(n, desdobrar_chamada(nome, entrada)[1][0].sessao)
                elif bloco.get("type") == "tool_result" and cadeira:
                    achado = sessao_no_texto(json.dumps(bloco.get("content"), ensure_ascii=False))
                    if achado:
                        marcos.marcar(n, achado[0], achado[1] or cadeira)
                        cadeira = None
        return marcos

    def _somar_envio(
        self, mensagem: dict[str, Any], ts: datetime, chave: str, texto: str, campos: dict[str, Any]
    ) -> None:
        colados = [str(a.get("extracted_content") or "") for a in mensagem.get("attachments") or [] if isinstance(a, dict)]
        fala = Fala(
            cliente="claude-ai", conversa=campos["conversa"], envio=str(mensagem.get("uuid")),
            texto=texto or "[anexo]", colagens=tuple(c for c in colados if c.strip()),
            lugar=f"{self._lugar}@{chave}",
            motivo_da_falta=None if campos.get("sessao") else _MOTIVO_SEM_SESSAO_CLAUDE,
        )
        self._somar("envio", ts, chave, SOBRE_POSTO, {}, fala=fala, **campos)

    def _somar_resposta(
        self, mensagem: dict[str, Any], blocos: list[dict[str, Any]], ts: datetime, chave: str, texto: str,
        campos: dict[str, Any], *, metadados: dict[str, Any] | None = None,
    ) -> None:
        resumo: dict[str, Any] = {
            **mensagem,
            "content": [b for b in blocos if b.get("type") not in ("tool_use", "tool_result")],
        }
        if metadados:
            resumo["conversa"] = metadados
        original = self._original(ts, json.dumps(resumo, ensure_ascii=False))
        self._somar(
            "inferencia", ts, chave, SOBRE_CLAUDE, {"resposta": texto or None, "fechou_o_turno": True},
            etapa=chave, originais=(original,), **campos,
        )
        retornos = {b.get("tool_use_id"): b for b in blocos if b.get("type") == "tool_result"}
        for ordem, bloco in enumerate(blocos):
            if bloco.get("type") != "tool_use":
                continue
            retorno = retornos.get(bloco.get("id")) if bloco.get("id") else None
            if retorno is None and ordem + 1 < len(blocos) and blocos[ordem + 1].get("type") == "tool_result":
                retorno = blocos[ordem + 1]
            self._somar_chamadas(bloco, retorno, ts, f"{chave}:{ordem}", chave, campos)

    def _somar_chamadas(
        self, bloco: dict[str, Any], retorno: dict[str, Any] | None, ts: datetime, chave: str, mae: str,
        campos: dict[str, Any],
    ) -> None:
        nome, entrada = str(bloco.get("name")), bloco.get("input")
        ferramenta, itens = desdobrar_chamada(nome, entrada)
        quando = ler_instante(bloco.get("start_timestamp")) or ts
        texto = sem_a_fala(json.dumps(bloco, ensure_ascii=False), nome, entrada)
        originais = [self._original(quando, texto)]
        if retorno is not None:
            fim = ler_instante(retorno.get("stop_timestamp") or retorno.get("start_timestamp")) or ts
            originais.append(self._original(fim, json.dumps(retorno, ensure_ascii=False), "retorno"))
        for item in itens:
            self._somar(
                "chamada", quando, chave + item.sufixo, item.sobre,
                {
                    "ato": item.ato, "argumento": item.argumento, "ferramenta": ferramenta,
                    "lote_id": chave if item.lote_n is not None else None, "lote_n": item.lote_n,
                },
                etapa=chave, etapa_mae=mae, originais=tuple(originais),
                **(campos | ({"sessao": item.sessao} if item.sessao else {})),
            )


def sinais_da_conversa(item: dict[str, Any], lugar: str, release: str) -> list[Sinal]:
    """Os sinais de uma conversa do claude.ai, para quem mede sem gravar."""
    conversa = _Anthropic("anthropic", lugar, release, 0)
    conversa.ler(item)
    return conversa.sinais


class _Google(_Conversa):
    def ler(self, item: dict[str, Any]) -> None:
        """Um registro da atividade do Gemini: o pedido e a resposta vêm juntos."""
        self.lidas += 1
        ts = ler_instante(item.get("time"))
        titulo = str(item.get("title") or "")
        if ts is None or ts < PRIMEIRO_MES or not titulo.startswith(_PEDIDO_GEMINI):
            return
        casou = _RE_CONVERSA_GEMINI.search(json.dumps(item.get("details") or []))
        conversa = casou.group(1) if casou else "sem-conversa"
        chave = f"{conversa}:{item.get('time')}"
        fala = Fala(
            cliente="gemini", conversa=conversa, envio=str(item.get("time")),
            texto=titulo.removeprefix(_PEDIDO_GEMINI).strip() or "[anexo]", colagens=(),
            lugar=f"{self._lugar}@{chave}", motivo_da_falta=_MOTIVO_SEM_SESSAO_GEMINI,
        )
        self._somar("envio", ts, chave, SOBRE_POSTO, {}, fala=fala, conversa=conversa)
        partes = [str(p.get("html") or "") for p in item.get("safeHtmlItem") or [] if isinstance(p, dict)]
        if not any(partes):
            return
        resposta = html.unescape(_RE_MARCA.sub("", _RE_BLOCO.sub("\n", "\n".join(partes)))).strip()
        original = self._original(ts, json.dumps({"time": item.get("time"), "safeHtmlItem": partes}, ensure_ascii=False))
        self._somar(
            "inferencia", ts, chave, SOBRE_GEMINI, {"resposta": resposta or None, "fechou_o_turno": True},
            conversa=conversa, etapa=chave, originais=(original,),
        )


_FORMATOS: dict[str, tuple[str, type[_Anthropic | _Google]]] = {
    "conversations.json": ("anthropic", _Anthropic),
    "MyActivity.json": ("google", _Google),
}


@contextmanager
def _abrir_membros(arquivo: Path) -> Iterator[Iterator[tuple[str, IO[bytes]]]]:
    """Os arquivos de conversa da exportação, venha ela em ZIP ou já aberta."""
    if not zipfile.is_zipfile(arquivo):
        with arquivo.open("rb") as fluxo:
            yield iter([(arquivo.name, fluxo)])
        return
    with zipfile.ZipFile(arquivo) as pacote:
        yield ((nome.rsplit("/", 1)[-1], pacote.open(nome)) for nome in pacote.namelist())


def carregar(arquivo: Path, endereco: str, gravador: Gravador, release: str) -> Conta:
    """Grava a exportação inteira como uma fonte; a que já entrou só soma repetidas."""
    with arquivo.open("rb") as fh:
        sha256 = hashlib.file_digest(fh, "sha256").hexdigest()
    fonte_id = gravador.abrir_fonte(endereco, sha256)
    total = Conta()
    posicao = 0
    with _abrir_membros(arquivo) as membros:
        for nome, fluxo in membros:
            if nome not in _FORMATOS:
                continue
            fonte, leitor = _FORMATOS[nome]
            for item in itens_da_lista(fluxo):
                conversa = leitor(fonte, endereco, release, posicao)
                conversa.ler(item)
                posicao = conversa.posicao
                total.somar(gravador.gravar(fonte_id, conversa.sinais, conversa.lidas, 0))
    gravador.fechar_conta(fonte_id, total)
    return total
