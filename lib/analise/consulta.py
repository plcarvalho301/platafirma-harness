"""`analise consultar`: consulta SQL ad-hoc somente de leitura nos bancos declarados (DT #1601).

Opera exclusivamente sobre bancos da projeção `bancos.json`, pela role `analise_leitura`,
com `default_transaction_read_only=on`, transação `READ ONLY`, prazos locais e teto de
linhas e bytes para proteger a fita.
"""

from __future__ import annotations

import csv
import io
import os
import subprocess
import uuid

from . import Falha, exigir
from .extrator import CORRECAO_ROLE, ROLE_LEITURA
from .receita import bancos_registrados

TETO_LINHAS_PADRAO = 200
TETO_LINHAS_MAX = 1000
TETO_BYTES_SAIDA = 512 * 1024
PRAZO_CONSULTA_S = 30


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


def _causa_consulta(slug: str, err: str) -> Falha:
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
    if "permission denied" in e or "read-only transaction" in e:
        return Falha(4, "consulta-recusada:" + slug)
    if "statement timeout" in e or "lock timeout" in e or "canceling statement" in e:
        return Falha(5, "consulta-estourou-prazo:" + slug)
    if "error:" in e:
        primeira = next(
            (ln.strip() for ln in err.splitlines() if "error:" in ln.lower()),
            "corrija o SQL e tente novamente",
        )
        return Falha(1, "sql-invalido:" + slug, primeira[:240])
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
    registro = bancos_registrados()
    if slug not in registro:
        raise Falha(1, "banco-fora-do-registro:" + slug, "acervo listar banco")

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
        raise Falha(5, "consulta-estourou-prazo:" + slug) from None

    if proc.returncode != 0:
        raise _causa_consulta(slug, proc.stderr or proc.stdout)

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
