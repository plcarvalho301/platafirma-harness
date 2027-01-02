"""`dados consultar`: consulta SQL ad-hoc somente de leitura em vistas declaradas.

Opera sobre os bancos consultáveis da projeção `bancos.json` (sem `rastreador` nem `analise` cru),
pela role `analise_leitura`, com `default_transaction_read_only=on`, transação `READ ONLY`, prazos
locais e teto de linhas e bytes para proteger a fita. Uso orientado apenas pela exploração escavar.
"""

from __future__ import annotations

import csv
import io
import os
import re
import subprocess
import uuid
from collections.abc import Callable

from . import Falha, exigir
from .extrator import CORRECAO_ROLE, ROLE_LEITURA
from .receita import bancos_registrados

TETO_LINHAS_PADRAO = 200
TETO_LINHAS_MAX = 1000
TETO_BYTES_SAIDA = 512 * 1024
PRAZO_CONSULTA_S = 30
# Rastreador e analise cru ficam fora da consulta SQL ad-hoc; use tarefas, receitas ou busca ler-analise.
BANCOS_SEM_CONSULTA = frozenset({"rastreador", "analise"})
_TETO_TRECHO_SQL = 60

_RE_PREFIXO_PSQL = re.compile(r"^(?:psql:[^\s:]+:\d+:\s*)?(?:ERROR|ERRO):\s*", re.IGNORECASE)
_RE_PERMISSAO_NEGADA = re.compile(
    r'permission denied for (schema|table|relation|view|materialized view|sequence)\s+"?([^"\s,;]+)"?',
    re.IGNORECASE,
)
_TIPO_ALVO_PT: dict[str, str] = {
    "schema": "o esquema",
    "table": "a tabela",
    "relation": "a tabela",
    "view": "a vista",
    "materialized view": "a vista materializada",
    "sequence": "a sequência",
}


def _limpar_trecho(texto: str) -> str:
    limpo = " ".join(texto.strip().strip('"').split())
    return limpo if len(limpo) <= _TETO_TRECHO_SQL else limpo[: _TETO_TRECHO_SQL - 1] + "…"


_REGRAS_ERRO_SQL: tuple[tuple[re.Pattern[str], Callable[[re.Match[str]], str]], ...] = (
    (
        re.compile(r'column "([^"]+)" of relation "([^"]+)" does not exist', re.IGNORECASE),
        lambda m: f"a coluna '{_limpar_trecho(m[1])}' não existe em '{_limpar_trecho(m[2])}'",
    ),
    (
        re.compile(r"column ([^\s]+) does not exist", re.IGNORECASE),
        lambda m: f"a coluna '{_limpar_trecho(m[1])}' não existe na tabela consultada",
    ),
    (
        re.compile(r'relation "([^"]+)" does not exist', re.IGNORECASE),
        lambda m: f"a tabela '{_limpar_trecho(m[1])}' não existe neste banco",
    ),
    (
        re.compile(r'schema "([^"]+)" does not exist', re.IGNORECASE),
        lambda m: f"o esquema '{_limpar_trecho(m[1])}' não existe neste banco",
    ),
    (
        re.compile(r'invalid input syntax for type ([^:]+):\s*"([^"]*)"', re.IGNORECASE),
        lambda m: f"valor '{_limpar_trecho(m[2])}' inválido para o tipo {_limpar_trecho(m[1])}",
    ),
    (
        re.compile(r"operator does not exist:\s*(.+)", re.IGNORECASE),
        lambda m: f"tipos incompatíveis na comparação ({_limpar_trecho(m[1])}); converta os tipos explicitamente",
    ),
    (
        re.compile(r"COALESCE types (.+?) and (.+?) cannot be matched", re.IGNORECASE),
        lambda m: f"tipos incompatíveis em COALESCE ({_limpar_trecho(m[1])} e {_limpar_trecho(m[2])}); converta para o mesmo tipo",
    ),
    (
        re.compile(r"cannot cast type (.+?) to (.+)", re.IGNORECASE),
        lambda m: f"não é possível converter o tipo {_limpar_trecho(m[1])} para {_limpar_trecho(m[2])}",
    ),
    (
        re.compile(r"argument of ([^\s]+) must be type ([^,]+), not type (.+)", re.IGNORECASE),
        lambda m: f"expressão em {_limpar_trecho(m[1])} exige tipo {_limpar_trecho(m[2])}, mas recebeu {_limpar_trecho(m[3])}",
    ),
    (
        re.compile(r'syntax error at or near "([^"]*)"', re.IGNORECASE),
        lambda m: f"erro de sintaxe perto de '{_limpar_trecho(m[1])}'",
    ),
    (
        re.compile(r"syntax error at end of input", re.IGNORECASE),
        lambda _m: "erro de sintaxe no fim da consulta",
    ),
    (
        re.compile(r'unterminated quoted string at or near "([^"]*)"', re.IGNORECASE),
        lambda m: f"texto entre aspas sem fechamento perto de '{_limpar_trecho(m[1])}'",
    ),
    (
        re.compile(r"function ([^(]+\([^)]*\)) does not exist", re.IGNORECASE),
        lambda m: f"a função '{_limpar_trecho(m[1])}' não existe ou recebeu tipos incompatíveis",
    ),
    (
        re.compile(r'column "([^"]+)" must appear in the GROUP BY clause', re.IGNORECASE),
        lambda m: f"a coluna '{_limpar_trecho(m[1])}' precisa entrar no GROUP BY ou em função de agregação",
    ),
    (
        re.compile(r"aggregate functions are not allowed in (.+)", re.IGNORECASE),
        lambda m: f"função de agregação não é permitida em {_limpar_trecho(m[1])}",
    ),
    (
        re.compile(r'column reference "([^"]+)" is ambiguous', re.IGNORECASE),
        lambda m: f"a coluna '{_limpar_trecho(m[1])}' é ambígua; informe o apelido da tabela",
    ),
    (
        re.compile(r'missing FROM-clause entry for table "([^"]+)"', re.IGNORECASE),
        lambda m: f"falta declarar a tabela ou o apelido '{_limpar_trecho(m[1])}' na cláusula FROM",
    ),
    (
        re.compile(r"division by zero", re.IGNORECASE),
        lambda _m: "divisão por zero na expressão da consulta",
    ),
    (
        re.compile(r"more than one row returned by a subquery", re.IGNORECASE),
        lambda _m: "subconsulta devolveu mais de uma linha onde se espera valor único",
    ),
)


def _descrever_alvo_fora_da_superficie(err: str) -> str:
    """Extrai o esquema ou tabela recusada pelo PostgreSQL sem vazar linhas de dado."""
    for ln in err.splitlines():
        casou = _RE_PERMISSAO_NEGADA.search(ln)
        if casou is not None:
            tipo = _TIPO_ALVO_PT.get(casou[1].lower(), "o objeto")
            return f"{tipo} '{_limpar_trecho(casou[2])}'"
    return ""


def _descrever_erro_sql(err: str) -> str:
    """Traduz a linha de erro do PostgreSQL para linguagem da casa sem vazar saída crua do psql."""
    linha = next(
        (ln.strip() for ln in err.splitlines() if "error:" in ln.lower() or "erro:" in ln.lower()),
        "",
    )
    detalhe = _RE_PREFIXO_PSQL.sub("", linha).strip()
    for padrao, tradutor in _REGRAS_ERRO_SQL:
        casou = padrao.search(detalhe)
        if casou is not None:
            return tradutor(casou)
    return "o banco recusou a sintaxe, tabela, coluna ou expressão da consulta"


def _comando_consulta(banco: dict) -> list[str]:
    return [
        os.getenv("PF_ANALISE_DOCKER", "docker"),
        "exec",
        "-i",
        "-e",
        "PGOPTIONS=-c default_transaction_read_only=on",
        banco["conteiner"],
        "psql",
        "-X",
        "-q",
        "--csv",
        "-P",
        "pager=off",
        "-v",
        "ON_ERROR_STOP=1",
        "-U",
        ROLE_LEITURA,
        "-d",
        banco["base"],
        "-f",
        "-",
    ]


def _roteiro_consulta(sql: str, marca_ini: str, marca_fim: str, prazo_s: int) -> str:
    corpo = sql.strip().rstrip(";").strip()
    exigir(corpo, "sql-ausente")
    linhas = [
        "\\set ON_ERROR_STOP 1",
        "BEGIN TRANSACTION READ ONLY;",
        f"SET LOCAL statement_timeout = '{prazo_s}s';",
        "SET LOCAL lock_timeout = '2s';",
        "SET LOCAL idle_in_transaction_session_timeout = '10s';",
        "SET LOCAL TimeZone = 'UTC';",
        "SET LOCAL DateStyle = 'ISO, YMD';",
        "\\echo " + marca_ini,
        corpo + ";",
        "\\echo " + marca_fim,
        "ROLLBACK;",
        "",
    ]
    return "\n".join(linhas)


def _causa_consulta(slug: str, err: str, *, prazo_s: int = PRAZO_CONSULTA_S) -> Falha:
    e = err.lower()
    if (
        "no such container" in e
        or "is not running" in e
        or "cannot connect to the docker" in e
    ):
        return Falha(3, "banco-indisponivel:" + slug)
    if (
        'role "analise_leitura" does not exist' in e
        or "not permitted to log in" in e
    ):
        return Falha(3, "leitura-sem-role:" + slug, CORRECAO_ROLE.format(banco=slug))
    if "permission denied" in e:
        return Falha(
            2,
            "tabela-fora-da-superficie:" + slug,
            _descrever_alvo_fora_da_superficie(err),
        )
    if "read-only transaction" in e:
        return Falha(4, "consulta-recusada:" + slug)
    if "statement timeout" in e or "lock timeout" in e or "canceling statement" in e:
        return Falha(
            2,
            "consulta-estourou-prazo:" + slug,
            f"a consulta excedeu o teto de {prazo_s} segundos; estreite filtros, reduza junções ou acrescente LIMIT",
        )
    if "error:" in e or "erro:" in e:
        return Falha(2, "sql-invalido:" + slug, _descrever_erro_sql(err))
    return Falha(5, "consulta-incompleta:" + slug)


def _extrair_bloco(stdout: str, marca_ini: str, marca_fim: str, slug: str) -> str:
    linhas = stdout.splitlines()
    try:
        idx_ini = linhas.index(marca_ini)
        idx_fim = linhas.index(marca_fim, idx_ini + 1)
    except ValueError:
        raise Falha(5, "consulta-incompleta:" + slug) from None
    trecho = "\n".join(linhas[idx_ini + 1 : idx_fim])
    if len(trecho.encode("utf-8")) > TETO_BYTES_SAIDA:
        raise Falha(
            5,
            "consulta-excedeu-teto:" + slug,
            "adicione LIMIT na consulta ou selecione menos colunas",
        )
    return trecho


def consultar(
    slug: str,
    sql: str,
    *,
    limite: int = TETO_LINHAS_PADRAO,
    prazo_s: int = PRAZO_CONSULTA_S,
) -> tuple[int, dict]:
    exigir(bool(slug and slug.strip()), "banco-ausente")
    exigir(
        isinstance(limite, int) and 1 <= limite <= TETO_LINHAS_MAX,
        "limite-invalido",
        2,
        f"informe --limite entre 1 e {TETO_LINHAS_MAX}",
    )
    if slug in BANCOS_SEM_CONSULTA:
        raise Falha(2, "banco-fora-da-consulta:" + slug)
    registro = bancos_registrados()
    if slug not in registro:
        raise Falha(1, "banco-fora-do-registro:" + slug, "dados listar banco")

    token = uuid.uuid4().hex
    marca_ini = f"--analise-ini-{token}--"
    marca_fim = f"--analise-fim-{token}--"
    roteiro = _roteiro_consulta(sql, marca_ini, marca_fim, prazo_s)

    try:
        proc = subprocess.run(
            _comando_consulta(registro[slug]),
            input=roteiro,
            capture_output=True,
            text=True,
            timeout=prazo_s + 5,
            check=False,
        )
    except OSError:
        raise Falha(3, "docker-ausente") from None
    except subprocess.TimeoutExpired:
        raise Falha(
            2,
            "consulta-estourou-prazo:" + slug,
            f"a consulta excedeu o teto de {prazo_s} segundos; estreite filtros, reduza junções ou acrescente LIMIT",
        ) from None

    if proc.returncode != 0:
        raise _causa_consulta(slug, proc.stderr or proc.stdout, prazo_s=prazo_s)

    trecho = _extrair_bloco(proc.stdout, marca_ini, marca_fim, slug)
    if not trecho.strip():
        return 0, {
            "estado": "pronta",
            "banco": slug,
            "colunas": [],
            "linhas": [],
            "total_linhas": 0,
            "truncado": False,
        }

    linhas_csv = list(csv.reader(io.StringIO(trecho)))
    colunas = linhas_csv[0] if linhas_csv else []
    dados = linhas_csv[1:] if len(linhas_csv) > 1 else []
    truncado = len(dados) > limite
    recorte = dados[:limite]
    return 0, {
        "estado": "pronta",
        "banco": slug,
        "colunas": colunas,
        "linhas": recorte,
        "total_linhas": len(recorte),
        "truncado": truncado,
    }
