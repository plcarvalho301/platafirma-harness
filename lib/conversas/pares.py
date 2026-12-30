"""Procura do par: a mesma chamada, ou o mesmo pedido, visto pela porta e pela conversa.

Uma candidata grava a ligação. Duas gravam a ligação sem alvo, com o número delas, porque ligação errada
conta o trabalho de outro pedido. Nenhuma não grava nada, e a procura volta na carga seguinte.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from conversas.banco import Banco
from telemetria_porta import LOTE, ClienteTelemetria, _com_retomada

_FOLGA = timedelta(seconds=2)
_SEM_RETORNO = timedelta(minutes=5)
_FOLGA_DO_ENVIO = timedelta(seconds=10)
# O par nunca sai da sessão, e a consulta com todas elas de uma vez estoura a memória do banco.
_SESSOES_POR_VEZ = 20
# A porta corta o argumento aqui; a máscara de segredo pode encurtar um pouco mais.
_CORTE_DA_PORTA = 500
_CORTE_COMPARADO = 450
REGRA_CHAMADA = "sessão, verbo, ato, argumento e hora entre o pedido e o retorno"
REGRA_ENVIO = "sessão e hora do pedido"


@dataclass(frozen=True, slots=True)
class _Visto:
    sinal_id: str
    ts: datetime
    ate: datetime
    chave: tuple[str, ...]
    argumento: str
    lote_n: int | None


def _serve(porta: _Visto, conversa: _Visto) -> bool:
    if porta.lote_n is not None and conversa.lote_n is not None and porta.lote_n != conversa.lote_n:
        return False
    if not conversa.ts - _FOLGA <= porta.ts <= conversa.ate + _FOLGA:
        return False
    if len(porta.argumento) >= _CORTE_COMPARADO:
        return conversa.argumento.startswith(porta.argumento[:_CORTE_COMPARADO])
    return porta.argumento == conversa.argumento[:_CORTE_DA_PORTA]


def _ligacao(sinal: _Visto, relacao: str, alvo: str | None, candidatas: int, regra: str) -> dict[str, Any]:
    return {
        "esfera": "negocio", "sinal_id": sinal.sinal_id, "ts": sinal.ts.isoformat(),
        "relacao": relacao, "alvo": alvo, "candidatas": candidatas, "regra": regra,
    }


def _casar(sinais: list[_Visto], candidatas: dict[str, list[str]], relacao: str, regra: str) -> list[dict[str, Any]]:
    """Liga só o par em que cada lado tem o outro como única candidata."""
    disputas: dict[str, int] = defaultdict(int)
    for alvos in candidatas.values():
        for alvo in alvos:
            disputas[alvo] += 1
    ligacoes = []
    for sinal in sinais:
        alvos = candidatas.get(sinal.sinal_id) or []
        if not alvos:
            continue
        concorrentes = max(len(alvos), disputas[alvos[0]])
        ligacoes.append(_ligacao(sinal, relacao, alvos[0] if concorrentes == 1 else None, concorrentes, regra))
    return ligacoes


def _retornos(banco: Banco, sinais: list[str]) -> dict[str, datetime]:
    """Hora do retorno de cada sinal que tem um, pedida em lotes para a lista não pesar no banco."""
    retornos: dict[str, datetime] = {}
    for n in range(0, len(sinais), LOTE):
        retornos.update(banco.consultar(
            "SELECT sinal_id::text, max(original_ts) FROM vista.original "
            "WHERE sinal_id = ANY(%s::uuid[]) AND papel = 'retorno' GROUP BY 1",
            [sinais[n : n + LOTE]],
        ))
    return retornos


def _chamadas(banco: Banco, sessoes: list[str]) -> tuple[list[_Visto], list[_Visto]]:
    linhas = banco.consultar(
        "SELECT sinal_id::text, ts, sessao::text, sobre, ato, argumento, lote_n, sinal_porta IS NOT NULL "
        "FROM vista.chamada WHERE esfera = 'negocio' AND sessao = ANY(%s::uuid[]) "
        "AND starts_with(sobre, 'verbo:') AND NOT ligacao_deduzida",
        [sessoes],
    )
    retornos = _retornos(banco, [linha[0] for linha in linhas if not linha[7]])
    porta: list[_Visto] = []
    conversa: list[_Visto] = []
    for sinal_id, ts, sessao, sobre, ato, argumento, lote_n, eh_porta in linhas:
        visto = _Visto(
            sinal_id, ts, retornos.get(sinal_id, ts + _SEM_RETORNO), (sessao, sobre, ato or ""),
            (argumento or "").strip(), lote_n,
        )
        (porta if eh_porta else conversa).append(visto)
    return porta, conversa


def _ligar_chamadas(banco: Banco, sessoes: list[str]) -> list[dict[str, Any]]:
    porta, conversa = _chamadas(banco, sessoes)
    por_chave: dict[tuple[str, ...], list[_Visto]] = defaultdict(list)
    for visto in porta:
        por_chave[visto.chave].append(visto)
    candidatas = {c.sinal_id: [p.sinal_id for p in por_chave[c.chave] if _serve(p, c)] for c in conversa}
    return _casar(conversa, candidatas, "mesma-chamada", REGRA_CHAMADA)


def _ligar_envios(banco: Banco, sessoes: list[str]) -> list[dict[str, Any]]:
    linhas = banco.consultar(
        "SELECT sinal_id::text, ts, sessao::text, starts_with(instrumento, 'instrumento:porta-') "
        "FROM vista.envio WHERE esfera = 'negocio' AND sessao = ANY(%s::uuid[]) "
        "AND cardinality(visto_por) = 1",
        [sessoes],
    )
    vistos = [(_Visto(sid, ts, ts, (sessao,), "", None), eh_porta) for sid, ts, sessao, eh_porta in linhas]
    porta = [v for v, eh_porta in vistos if eh_porta]
    conversa = [v for v, eh_porta in vistos if not eh_porta]
    candidatas = {
        p.sinal_id: [c.sinal_id for c in conversa if c.chave == p.chave and abs(c.ts - p.ts) <= _FOLGA_DO_ENVIO]
        for p in porta
    }
    # A leitura mostra o alvo, e quem traz a chave da fala é o envio da conversa.
    return _casar(porta, candidatas, "mesmo-envio", REGRA_ENVIO)


def ligar(api: ClienteTelemetria, banco: Banco, sessoes: list[str]) -> int:
    """Procura o par nas sessões dadas e devolve quantas ligações gravou."""
    gravadas = 0
    for i in range(0, len(sessoes), _SESSOES_POR_VEZ):
        grupo = sessoes[i : i + _SESSOES_POR_VEZ]
        ligacoes = _ligar_chamadas(banco, grupo) + _ligar_envios(banco, grupo)
        for n in range(0, len(ligacoes), LOTE):
            lote = ligacoes[n : n + LOTE]
            _com_retomada(lambda lote=lote: api.chamar("POST", "/ligacoes", {"ligacoes": lote}))
        gravadas += len(ligacoes)
    return gravadas


def sessoes_por_ligar(banco: Banco) -> list[str]:
    """Sessões com chamada de conversa ainda sem par, para a passada depois da carga da madrugada.

    A sessão de que a porta não gravou nada fica de fora, porque nela não há par a achar. Se o registro da porta
    entrar depois, a passada seguinte a pega.
    """
    linhas = banco.consultar(
        "SELECT DISTINCT sessao::text FROM vista.chamada WHERE esfera = 'negocio' AND sessao IS NOT NULL "
        "AND sinal_porta IS NULL AND starts_with(sobre, 'verbo:') AND ts > now() - interval '30 days' "
        "AND sessao IN ("
        "SELECT sessao FROM vista.chamada WHERE esfera = 'negocio' AND instrumento = 'instrumento:porta-chamada' "
        "AND ts > now() - interval '30 days' "
        "UNION SELECT sessao FROM vista.envio WHERE esfera = 'negocio' AND instrumento = 'instrumento:porta-envio' "
        "AND ts > now() - interval '30 days')"
    )
    return [linha[0] for linha in linhas]
