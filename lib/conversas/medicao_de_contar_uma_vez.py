"""Medição da regra de contar uma vez sobre os envios de uma exportação, sem gravar.

Diz quantos envios a telemetria já tem por outra conversa e, nos turnos casados, se a exportação traz mais
chamadas e se a resposta dela é a mesma. Guarda e devolve só contagens.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta

from telemetria_porta import Falha

from conversas import contar_uma_vez
from conversas.banco import Banco
from conversas.contar_uma_vez import EnvioGravado, LerFala, sem_espacos

# Quanto do começo da resposta da telemetria se procura na resposta da exportação, sem contar espaços.
_COMECO = 80
_LIDO_DA_RESPOSTA = 400
_SEM_A_FALA_NO_BALDE = 5
_DISTANCIAS = (
    (timedelta(seconds=2), "a até 2 s"),
    (timedelta(seconds=10), "a até 10 s"),
    (timedelta(minutes=1), "a até 1 min"),
    (contar_uma_vez.FOLGA, "a até 2 min"),
)


@dataclass(frozen=True, slots=True)
class EnvioMedido:
    """Um envio da exportação, com as chamadas e a resposta do turno que ele abriu."""

    ts: datetime
    texto: str
    sessao: str | None = None
    chamadas: int = 0
    resposta: str = ""


@dataclass(frozen=True, slots=True)
class _TurnoCasado:
    conversa: str
    turno: str
    modo: str
    chamadas: int
    resposta: str


def _distancia(ts: datetime, gravados: list[EnvioGravado]) -> str:
    perto = min((abs(e.ts - ts) for e in gravados), default=None)
    if perto is not None:
        for teto, nome in _DISTANCIAS:
            if perto <= teto:
                return nome
    return "a mais de 2 min"


def _comparar_chamadas(a_mais: int, turnos: Counter[str]) -> None:
    if a_mais > 0:
        turnos["com mais chamadas na exportação"] += 1
        turnos["com mais chamadas na exportação, soma das chamadas a mais"] += a_mais
    elif a_mais < 0:
        turnos["com menos chamadas na exportação"] += 1
    else:
        turnos["com as mesmas chamadas"] += 1


def _comparar_resposta(da_telemetria: str | None, da_exportacao: str) -> str:
    """Se o começo da resposta que fechou o turno na telemetria está na resposta da exportação."""
    comeco = sem_espacos(da_telemetria or "")[:_COMECO]
    if not comeco:
        return "de texto igual sem resposta que feche o turno na telemetria"
    if comeco in da_exportacao:
        return "de texto igual com a mesma resposta"
    return "de texto igual com outra resposta"


class MedicaoDeContarUmaVez:
    """Acumula a medição de um arquivo de conversas e a devolve em linhas de contagem."""

    def __init__(self, banco: Banco, ler_fala: LerFala, instrumento: str) -> None:
        self._banco = banco
        self._ler_fala = ler_fala
        self._instrumento = instrumento
        self._falas: dict[str, str | None] = {}
        self._conta: Counter[str] = Counter()
        self._casados: list[_TurnoCasado] = []

    def _fala(self, chave: str) -> str | None:
        if chave not in self._falas:
            try:
                self._falas[chave] = self._ler_fala(chave)
            except Falha as falha:
                # A chave que o balde não acha não para a medição; o balde fora do ar para.
                if falha.codigo != _SEM_A_FALA_NO_BALDE:
                    raise
                self._falas[chave] = None
                self._conta["falas que o balde não devolveu"] += 1
        return self._falas[chave]

    def somar(self, envios: list[EnvioMedido]) -> None:
        """Mede os envios de uma conversa contra o que a telemetria tem no período dela."""
        if not envios:
            return
        horas = [e.ts for e in envios]
        gravados = self._banco.envios_de_outras_conversas(
            self._instrumento, min(horas) - contar_uma_vez.FOLGA, max(horas) + contar_uma_vez.FOLGA
        )
        for envio in envios:
            par = contar_uma_vez.procurar(envio.ts, envio.texto, envio.sessao, gravados, self._fala)
            self._conta[f"envios {par.modo}"] += 1
            self._conta[f"envios com o gravado mais próximo {_distancia(envio.ts, gravados)}"] += 1
            if par.instrumentos:
                self._conta["envios em dúvida entre " + " e ".join(par.instrumentos)] += 1
            casado = par.envio
            if casado is None:
                continue
            self._conta[f"envios com par em {casado.instrumento}"] += 1
            if casado.conversa and casado.turno:
                self._casados.append(
                    _TurnoCasado(casado.conversa, casado.turno, par.modo, envio.chamadas, sem_espacos(envio.resposta))
                )
            else:
                self._conta["envios com par sem turno na telemetria"] += 1

    def linhas(self) -> Iterator[str]:
        """As contagens dos envios e, lidas da telemetria só no fim, as dos turnos casados."""
        for nome, n in sorted(self._conta.items()):
            yield f"{nome}={n}"
        if not self._casados:
            return
        conversas = sorted({t.conversa for t in self._casados})
        try:
            chamadas = self._banco.chamadas_por_turno(conversas)
            comecos = self._banco.comecos_das_respostas(conversas, _LIDO_DA_RESPOSTA)
        except Falha as falha:
            yield f"turnos casados={len(self._casados)} sem comparação com a telemetria: {falha}"
            return
        turnos: Counter[str] = Counter()
        for turno in self._casados:
            chave = (turno.conversa, turno.turno)
            turnos["casados"] += 1
            _comparar_chamadas(turno.chamadas - chamadas.get(chave, 0), turnos)
            if turno.modo == contar_uma_vez.TEXTO_IGUAL:
                turnos[_comparar_resposta(comecos.get(chave), turno.resposta)] += 1
        for nome, n in sorted(turnos.items()):
            yield f"turnos {nome}={n}"
