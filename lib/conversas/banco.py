"""Leitura das vistas da telemetria: o ponto de retomada, o contexto e o que já foi gravado."""
from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import psycopg
from conversas.comum import Contexto, Sinal
from conversas.historico_curto import Envio
from telemetria_porta import ConfigTelemetria, Falha

_OPCOES = (
    "-c statement_timeout=60000 -c idle_in_transaction_session_timeout=60000 "
    "-c default_transaction_read_only=on"
)


class Banco:
    """Consultas da carga, todas pela conta de leitura."""

    def __init__(self, conexao: psycopg.Connection[Any]) -> None:
        self._conexao = conexao

    def consultar(self, sql: str, parametros: Iterable[Any] = ()) -> list[tuple[Any, ...]]:
        """Linhas da consulta; banco que não responde vira falha de fora do ar."""
        try:
            return self._conexao.execute(sql, tuple(parametros)).fetchall()
        except psycopg.Error as exc:
            raise Falha(3, f"consulta à telemetria falhou ({type(exc).__name__})") from None

    def posicao(self, endereco: str) -> int:
        """De onde a leitura do arquivo segue; zero quando nada dele entrou.

        É o fim da maior parte com conta fechada, ou o começo da primeira parte de que a telemetria
        recusou algum campo e que ainda não foi relida. A parte interrompida antes da conta fica com zero
        linhas lidas, que também fecha, e por isso não vale.
        """
        linhas = self.consultar(
            r"WITH parte AS (SELECT substring(endereco from '#(\d+)-\d+$')::bigint AS inicio, "
            r"substring(endereco from '#\d+-(\d+)$')::bigint AS fim, sem_destino <> '{}'::jsonb AS faltou "
            "FROM vista.fonte WHERE starts_with(endereco, %s) AND conta_fecha AND lidas > 0) "
            "SELECT COALESCE((SELECT min(p.inicio) FROM parte p WHERE p.faltou AND NOT EXISTS ("
            "SELECT 1 FROM parte q WHERE q.inicio = p.inicio AND NOT q.faltou)), (SELECT max(fim) FROM parte))",
            [f"{endereco}#"],
        )
        return int(linhas[0][0] or 0)

    def contexto(self, conversa: str, antes_de: datetime) -> Contexto | None:
        """Sessão, cadeira e turno em que a conversa estava no instante dado."""
        linhas = self.consultar(
            "SELECT sessao::text, quem, turno FROM ("
            " SELECT ts, sessao, quem, turno FROM vista.inferencia WHERE conversa = %s AND execucao IS NULL"
            " UNION ALL SELECT ts, sessao, quem, turno FROM vista.envio WHERE conversa = %s"
            ") x WHERE ts <= %s ORDER BY ts DESC LIMIT 1",
            [conversa, conversa, antes_de],
        )
        if not linhas:
            return None
        sessao, quem, turno = linhas[0]
        return Contexto(sessao, quem, int(turno[1:]) if turno and turno[1:].isdecimal() else 0)

    def comeco_do_agente(self, agente_id: str) -> datetime | None:
        """Instante do começo já gravado do agente."""
        linhas = self.consultar(
            "SELECT inicio FROM vista.execucao WHERE execucao = %s AND inicio IS NOT NULL LIMIT 1", [agente_id]
        )
        return linhas[0][0] if linhas else None

    def envios_das_conversas(self, conversas: list[str]) -> list[Envio]:
        """Os envios do Claude Code já gravados dessas conversas."""
        if not conversas:
            return []
        linhas = self.consultar(
            "SELECT conversa, ts, origem, chave_da_fala FROM vista.envio "
            "WHERE instrumento = 'instrumento:claude-code-envio' AND conversa = ANY(%s)",
            [conversas],
        )
        return [Envio(*linha) for linha in linhas]

    def chaves_das_falas(self, sinais: list[Sinal]) -> dict[str, str]:
        """Chave da fala de cada envio já gravado, pela origem do envio."""
        origens = [s.origem for s in sinais if s.fala is not None]
        if not origens:
            return {}
        instrumento = next(s.instrumento for s in sinais if s.fala is not None)
        linhas = self.consultar(
            "SELECT origem, chave_da_fala FROM vista.envio WHERE instrumento = %s AND origem = ANY(%s)",
            [instrumento, origens],
        )
        return {origem: chave or "" for origem, chave in linhas}

    def ja_gravados(self, sinais: list[Sinal]) -> set[str]:
        """Identificadores dos sinais com linha original que a telemetria já tem."""
        ids = [s.sinal_id for s in sinais if s.originais]
        if not ids:
            return set()
        linhas = self.consultar(
            "SELECT DISTINCT sinal_id::text FROM vista.original WHERE sinal_id = ANY(%s::uuid[])", [ids]
        )
        return {linha[0] for linha in linhas}


@contextmanager
def abrir_banco(cfg: ConfigTelemetria) -> Iterator[Banco]:
    """Conexão de leitura com a telemetria."""
    if not cfg.db_password:
        raise Falha(3, "credencial de leitura da telemetria ausente")
    try:
        conexao = psycopg.connect(
            host=cfg.db_host, port=cfg.db_port, dbname=cfg.db_name, user=cfg.db_user,
            password=cfg.db_password, connect_timeout=5, options=_OPCOES, autocommit=True,
        )
    except psycopg.Error as exc:
        raise Falha(3, f"telemetria fora do ar ({type(exc).__name__})") from None
    with conexao:
        yield Banco(conexao)
