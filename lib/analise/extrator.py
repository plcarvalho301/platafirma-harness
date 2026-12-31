"""Extração: uma transação REPEATABLE READ só de leitura por banco, fechada antes de calcular.

A origem é qualquer Postgres de projecoes/current/bancos.json. Cada banco se lê pela role
analise_leitura (lib/analise/sql/leitura.sql), pelo socket local do contêiner, com
`docker exec … psql`: não depende de porta publicada nem de senha, e alcança também o banco
que só vive na rede do compose (rastreador, keycloak). O cruzamento entre bancos é do código
da receita, sobre as CSVs de entrada.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from psycopg import Connection

import csv
import os
import re
import subprocess
import sys
import uuid
from datetime import timedelta

csv.field_size_limit(sys.maxsize)

from . import Falha, agora, exigir, hash_arquivo, relativo
from .receita import (
    CURA_SUBSTRATO_SEM_FICHA,
    banco_da_consulta,
    bancos_por_substrato,
    bancos_registrados,
    validar_sql,
)

ROLE_LEITURA = "analise_leitura"
TETO_ENTRADA = 2 * 1024**3
CORRECAO_ROLE = "release migrar aplicar {banco} com lib/analise/sql/leitura.sql no stdin"


BANCO_DESTINO = "analise"
COFRE_DESTINO = "segredos/analise-db"
SENHA_DESTINO = "ANALISE_DESTINO_PASSWORD"


def configuracao(parte: str) -> dict:
    """O destino (catálogo, bases, resultados, tabelas t_ e projeções) mora só no banco analise (#4287).

    Endereço e base vêm da entrada `analise` de registro/bancos.json e a senha da role de
    publicação, de segredos/analise-db. Não há default: sem a entrada ou sem a senha o verbo
    sai 3, e nunca grava no banco do acervo.
    """
    from raizes import instancia

    exigir(parte == "destino", "origem-por-banco")
    banco = bancos_registrados().get(BANCO_DESTINO)
    exigir(isinstance(banco, dict), "destino-fora-do-registro:" + BANCO_DESTINO, 3)
    exigir(
        banco.get("base") and type(banco.get("porta")) is int,
        "destino-incompleto-no-registro:" + BANCO_DESTINO,
        3,
    )
    arq = instancia() / COFRE_DESTINO / SENHA_DESTINO
    senha = arq.read_text().strip() if arq.is_file() else ""
    exigir(senha, "credencial-ausente:" + COFRE_DESTINO + "/" + SENHA_DESTINO, 3)
    return dict(
        host=banco.get("host", "127.0.0.1"),
        port=banco["porta"],
        dbname=banco["base"],
        user="analise_publicacao",
        password=senha,
        connect_timeout=5,
    )


def conectar(parte: str) -> Connection | None:
    if parte == "origem":
        # A origem não é uma conexão: é o registro de bancos, lido na extração.
        return None
    try:
        import psycopg

        return psycopg.connect(**configuracao(parte))
    except Falha:
        raise
    except ImportError:
        raise Falha(3, "driver-ausente") from None
    except Exception:
        raise Falha(5, "banco-indisponivel") from None


def resolver_corte(receita: dict, valor: object) -> datetime:
    if valor:
        try:
            dt = datetime.fromisoformat(valor.replace("Z", "+00:00"))
            exigir(dt.tzinfo is not None, "corte-sem-fuso")
            return dt
        except ValueError:
            raise Falha(2, "corte-invalido") from None
    margens = [0]
    for c in receita["corte"].values():
        if c.get("por") == "snapshot":
            continue
        exigir(c["por"] == "instante", "corte-chave-exige-valor")
        m = re.fullmatch(r"(\d+)(s|min|h|d)", str(c["margem"]))
        exigir(m, "margem-invalida")
        margens.append(int(m[1]) * {"s": 1, "min": 60, "h": 3600, "d": 86400}[m[2]])
    return agora() - timedelta(seconds=max(margens))


def _duracao_segundos(valor: object, codigo: str) -> int:
    m = re.fullmatch(r"(\d+)(s|min|h|d)", str(valor))
    exigir(bool(m) and int(m[1]) >= 1, codigo)
    return int(m[1]) * {"s": 1, "min": 60, "h": 3600, "d": 86400}[m[2]]


def resolver_inicio(
    receita: dict,
    corte: datetime,
    params: dict | None = None,
    valor: object = None,
) -> datetime | None:
    """Resolve o limite inferior de extração (`:inicio`) a partir de valor, parâmetros ou janela."""
    if valor:
        if isinstance(valor, datetime):
            dt = valor
        else:
            try:
                dt = datetime.fromisoformat(str(valor).replace("Z", "+00:00"))
            except ValueError:
                raise Falha(2, "inicio-invalido") from None
        exigir(dt.tzinfo is not None, "inicio-sem-fuso")
        exigir(dt < corte, "inicio-invalido")
        return dt
    p = params or {}
    desde = p.get("desde")
    if desde is not None and desde != "":
        try:
            dt = datetime.fromisoformat(str(desde).replace("Z", "+00:00"))
        except ValueError:
            raise Falha(2, "inicio-invalido") from None
        exigir(dt.tzinfo is not None, "inicio-sem-fuso")
        exigir(dt < corte, "inicio-invalido")
        return dt
    dias = p.get("dias")
    if dias is not None:
        exigir(
            isinstance(dias, int) and not isinstance(dias, bool) and dias >= 1,
            "inicio-invalido",
        )
        return corte - timedelta(days=dias)
    janelas = [
        _duracao_segundos(c["janela"], "janela-invalida")
        for c in receita.get("corte", {}).values()
        if c.get("janela")
    ]
    if janelas:
        return corte - timedelta(seconds=max(janelas))
    return None


def _roteiro(
    consultas: list[tuple[dict, str]],
    corte: datetime,
    marca: str,
    inicio: datetime | None = None,
) -> str:
    linhas = [
        "\\set ON_ERROR_STOP 1",
        # Os valores são datetimes validados: isoformat não tem aspa nem barra invertida.
        "\\set corte '" + corte.isoformat() + "'",
    ]
    if inicio is not None:
        linhas.append("\\set inicio '" + inicio.isoformat() + "'")
    linhas += [
        "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;",
        "SET LOCAL statement_timeout = '120s';",
        "SET LOCAL lock_timeout = '2s';",
        "SET LOCAL idle_in_transaction_session_timeout = '30s';",
        "SET LOCAL TimeZone = 'UTC';",
        "SET LOCAL DateStyle = 'ISO, YMD';",
        "SET LOCAL extra_float_digits = 1;",
        "\\echo " + marca + " snapshot",
        "SELECT pg_current_snapshot();",
    ]
    for q, sql in consultas:
        corpo = sql.rstrip().rstrip(";")
        # Só os tokens conhecidos viram variáveis do psql, que o psql cita como literais.
        corpo = re.sub(r":corte\b", ":'corte'", corpo)
        if inicio is not None:
            corpo = re.sub(r":inicio\b", ":'inicio'", corpo)
        linhas += [
            "\\echo " + marca + " q " + q["nome"],
            "COPY (\n" + corpo + "\n) TO STDOUT WITH (FORMAT csv, HEADER true);",
        ]
    linhas += ["ROLLBACK;", "\\echo " + marca + " fim", ""]
    return "\n".join(linhas)


def _comando(banco: dict) -> list[str]:
    return [
        os.getenv("PF_ANALISE_DOCKER", "docker"),
        "exec",
        "-i",
        banco["conteiner"],
        "psql",
        "-X",
        "-q",
        "-A",
        "-t",
        "-v",
        "ON_ERROR_STOP=1",
        "-U",
        ROLE_LEITURA,
        "-d",
        banco["base"],
        "-f",
        "-",
    ]


def _causa(slug: str, rc: int, err: str) -> Falha:
    # Nunca devolve o diagnóstico do servidor: pode conter linha de dado.
    e = err.lower()
    if "no such container" in e or "is not running" in e or "cannot connect to the docker" in e:
        return Falha(3, "banco-indisponivel:" + slug)
    if 'role "analise_leitura" does not exist' in e or "not permitted to log in" in e:
        return Falha(3, "leitura-sem-role:" + slug, CORRECAO_ROLE.format(banco=slug))
    if "permission denied" in e or "read-only transaction" in e:
        return Falha(4, "extracao-recusada:" + slug)
    if "statement timeout" in e or "canceling statement" in e:
        return Falha(5, "extracao-estourou-prazo:" + slug)
    return Falha(5, "extracao-incompleta:" + slug)


def _extrair_banco(
    slug: str,
    banco: dict,
    consultas: list[tuple[dict, str]],
    entrada: Path,
    corte: datetime,
    prazo: float,
    inicio: datetime | None = None,
) -> tuple[str, dict]:
    marca = "--analise-" + uuid.uuid4().hex + "--"
    roteiro = _roteiro(consultas, corte, marca, inicio=inicio)
    abertos: dict[str, Path] = {}
    atual = None
    destino = None
    snapshot = None
    fim = False
    try:
        p = subprocess.Popen(
            _comando(banco),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError:
        raise Falha(3, "docker-ausente") from None
    try:
        import threading

        erro: list[bytes] = []
        t = threading.Thread(target=lambda: erro.append(p.stderr.read()), daemon=True)
        t.start()
        p.stdin.write(roteiro.encode())
        p.stdin.close()
        relogio = threading.Timer(prazo, p.kill)
        relogio.start()
        try:
            for linha in p.stdout:
                texto = linha.rstrip(b"\r\n").decode("utf-8", "replace")
                if texto.startswith(marca + " "):
                    if destino:
                        destino.close()
                        destino = None
                    resto = texto[len(marca) + 1 :]
                    if resto == "snapshot":
                        atual = "snapshot"
                    elif resto == "fim":
                        atual, fim = None, True
                    else:
                        nome = resto[2:]
                        arq = entrada / (nome + ".csv")
                        abertos[nome] = arq
                        destino = arq.open("wb")
                        atual = nome
                    continue
                if atual == "snapshot":
                    snapshot = snapshot or texto.strip()
                elif destino is not None:
                    destino.write(linha)
                    if destino.tell() > TETO_ENTRADA:
                        p.kill()
                        raise Falha(5, "teto-disco-extracao")
        finally:
            relogio.cancel()
        rc = p.wait()
        t.join(timeout=5)
    finally:
        if destino:
            destino.close()
        if p.poll() is None:
            p.kill()
            p.wait()
    if rc != 0 or not fim:
        if rc in (-9, 137) and not fim:
            raise Falha(5, "extracao-estourou-prazo:" + slug)
        raise _causa(slug, rc, b"".join(erro).decode("utf-8", "replace"))
    exigir(set(abertos) == {q["nome"] for q, _ in consultas}, "extracao-incompleta:" + slug, 5)
    return snapshot or "", abertos


def _linhas(arq: Path) -> int:
    with arq.open(newline="") as f:
        return max(sum(1 for _ in csv.reader(f)) - 1, 0)


def extrair(
    conn: object,
    receita: dict,
    pasta: Path,
    entrada: Path,
    corte: datetime,
    prazo: float = 300,
    bancos: dict | None = None,
    inicio: datetime | None = None,
) -> dict:
    """Extrai cada consulta em transação só de leitura agrupada por substrato.

    `conn` fica pela assinatura antiga e não se usa: cada origem resolve seu
    substrato na projeção compilada de bancos.
    """
    _ = conn
    bancos = bancos if bancos is not None else bancos_por_substrato()
    origens_por_nome = {b["origem"]: b for b in receita["origens"]}
    por_substrato: dict[str, list[tuple[dict, str, str]]] = {}
    for q in receita["consultas"]:
        sql = relativo(pasta, q["arquivo"]).read_text(encoding="utf-8")
        nome_origem = q.get("origem") or banco_da_consulta(q, sql, receita)
        validar_sql(sql, receita, nome_origem)
        bloco = origens_por_nome.get(nome_origem)
        exigir(bloco is not None, "origem-da-consulta-nao-declarada")
        substrato = q.get("substrato") or bloco["substrato"]
        exigir(
            substrato in bancos,
            "substrato-sem-ficha:" + substrato,
            2,
            CURA_SUBSTRATO_SEM_FICHA,
        )
        por_substrato.setdefault(substrato, []).append((q, sql, nome_origem))
    metadados = {}
    total = 0
    for substrato, consultas in por_substrato.items():
        snapshot, arquivos = _extrair_banco(
            substrato,
            bancos[substrato],
            [(q, sql) for q, sql, _ in consultas],
            entrada,
            corte,
            prazo,
            inicio=inicio,
        )
        for q, _, nome_origem in consultas:
            arquivo = arquivos[q["nome"]]
            arquivo.chmod(0o400)
            total += arquivo.stat().st_size
            exigir(total <= TETO_ENTRADA, "teto-disco-extracao", 5)
            origens_resolvidas = [
                {
                    "origem": b["origem"],
                    "conjunto_de_dados": b["conjunto_de_dados"],
                    "distribuicao": b["distribuicao"],
                    "substrato": b["substrato"],
                    "tabelas": b["tabelas"],
                }
                for b in receita["origens"]
                if b["origem"] == nome_origem
            ]
            meta = {
                "sha256": hash_arquivo(arquivo),
                "linhas": _linhas(arquivo),
                "bytes": arquivo.stat().st_size,
                "substrato": substrato,
                "origem": nome_origem,
                "snapshot": snapshot,
                "corte": str(corte),
                "instante": agora().isoformat(),
                "role": ROLE_LEITURA + "@" + substrato,
                "origens": origens_resolvidas,
                "garantia": receita["corte"],
            }
            if inicio is not None:
                meta["inicio"] = str(inicio)
            metadados[q["nome"]] = meta
    return metadados
