"""Recebimento das conversas em partes: a posição confirmada, a tradução e a gravação.

O ponto de retomada sai da conta das fontes. Cada parte gravada é uma fonte com o intervalo de bytes no
endereço, e a posição é o fim da maior com conta fechada.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import oplog_extracao
import raizes
from conversas import antigravity, claude_code, exportacoes, historico_curto, outros_programas, pares
from conversas.banco import Banco, abrir_banco
from conversas.comum import Contexto, Sinal, Traducao
from conversas.falas import BaldeDeFalas
from conversas.gravacao import Conta, Gravador
from telemetria_porta import ClienteTelemetria, Falha, carregar_config

TETO_PARTE_BYTES = 4 * 1024 * 1024
_MODO_PASTA = 0o700
_MODO_ARQUIVO = 0o600
_DADOS_DO_AGENTE = ".meta.json"
_RETORNOS_LONGOS = ("steps/", "tool-results/")
# Depois disso a conversa sem linha nova não espera mais o fim da mensagem, o agente nem o arquivo ao lado.
PRAZO_DA_PARADA = timedelta(days=1)
# A cópia de resgate tem conta própria, separada da conversa que segue em uso com o mesmo número.
_RE_COPIA = re.compile(r"resgate-[a-z]+/")
# O gancho juntou os pedaços com uma quebra no meio da linha cortada, e a linha se perdia. O histórico e o
# inventário esperam, porque se comparam com as conversas. Sai quando o gancho corrigido estiver no posto.
_PASTA_COM_EMENDA = "logs/chunks/"
_RE_A_ESPERA = re.compile(
    r"antigravity/[^/]+/resgate-[a-z]+/logs/chunks/.*|fonte-antiga/(antigravity|codex|openclaw)-[a-z]+/.*"
)


@dataclass(frozen=True, slots=True)
class Arquivo:
    """Um arquivo da conversa, como o programa cliente o nomeia."""

    programa: str
    conversa: str
    nome: str

    @property
    def endereco(self) -> str:
        """Endereço da fonte, sem o intervalo de bytes."""
        return f"{self.programa}/{self.conversa}/{self.nome}"

    @property
    def copia(self) -> str:
        """A pasta da cópia de resgate, vazia na conversa em uso."""
        casou = _RE_COPIA.match(self.nome)
        return casou.group() if casou else ""

    @property
    def na_conversa(self) -> str:
        """O nome dentro da pasta da conversa, seja ela a em uso ou uma cópia."""
        return self.nome.removeprefix(self.copia)

    def vizinho(self, na_conversa: str) -> Arquivo:
        """Outro arquivo da mesma pasta de conversa."""
        return replace(self, nome=self.copia + na_conversa)

    @property
    def ao_lado(self) -> bool:
        """O arquivo que não é conversa e só completa a tradução dela."""
        return self.nome.endswith(_DADOS_DO_AGENTE) or self.na_conversa.startswith(_RETORNOS_LONGOS)

    @property
    def comprimido(self) -> bool:
        """A conversa que só se lê depois de o arquivo chegar inteiro."""
        return self.nome.endswith(outros_programas.COMPRIMIDO)

    @property
    def guardado(self) -> Path:
        """Onde a cópia de passagem fica na instância até a tradução a usar."""
        return raizes.instancia() / "var" / "carga-de-conversas" / self.programa / self.conversa / self.nome


def _escrever(caminho: Path, inicio: int, dados: bytes) -> int:
    """Grava os bytes no lugar deles, corta o que havia depois e devolve o tamanho."""
    caminho.parent.mkdir(parents=True, exist_ok=True, mode=_MODO_PASTA)
    fd = os.open(caminho, os.O_WRONLY | os.O_CREAT, _MODO_ARQUIVO)
    with os.fdopen(fd, "wb") as fh:
        fh.truncate(inicio)
        fh.seek(inicio)
        fh.write(dados)
    return inicio + len(dados)


def _tamanho(caminho: Path) -> int:
    try:
        return caminho.stat().st_size
    except FileNotFoundError:
        return 0


def _marca_de_lido(caminho: Path) -> Path:
    # A cópia de resgate se relê inteira depois da emenda errada, e o retorno longo dela precisa vir de novo.
    da_copia = any(_RE_COPIA.fullmatch(f"{parte}/") for parte in caminho.parts)
    return caminho.with_name(caminho.name + (".relido" if da_copia else ".lido"))


def _posicao_ao_lado(arquivo: Arquivo) -> int:
    # O arquivo de dados do agente muda no lugar, e por isso volta inteiro a cada envio.
    if arquivo.nome.endswith(_DADOS_DO_AGENTE):
        return 0
    try:
        return int(_marca_de_lido(arquivo.guardado).read_text(encoding="ascii"))
    except (OSError, ValueError):
        return _tamanho(arquivo.guardado)


def _guardar_ao_lado(arquivo: Arquivo, inicio: int, dados: bytes) -> int:
    if not arquivo.nome.endswith(_DADOS_DO_AGENTE):
        posicao = _posicao_ao_lado(arquivo)
        return posicao if inicio != posicao else _escrever(arquivo.guardado, inicio, dados)
    try:
        lido = json.loads(dados)
    except ValueError:
        lido = {}
    # Só o que a tradução usa: a descrição do agente pode repetir a fala do dono.
    util = {c: lido.get(c) for c in ("agentType", "toolUseId", "finished")} if isinstance(lido, dict) else {}
    _escrever(arquivo.guardado, 0, json.dumps(util).encode())
    return inicio + len(dados)


@contextmanager
def _uma_por_vez(arquivo: Arquivo) -> Iterator[None]:
    """Duas partes da mesma conversa não se traduzem ao mesmo tempo."""
    trava = raizes.instancia() / "var" / "carga-de-conversas" / arquivo.programa / f"{arquivo.conversa}.trava"
    trava.parent.mkdir(parents=True, exist_ok=True, mode=_MODO_PASTA)
    fd = os.open(trava, os.O_RDWR | os.O_CREAT, _MODO_ARQUIVO)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _ler_ao_lado(arquivo: Arquivo, nome: str) -> str | None:
    caminho = arquivo.vizinho(nome).guardado
    try:
        return caminho.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        # Já lido numa carga anterior: o texto está na telemetria, e a cópia saiu.
        return "" if _marca_de_lido(caminho).exists() else None


def _apagar_copias(arquivo: Arquivo, nomes: tuple[str, ...]) -> None:
    """Tira as cópias de passagem já usadas; o arquivo do dono não é tocado."""
    for nome in nomes:
        caminho = arquivo.vizinho(nome).guardado
        if caminho.exists():
            _escrever(_marca_de_lido(caminho), 0, str(_tamanho(caminho)).encode())
            caminho.unlink()


def _ler_agente(arquivo: Arquivo) -> claude_code.Agente:
    nome = arquivo.nome.removesuffix(".jsonl")
    try:
        dados = json.loads(replace(arquivo, nome=nome + _DADOS_DO_AGENTE).guardado.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        dados = {}
    return claude_code.Agente(
        agente_id=nome.rsplit("/", 1)[-1].removeprefix("agent-"), tipo=dados.get("agentType"),
        chamada=dados.get("toolUseId"), terminou=bool(dados.get("finished")),
    )


class Carga:
    """Uma chamada da porta: consulta a posição ou recebe uma parte."""

    def __init__(self, arquivo: Arquivo) -> None:
        if _RE_A_ESPERA.fullmatch(arquivo.endereco):
            raise Falha(2, "cópia à espera do gancho corrigido")
        self._arquivo = arquivo
        self._cfg = carregar_config()
        self._release = oplog_extracao.versao_do_extrator()

    def posicao(self, tamanho: int | None) -> int:
        """Até que byte a casa confirmou o arquivo."""
        if self._arquivo.ao_lado:
            return _posicao_ao_lado(self._arquivo)
        with abrir_banco(self._cfg) as banco:
            return self._confirmada(banco, tamanho)

    def _confirmada(self, banco: Banco, tamanho: int | None) -> int:
        confirmada = banco.posicao(self._arquivo.endereco)
        so_inteiro = self._arquivo.programa == exportacoes.PROGRAMA or self._arquivo.comprimido
        if confirmada or not so_inteiro:
            return confirmada
        return exportacoes.posicao_guardada(_tamanho(self._arquivo.guardado), tamanho)

    def receber(self, inicio: int, dados: bytes, tamanho: int | None) -> dict[str, Any]:
        """Traduz e grava a parte até o último ponto sem nada em aberto."""
        if self._arquivo.ao_lado:
            posicao = _guardar_ao_lado(self._arquivo, inicio, dados)
            return {"posicao": posicao, "recebidos": len(dados), "pede_parte_maior": False}
        if self._arquivo.programa == exportacoes.PROGRAMA:
            posicao = self._receber_exportacao(inicio, dados, tamanho)
            return {"posicao": posicao, "recebidos": len(dados), "pede_parte_maior": False}
        with _uma_por_vez(self._arquivo), abrir_banco(self._cfg) as banco:
            if self._arquivo.comprimido:
                posicao = self._receber_comprimido(banco, inicio, dados, tamanho)
                return {"posicao": posicao, "recebidos": len(dados), "pede_parte_maior": False}
            confirmada = banco.posicao(self._arquivo.endereco)
            if inicio > confirmada:
                return {"posicao": confirmada, "recebidos": len(dados), "pede_parte_maior": False}
            fim, pede = self._gravar_parte(banco, inicio, dados, tamanho)
        return {"posicao": fim, "recebidos": len(dados), "pede_parte_maior": pede}

    def _receber_comprimido(self, banco: Banco, inicio: int, dados: bytes, tamanho: int | None) -> int:
        """Junta as partes e, com o arquivo inteiro, grava a conversa como uma fonte só."""
        if tamanho is None:
            raise Falha(2, "conversa comprimida sem o tamanho do arquivo")
        confirmada = self._confirmada(banco, tamanho)
        if inicio != confirmada or confirmada >= tamanho:
            return confirmada
        arquivo, guardado = self._arquivo, self._arquivo.guardado
        if _tamanho(guardado) < tamanho and _escrever(guardado, inicio, dados) < tamanho:
            return _tamanho(guardado)
        texto = outros_programas.abrir(guardado)
        # O arquivo que não abre conta como uma linha perdida.
        traducao = Traducao([], 0) if texto is None else outros_programas.traduzir(
            texto, 0, conversa=arquivo.conversa, nome=arquivo.nome, lugar=arquivo.endereco, release=self._release
        )
        ilegiveis = sum(linha.obj is None for linha in traducao.linhas) if traducao.linhas else 1
        sha256 = hashlib.sha256(guardado.read_bytes()).hexdigest()
        self._gravar_fonte(
            Gravador(ClienteTelemetria(self._cfg), banco), f"{arquivo.endereco}#0-{tamanho}", sha256, traducao.sinais,
            len(traducao.linhas) or 1, ilegiveis,
        )
        guardado.unlink()
        return tamanho

    def _gravar_fonte(
        self, gravador: Gravador, endereco: str, sha256: str, sinais: list[Sinal], lidas: int, ilegiveis: int
    ) -> None:
        fonte_id = gravador.abrir_fonte(endereco, sha256)
        conta = gravador.gravar(fonte_id, sinais, lidas, ilegiveis)
        gravador.fechar_conta(fonte_id, conta, sinais)
        self._registrar(endereco, conta)

    def _receber_exportacao(self, inicio: int, dados: bytes, tamanho: int | None) -> int:
        if tamanho is None:
            raise Falha(2, "exportação sem o tamanho do arquivo")
        confirmada = self.posicao(tamanho)
        if inicio != confirmada or confirmada >= tamanho:
            return confirmada
        guardado = _tamanho(self._arquivo.guardado)
        if guardado < tamanho:
            guardado = _escrever(self._arquivo.guardado, inicio, dados)
        # O pacote antigo só se guarda: quem o carrega é a carga das fontes antigas, depois de medir.
        if guardado == tamanho and not exportacoes.pacote_antigo(self._arquivo.nome):
            exportacoes.soltar(self._arquivo.conversa, self._arquivo.nome)
        return exportacoes.posicao_guardada(guardado, tamanho)

    def carregar_exportacao(self) -> None:
        """Lê a exportação já inteira, grava o que falta e apaga a cópia de passagem."""
        guardado = self._arquivo.guardado
        with exportacoes.sem_outra_carga(guardado) as livre:
            if not livre or not guardado.exists():
                return
            with abrir_banco(self._cfg) as banco:
                gravador = Gravador(ClienteTelemetria(self._cfg), banco)
                endereco = f"{self._arquivo.endereco}#0-{_tamanho(guardado)}"
                conta = exportacoes.carregar(guardado, endereco, gravador, self._release)
            guardado.unlink()
        self._registrar(endereco, conta)

    def _traduzir(self, banco: Banco, inicio: int, dados: bytes, tamanho: int | None) -> Traducao | None:
        arquivo = self._arquivo
        if arquivo.nome in outros_programas.FORMATOS:
            return outros_programas.traduzir(
                dados, inicio, conversa=arquivo.conversa, nome=arquivo.nome, lugar=arquivo.endereco,
                release=self._release,
            )
        if arquivo.programa == historico_curto.PROGRAMA:
            return historico_curto.traduzir(
                dados, inicio, banco.envios_entre, BaldeDeFalas().ler,
                pasta=arquivo.conversa, nome=arquivo.nome, lugar=arquivo.endereco, release=self._release,
            )
        limite = datetime.now(UTC) - PRAZO_DA_PARADA
        comuns: dict[str, Any] = {
            "conversa": arquivo.conversa, "lugar": arquivo.endereco, "release": self._release,
            "forcar": False, "limite": limite, "ate_o_fim": inicio + len(dados) == tamanho,
        }
        traduzir: Callable[..., Traducao]
        if arquivo.programa == antigravity.CLIENTE:
            campo, traduzir = "created_at", antigravity.traduzir
        else:
            campo, traduzir = "timestamp", claude_code.traduzir
        ao_lado = partial(_ler_ao_lado, arquivo)
        contexto: Contexto | None
        if arquivo.programa == claude_code.CLIENTE and arquivo.na_conversa.startswith("subagents/"):
            agente = _ler_agente(arquivo)
            agente = replace(agente, comecou_em=banco.comeco_do_agente(agente.agente_id))
            quando = agente.comecou_em or claude_code.primeiro_instante(dados)
            contexto = banco.contexto(arquivo.conversa, quando) if quando else None
            if contexto is None:
                quando = quando or claude_code.instante_da_parte(dados, inicio, campo)
                if quando is None or quando >= limite:
                    return None
                # A conversa que chamou o agente vai antes dele: se não está aqui a esta altura, não existe.
                contexto = Contexto()
            comuns["agente"] = agente
        else:
            quando = claude_code.instante_da_parte(dados, inicio, campo)
            contexto = (banco.contexto(arquivo.conversa, quando) if quando else None) or Contexto()
        traducao = traduzir(dados, inicio, contexto, ao_lado, **comuns)
        if traducao.confirmadas == 0 and len(dados) >= TETO_PARTE_BYTES:
            # Mensagem maior que o teto da parte: entra como está, para não parar a conversa.
            traducao = traduzir(dados, inicio, contexto, ao_lado, **(comuns | {"forcar": True}))
        return traducao

    def _gravar_parte(self, banco: Banco, inicio: int, dados: bytes, tamanho: int | None) -> tuple[int, bool]:
        traducao = self._traduzir(banco, inicio, dados, tamanho)
        cheia = len(dados) >= TETO_PARTE_BYTES
        if traducao is None:
            return inicio, False
        linhas = traducao.linhas[: traducao.confirmadas]
        if not linhas and not (cheia and not traducao.linhas):
            return inicio, not cheia
        # A linha maior que o teto, sem quebra na parte, conta como uma perdida.
        fim = linhas[-1].fim if linhas else inicio + len(dados)
        lidas = len(linhas) or 1
        ilegiveis = sum(linha.obj is None for linha in linhas) if linhas else 1
        arquivo = self._arquivo
        endereco = f"{arquivo.endereco}#{inicio}-{fim}"
        com_emenda = arquivo.programa == antigravity.CLIENTE and arquivo.copia
        if com_emenda and banco.tem_fonte(arquivo.vizinho(_PASTA_COM_EMENDA).endereco):
            # A leitura com a linha partida pode ter posto o retorno na chamada errada.
            for sinal in traducao.sinais:
                sinal.trocar_o_gravado()
        api = ClienteTelemetria(self._cfg)
        sha256 = hashlib.sha256(dados[: fim - inicio]).hexdigest()
        self._gravar_fonte(Gravador(api, banco), endereco, sha256, traducao.sinais, lidas, ilegiveis)
        _apagar_copias(self._arquivo, traducao.ao_lado)
        # A procura do par relê todas as chamadas da telemetria: roda só na parte que alcança o fim do
        # arquivo. A da cópia de resgate fica para a passada da madrugada, porque a porta daquele tempo ainda
        # não foi carregada.
        if not self._arquivo.copia and inicio + len(dados) == tamanho:
            self._ligar_pares(api, banco, traducao)
        return fim, False

    @staticmethod
    def _ligar_pares(api: ClienteTelemetria, banco: Banco, traducao: Traducao) -> None:
        sessoes = {s.sessao for s in traducao.sinais if s.sessao}
        try:
            pares.ligar(api, banco, sorted(sessoes))
        except Falha as falha:
            # O par volta a ser procurado depois da carga da madrugada; a conversa já entrou.
            sys.stderr.write(f"carga-de-conversas: pares por ligar: {falha}\n")

    @staticmethod
    def _registrar(endereco: str, conta: Conta) -> None:
        # Só contagem e lugar: este texto vai ao registro da porta.
        sys.stderr.write(f"carga-de-conversas: {endereco} {conta}\n")
