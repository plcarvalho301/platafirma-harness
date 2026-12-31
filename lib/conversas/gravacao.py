"""Gravação de uma fonte na telemetria: a fala no balde, os sinais em lotes e a conta fechada."""
from __future__ import annotations

import json
import sys
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import timedelta, timezone
from typing import Any

import frases_da_pratica
from conversas.banco import Banco
from conversas.comum import Sinal
from conversas.falas import BaldeDeFalas
from telemetria_porta import LOTE, ClienteTelemetria, Falha, _com_retomada

_FUSO_DA_FALA = timezone(timedelta(hours=-3))
_FALHAS_DAS_FRASES = (
    frases_da_pratica.Recusada,
    frases_da_pratica.SemBalde,
    frases_da_pratica.laudo_por_soquete.PedidoRecusado,
    frases_da_pratica.laudo_por_soquete.SemLaudo,
)

# Abaixo dos 16 MiB que a API aceita por pedido.
LOTE_BYTES = 10 * 1024 * 1024


@dataclass(slots=True)
class Conta:
    """O destino de cada linha lida, que a fonte precisa explicar por inteiro."""

    lidas: int = 0
    entraram: int = 0
    repetidas: int = 0
    sem_interesse: int = 0
    perdidas: int = 0
    sem_destino: Counter[str] = field(default_factory=Counter)

    def somar(self, outra: Conta) -> None:
        """Junta a conta de outro pedaço da mesma fonte."""
        self.lidas += outra.lidas
        self.entraram += outra.entraram
        self.repetidas += outra.repetidas
        self.sem_interesse += outra.sem_interesse
        self.perdidas += outra.perdidas
        self.sem_destino.update(outra.sem_destino)

    def __str__(self) -> str:
        return (
            f"lidas={self.lidas} entraram={self.entraram} repetidas={self.repetidas} "
            f"sem_interesse={self.sem_interesse} perdidas={self.perdidas}"
        )


def _lotes(corpos: list[dict[str, Any]]) -> Iterator[tuple[int, list[dict[str, Any]]]]:
    inicio = tamanho = 0
    for n, corpo in enumerate(corpos):
        peso = len(json.dumps(corpo, ensure_ascii=False).encode("utf-8"))
        if n > inicio and (tamanho + peso > LOTE_BYTES or n - inicio >= LOTE):
            yield inicio, corpos[inicio:n]
            inicio, tamanho = n, 0
        tamanho += peso
    if corpos:
        yield inicio, corpos[inicio:]


class Gravador:
    """Leva sinais traduzidos à API da telemetria, sem repetir o que ela já tem."""

    def __init__(self, api: ClienteTelemetria, banco: Banco, *, exigir_fala: bool = False) -> None:
        self._api = api
        self._banco = banco
        self._balde: BaldeDeFalas | None = None
        self._frases: frases_da_pratica.Eventos | None = None
        self._exigir_fala = exigir_fala

    def balde(self) -> BaldeDeFalas:
        """Cliente reutilizado do balde de falas do dono."""
        self._balde = self._balde or BaldeDeFalas()
        return self._balde

    def abrir_fonte(self, endereco: str, sha256: str) -> str:
        """Identificador da fonte; o mesmo endereço com o mesmo conteúdo devolve o mesmo."""
        corpo = {"endereco": endereco, "sha256": sha256}
        return str(_com_retomada(lambda: self._api.chamar("POST", "/fontes", corpo))["fonte_id"])

    def fechar_conta(self, fonte_id: str, conta: Conta, sinais: list[Sinal] | None = None) -> None:
        """Fecha a conta da fonte; a que não bate para a carga."""
        instantes = [s.ts for s in sinais or []]
        corpo: dict[str, Any] = {
            "lidas": conta.lidas, "entraram": conta.entraram, "repetidas": conta.repetidas,
            "sem_interesse": conta.sem_interesse, "perdidas": conta.perdidas,
            "sem_destino": dict(conta.sem_destino),
        }
        if instantes:
            corpo |= {"de": min(instantes).isoformat(), "ate": max(instantes).isoformat()}
        resposta = _com_retomada(lambda: self._api.chamar("POST", f"/fontes/{fonte_id}/conta", corpo))
        if not resposta.get("conta_fecha"):
            raise Falha(1, "a conta da fonte não fechou")

    def _guardar_falas(self, sinais: list[Sinal]) -> set[str]:
        """Põe a chave da fala em cada envio e devolve os envios que a telemetria já tinha."""
        conhecidas = self._banco.chaves_das_falas(sinais)
        repetidos: set[str] = set()
        for sinal in sinais:
            if sinal.fala is None:
                continue
            if sinal.origem in conhecidas and (conhecidas[sinal.origem] or not self._exigir_fala):
                sinal.payload["chave_da_fala"] = conhecidas[sinal.origem] or None
                repetidos.add(sinal.sinal_id)
                continue
            if sinal.payload.get("chave_da_fala"):
                # A fala já está no balde por outro caminho, e o envio só aponta para ela.
                continue
            chave = self.balde().guardar(sinal, sinal.fala, exigir=self._exigir_fala)
            if self._exigir_fala and not chave:
                raise Falha(1, f"envio sem chave da fala em {sinal.fala.lugar}")
            sinal.payload["chave_da_fala"] = chave
            if chave:
                self._cortar_em_frases(sinal, chave)
        return repetidos

    def _cortar_em_frases(self, sinal: Sinal, chave: str) -> None:
        """Leva a fala nova ao balde de frases; a falha não para a gravação da fala.

        A fala que fica sem frase volta na próxima rodada da peça frases-da-pratica, que pega
        toda fala ainda sem frase.
        """
        try:
            self._frases = self._frases or frases_da_pratica.Eventos()
            medido_em = sinal.ts.astimezone(_FUSO_DA_FALA).date().isoformat()
            frases_da_pratica.cortar(self._frases, chave, sinal.fala.texto, medido_em)
        except _FALHAS_DAS_FRASES as exc:
            sys.stderr.write(f"carga-de-conversas: fala {chave} sem frases agora ({type(exc).__name__})\n")

    def gravar(
        self,
        fonte_id: str,
        sinais: list[Sinal],
        lidas: int,
        ilegiveis: int,
        *,
        linhas_repetidas: Iterable[int] = (),
    ) -> Conta:
        """Grava os sinais e conta o destino de cada uma das `lidas` linhas."""
        repetidos = self._banco.ja_gravados(sinais) | self._guardar_falas(sinais)
        conta = Conta(lidas=lidas)
        perdidos: set[int] = set()
        for inicio, lote in _lotes([s.corpo(fonte_id) for s in sinais]):
            resposta = _com_retomada(lambda lote=lote: self._api.chamar("POST", "/sinais", {"sinais": lote}))
            perdidos.update(inicio + int(p) for p in resposta.get("perdidos_posicoes") or [])
            conta.sem_destino.update(resposta.get("sem_destino") or {})
        destino: dict[int, str] = {}
        for n, sinal in enumerate(sinais):
            situacao = "perdida" if n in perdidos else "repetida" if sinal.sinal_id in repetidos else "nova"
            for linha in sinal.linhas:
                # A linha com vários sinais conta pelo melhor destino deles.
                atual = destino.get(linha, "perdida")
                destino[linha] = max(atual, situacao, key=("perdida", "repetida", "nova").index)
        for linha in linhas_repetidas:
            destino.setdefault(linha, "repetida")
        contagem = Counter(destino.values())
        conta.entraram, conta.repetidas = contagem["nova"], contagem["repetida"]
        conta.perdidas = contagem["perdida"] + ilegiveis
        conta.sem_interesse = lidas - conta.entraram - conta.repetidas - conta.perdidas
        return conta
