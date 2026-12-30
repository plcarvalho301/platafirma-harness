"""Carga dos pacotes de exportação com regra de contar uma vez, progresso e ligação de pares."""
from __future__ import annotations

import hashlib
import time
import zipfile
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from typing import IO, Protocol

import oplog_extracao
import raizes
from telemetria_porta import ClienteTelemetria, Falha

from conversas import contar_uma_vez, exportacoes, pares
from conversas.banco import Banco, ChamadaDoTurno
from conversas.comum import Sinal
from conversas.contar_uma_vez import EnvioGravado
from conversas.gravacao import Conta, Gravador

_SEM_A_FALA_NO_BALDE = 5
_INTERVALO_PROGRESSO_S = 10.0
_SEM_RETORNO = timedelta(minutes=5)
_KIB = 1024


class Progresso(Protocol):
    """Superfície mínima usada pela carga para reportar taxa e previsão."""

    def registrar(
        self, gravados: int, processados: int | None = None, *, enviados: int | None = None
    ) -> None: ...

    def linha(self) -> str: ...


CriarProgresso = Callable[[str, int, int | None], Progresso]


@dataclass(frozen=True, slots=True)
class OpcoesCarga:
    """Ajustes opcionais da execução de carga de exportações."""

    release: str = ""
    criar_progresso: CriarProgresso | None = None
    amostra: int | None = None
    emitir: Callable[[str], None] | None = None


def _chamada_casada(sinal: Sinal, existentes: list[ChamadaDoTurno]) -> bool:
    retornos = [o.ts for o in sinal.originais if o.papel == "retorno"]
    ate = max(retornos) if retornos else sinal.ts + _SEM_RETORNO
    atual = pares._Visto(
        sinal_id=sinal.sinal_id,
        ts=sinal.ts,
        ate=ate,
        chave=(sinal.sobre, str(sinal.payload.get("ato") or "")),
        argumento=str(sinal.payload.get("argumento") or "").strip(),
        lote_n=sinal.payload.get("lote_n"),
    )
    for existente in existentes:
        chave = (existente.sobre, existente.ato)
        if chave != atual.chave:
            continue
        outro = pares._Visto(
            sinal_id=existente.sinal_id,
            ts=existente.ts,
            ate=existente.ate,
            chave=chave,
            argumento=existente.argumento,
            lote_n=existente.lote_n,
        )
        if pares._serve(outro, atual) or pares._serve(atual, outro):
            return True
    return False


def _motivo_duvida(atual: str | None, instrumentos: tuple[str, ...]) -> str:
    duvida = "envio em dúvida entre " + ", ".join(instrumentos)
    return f"{atual}; {duvida}" if atual else duvida


class _Deduplicador:
    """Aplica a regra de contar uma vez a cada conversa antes da gravação."""

    def __init__(self, banco: Banco, gravador: Gravador) -> None:
        self._banco = banco
        self._gravador = gravador
        self._falas: dict[str, str | None] = {}
        self._chamadas_turno: dict[tuple[str, str], list[ChamadaDoTurno]] = {}
        self.em_duvida = 0

    def _ler_fala(self, chave: str) -> str | None:
        if chave not in self._falas:
            try:
                self._falas[chave] = self._gravador.balde().ler(chave)
            except Falha as falha:
                if falha.codigo != _SEM_A_FALA_NO_BALDE:
                    raise
                self._falas[chave] = None
        return self._falas[chave]

    def _chamadas_do_turno(self, conversa: str, turno: str) -> list[ChamadaDoTurno]:
        chave = (conversa, turno)
        if chave not in self._chamadas_turno:
            self._chamadas_turno[chave] = self._banco.chamadas_do_turno(conversa, turno)
        return self._chamadas_turno[chave]

    def _casar_envios(
        self, envios: list[Sinal], gravados: list[EnvioGravado]
    ) -> tuple[dict[str, EnvioGravado], set[int], set[int]]:
        casados_por_turno: dict[str, EnvioGravado] = {}
        envios_casados: set[int] = set()
        linhas_repetidas: set[int] = set()
        for envio in envios:
            if envio.fala is None:
                continue
            par = contar_uma_vez.procurar(envio.ts, envio.fala.texto, envio.sessao, gravados, self._ler_fala)
            if par.modo == contar_uma_vez.EM_DUVIDA:
                self.em_duvida += 1
                motivo = _motivo_duvida(envio.fala.motivo_da_falta, par.instrumentos)
                envio.fala = replace(envio.fala, motivo_da_falta=motivo)
                continue
            casado = par.envio
            if casado is None:
                continue
            if casado.chave_da_fala:
                self._gravador.balde().somar_lugar(casado.chave_da_fala, envio, envio.fala.lugar)
            envios_casados.add(id(envio))
            linhas_repetidas.update(envio.linhas)
            if envio.turno:
                casados_por_turno[envio.turno] = casado
        return casados_por_turno, envios_casados, linhas_repetidas

    def _manter_sinal(
        self, sinal: Sinal, casado: EnvioGravado, linhas_repetidas: set[int]
    ) -> bool:
        if sinal.tipo == "inferencia":
            linhas_repetidas.update(sinal.linhas)
            return False
        if sinal.tipo != "chamada" or not (casado.conversa and casado.turno):
            return True
        existentes = self._chamadas_do_turno(casado.conversa, casado.turno)
        if _chamada_casada(sinal, existentes):
            linhas_repetidas.update(sinal.linhas)
            return False
        sinal.conversa = casado.conversa
        sinal.turno = casado.turno
        if casado.sessao and not sinal.sessao:
            sinal.sessao = casado.sessao
        return True

    def filtrar(self, sinais: list[Sinal]) -> tuple[list[Sinal], set[int]]:
        """Separa sinais que entram das linhas já presentes em outra fonte da telemetria."""
        envios = [s for s in sinais if s.fala is not None]
        if not envios:
            return sinais, set()
        horas = [e.ts for e in envios]
        gravados = self._banco.envios_de_outras_conversas(
            envios[0].instrumento, min(horas) - contar_uma_vez.FOLGA, max(horas) + contar_uma_vez.FOLGA
        )
        if not gravados:
            return sinais, set()
        casados_por_turno, envios_casados, linhas_repetidas = self._casar_envios(envios, gravados)
        if not envios_casados:
            return sinais, set()
        filtrados: list[Sinal] = []
        for sinal in sinais:
            if id(sinal) in envios_casados:
                continue
            casado = casados_por_turno.get(sinal.turno) if sinal.turno else None
            if casado is None or self._manter_sinal(sinal, casado, linhas_repetidas):
                filtrados.append(sinal)
        return filtrados, linhas_repetidas


def _posicao_fluxo(fluxo: IO[bytes]) -> int:
    try:
        return int(fluxo.tell())
    except (OSError, AttributeError):
        return 0


def _total_kib(arquivo: Path) -> int:
    if not zipfile.is_zipfile(arquivo):
        return max(1, arquivo.stat().st_size // _KIB)
    with zipfile.ZipFile(arquivo) as pacote:
        bytes_lidos = sum(
            m.file_size
            for m in pacote.infolist()
            if not m.is_dir() and m.filename.rsplit("/", 1)[-1] in exportacoes._FORMATOS
        )
    return max(1, bytes_lidos // _KIB)


class _MedidorDeCarga:
    """Atualiza e emite progresso em intervalo fixo durante a carga de um arquivo."""

    def __init__(self, arquivo: Path, opcoes: OpcoesCarga) -> None:
        total_meta = opcoes.amostra if opcoes.amostra is not None else _total_kib(arquivo)
        self._progresso = opcoes.criar_progresso(arquivo.name, total_meta, opcoes.amostra) if opcoes.criar_progresso else None
        self._emitir = opcoes.emitir
        self._amostra = opcoes.amostra
        self._ultimo_log = time.monotonic()
        self._kib_anterior = 0
        self.itens = 0

    def avancar(self, sinais_n: int, fluxo: IO[bytes], kib_base: int) -> None:
        self.itens += 1
        if self._progresso is None:
            return
        if self._amostra is not None:
            delta_proc = 1
        else:
            atual_kib = kib_base + _posicao_fluxo(fluxo) // _KIB
            delta_proc = max(0, atual_kib - self._kib_anterior)
            self._kib_anterior = max(self._kib_anterior, atual_kib)
        self._progresso.registrar(sinais_n, delta_proc, enviados=sinais_n)
        agora = time.monotonic()
        if self._emitir is not None and agora - self._ultimo_log >= _INTERVALO_PROGRESSO_S:
            self._ultimo_log = agora
            self._emitir(self._progresso.linha())

    def concluir(self) -> None:
        if self._progresso is not None and self._emitir is not None:
            self._emitir(self._progresso.linha())

    @property
    def kib_atual(self) -> int:
        return self._kib_anterior


def carregar_arquivo(
    arquivo: Path,
    endereco: str,
    api: ClienteTelemetria,
    banco: Banco,
    *,
    opcoes: OpcoesCarga | None = None,
) -> tuple[Conta, int, int]:
    """Carrega um arquivo de exportação com regra de contar uma vez, exigindo fala no balde.

    Devolve `(conta, em_duvida, pares_ligados)`. Em modo `amostra`, limita a `amostra` itens e não
    fecha a conta da fonte.
    """
    cfg = opcoes or OpcoesCarga()
    release = cfg.release or oplog_extracao.versao_do_extrator()
    with arquivo.open("rb") as fh:
        sha256 = hashlib.file_digest(fh, "sha256").hexdigest()
    gravador = Gravador(api, banco, exigir_fala=True)
    fonte_id = gravador.abrir_fonte(endereco, sha256)
    dedup = _Deduplicador(banco, gravador)
    medidor = _MedidorDeCarga(arquivo, cfg)
    total = Conta()
    posicao = 0
    sessoes: set[str] = set()

    with exportacoes._abrir_membros(arquivo) as membros:
        for nome, fluxo in membros:
            if nome not in exportacoes._FORMATOS:
                continue
            fonte, leitor = exportacoes._FORMATOS[nome]
            kib_base = medidor.kib_atual
            for item in exportacoes.itens_da_lista(fluxo):
                conversa = leitor(fonte, endereco, release, posicao)
                conversa.ler(item)
                posicao = conversa.posicao
                sinais, repetidas = dedup.filtrar(conversa.sinais)
                sessoes.update(s.sessao for s in sinais if s.sessao)
                total.somar(gravador.gravar(fonte_id, sinais, conversa.lidas, 0, linhas_repetidas=repetidas))
                medidor.avancar(len(sinais), fluxo, kib_base)
                if cfg.amostra is not None and medidor.itens >= cfg.amostra:
                    break
            if cfg.amostra is not None and medidor.itens >= cfg.amostra:
                break

    medidor.concluir()
    pares_ligados = pares.ligar(api, banco, sorted(sessoes)) if sessoes else 0
    if cfg.amostra is None:
        gravador.fechar_conta(fonte_id, total)
    return total, dedup.em_duvida, pares_ligados


def carregar_guardados(
    api: ClienteTelemetria,
    banco: Banco,
    so: Sequence[str] = (),
    *,
    opcoes: OpcoesCarga | None = None,
) -> Iterator[str]:
    """Carrega pacotes antigos guardados na instância, apagando a cópia de passagem após fechar a conta."""
    cfg = opcoes or OpcoesCarga()
    raiz = raizes.instancia() / "var" / "carga-de-conversas" / exportacoes.PROGRAMA
    pasta = exportacoes.PASTA_DO_PACOTE_ANTIGO.rstrip("/")
    pacotes = sorted(raiz.glob(f"*/{pasta}/*.zip"), key=lambda c: c.name)
    selecionados = [c for c in pacotes if not so or c.name in so]
    if not selecionados:
        yield "nenhum pacote antigo encontrado para carregar"
        return
    cfg_com_release = replace(cfg, release=cfg.release or oplog_extracao.versao_do_extrator())
    for caminho in selecionados:
        with exportacoes.sem_outra_carga(caminho) as livre:
            if not livre or not caminho.exists():
                yield f"{caminho.name}: já em carga por outra instância"
                continue
            if not zipfile.is_zipfile(caminho):
                raise Falha(1, f"{caminho.name}: pacote incompleto ({caminho.stat().st_size} bytes)")
            chave = caminho.parents[1].name
            tamanho = caminho.stat().st_size
            endereco = f"{exportacoes.PROGRAMA}/{chave}/{exportacoes.PASTA_DO_PACOTE_ANTIGO}{caminho.name}#0-{tamanho}"
            conta, em_duvida, pares_ligados = carregar_arquivo(
                caminho, endereco, api, banco, opcoes=cfg_com_release
            )
            if cfg.amostra is None:
                caminho.unlink()
            modo = f"amostra={cfg.amostra} " if cfg.amostra is not None else ""
            yield f"{caminho.name}: {modo}{conta} em_duvida={em_duvida} pares_ligados={pares_ligados}"
