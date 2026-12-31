"""leitura_da_telemetria — as contas do uso da porta, tiradas das vistas do banco da telemetria.

Quem grava é a carga da madrugada (`lib/telemetria_porta.py`), do arquivo do dia fechado. Aqui só se lê, pela conta
`leitura`, e quem abre a conexão é quem chama.

O QUE CONTA COMO GIRO. A chamada de verbo que a porta viu, com `sobre` na forma `verbo:<nome>`. A mesma vista traz a
chamada que só a conversa viu e a linha que fecha um lote, e as duas ficam fora. A abertura de sessão mora em outra
vista e entra na contagem como `monta_sessao`, porque a leitura direta do arquivo também a conta.

O TURNO. O número que vale é o que a porta gravou, e ele se lê da linha original. A coluna `turno` de `vista.chamada`
prefere o número da conversa, que é outro, e `turno_fonte` só diz de onde veio o da porta.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import date, datetime, time, timedelta
from typing import Any, Protocol

from oplog import FUSO
from telemetria_porta import endereco_da_fonte

DIMENSOES = ("dia", "hora", "tool", "ato", "classe", "origem", "cadeira")
DIMENSOES_DO_TURNO = ("dia", "superficie", "cadeira", "origem")
SUPERFICIE_SEM_RESPOSTA = "claude-ai"
AJUSTE_DA_SUPERFICIE = ("claude.ai: o giro da resposta final não cruza a porta, então cada turno dessa superfície "
                        "ganha 1 giro")

_BALDES = ("250", "500", "1000", "2500", "5000", "10000", "30000", "120000", "acima")
_BYTES = ("com_bytes", "servidos", "produzidos", "p50", "p90", "podados", "cortados")
_COLUNAS = (*DIMENSOES, "n", *_BALDES, "sem_duracao", *_BYTES)
_FAIXAS = (("1", 1), ("2-5", 5), ("6-20", 20), ("21-50", 50))
_FAIXA_ABERTA = "51+"

# O tempo da chamada que nenhuma fase explica, medido ao lado delas.
RESTO = "resto"

# As três medidas saem da mesma consulta. A dimensão que não foi pedida vai nula e não separa grupo.
_SQL_GIROS = """
    WITH giro AS (
        SELECT c.ts AT TIME ZONE 'America/Sao_Paulo' AS local, substr(c.sobre, 7) AS tool, c.ato, c.classe,
               CASE WHEN c.esfera = 'plataforma' THEN 'sonda' WHEN c.origem_sessao IS NOT NULL THEN 'agente'
                    ELSE 'cadeira' END AS origem,
               c.quem AS cadeira, c.dur_ms, c.bytes_produzidos, c.bytes_servidos
          FROM vista.chamada c
         WHERE c.instrumento = 'instrumento:porta-chamada' AND starts_with(c.sobre, 'verbo:')
           AND c.ts >= %s AND c.ts < %s
        UNION ALL
        SELECT a.ts AT TIME ZONE 'America/Sao_Paulo', 'monta_sessao', NULL, 'ok', 'cadeira', a.quem, NULL, NULL, NULL
          FROM vista.abertura a
         WHERE %s AND a.instrumento = 'instrumento:porta-abertura' AND a.ts >= %s AND a.ts < %s
    )
    SELECT CASE WHEN %s THEN local::date END,
           CASE WHEN %s THEN extract(hour FROM local)::int END,
           CASE WHEN %s THEN tool END,
           CASE WHEN %s THEN ato END,
           CASE WHEN %s THEN classe END,
           CASE WHEN %s THEN origem END,
           CASE WHEN %s THEN cadeira END,
           count(*),
           count(*) FILTER (WHERE dur_ms <= 250),
           count(*) FILTER (WHERE dur_ms > 250 AND dur_ms <= 500),
           count(*) FILTER (WHERE dur_ms > 500 AND dur_ms <= 1000),
           count(*) FILTER (WHERE dur_ms > 1000 AND dur_ms <= 2500),
           count(*) FILTER (WHERE dur_ms > 2500 AND dur_ms <= 5000),
           count(*) FILTER (WHERE dur_ms > 5000 AND dur_ms <= 10000),
           count(*) FILTER (WHERE dur_ms > 10000 AND dur_ms <= 30000),
           count(*) FILTER (WHERE dur_ms > 30000 AND dur_ms <= 120000),
           count(*) FILTER (WHERE dur_ms > 120000),
           count(*) FILTER (WHERE dur_ms IS NULL),
           count(bytes_servidos),
           COALESCE(sum(bytes_servidos), 0),
           COALESCE(sum(bytes_produzidos), 0),
           percentile_disc(0.5) WITHIN GROUP (ORDER BY bytes_servidos),
           percentile_disc(0.9) WITHIN GROUP (ORDER BY bytes_servidos),
           COALESCE(sum(bytes_produzidos - bytes_servidos), 0),
           count(*) FILTER (WHERE bytes_produzidos > bytes_servidos)
      FROM giro
     WHERE local::date = ANY(%s::date[])
     GROUP BY 1, 2, 3, 4, 5, 6, 7
     ORDER BY 1, 2, 3, 4, 5, 6, 7
"""

# O verbo nulo é a medida de todos juntos: percentil não se soma, e por isso sai da mesma consulta. O resto se
# calcula aqui porque a coluna `resto_ms` da vista chama função do esquema `registro`, fechado à conta de leitura.
_SQL_FASES = """
    WITH giro AS (
        SELECT substr(c.sobre, 7) AS tool, c.fases, c.dur_ms
          FROM vista.chamada c
         WHERE c.instrumento = 'instrumento:porta-chamada' AND starts_with(c.sobre, 'verbo:')
           AND c.ts >= %s AND c.ts < %s AND (c.ts AT TIME ZONE 'America/Sao_Paulo')::date = ANY(%s::date[])
           AND (%s::text IS NULL OR c.quem = %s) AND jsonb_typeof(c.fases) = 'object'
    ), tempo AS (
        SELECT g.tool, p.fase, p.ms
          FROM giro g CROSS JOIN LATERAL (
                SELECT f.fase, f.ms::int AS ms FROM jsonb_each_text(g.fases) AS f(fase, ms)
                 UNION ALL
                SELECT %s::text, (g.dur_ms - coalesce(sum(f.ms::int), 0))::int
                  FROM jsonb_each_text(g.fases) AS f(fase, ms)
                HAVING g.dur_ms IS NOT NULL
          ) p
    )
    SELECT tool, fase, count(*), percentile_disc(0.5) WITHIN GROUP (ORDER BY ms),
           percentile_disc(0.9) WITHIN GROUP (ORDER BY ms), max(ms)
      FROM tempo
     GROUP BY GROUPING SETS ((fase), (tool, fase))
"""

_SQL_CARGAS = """
    SELECT endereco, conta_fecha AND lidas > 0, perdidas, carregada_em
      FROM vista.fonte
     WHERE endereco = ANY(%s)
     ORDER BY carregada_em
"""

_SQL_TURNOS = """
    WITH giro AS (
        SELECT c.sessao, c.turno_fonte, (c.ts AT TIME ZONE 'America/Sao_Paulo')::date AS dia, c.quem AS cadeira,
               CASE WHEN c.esfera = 'plataforma' THEN 'sonda' WHEN c.origem_sessao IS NOT NULL THEN 'agente'
                    ELSE 'cadeira' END AS origem,
               COALESCE(substring(o.conteudo FROM '"turno_id":\\s*"([^"]+)"'), '-') AS turno
          FROM vista.chamada c
          JOIN vista.original o ON o.sinal_id = c.sinal_id AND o.ts = c.ts AND o.papel = 'linha'
         WHERE c.instrumento = 'instrumento:porta-chamada' AND starts_with(c.sobre, 'verbo:')
           AND c.sessao IS NOT NULL AND c.turno_fonte IS NOT NULL
           AND c.ts >= %s AND c.ts < %s AND o.ts >= %s AND o.ts < %s
    ), superficie AS (
        SELECT DISTINCT ON (a.sessao) a.sessao, a.superficie
          FROM vista.abertura a
         WHERE a.instrumento = 'instrumento:porta-abertura' AND a.sessao IS NOT NULL AND a.ts >= %s AND a.ts < %s
         ORDER BY a.sessao, a.ts
    ), turno AS (
        SELECT sessao, turno, turno_fonte, min(dia) AS dia, min(cadeira) AS cadeira, min(origem) AS origem,
               count(*) AS giros
          FROM giro
         WHERE dia = ANY(%s::date[])
         GROUP BY sessao, turno, turno_fonte
    )
    SELECT t.dia, COALESCE(s.superficie, 'nao_declarada'), t.cadeira, t.origem, t.turno_fonte, t.sessao::text,
           array_agg(t.giros)
      FROM turno t
      LEFT JOIN superficie s ON s.sessao = t.sessao
     GROUP BY 1, 2, 3, 4, 5, 6
"""

_SQL_GIROS_SEM_TURNO = """
    SELECT count(*)
      FROM vista.chamada c
     WHERE c.instrumento = 'instrumento:porta-chamada' AND starts_with(c.sobre, 'verbo:') AND c.turno_fonte IS NULL
       AND c.ts >= %s AND c.ts < %s AND (c.ts AT TIME ZONE 'America/Sao_Paulo')::date = ANY(%s::date[])
"""


_SQL_ORIGINAIS = """
    SELECT DISTINCT ON (posicao) posicao, conteudo
      FROM vista.original
     WHERE endereco = %s AND papel = 'linha' AND ts >= %s AND ts < %s
     ORDER BY posicao
"""


class Consulta(Protocol):
    """O que estas leituras usam da conexão com o banco da telemetria."""

    def consultar(self, sql: str, parametros: Iterable[Any] = ()) -> list[tuple[Any, ...]]: ...


def _comeco(dia: str) -> datetime:
    return datetime.combine(date.fromisoformat(dia), time.min, FUSO)


def _janela(dias: list[str]) -> tuple[datetime, datetime]:
    """Do começo do primeiro dia ao fim do último, no fuso da porta."""
    return _comeco(min(dias)), _comeco(max(dias)) + timedelta(days=1)


def cargas_dos_dias(banco: Consulta, dias: list[str]) -> dict[str, dict[str, Any]]:
    """A cobertura de cada dia que teve carga depois de fechado; o dia sem carga não aparece.

    A carga feita com o dia ainda aberto não vale: a conta dela fecha, mas falta o resto do dia. A interrompida fica com
    zero linhas lidas, que também fecha, e sai como falha.
    """
    if not dias:
        return {}
    por_endereco = {endereco_da_fonte(d): d for d in dias}
    cargas: dict[str, dict[str, Any]] = {}
    for endereco, fechou, perdidas, carregada_em in banco.consultar(_SQL_CARGAS, [list(por_endereco)]):
        dia = por_endereco[endereco]
        if carregada_em < _comeco(dia) + timedelta(days=1):
            continue
        if fechou:
            cargas[dia] = {"cobertura": "parcial" if perdidas else "completo", "motivo": None,
                           "carregada_em": carregada_em.astimezone(FUSO).isoformat(timespec="seconds")}
        else:
            cargas.setdefault(dia, {"cobertura": "ausente", "motivo": "extracao_falhou", "carregada_em": None})
    return cargas


def linhas_originais(banco: Consulta, dia: str, hora: str | None = None) -> list[tuple[int, str]]:
    """(número da linha, texto com as senhas mascaradas) do arquivo do dia, em ordem.

    `hora` é a faixa local `HH:MM-HH:MM`, com os dois minutos dentro.
    """
    inicio, fim = _janela([dia])
    if hora:
        de, ate = (datetime.combine(inicio.date(), time.fromisoformat(h), FUSO) for h in hora.split("-"))
        inicio, fim = de, ate + timedelta(minutes=1)
    return [(n, texto) for n, texto in banco.consultar(_SQL_ORIGINAIS, [endereco_da_fonte(dia), inicio, fim])]


def medir_giros(banco: Consulta, dias: list[str], por: list[str], medida: str = "contagem") -> list[dict[str, Any]]:
    """Uma série por combinação das dimensões de `por`, só com os dias pedidos: `contagem`, `latencia` ou `bytes`.

    A abertura de sessão entra só na contagem.
    """
    if not dias:
        return []
    inicio, fim = _janela(dias)
    parametros = [inicio, fim, medida == "contagem", inicio, fim, *(d in por for d in DIMENSOES), dias]
    series = []
    for linha in banco.consultar(_SQL_GIROS, parametros):
        valores = dict(zip(_COLUNAS, linha, strict=True))
        if valores["dia"] is not None:
            valores["dia"] = valores["dia"].isoformat()
        serie: dict[str, Any] = {"chave": {d: valores[d] for d in DIMENSOES if d in por}}
        if medida == "latencia":
            serie |= {"baldes": {b: valores[b] for b in _BALDES}, "sem_duracao": valores["sem_duracao"]}
        else:
            serie["n"] = valores["n"]
        if medida == "bytes":
            serie |= {campo: valores[campo] for campo in _BYTES}
        series.append(serie)
    return series


def medir_fases(banco: Consulta, dias: list[str], cadeira: str | None = None) -> list[dict[str, Any]]:
    """Quantas chamadas passaram por cada fase e quanto ela levou, por verbo e, com `tool` vazio, em todos.

    `RESTO` entra como fase. A chamada sem fase gravada não entra.
    """
    inicio, fim = _janela(dias)
    colunas = ("tool", "fase", "n", "p50_ms", "p90_ms", "pior_ms")
    linhas = banco.consultar(_SQL_FASES, [inicio, fim, dias, cadeira, cadeira, RESTO])
    return [dict(zip(colunas, linha, strict=True)) for linha in linhas]


def _faixa_da_contagem(n: int) -> str:
    return next((nome for nome, teto in _FAIXAS if n <= teto), _FAIXA_ABERTA)


def _em_faixas(contagens: Iterable[int]) -> dict[str, int]:
    quantos = Counter(map(_faixa_da_contagem, contagens))
    return {nome: quantos[nome] for nome in (*(nome for nome, _ in _FAIXAS), _FAIXA_ABERTA)}


def medir_turnos(banco: Consulta, dias: list[str], por: list[str]) -> dict[str, Any]:
    """Giros por turno e turnos por sessão, em faixas, por série. `turno_fonte` está na chave de toda série.

    O giro sem `turno_fonte` não entra em série e vem contado em `giros_sem_turno`.
    """
    inicio, fim = _janela(dias)
    dims = [d for d in DIMENSOES_DO_TURNO if d in por]
    # A mesma sessão volta em mais de uma linha quando `por` não separa o que a divide: os turnos dela se juntam aqui.
    turnos: dict[tuple[Any, ...], dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    giros: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    ajustadas = set()
    for linha in banco.consultar(_SQL_TURNOS, [inicio, fim, inicio, fim, inicio, fim, dias]):
        dia, superficie, cadeira, origem, turno_fonte, sessao, giros_por_turno = linha
        valores = {"dia": dia.isoformat(), "superficie": superficie, "cadeira": cadeira, "origem": origem}
        chave = (*(valores[d] for d in dims), turno_fonte)
        a_mais = 1 if superficie == SUPERFICIE_SEM_RESPOSTA else 0
        if a_mais:
            ajustadas.add(chave)
        turnos[chave][sessao].extend(giros_por_turno)
        giros[chave].extend(n + a_mais for n in giros_por_turno)
    series = [{"chave": dict(zip((*dims, "turno_fonte"), chave, strict=True)),
               "giros_por_turno": _em_faixas(giros[chave]),
               "turnos_por_sessao": _em_faixas(map(len, sessoes.values())),
               "sessoes": len(sessoes), "turnos": sum(map(len, sessoes.values())),
               "ajuste": AJUSTE_DA_SUPERFICIE if chave in ajustadas else None}
              for chave, sessoes in sorted(turnos.items(), key=lambda kv: tuple(str(v or "") for v in kv[0]))]
    sem_turno = banco.consultar(_SQL_GIROS_SEM_TURNO, [inicio, fim, dias])[0][0]
    return {"series": series, "giros_sem_turno": sem_turno}
