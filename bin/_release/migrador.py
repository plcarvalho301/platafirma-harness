#!/usr/bin/env python3
"""Núcleo do aplicador de migrações por pasta da release (story #4736)."""
from __future__ import annotations

import argparse
import contextlib
import csv
import fcntl
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_LIB_DIR = Path(__file__).resolve().parents[2] / "lib"
if str(_LIB_DIR) not in sys.path:
    sys.path.insert(0, str(_LIB_DIR))

from cliente_io.recusa import Recusa, escrever
from desfechante import Fatos, resolver
from dev.item import nome_do_item, nomes_da_bancada

VERSAO_FORMATO = 1
_TIMEOUT_DOCKER_S = 15
_TIMEOUT_PSQL_S = 600
_MAX_TOKENS_INSTRUCAO = 3
_MIN_TOKENS_START_TX = 2
_COLUNAS_REGISTRO = 4
_MAX_DETALHE = 600
_SUPERUSUARIO_PADRAO = "postgres"
_RE_LINHA_DE_ERRO = re.compile(r"\b(?:ERROR|FATAL|error):")

_RE_PREFIXO_SQL = re.compile(r"^([0-9]+)(?:[_-].*|\.sql)$")
_RE_DIRETIVA_FORA_TX = re.compile(r"^--\s*migrar:fora-de-transacao\s*$")
_RE_TAG_DOLAR = re.compile(r"\$([A-Za-z_\x80-\xff][A-Za-z0-9_\x80-\xff]*)?\$")
_RE_IDENT_SQL = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
_COMANDOS_TX_SIMPLES = frozenset({"BEGIN", "COMMIT", "END", "ROLLBACK", "ABORT"})

_DDL_SCHEMA_MIGRATIONS = """
CREATE TABLE IF NOT EXISTS public.schema_migrations (
    nome_arquivo text PRIMARY KEY,
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    aplicado_em timestamptz NOT NULL DEFAULT now(),
    executor text NOT NULL CHECK (btrim(executor) <> ''),
    origem text NOT NULL CHECK (origem IN ('aplicada', 'linha-de-base'))
);
""".strip()

_SQL_TABELA_EXISTE = "SELECT to_regclass('public.schema_migrations') IS NOT NULL;\n"

_SQL_LISTAR_REGISTRADAS = (
    "SELECT nome_arquivo || E'\\t' || sha256 || E'\\t' || origem || E'\\t' || executor "
    "FROM public.schema_migrations ORDER BY nome_arquivo;\n"
)

_SQL_INDICES_INVALIDOS = (
    "SELECT n.nspname || '.' || c.relname "
    "FROM pg_index i "
    "JOIN pg_class c ON c.oid = i.indexrelid "
    "JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE NOT i.indisvalid OR NOT i.indisready "
    "ORDER BY 1;\n"
)

_SQL_INSERT_MIGRACAO = (
    "INSERT INTO public.schema_migrations (nome_arquivo, sha256, executor, origem) "
    "VALUES (:'pf_mig_nome', :'pf_mig_sha', :'pf_mig_exec', :'pf_mig_orig');\n"
)

_SQL_COPY_MIGRACOES = (
    "COPY public.schema_migrations (nome_arquivo, sha256, executor, origem) "
    "FROM STDIN WITH (FORMAT csv);\n"
)

_SQL_CONTAR_TABELAS_USUARIO = (
    "SELECT count(*) FROM pg_class c "
    "JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') "
    "AND n.nspname NOT LIKE 'pg_toast%' "
    "AND n.nspname NOT LIKE 'pg_temp_%' "
    "AND c.relkind IN ('r', 'p', 'v', 'm', 'f') "
    "AND NOT EXISTS ("
    "SELECT 1 FROM pg_depend d "
    "WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid AND d.deptype = 'e'"
    ");\n"
)


@dataclass(frozen=True, slots=True)
class AlvoBanco:
    """Conexão de contêiner e base lida de bancos.json."""

    slug: str
    conteiner: str
    dono: str
    base: str


@dataclass(frozen=True, slots=True)
class ExecutorPsql:
    """Par executável Docker e alvo de banco para invocação de psql."""

    docker_bin: str
    alvo: AlvoBanco


@dataclass(frozen=True, slots=True)
class MapaBanco:
    """Declaração da pasta de migrações e lista legada em migracoes.json."""

    slug: str
    familia: str
    pasta: str
    arquivos_legados_duplicados: frozenset[str]


@dataclass(frozen=True, slots=True)
class ArquivoMigracao:
    """Arquivo .sql descoberto na pasta servida da release."""

    nome: str
    prefixo: int
    caminho: Path
    sha256: str
    conteudo_bytes: bytes
    fora_de_transacao: bool


@dataclass(frozen=True, slots=True)
class RegistroMigracao:
    """Linha gravada em public.schema_migrations."""

    nome: str
    sha256: str
    origem: str
    executor: str


@dataclass(frozen=True, slots=True)
class ContextoPasta:
    """Contexto resolvido da pasta de migrações para um banco e release."""

    alvo: AlvoBanco
    mapa: MapaBanco
    familia: str
    sha: str
    arquivos: tuple[ArquivoMigracao, ...]


@dataclass(frozen=True, slots=True)
class DetalheErro:
    """Payload estruturado de uma recusa do aplicador de migrações."""

    saida: int
    codigo: str
    recebido: str
    regra: str
    cura: str
    onde: str = "ops migrar"
    proximo: str = "ops migrar --help"
    fatos: Mapping[str, Any] = field(default_factory=dict)


class ErroMigracao(Exception):
    """Recusa estruturada do aplicador de migrações."""

    def __init__(self, detalhe: DetalheErro) -> None:
        super().__init__(detalhe.regra)
        self.detalhe = detalhe


def _caminho_migracoes_json(env: Mapping[str, str]) -> Path:
    override = (env.get("PF_MIGRACOES_JSON") or "").strip()
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[2] / "registro" / "migracoes.json"


def _caminho_bancos_json(env: Mapping[str, str]) -> Path:
    override = (env.get("PF_BANCOS_JSON") or "").strip()
    if override:
        return Path(override)
    proj_dir = (env.get("PF_PROJECOES_DIR") or "").strip()
    if proj_dir:
        return Path(proj_dir) / "current" / "bancos.json"
    raiz = (env.get("PF_RELEASE_RAIZ") or "/opt/platafirma").strip()
    return Path(raiz) / "projecoes" / "current" / "bancos.json"


def _carregar_mapa_migracoes(env: Mapping[str, str]) -> dict[str, MapaBanco]:
    caminho = _caminho_migracoes_json(env)
    try:
        bruto = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ErroMigracao(
            DetalheErro(
                saida=3,
                codigo="migracao-mapa-ilegivel",
                recebido=str(caminho),
                regra=f"Mapa de migrações ausente ou ilegível em {caminho}: {exc}",
                cura="Verifique a integridade de registro/migracoes.json na release do harness.",
                fatos={"caminho": str(caminho)},
            )
        ) from exc

    if (
        not isinstance(bruto, dict)
        or bruto.get("versao_formato") != VERSAO_FORMATO
        or not isinstance(bruto.get("bancos"), dict)
    ):
        raise ErroMigracao(
            DetalheErro(
                saida=3,
                codigo="migracao-mapa-ilegivel",
                recebido=str(caminho),
                regra=f"Formato inválido em {caminho}: esperado versao_formato={VERSAO_FORMATO} e mapa bancos.",
                cura="Alinhe registro/migracoes.json ao formato declarado e promova a release.",
                fatos={"caminho": str(caminho)},
            )
        )

    mapa: dict[str, MapaBanco] = {}
    for slug, entrada in bruto["bancos"].items():
        if not isinstance(entrada, dict):
            raise ErroMigracao(
                DetalheErro(
                    saida=3,
                    codigo="migracao-mapa-ilegivel",
                    recebido=str(slug),
                    regra=f"Entrada de banco '{slug}' malformada em {caminho}.",
                    cura="Corrija o objeto JSON de bancos em registro/migracoes.json.",
                    fatos={"caminho": str(caminho), "banco": str(slug)},
                )
            )
        familia = str(entrada.get("familia") or "").strip()
        pasta = str(entrada.get("pasta") or "").strip()
        legados_raw = entrada.get("arquivos_legados_duplicados")
        if not familia or not pasta or not isinstance(legados_raw, list):
            raise ErroMigracao(
                DetalheErro(
                    saida=3,
                    codigo="migracao-mapa-ilegivel",
                    recebido=str(slug),
                    regra=f"Entrada de banco '{slug}' sem familia, pasta ou arquivos_legados_duplicados.",
                    cura="Complete os campos obrigatórios em registro/migracoes.json.",
                    fatos={"caminho": str(caminho), "banco": str(slug)},
                )
            )
        mapa[str(slug)] = MapaBanco(
            slug=str(slug),
            familia=familia,
            pasta=pasta,
            arquivos_legados_duplicados=frozenset(str(x) for x in legados_raw),
        )
    return mapa


def _caminho_bancos_reservados_json(env: Mapping[str, str], caminho_comum: Path) -> Path:
    override = (env.get("PF_BANCOS_RESERVADOS_JSON") or "").strip()
    if override:
        return Path(override)
    return caminho_comum.with_name("bancos-reservados.json")


def _ler_arquivo_bancos(caminho: Path) -> dict[str, AlvoBanco]:
    try:
        bruto = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ErroMigracao(
            DetalheErro(
                saida=3,
                codigo="dependencia-sem-resposta",
                recebido=str(caminho),
                regra=f"Projeção de bancos ausente ou ilegível em {caminho}: {exc}",
                cura="Verifique projecoes/current/bancos.json ou PF_BANCOS_JSON.",
                proximo="ops migrar bancos",
                fatos={"dependencia": str(caminho)},
            )
        ) from exc

    if not isinstance(bruto, dict):
        raise ErroMigracao(
            DetalheErro(
                saida=3,
                codigo="dependencia-sem-resposta",
                recebido=str(caminho),
                regra=f"Raiz de {caminho} não é um objeto JSON.",
                cura="Recompile a projeção de bancos antes de repetir.",
                proximo="ops migrar bancos",
                fatos={"dependencia": str(caminho)},
            )
        )

    proc = bruto.get("procedencia")
    versao = proc.get("versao_formato") if isinstance(proc, dict) else bruto.get("versao_formato")
    if versao is not None and versao != VERSAO_FORMATO:
        raise ErroMigracao(
            DetalheErro(
                saida=5,
                codigo="indeterminavel",
                recebido=str(versao),
                regra=f"versao_formato={versao} desconhecida em {caminho}.",
                cura="Alinhe a versão da projeção de bancos à release do harness.",
                proximo="ops migrar bancos",
                fatos={"versao_formato": str(versao)},
            )
        )

    bloco = bruto.get("bancos") if isinstance(bruto.get("bancos"), dict) else bruto
    bancos: dict[str, AlvoBanco] = {}
    for slug, entrada in bloco.items():
        if slug in ("versao_formato", "procedencia") or not isinstance(entrada, dict):
            continue
        ctr = str(entrada.get("conteiner") or "").strip()
        dono = str(entrada.get("dono") or "").strip()
        base = str(entrada.get("base") or "").strip()
        if ctr and dono and base:
            bancos[str(slug)] = AlvoBanco(slug=str(slug), conteiner=ctr, dono=dono, base=base)
    return bancos


def _carregar_bancos_json(env: Mapping[str, str]) -> dict[str, AlvoBanco]:
    caminho = _caminho_bancos_json(env)
    bancos = _ler_arquivo_bancos(caminho)
    reservados = _caminho_bancos_reservados_json(env, caminho)
    if reservados.is_file():
        bancos.update(_ler_arquivo_bancos(reservados))
    return bancos


def _resolver_banco(banco: str, env: Mapping[str, str]) -> tuple[AlvoBanco, MapaBanco]:
    mapa = _carregar_mapa_migracoes(env)
    bancos = _carregar_bancos_json(env)
    if banco not in bancos or banco not in mapa:
        raise ErroMigracao(
            DetalheErro(
                saida=4,
                codigo="migracao-pasta-nao-declarada",
                recebido=banco,
                regra=f"Banco '{banco}' não está declarado na projeção de bancos e no mapa de migrações.",
                cura="Informe um banco declarado com pasta de migrações (casa, rastreador, eventos ou rag).",
                proximo="ops migrar bancos",
                fatos={"banco": banco},
            )
        )
    return bancos[banco], mapa[banco]


def _segmento_valido(valor: str) -> bool:
    return bool(valor) and "/" not in valor and "\\" not in valor and ".." not in valor and valor not in (".", "..")


def _validar_segmento_simples(valor: str, nome: str) -> None:
    if not _segmento_valido(valor):
        raise ErroMigracao(
            DetalheErro(
                saida=1,
                codigo="arquivo-inexistente",
                recebido=valor,
                regra=f"Segmento inválido em {nome}: '{valor}'.",
                cura="Informe família e revisão válidas dentro da árvore de releases.",
                proximo="ops listar arvore-da-release release",
                fatos={"caminho": valor},
            )
        )


def _resolver_pasta_release(
    env: Mapping[str, str],
    familia: str,
    sha: str,
    pasta_rel: str,
) -> tuple[Path, Path]:
    _validar_segmento_simples(familia, "familia")
    _validar_segmento_simples(sha, "sha")
    if not pasta_rel or pasta_rel.startswith("/") or ".." in Path(pasta_rel).parts:
        raise ErroMigracao(
            DetalheErro(
                saida=1,
                codigo="arquivo-inexistente",
                recebido=pasta_rel,
                regra=f"Pasta relativa inválida: '{pasta_rel}'.",
                cura="Declare um caminho relativo dentro da árvore da release em registro/migracoes.json.",
                proximo="ops listar arvore-da-release release",
                fatos={"caminho": pasta_rel},
            )
        )

    raiz_releases = Path((env.get("PF_RELEASE_RAIZ") or "/opt/platafirma").strip())
    arvore = raiz_releases / familia / sha
    if not arvore.is_dir():
        raise ErroMigracao(
            DetalheErro(
                saida=1,
                codigo="arquivo-inexistente",
                recebido=str(arvore),
                regra=f"Árvore da release ausente em {arvore}.",
                cura="Confira a família e a revisão servidas em ops listar arvore-da-release release.",
                proximo="ops listar arvore-da-release release",
                fatos={"caminho": str(arvore)},
            )
        )

    arvore_real = Path(os.path.realpath(arvore))
    pasta_bruta = arvore / pasta_rel
    pasta_real = Path(os.path.realpath(pasta_bruta))
    try:
        pasta_real.relative_to(arvore_real)
    except ValueError as exc:
        raise ErroMigracao(
            DetalheErro(
                saida=1,
                codigo="arquivo-inexistente",
                recebido=pasta_rel,
                regra=f"Pasta de migrações '{pasta_rel}' escapa da raiz servida {arvore_real}.",
                cura="Mantenha a pasta de migrações dentro da árvore da release sem symlink externo.",
                proximo="ops listar arvore-da-release release",
                fatos={"caminho": pasta_rel},
            )
        ) from exc

    if not pasta_real.is_dir():
        raise ErroMigracao(
            DetalheErro(
                saida=1,
                codigo="arquivo-inexistente",
                recebido=str(pasta_bruta),
                regra=f"Pasta de migrações inexistente em {pasta_bruta}.",
                cura="Verifique a pasta declarada para o banco na árvore da release.",
                proximo="ops listar arvore-da-release release",
                fatos={"caminho": pasta_rel},
            )
        )
    return arvore_real, pasta_real


def tem_diretiva_fora_de_transacao(texto: str) -> bool:
    """Reconhece `-- migrar:fora-de-transacao` apenas no bloco inicial de comentários."""
    conteudo = texto.removeprefix("\ufeff")
    for linha in conteudo.splitlines():
        limpa = linha.strip()
        if not limpa:
            continue
        if limpa.startswith("--"):
            if _RE_DIRETIVA_FORA_TX.match(limpa):
                return True
            continue
        break
    return False


def _pular_comentario_bloco(texto: str, pos: int) -> int:
    """Avança além de `/* ... */` respeitando comentários aninhados do PostgreSQL."""
    n = len(texto)
    prof = 1
    pos += 2
    while pos < n and prof > 0:
        if texto.startswith("/*", pos):
            prof += 1
            pos += 2
        elif texto.startswith("*/", pos):
            prof -= 1
            pos += 2
        else:
            pos += 1
    return pos


def _pular_string_simples(texto: str, pos: int, *, escape_barra: bool) -> int:
    """Avança além de literal `'...'` (incluindo `''` e `E'...'` com barra)."""
    n = len(texto)
    pos += 1
    while pos < n:
        ch = texto[pos]
        if escape_barra and ch == "\\" and pos + 1 < n:
            pos += 2
            continue
        if ch == "'":
            if pos + 1 < n and texto[pos + 1] == "'":
                pos += 2
                continue
            return pos + 1
        pos += 1
    return n


def _pular_identificador_aspas(texto: str, pos: int) -> int:
    """Avança além de identificador entre aspas duplas `\"...\"`."""
    n = len(texto)
    pos += 1
    while pos < n:
        if texto[pos] == '"':
            if pos + 1 < n and texto[pos + 1] == '"':
                pos += 2
                continue
            return pos + 1
        pos += 1
    return n


def _pular_dollar_quote(texto: str, pos: int, delimitador: str) -> int:
    """Avança além de bloco dollar-quoted `$tag$...$tag$`."""
    fim = texto.find(delimitador, pos + len(delimitador))
    return len(texto) if fim == -1 else fim + len(delimitador)


def _consumir_comentario_ou_espaco(sql: str, pos: int) -> int | None:
    ch = sql[pos]
    if ch.isspace():
        return pos + 1
    if sql.startswith("--", pos):
        quebra = sql.find("\n", pos + 2)
        return len(sql) if quebra == -1 else quebra + 1
    if sql.startswith("/*", pos):
        return _pular_comentario_bloco(sql, pos)
    return None


def _consumir_literal_ou_ident(sql: str, pos: int) -> tuple[int, str] | None:
    ch = sql[pos]
    if ch in ("E", "e") and pos + 1 < len(sql) and sql[pos + 1] == "'":
        return _pular_string_simples(sql, pos + 1, escape_barra=True), "<STR>"
    if ch == "'":
        return _pular_string_simples(sql, pos, escape_barra=False), "<STR>"
    if ch == '"':
        return _pular_identificador_aspas(sql, pos), "<IDENT>"
    if ch == "$":
        m_tag = _RE_TAG_DOLAR.match(sql, pos)
        if m_tag:
            return _pular_dollar_quote(sql, pos, m_tag.group(0)), "<DOLLAR>"
    m_id = _RE_IDENT_SQL.match(sql, pos)
    if m_id:
        return m_id.end(), m_id.group(0).upper()
    return None


def _tokenizar_instrucoes_nivel_superior(sql: str) -> list[list[str]]:
    """Extrai tokens iniciais de cada instrução SQL fora de comentários, strings e parênteses."""
    instrucoes: list[list[str]] = []
    atual: list[str] = []
    pos = 0
    n = len(sql)
    prof_par = 0

    while pos < n:
        pulado = _consumir_comentario_ou_espaco(sql, pos)
        if pulado is not None:
            pos = pulado
            continue

        lit = _consumir_literal_ou_ident(sql, pos)
        if lit is not None:
            pos, tok = lit
            if prof_par == 0 and len(atual) < _MAX_TOKENS_INSTRUCAO:
                atual.append(tok)
            continue

        ch = sql[pos]
        if ch == "(":
            prof_par += 1
        elif ch == ")":
            prof_par = max(0, prof_par - 1)
        elif ch == ";" and prof_par == 0 and atual:
            instrucoes.append(atual)
            atual = []
        pos += 1

    if atual:
        instrucoes.append(atual)
    return instrucoes


def detectar_comando_transacao_superior(sql: str) -> str | None:
    """Retorna o comando de transação encontrado no nível superior SQL, ou None."""
    for tokens in _tokenizar_instrucoes_nivel_superior(sql):
        primeiro = tokens[0]
        if primeiro in _COMANDOS_TX_SIMPLES:
            return primeiro
        if primeiro == "START" and len(tokens) >= _MIN_TOKENS_START_TX and tokens[1] == "TRANSACTION":
            return "START TRANSACTION"
    return None


def _carregar_arquivos_pasta(
    arvore_real: Path,
    pasta_real: Path,
    banco: str,
) -> tuple[ArquivoMigracao, ...]:
    encontrados: list[ArquivoMigracao] = []
    for entrada in sorted(pasta_real.iterdir(), key=lambda p: p.name):
        if not entrada.name.endswith(".sql"):
            continue
        alvo_real = Path(os.path.realpath(entrada))
        try:
            alvo_real.relative_to(arvore_real)
        except ValueError as exc:
            raise ErroMigracao(
                DetalheErro(
                    saida=1,
                    codigo="arquivo-inexistente",
                    recebido=entrada.name,
                    regra=f"Arquivo '{entrada.name}' escapa da árvore servida da release via symlink.",
                    cura="Remova symlinks externos na pasta de migrações da release.",
                    fatos={"banco": banco, "caminho": entrada.name},
                )
            ) from exc
        if not alvo_real.is_file():
            continue

        m_pref = _RE_PREFIXO_SQL.match(entrada.name)
        if not m_pref:
            raise ErroMigracao(
                DetalheErro(
                    saida=1,
                    codigo="migracao-prefixo-duplicado",
                    recebido=entrada.name,
                    regra=f"Arquivo '{entrada.name}' na pasta de '{banco}' não começa com prefixo numérico válido.",
                    cura="Renomeie o arquivo pendente usando prefixo numérico crescente (ex: 004_descricao.sql).",
                    fatos={"banco": banco, "arquivo": entrada.name, "motivo": "sem-prefixo-numerico"},
                )
            )
        dados = alvo_real.read_bytes()
        texto = dados.decode("utf-8", errors="replace")
        encontrados.append(
            ArquivoMigracao(
                nome=entrada.name,
                prefixo=int(m_pref.group(1)),
                caminho=alvo_real,
                sha256=hashlib.sha256(dados).hexdigest(),
                conteudo_bytes=dados,
                fora_de_transacao=tem_diretiva_fora_de_transacao(texto),
            )
        )
    encontrados.sort(key=lambda a: (a.prefixo, a.nome))
    return tuple(encontrados)


def _preparar_contexto(
    banco: str,
    *,
    familia: str,
    sha: str,
    env: Mapping[str, str],
) -> ContextoPasta:
    alvo, mapa = _resolver_banco(banco, env)
    fam_efetiva = familia or mapa.familia
    sha_efetivo = sha or "current"
    arvore_real, pasta_real = _resolver_pasta_release(env, fam_efetiva, sha_efetivo, mapa.pasta)
    arquivos = _carregar_arquivos_pasta(arvore_real, pasta_real, banco)
    return ContextoPasta(
        alvo=alvo,
        mapa=mapa,
        familia=fam_efetiva,
        sha=sha_efetivo,
        arquivos=arquivos,
    )


def _validar_prefixos(
    banco: str,
    arquivos: Sequence[ArquivoMigracao],
    legados: frozenset[str],
    registrados: Mapping[str, RegistroMigracao],
    *,
    permitir_todos_legados: bool,
) -> None:
    por_prefixo: dict[int, list[ArquivoMigracao]] = defaultdict(list)
    for arq in arquivos:
        por_prefixo[arq.prefixo].append(arq)

    for prefixo, grupo in sorted(por_prefixo.items()):
        if len(grupo) <= 1:
            continue
        for arq in grupo:
            if arq.nome in legados:
                if permitir_todos_legados or arq.nome in registrados:
                    continue
                if all(item.nome in legados for item in grupo):
                    continue
            raise ErroMigracao(
                DetalheErro(
                    saida=1,
                    codigo="migracao-prefixo-duplicado",
                    recebido=arq.nome,
                    regra=(
                        f"Arquivo '{arq.nome}' em '{banco}' repete o prefixo numérico {prefixo:03d} "
                        "fora da lista fechada de arquivos legados."
                    ),
                    cura="Atribua um prefixo numérico novo e exclusivo ao arquivo de migração antes de aplicar.",
                    fatos={
                        "banco": banco,
                        "arquivo": arq.nome,
                        "prefixo": str(prefixo),
                        "conflito": ", ".join(item.nome for item in grupo),
                    },
                )
            )


def _validar_resumos(
    banco: str,
    arquivos: Sequence[ArquivoMigracao],
    registrados: Mapping[str, RegistroMigracao],
) -> None:
    for arq in arquivos:
        reg = registrados.get(arq.nome)
        if reg is not None and reg.sha256 != arq.sha256:
            raise ErroMigracao(
                DetalheErro(
                    saida=1,
                    codigo="migracao-resumo-divergente",
                    recebido=arq.nome,
                    regra=(
                        f"Arquivo '{arq.nome}' em '{banco}' foi alterado após registrado "
                        f"(esperado {reg.sha256[:12]}..., encontrado {arq.sha256[:12]}...)."
                    ),
                    cura="Restaure o conteúdo original do arquivo aplicado e crie uma nova migração para a alteração.",
                    fatos={
                        "banco": banco,
                        "arquivo": arq.nome,
                        "sha256_registrado": reg.sha256,
                        "sha256_atual": arq.sha256,
                    },
                )
            )


def _validar_transacoes_internas(
    banco: str,
    pendentes: Sequence[ArquivoMigracao],
) -> None:
    for arq in pendentes:
        if arq.fora_de_transacao:
            continue
        texto = arq.conteudo_bytes.decode("utf-8", errors="replace")
        comando = detectar_comando_transacao_superior(texto)
        if comando is not None:
            raise ErroMigracao(
                DetalheErro(
                    saida=1,
                    codigo="migracao-transacao-interna",
                    recebido=arq.nome,
                    regra=(
                        f"Arquivo transacional '{arq.nome}' em '{banco}' contém comando "
                        f"'{comando}' no nível superior SQL."
                    ),
                    cura=(
                        "Remova o controle explícito de transação do arquivo ou declare "
                        "'-- migrar:fora-de-transacao' no cabeçalho quando necessário."
                    ),
                    fatos={"banco": banco, "arquivo": arq.nome, "comando": comando},
                )
            )


def _garantir_executor_psql(alvo: AlvoBanco) -> ExecutorPsql:
    docker_bin = shutil.which("docker")
    if not docker_bin:
        raise ErroMigracao(
            DetalheErro(
                saida=3,
                codigo="dependencia-sem-resposta",
                recebido="docker",
                regra="Executável 'docker' não encontrado no PATH desta conta.",
                cura="Verifique a instalação do Docker no host antes de repetir.",
                proximo="ops listar instancia",
                fatos={"dependencia": "docker"},
            )
        )
    proc = subprocess.run(
        [docker_bin, "inspect", "-f", "{{.State.Running}}", alvo.conteiner],
        capture_output=True,
        text=True,
        timeout=_TIMEOUT_DOCKER_S,
        check=False,
    )
    if proc.returncode != 0 or proc.stdout.strip() != "true":
        raise ErroMigracao(
            DetalheErro(
                saida=3,
                codigo="dependencia-sem-resposta",
                recebido=alvo.conteiner,
                regra=f"Contêiner '{alvo.conteiner}' do banco '{alvo.slug}' não está em execução.",
                cura="Suba a stack do banco e confirme que o contêiner está de pé.",
                proximo="ops listar instancia",
                fatos={"dependencia": alvo.conteiner, "banco": alvo.slug},
            )
        )
    return ExecutorPsql(docker_bin=docker_bin, alvo=alvo)


def _rodar_psql(
    executor: ExecutorPsql,
    sql_bytes: bytes,
    *,
    transacao_unica: bool,
    tuples_only: bool = False,
    vars_psql: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    alvo = executor.alvo
    cmd = [
        executor.docker_bin,
        "exec",
        "-i",
        alvo.conteiner,
        "psql",
        "-U",
        alvo.dono,
        "-d",
        alvo.base,
        "-X",
        "-v",
        "ON_ERROR_STOP=1",
        "-P",
        "pager=off",
    ]
    if transacao_unica:
        cmd.append("-1")
    if tuples_only:
        cmd.extend(["-t", "-A"])
    for chave, valor in (vars_psql or {}).items():
        cmd.extend(["-v", f"{chave}={valor}"])
    cmd.extend(["-f", "-"])
    return subprocess.run(
        cmd,
        input=sql_bytes,
        capture_output=True,
        timeout=_TIMEOUT_PSQL_S,
        check=False,
    )


def _mensagem_do_banco(stderr: bytes) -> str:
    """O que o banco disse, a partir da primeira linha de erro: antes dela só vêm avisos."""
    linhas = stderr.decode("utf-8", errors="replace").strip().splitlines()
    inicio = next((i for i, ln in enumerate(linhas) if _RE_LINHA_DE_ERRO.search(ln)), 0)
    return "\n".join(linhas[inicio:]).strip()


def _falhar_psql(
    banco: str,
    arquivo: str,
    proc: subprocess.CompletedProcess[bytes],
    *,
    prefixo_regra: str,
    cura: str,
) -> None:
    detalhe = _mensagem_do_banco(proc.stderr) or "psql retornou erro"
    raise ErroMigracao(
        DetalheErro(
            saida=1,
            codigo="migracao-falhou",
            recebido=arquivo,
            regra=f"{prefixo_regra}: {detalhe}",
            cura=cura,
            # A base de rascunho leva `@<base>` no nome, e a próxima chamada pede só o banco.
            fatos={"banco": banco.partition("@")[0], "arquivo": arquivo, "detalhe": detalhe[:_MAX_DETALHE]},
        )
    )


def _rodar_psql_interno(
    executor: ExecutorPsql,
    sql_texto: str,
    *,
    transacao_unica: bool,
    tuples_only: bool,
    alvo_erro: str,
) -> str:
    proc = _rodar_psql(
        executor,
        sql_texto.encode("utf-8"),
        transacao_unica=transacao_unica,
        tuples_only=tuples_only,
    )
    if proc.returncode != 0:
        _falhar_psql(
            executor.alvo.slug,
            alvo_erro,
            proc,
            prefixo_regra=f"Falha ao operar {alvo_erro} em '{executor.alvo.slug}'",
            cura="Confira a saúde do banco e as permissões do papel dono.",
        )
    return proc.stdout.decode("utf-8", errors="replace")


def _tabela_migracoes_existe(executor: ExecutorPsql) -> bool:
    saida = _rodar_psql_interno(
        executor,
        _SQL_TABELA_EXISTE,
        transacao_unica=False,
        tuples_only=True,
        alvo_erro="public.schema_migrations",
    )
    return saida.strip() == "t"


_RE_IDENT_PG_SEGURO = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def _criar_base_declarada(executor: ExecutorPsql) -> None:
    alvo = executor.alvo
    if not _RE_IDENT_PG_SEGURO.match(alvo.base) or not _RE_IDENT_PG_SEGURO.match(alvo.dono):
        raise ErroMigracao(
            DetalheErro(
                saida=1,
                codigo="migracao-falhou",
                recebido=alvo.base,
                regra=f"Nome de base '{alvo.base}' ou dono '{alvo.dono}' inválido para criação automática.",
                cura="Revise base e dono-banco na ficha do substrato do banco, de onde sai o bancos.json.",
                fatos={"banco": alvo.slug, "base": alvo.base},
            )
        )
    exec_admin = ExecutorPsql(
        docker_bin=executor.docker_bin,
        alvo=AlvoBanco(slug=alvo.slug, conteiner=alvo.conteiner, dono=alvo.dono, base="postgres"),
    )
    sql_criar = f'CREATE DATABASE "{alvo.base}" OWNER "{alvo.dono}";\n'
    proc = _rodar_psql(exec_admin, sql_criar.encode("utf-8"), transacao_unica=False)
    if proc.returncode != 0:
        detalhe = proc.stderr.decode("utf-8", errors="replace").strip()
        if "already exists" not in detalhe:
            _falhar_psql(
                alvo.slug,
                alvo.base,
                proc,
                prefixo_regra=f"Falha ao criar database declarado '{alvo.base}' em '{alvo.conteiner}'",
                cura="Verifique se o papel dono tem permissão CREATEDB no contêiner.",
            )


def _garantir_tabela_migracoes(executor: ExecutorPsql) -> None:
    proc = _rodar_psql(
        executor,
        (_DDL_SCHEMA_MIGRATIONS + "\n").encode("utf-8"),
        transacao_unica=True,
        tuples_only=False,
    )
    if proc.returncode != 0:
        detalhe = proc.stderr.decode("utf-8", errors="replace")
        if f'database "{executor.alvo.base}" does not exist' in detalhe:
            _criar_base_declarada(executor)
            _rodar_psql_interno(
                executor,
                _DDL_SCHEMA_MIGRATIONS + "\n",
                transacao_unica=True,
                tuples_only=False,
                alvo_erro="public.schema_migrations",
            )
            return
        _falhar_psql(
            executor.alvo.slug,
            "public.schema_migrations",
            proc,
            prefixo_regra=f"Falha ao operar public.schema_migrations em '{executor.alvo.slug}'",
            cura="Confira a saúde do banco e as permissões do papel dono.",
        )


def _ler_registradas(executor: ExecutorPsql) -> dict[str, RegistroMigracao]:
    saida = _rodar_psql_interno(
        executor,
        _SQL_LISTAR_REGISTRADAS,
        transacao_unica=False,
        tuples_only=True,
        alvo_erro="public.schema_migrations",
    )
    registros: dict[str, RegistroMigracao] = {}
    for linha in saida.splitlines():
        if not linha.strip():
            continue
        partes = linha.split("\t")
        if len(partes) >= _COLUNAS_REGISTRO:
            registros[partes[0]] = RegistroMigracao(
                nome=partes[0],
                sha256=partes[1],
                origem=partes[2],
                executor=partes[3],
            )
    return registros


def _consultar_indices_invalidos(executor: ExecutorPsql) -> list[str]:
    saida = _rodar_psql_interno(
        executor,
        _SQL_INDICES_INVALIDOS,
        transacao_unica=False,
        tuples_only=True,
        alvo_erro="pg_index",
    )
    return [ln.strip() for ln in saida.splitlines() if ln.strip()]


@contextlib.contextmanager
def _trava_banco(env: Mapping[str, str], banco: str) -> Iterator[None]:
    instancia = Path((env.get("PLATAFIRMA_INSTANCIA") or "/srv/platafirma/casa").strip())
    pasta_locks = instancia / "var" / "locks"
    try:
        pasta_locks.mkdir(parents=True, exist_ok=True)
        caminho_lock = pasta_locks / f"migrar-{banco}.lock"
        fd = caminho_lock.open("a+", encoding="utf-8")
    except OSError as exc:
        raise ErroMigracao(
            DetalheErro(
                saida=3,
                codigo="dependencia-sem-resposta",
                recebido=str(pasta_locks),
                regra=f"Não foi possível abrir a trava de migração em {pasta_locks}: {exc}",
                cura="Verifique permissão de escrita em var/locks da instância.",
                fatos={"dependencia": str(pasta_locks), "banco": banco},
            )
        ) from exc
    try:
        fcntl.flock(fd.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fd.fileno(), fcntl.LOCK_UN)
        fd.close()


def _exigir_sujeito(env: Mapping[str, str], ato_rotulo: str) -> str:
    sujeito = (env.get("PF_SUJEITO") or "").strip()
    if not sujeito:
        raise ErroMigracao(
            DetalheErro(
                saida=3,
                codigo="dependencia-sem-resposta",
                recebido="PF_SUJEITO",
                regra=f"Variável PF_SUJEITO ausente: {ato_rotulo} exige identidade de sujeito.",
                cura="Execute dentro da sessão autenticada com PF_SUJEITO preenchido.",
                fatos={"dependencia": "PF_SUJEITO"},
            )
        )
    return sujeito


def _vars_insert_migracao(arq: ArquivoMigracao, sujeito: str, origem: str) -> dict[str, str]:
    return {
        "pf_mig_nome": arq.nome,
        "pf_mig_sha": arq.sha256,
        "pf_mig_exec": sujeito,
        "pf_mig_orig": origem,
    }


def _montar_payload_copy(
    arquivos: Sequence[ArquivoMigracao],
    sujeito: str,
    origem: str,
) -> bytes:
    buf = io.StringIO()
    buf.write(_SQL_COPY_MIGRACOES)
    escritor = csv.writer(buf, lineterminator="\n")
    for arq in arquivos:
        escritor.writerow([arq.nome, arq.sha256, sujeito, origem])
    buf.write("\\.\n")
    return buf.getvalue().encode("utf-8")


def _preparar_escrita_sob_trava(
    executor: ExecutorPsql,
    ctx: ContextoPasta,
    *,
    permitir_todos_legados: bool,
) -> dict[str, RegistroMigracao]:
    _garantir_tabela_migracoes(executor)
    registrados = _ler_registradas(executor)
    _validar_resumos(ctx.alvo.slug, ctx.arquivos, registrados)
    _validar_prefixos(
        ctx.alvo.slug,
        ctx.arquivos,
        ctx.mapa.arquivos_legados_duplicados,
        registrados,
        permitir_todos_legados=permitir_todos_legados,
    )
    return registrados


def _aplicar_transacional(
    executor: ExecutorPsql,
    arq: ArquivoMigracao,
    sujeito: str,
) -> None:
    corpo = arq.conteudo_bytes
    if not corpo.endswith(b"\n"):
        corpo += b"\n"
    payload = corpo + b";\n" + _SQL_INSERT_MIGRACAO.encode("utf-8")
    proc = _rodar_psql(
        executor,
        payload,
        transacao_unica=True,
        vars_psql=_vars_insert_migracao(arq, sujeito, "aplicada"),
    )
    if proc.returncode != 0:
        _falhar_psql(
            executor.alvo.slug,
            arq.nome,
            proc,
            prefixo_regra=(
                f"psql abortou ao aplicar '{arq.nome}' em '{executor.alvo.slug}' (transação revertida)"
            ),
            cura="Corrija o arquivo de migração na bancada, promova a release e reaplique.",
        )


def _aplicar_fora_de_transacao(
    executor: ExecutorPsql,
    arq: ArquivoMigracao,
    sujeito: str,
) -> None:
    corpo = arq.conteudo_bytes
    if not corpo.endswith(b"\n"):
        corpo += b"\n"
    proc = _rodar_psql(executor, corpo, transacao_unica=False)
    invalidos = _consultar_indices_invalidos(executor)
    if invalidos:
        lista_inv = ", ".join(invalidos)
        raise ErroMigracao(
            DetalheErro(
                saida=1,
                codigo="migracao-indice-invalido",
                recebido=arq.nome,
                regra=(
                    f"Migração fora de transação '{arq.nome}' em '{executor.alvo.slug}' deixou índice(s) "
                    f"inválido(s): {lista_inv}. Arquivo não registrado."
                ),
                cura="Remova os índices inválidos (DROP INDEX CONCURRENTLY), corrija o SQL e reaplique.",
                fatos={"banco": executor.alvo.slug, "arquivo": arq.nome, "indices": lista_inv},
            )
        )
    if proc.returncode != 0:
        _falhar_psql(
            executor.alvo.slug,
            arq.nome,
            proc,
            prefixo_regra=f"psql abortou ao aplicar '{arq.nome}' fora de transação em '{executor.alvo.slug}'",
            cura="Verifique o estado parcial do banco, corrija o SQL e reaplique.",
        )
    proc_reg = _rodar_psql(
        executor,
        _SQL_INSERT_MIGRACAO.encode("utf-8"),
        transacao_unica=True,
        vars_psql=_vars_insert_migracao(arq, sujeito, "aplicada"),
    )
    if proc_reg.returncode != 0:
        _falhar_psql(
            executor.alvo.slug,
            arq.nome,
            proc_reg,
            prefixo_regra=f"SQL de '{arq.nome}' rodou fora de transação, mas gravação em schema_migrations falhou",
            cura="Verifique public.schema_migrations antes de repetir.",
        )


_IDENT_ALTER = r'(?:"[^"]+"|[A-Za-z_][A-Za-z0-9_$]*)'
_RE_ALTER_TABLE = re.compile(
    rf"\bALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?({_IDENT_ALTER}(?:\.{_IDENT_ALTER})?)\s+(.*?)(?:;|\Z)",
    re.IGNORECASE | re.DOTALL,
)
_RE_DROP_COLUNA = re.compile(
    r"\bDROP\s+(?:COLUMN\s+)?(?:IF\s+EXISTS\s+)?"
    r"(?!(?:CONSTRAINT|DEFAULT|NOT|EXPRESSION|IDENTITY|COLUMN|IF)\b)"
    rf"({_IDENT_ALTER})",
    re.IGNORECASE,
)
_EXTENSOES_CONSUMIDOR = frozenset({".py", ".sh", ".sql", ".js", ".mjs", ".cjs", ".ts", ".go", ".rs", ".rb"})
_PASTAS_IGNORADAS_CONSUMIDOR = frozenset(
    {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache"}
)
_TETO_BYTES_CONSUMIDOR = 2 * 1024 * 1024
_TETO_ARQUIVOS_AVISO = 20


def _sem_comentarios_sql(sql: str) -> str:
    sem_bloco = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    return re.sub(r"--[^\n]*", " ", sem_bloco)


def _normalizar_ident_sql(bruto: str) -> str:
    bruto = bruto.strip()
    if len(bruto) >= 2 and bruto.startswith('"') and bruto.endswith('"'):
        return bruto[1:-1]
    return bruto.lower()


def colunas_tiradas(sql: str) -> list[tuple[str, str]]:
    """Lista (tabela, coluna) de cada `ALTER TABLE ... DROP [COLUMN]` do SQL, na ordem em que aparecem."""
    vistos: list[tuple[str, str]] = []
    for m_alt in _RE_ALTER_TABLE.finditer(_sem_comentarios_sql(sql)):
        tabela = ".".join(_normalizar_ident_sql(p) for p in re.findall(_IDENT_ALTER, m_alt.group(1)))
        for m_drop in _RE_DROP_COLUNA.finditer(m_alt.group(2)):
            par = (tabela, _normalizar_ident_sql(m_drop.group(1)))
            if par not in vistos:
                vistos.append(par)
    return vistos


def _arvores_no_ar(env: Mapping[str, str]) -> list[tuple[str, Path]]:
    raiz = Path((env.get("PF_RELEASE_RAIZ") or "/opt/platafirma").strip())
    try:
        filhos = sorted(raiz.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    arvores: list[tuple[str, Path]] = []
    for fam in filhos:
        atual = fam / "current"
        if atual.is_dir():
            arvores.append((fam.name, Path(os.path.realpath(atual))))
    return arvores


def consumidores_de_colunas_tiradas(
    pendentes: Sequence[ArquivoMigracao],
    ctx: ContextoPasta,
    env: Mapping[str, str],
) -> list[dict[str, Any]]:
    """Acha, nas releases no ar, o código que ainda cita coluna que uma migração pendente tira.

    Só avisa e nunca recusa (dt-2062): a migração de 014_tira_terminou subiu sem que ninguém
    visse o leitor-escritor no ar ainda filtrando a coluna (incidente 4968). A pasta de
    migrações do próprio banco fica fora, porque as migrações antigas citam a coluna sem lê-la.
    """
    alvos: list[tuple[str, str, str, re.Pattern[str]]] = []
    for arq in pendentes:
        texto = arq.conteudo_bytes.decode("utf-8", errors="replace")
        for tabela, coluna in colunas_tiradas(texto):
            padrao = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(coluna)}(?![A-Za-z0-9_])")
            alvos.append((arq.nome, tabela, coluna, padrao))
    if not alvos:
        return []

    achados: list[list[str]] = [[] for _ in alvos]
    partes_pasta = Path(ctx.mapa.pasta).parts
    for familia, arvore in _arvores_no_ar(env):
        for dirpath, dirnames, filenames in os.walk(arvore):
            dirnames[:] = sorted(d for d in dirnames if d not in _PASTAS_IGNORADAS_CONSUMIDOR)
            rel_dir = Path(dirpath).relative_to(arvore)
            if familia == ctx.familia and rel_dir.parts[: len(partes_pasta)] == partes_pasta:
                continue
            for nome in sorted(filenames):
                if Path(nome).suffix not in _EXTENSOES_CONSUMIDOR:
                    continue
                caminho = Path(dirpath) / nome
                try:
                    if caminho.stat().st_size > _TETO_BYTES_CONSUMIDOR:
                        continue
                    conteudo = caminho.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                for i, alvo in enumerate(alvos):
                    if alvo[3].search(conteudo):
                        achados[i].append(f"{familia}@{(rel_dir / nome).as_posix()}")

    return [
        {
            "migracao": migracao,
            "tabela": tabela,
            "coluna": coluna,
            "total_arquivos": len(achados[i]),
            "arquivos": achados[i][:_TETO_ARQUIVOS_AVISO],
        }
        for i, (migracao, tabela, coluna, _) in enumerate(alvos)
    ]


def executar_aplicar(
    banco: str,
    *,
    familia: str,
    sha: str,
    env: Mapping[str, str],
) -> dict[str, Any]:
    """Aplica os arquivos pendentes da pasta da release no banco declarado."""
    ctx = _preparar_contexto(banco, familia=familia, sha=sha, env=env)
    sujeito = _exigir_sujeito(env, "ops migrar aplicar")
    executor = _garantir_executor_psql(ctx.alvo)

    with _trava_banco(env, banco):
        registrados = _preparar_escrita_sob_trava(executor, ctx, permitir_todos_legados=False)
        pendentes = [arq for arq in ctx.arquivos if arq.nome not in registrados]
        _validar_transacoes_internas(banco, pendentes)

        aplicados: list[dict[str, str]] = []
        for arq in pendentes:
            if arq.fora_de_transacao:
                _aplicar_fora_de_transacao(executor, arq, sujeito)
                modo = "fora-de-transacao"
            else:
                _aplicar_transacional(executor, arq, sujeito)
                modo = "transacional"
            aplicados.append({"nome_arquivo": arq.nome, "sha256": arq.sha256, "modo": modo})

    avisos_consumidores = consumidores_de_colunas_tiradas(pendentes, ctx, env)

    return {
        "ato": "aplicar",
        "banco": banco,
        "familia": ctx.familia,
        "sha": ctx.sha,
        "pasta": ctx.mapa.pasta,
        "sujeito": sujeito,
        "aplicados": aplicados,
        "total_aplicados": len(aplicados),
        "ja_registrados": len(ctx.arquivos) - len(pendentes),
        "total_pasta": len(ctx.arquivos),
        "avisos_consumidores": avisos_consumidores,
    }


def executar_marcar_base(
    banco: str,
    corte: str,
    *,
    familia: str,
    sha: str,
    env: Mapping[str, str],
) -> dict[str, Any]:
    """Grava até o arquivo de corte em public.schema_migrations com origem linha-de-base."""
    ctx = _preparar_contexto(banco, familia=familia, sha=sha, env=env)
    sujeito = _exigir_sujeito(env, "ops migrar marcar-base")

    idx_corte = next((i for i, arq in enumerate(ctx.arquivos) if arq.nome == corte), None)
    if idx_corte is None:
        raise ErroMigracao(
            DetalheErro(
                saida=1,
                codigo="migracao-corte-inexistente",
                recebido=corte,
                regra=f"Arquivo de corte '{corte}' não encontrado na pasta '{ctx.mapa.pasta}' do banco '{banco}'.",
                cura="Consulte a lista de arquivos da pasta com ops migrar estado e informe o nome canônico exato.",
                proximo=f"ops migrar estado {banco}",
                fatos={"banco": banco, "corte": corte, "pasta": ctx.mapa.pasta},
            )
        )
    selecionados = ctx.arquivos[: idx_corte + 1]
    executor = _garantir_executor_psql(ctx.alvo)

    with _trava_banco(env, banco):
        registrados = _preparar_escrita_sob_trava(executor, ctx, permitir_todos_legados=True)
        novos = [arq for arq in selecionados if arq.nome not in registrados]
        if novos:
            payload = _montar_payload_copy(novos, sujeito, "linha-de-base")
            proc = _rodar_psql(executor, payload, transacao_unica=True)
            if proc.returncode != 0:
                _falhar_psql(
                    banco,
                    corte,
                    proc,
                    prefixo_regra=f"Falha ao gravar linha-de-base até '{corte}' em '{banco}'",
                    cura="Verifique o estado da tabela public.schema_migrations antes de repetir.",
                )

    return {
        "ato": "marcar-base",
        "banco": banco,
        "corte": corte,
        "familia": ctx.familia,
        "sha": ctx.sha,
        "pasta": ctx.mapa.pasta,
        "sujeito": sujeito,
        "gravados": [arq.nome for arq in novos],
        "total_gravados": len(novos),
        "ja_existentes": len(selecionados) - len(novos),
        "total_ate_corte": len(selecionados),
    }


def executar_estado(
    banco: str,
    *,
    familia: str,
    sha: str,
    env: Mapping[str, str],
) -> dict[str, Any]:
    """Lê o estado das migrações na pasta da release contra public.schema_migrations."""
    ctx = _preparar_contexto(banco, familia=familia, sha=sha, env=env)
    executor = _garantir_executor_psql(ctx.alvo)

    tabela_existe = _tabela_migracoes_existe(executor)
    registrados = _ler_registradas(executor) if tabela_existe else {}

    pendentes: list[str] = []
    divergentes: list[dict[str, str]] = []
    aplicadas = 0
    linha_de_base = 0
    for arq in ctx.arquivos:
        reg = registrados.get(arq.nome)
        if reg is None:
            pendentes.append(arq.nome)
        else:
            if reg.origem == "linha-de-base":
                linha_de_base += 1
            else:
                aplicadas += 1
            if reg.sha256 != arq.sha256:
                divergentes.append(
                    {
                        "nome_arquivo": arq.nome,
                        "sha256_registrado": reg.sha256,
                        "sha256_atual": arq.sha256,
                    }
                )

    return {
        "ato": "estado",
        "banco": banco,
        "familia": ctx.familia,
        "sha": ctx.sha,
        "pasta": ctx.mapa.pasta,
        "tabela_existe": tabela_existe,
        "total_pasta": len(ctx.arquivos),
        "total_registrados": len(registrados),
        "aplicadas": aplicadas,
        "linha_de_base": linha_de_base,
        "pendentes": pendentes,
        "total_pendentes": len(pendentes),
        "divergentes": divergentes,
    }


def _resolver_raiz_bancada(env: Mapping[str, str]) -> Path:
    bruto = (env.get("PLATAFIRMA_BANCADA") or "").strip()
    if not bruto:
        arq_cfg = Path(
            (env.get("PLATAFIRMA_ARQUIVO_BANCADA") or "").strip()
            or str(Path.home() / ".config" / "platafirma" / "bancada")
        )
        try:
            linhas = arq_cfg.read_text(encoding="utf-8").splitlines()
        except OSError:
            linhas = []
        bruto = linhas[0].strip() if linhas else ""
    if not bruto:
        raise ErroMigracao(
            DetalheErro(
                saida=3,
                codigo="dependencia-sem-resposta",
                recebido="PLATAFIRMA_BANCADA",
                regra="Raiz da bancada não declarada em PLATAFIRMA_BANCADA nem em ~/.config/platafirma/bancada.",
                cura="Declare PLATAFIRMA_BANCADA ou grave o caminho em ~/.config/platafirma/bancada.",
                fatos={"dependencia": "PLATAFIRMA_BANCADA"},
            )
        )
    return Path(bruto).expanduser()


def _candidatos_pasta_bancada(card_limpo: str) -> list[str]:
    vistos: dict[str, None] = {}
    for nome in (card_limpo, *nomes_da_bancada(card_limpo)):
        if _segmento_valido(nome):
            vistos.setdefault(nome, None)
    return list(vistos)


def _candidatas_sufixo_bancada(wt_familia: Path, nomes: Sequence[str]) -> list[Path]:
    if not wt_familia.is_dir():
        return []
    vistos: set[Path] = set()
    achadas: list[Path] = []
    for nome in nomes:
        for pasta in sorted(wt_familia.glob(f"{nome}-*")):
            if pasta.is_dir() and pasta not in vistos:
                vistos.add(pasta)
                achadas.append(pasta)
    return achadas


def _localizar_arvore_bancada(wt_familia: Path, familia: str, card_limpo: str) -> Path:
    nomes = _candidatos_pasta_bancada(card_limpo)
    for nome in nomes:
        cand = wt_familia / nome
        if cand.is_dir():
            return cand

    resolvido = nome_do_item(card_limpo)
    if _segmento_valido(resolvido) and resolvido not in nomes:
        cand_resolvido = wt_familia / resolvido
        if cand_resolvido.is_dir():
            return cand_resolvido
        nomes.append(resolvido)

    sufixos = _candidatas_sufixo_bancada(wt_familia, nomes)
    if len(sufixos) == 1:
        return sufixos[0]
    if len(sufixos) > 1:
        lista = ", ".join(p.name for p in sufixos)
        raise ErroMigracao(
            DetalheErro(
                saida=2,
                codigo="uso-invalido",
                recebido=card_limpo,
                regra=f"Mais de uma bancada encontrada para '{card_limpo}' em {wt_familia}: {lista}.",
                cura="Informe o nome exato da pasta da bancada em --bancada.",
                proximo=f"dev listar bancada {familia}",
                fatos={"caminho": str(wt_familia), "bancada": card_limpo, "candidatas": lista},
            )
        )

    esperada = wt_familia / (nomes[-1] if nomes else card_limpo)
    raise ErroMigracao(
        DetalheErro(
            saida=1,
            codigo="arquivo-inexistente",
            recebido=str(esperada),
            regra=f"Bancada do card '{card_limpo}' não encontrada em {esperada}.",
            cura=f"Abra a bancada com dev abrir bancada {familia} {card_limpo} antes de ensaiar.",
            proximo=f"dev abrir bancada {familia} {card_limpo}",
            fatos={"caminho": str(esperada), "bancada": card_limpo},
        )
    )


def _resolver_pasta_bancada(
    env: Mapping[str, str],
    familia: str,
    card: str,
    pasta_rel: str,
) -> tuple[Path, Path]:
    card_limpo = card.strip().lstrip("#")
    _validar_segmento_simples(familia, "familia")
    _validar_segmento_simples(card_limpo, "bancada")
    if not pasta_rel or pasta_rel.startswith("/") or ".." in Path(pasta_rel).parts:
        raise ErroMigracao(
            DetalheErro(
                saida=1,
                codigo="arquivo-inexistente",
                recebido=pasta_rel,
                regra=f"Pasta relativa inválida: '{pasta_rel}'.",
                cura="Declare um caminho relativo válido em registro/migracoes.json.",
                fatos={"caminho": pasta_rel},
            )
        )
    wt_familia = _resolver_raiz_bancada(env) / "wt" / familia
    arvore = _localizar_arvore_bancada(wt_familia, familia, card_limpo)
    arvore_real = Path(os.path.realpath(arvore))
    pasta_bruta = arvore / pasta_rel
    pasta_real = Path(os.path.realpath(pasta_bruta))
    try:
        pasta_real.relative_to(arvore_real)
    except ValueError as exc:
        raise ErroMigracao(
            DetalheErro(
                saida=1,
                codigo="arquivo-inexistente",
                recebido=pasta_rel,
                regra=f"Pasta de migrações '{pasta_rel}' escapa da bancada {arvore_real}.",
                cura="Mantenha a pasta de migrações dentro da bancada sem symlink externo.",
                fatos={"caminho": pasta_rel},
            )
        ) from exc
    if not pasta_real.is_dir():
        raise ErroMigracao(
            DetalheErro(
                saida=1,
                codigo="arquivo-inexistente",
                recebido=str(pasta_bruta),
                regra=f"Pasta de migrações inexistente na bancada: {pasta_bruta}.",
                cura="Verifique a pasta declarada para o banco na bancada do card.",
                fatos={"caminho": pasta_rel},
            )
        )
    return arvore_real, pasta_real


def _rodar_pg_dump(exec_prod: ExecutorPsql, args_extra: Sequence[str], rotulo: str) -> bytes:
    alvo = exec_prod.alvo
    cmd = [
        exec_prod.docker_bin,
        "exec",
        alvo.conteiner,
        "pg_dump",
        "-U",
        alvo.dono,
        "-d",
        alvo.base,
        "--no-owner",
        "--no-privileges",
        *args_extra,
    ]
    proc = subprocess.run(cmd, capture_output=True, timeout=_TIMEOUT_PSQL_S, check=False)
    if proc.returncode != 0:
        _falhar_psql(
            alvo.slug,
            rotulo,
            proc,
            prefixo_regra=f"pg_dump ({rotulo}) falhou em '{alvo.slug}'",
            cura="Confira a saúde do banco e do contêiner antes de repetir o ensaio.",
        )
    return proc.stdout


def _executor_superusuario(exec_prod: ExecutorPsql, base: str) -> ExecutorPsql:
    """Fala com `base` pela conta que criou o banco do contêiner.

    A dona das tabelas pode nascer sem permissão de criar base, como a do rastreador.
    """
    alvo = exec_prod.alvo
    proc = subprocess.run(
        [exec_prod.docker_bin, "exec", alvo.conteiner, "printenv", "POSTGRES_USER"],
        capture_output=True,
        text=True,
        timeout=_TIMEOUT_DOCKER_S,
        check=False,
    )
    conta = proc.stdout.strip() or _SUPERUSUARIO_PADRAO
    return ExecutorPsql(
        docker_bin=exec_prod.docker_bin,
        alvo=AlvoBanco(slug=alvo.slug, conteiner=alvo.conteiner, dono=conta, base=base),
    )


def _preparar_base_rascunho(exec_prod: ExecutorPsql, nome_base: str) -> AlvoBanco:
    alvo = exec_prod.alvo
    alvo_rasc = AlvoBanco(slug=f"{alvo.slug}@{nome_base}", conteiner=alvo.conteiner, dono=alvo.dono, base=nome_base)
    sql_criar = f'CREATE DATABASE "{nome_base}" OWNER "{alvo.dono}";\n'
    exec_criador = _executor_superusuario(exec_prod, "postgres")
    proc_cr = _rodar_psql(exec_criador, sql_criar.encode("utf-8"), transacao_unica=False)
    if proc_cr.returncode != 0:
        _falhar_psql(
            alvo.slug,
            nome_base,
            proc_cr,
            prefixo_regra=f"Falha ao criar base de rascunho '{nome_base}' em '{alvo.conteiner}'",
            cura="Confira a saúde do banco e a conta que o criou no contêiner.",
        )
    try:
        _copiar_esquema(exec_prod, ExecutorPsql(docker_bin=exec_prod.docker_bin, alvo=alvo_rasc))
    except BaseException:
        _remover_base_rascunho(exec_prod, nome_base)
        raise
    return alvo_rasc


def _copiar_esquema(exec_prod: ExecutorPsql, exec_rasc: ExecutorPsql) -> None:
    """Leva à base de rascunho o esquema do banco e o registro do que já foi aplicado nele, sem os dados."""
    alvo = exec_prod.alvo
    nome_base = exec_rasc.alvo.base
    # A base nova entrega `public` ao dono dela por uma conta de sistema, e no banco de origem a posse é direta.
    posse = f'ALTER SCHEMA public OWNER TO "{alvo.dono}";\n'
    proc_posse = _rodar_psql(
        _executor_superusuario(exec_prod, nome_base), posse.encode("utf-8"), transacao_unica=False
    )
    if proc_posse.returncode != 0:
        _falhar_psql(
            alvo.slug,
            nome_base,
            proc_posse,
            prefixo_regra=f"Falha ao entregar o schema public de '{nome_base}' a '{alvo.dono}'",
            cura="Confira a conta que criou o banco no contêiner.",
        )
    schema_sql = _rodar_pg_dump(exec_prod, ("--schema-only",), "schema-only")
    proc_rest = _rodar_psql(exec_rasc, schema_sql, transacao_unica=False)
    if proc_rest.returncode != 0:
        _falhar_psql(
            alvo.slug,
            nome_base,
            proc_rest,
            prefixo_regra=f"Falha ao restaurar schema na base de rascunho '{nome_base}'",
            cura="Confira o schema atual do banco de origem antes de repetir o ensaio.",
        )
    if not _tabela_migracoes_existe(exec_prod):
        return
    mig_sql = _rodar_pg_dump(exec_prod, ("--data-only", "--table=public.schema_migrations"), "schema_migrations")
    if not mig_sql.strip():
        return
    proc_mig = _rodar_psql(exec_rasc, mig_sql, transacao_unica=True)
    if proc_mig.returncode != 0:
        _falhar_psql(
            alvo.slug,
            "public.schema_migrations",
            proc_mig,
            prefixo_regra=f"Falha ao copiar public.schema_migrations para '{nome_base}'",
            cura="Confira public.schema_migrations no banco de origem.",
        )


def _remover_base_rascunho(exec_prod: ExecutorPsql, nome_base: str) -> None:
    if not nome_base.startswith("rascunho_") or not _RE_IDENT_PG_SEGURO.match(nome_base):
        return
    sql_drop = f'DROP DATABASE IF EXISTS "{nome_base}" WITH (FORCE);\n'
    try:
        proc = _rodar_psql(
            _executor_superusuario(exec_prod, "postgres"), sql_drop.encode("utf-8"), transacao_unica=False
        )
        falha = _mensagem_do_banco(proc.stderr) if proc.returncode != 0 else ""
    except (OSError, subprocess.SubprocessError) as exc:
        falha = str(exc)
    if falha:
        sys.stderr.write(f"aviso: a base de rascunho '{nome_base}' ficou no banco: {falha}\n")


def _contar_tabelas_usuario(executor: ExecutorPsql) -> int:
    saida = _rodar_psql_interno(
        executor,
        _SQL_CONTAR_TABELAS_USUARIO,
        transacao_unica=False,
        tuples_only=True,
        alvo_erro="pg_class",
    )
    bruto = saida.strip()
    return int(bruto) if bruto.isdigit() else 0


def executar_ensaiar(
    banco: str,
    *,
    card: str,
    base_rascunho: str,
    manter: bool,
    env: Mapping[str, str],
) -> dict[str, Any]:
    """Ensaia migrações pendentes da bancada de um card numa base de rascunho."""
    alvo_prod, mapa = _resolver_banco(banco, env)
    arvore_real, pasta_real = _resolver_pasta_bancada(env, mapa.familia, card, mapa.pasta)
    bancada_resolvida = arvore_real.name
    arquivos = _carregar_arquivos_pasta(arvore_real, pasta_real, banco)
    sujeito = _exigir_sujeito(env, "ops migrar ensaiar")
    exec_prod = _garantir_executor_psql(alvo_prod)

    criou_base = False
    if base_rascunho:
        if not base_rascunho.startswith("rascunho_") or not _RE_IDENT_PG_SEGURO.match(base_rascunho):
            raise ErroMigracao(
                DetalheErro(
                    saida=2,
                    codigo="uso-invalido",
                    recebido=base_rascunho,
                    regra="A base de rascunho em --base precisa começar com 'rascunho_' e conter apenas [a-z0-9_].",
                    cura="Use uma base criada por ops migrar cortar ... --rascunho ou omita --base para criar uma temporária.",
                    fatos={"banco": banco, "base": base_rascunho},
                )
            )
        alvo_rasc = AlvoBanco(
            slug=f"{banco}@{base_rascunho}",
            conteiner=alvo_prod.conteiner,
            dono=alvo_prod.dono,
            base=base_rascunho,
        )
    else:
        ts = datetime.now(UTC).strftime("%Y%m%dt%H%M%S")
        card_safe = re.sub(r"[^a-z0-9_]", "_", bancada_resolvida.lower())[:20] or "card"
        nome_base = f"rascunho_{banco}_{card_safe}_{ts}"[:63]
        alvo_rasc = _preparar_base_rascunho(exec_prod, nome_base)
        criou_base = True

    exec_rasc = ExecutorPsql(docker_bin=exec_prod.docker_bin, alvo=alvo_rasc)
    ctx_rasc = ContextoPasta(
        alvo=alvo_rasc,
        mapa=mapa,
        familia=mapa.familia,
        sha=f"bancada:{bancada_resolvida}",
        arquivos=arquivos,
    )
    try:
        registrados = _preparar_escrita_sob_trava(exec_rasc, ctx_rasc, permitir_todos_legados=False)
        pendentes = [arq for arq in ctx_rasc.arquivos if arq.nome not in registrados]
        _validar_transacoes_internas(banco, pendentes)

        aplicados: list[dict[str, str]] = []
        for arq in pendentes:
            if arq.fora_de_transacao:
                _aplicar_fora_de_transacao(exec_rasc, arq, sujeito)
                modo = "fora-de-transacao"
            else:
                _aplicar_transacional(exec_rasc, arq, sujeito)
                modo = "transacional"
            aplicados.append({"nome_arquivo": arq.nome, "sha256": arq.sha256, "modo": modo})

        registrados_final = len(_ler_registradas(exec_rasc))
        tabelas_schema = _contar_tabelas_usuario(exec_rasc)
    finally:
        if criou_base and not manter:
            _remover_base_rascunho(exec_prod, alvo_rasc.base)

    return {
        "ato": "ensaiar",
        "banco": banco,
        "base_rascunho": alvo_rasc.base,
        "base_mantida": bool(manter or not criou_base),
        "familia": mapa.familia,
        "bancada": bancada_resolvida,
        "pasta": mapa.pasta,
        "sujeito": sujeito,
        "aplicados": aplicados,
        "total_aplicados": len(aplicados),
        "ja_registrados": len(ctx_rasc.arquivos) - len(pendentes),
        "total_pasta": len(ctx_rasc.arquivos),
        "total_registrados_final": registrados_final,
        "tabelas_schema": tabelas_schema,
    }


def _imprimir_resultado_texto(resultado: Mapping[str, Any], verbo: str) -> None:
    ato = resultado["ato"]
    banco = resultado["banco"]
    if ato == "aplicar":
        for item in resultado["aplicados"]:
            sys.stdout.write(f"  aplicado: {item['nome_arquivo']} ({item['modo']})\n")
        sys.stdout.write(
            f"{verbo}: {banco}: {resultado['total_aplicados']} arquivo(s) aplicado(s) "
            f"({resultado['ja_registrados']} já registrados, {resultado['total_pasta']} na pasta)\n"
        )
        for aviso in resultado.get("avisos_consumidores") or []:
            sys.stdout.write(
                f"  aviso: {aviso['migracao']} tira {aviso['tabela']}.{aviso['coluna']}, "
                f"e {aviso['total_arquivos']} arquivo(s) no ar ainda citam '{aviso['coluna']}'\n"
            )
            for caminho in aviso["arquivos"]:
                sys.stdout.write(f"    {caminho}\n")
            omitidos = aviso["total_arquivos"] - len(aviso["arquivos"])
            if omitidos > 0:
                sys.stdout.write(f"    (+{omitidos} arquivo(s) omitido(s))\n")
    elif ato == "ensaiar":
        for item in resultado["aplicados"]:
            sys.stdout.write(f"  ensaiado: {item['nome_arquivo']} ({item['modo']})\n")
        destino = resultado["base_rascunho"] + (" (mantida)" if resultado["base_mantida"] else " (removida)")
        sys.stdout.write(
            f"{verbo}: ensaio {banco} ({resultado['familia']}@bancada:{resultado['bancada']}:{resultado['pasta']}) "
            f"em {destino} · aplicados={resultado['total_aplicados']} · "
            f"ja_registrados={resultado['ja_registrados']} · pasta={resultado['total_pasta']} · "
            f"registrados_final={resultado['total_registrados_final']} · "
            f"tabelas={resultado['tabelas_schema']}\n"
        )
    elif ato == "marcar-base":
        sys.stdout.write(
            f"{verbo}: {banco}: {resultado['total_gravados']} arquivo(s) gravado(s) como linha-de-base "
            f"até {resultado['corte']} ({resultado['ja_existentes']} já existentes)\n"
        )
    elif ato == "estado":
        tabela = "presente" if resultado["tabela_existe"] else "ausente"
        sys.stdout.write(
            f"{verbo}: {banco} ({resultado['familia']}@{resultado['sha']}:{resultado['pasta']}) · "
            f"tabela={tabela} · pasta={resultado['total_pasta']} · "
            f"registrados={resultado['total_registrados']} "
            f"(linha-de-base={resultado['linha_de_base']}, aplicadas={resultado['aplicadas']}) · "
            f"pendentes={resultado['total_pendentes']} · divergentes={len(resultado['divergentes'])}\n"
        )
        for nome in resultado["pendentes"]:
            sys.stdout.write(f"  pendente: {nome}\n")
        for div in resultado["divergentes"]:
            sys.stdout.write(
                f"  divergente: {div['nome_arquivo']} "
                f"(registrado={div['sha256_registrado'][:12]} atual={div['sha256_atual'][:12]})\n"
            )


def anexar_desfecho_sucesso(
    dados: Mapping[str, Any],
    *,
    verbo: str = "ops",
    ato: str = "migrar",
) -> dict[str, Any]:
    """Acrescenta o bloco `desfecho` de sucesso resolvido pelo desfechante."""
    desf_ok = resolver(Fatos(verbo, ato, "nenhum", codigo="ok"))
    return {"desfecho": desf_ok.como_dict()["sessao"]["desfecho"], **dict(dados)}


def _emitir_erro(exc: ErroMigracao, env: Mapping[str, str]) -> int:
    det = exc.detalhe
    verbo = (env.get("VERBO_ATUAL") or "ops").strip() or "ops"
    ato = (env.get("ATO_ATUAL") or "migrar").strip() or "migrar"
    return escrever(
        Recusa(
            saida=det.saida,
            codigo=det.codigo,
            onde=det.onde,
            recebido=det.recebido,
            regra=det.regra,
            cura=det.cura,
            proximo=det.proximo,
            fatos=det.fatos,
        ),
        verbo=verbo,
        ato=ato,
    )


class _ParserMigrador(argparse.ArgumentParser):
    """Emite recusa estruturada no lugar de SystemExit sem desfecho."""

    def error(self, message: str) -> None:
        raise ErroMigracao(
            DetalheErro(
                saida=2,
                codigo="uso-invalido",
                recebido=message,
                regra=message,
                cura="Ajuste os argumentos conforme ops migrar --help.",
                onde="ops migrar",
                proximo="ops migrar --help",
            )
        )


def _construir_parser() -> argparse.ArgumentParser:
    parser = _ParserMigrador(prog="migrador")
    sub = parser.add_subparsers(dest="subcomando", required=True, parser_class=_ParserMigrador)

    for nome in ("aplicar", "estado"):
        p = sub.add_parser(nome)
        p.add_argument("banco")
        p.add_argument("--familia", default="")
        p.add_argument("--sha", default="")
        p.add_argument("--json", action="store_true")

    p_base = sub.add_parser("marcar-base")
    p_base.add_argument("banco")
    p_base.add_argument("corte")
    p_base.add_argument("--familia", default="")
    p_base.add_argument("--sha", default="")
    p_base.add_argument("--json", action="store_true")

    p_ens = sub.add_parser("ensaiar")
    p_ens.add_argument("banco")
    p_ens.add_argument("--bancada", required=True)
    p_ens.add_argument("--base", default="")
    p_ens.add_argument("--manter", action="store_true")
    p_ens.add_argument("--json", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada CLI do migrador de bancos."""
    env = os.environ
    parser = _construir_parser()
    verbo_nome = (env.get("PF_VERBO_NOME") or "ops migrar").strip()

    try:
        ns = parser.parse_args(list(argv) if argv is not None else None)
        familia = (getattr(ns, "familia", "") or env.get("PF_MIGRAR_FAMILIA") or "").strip()
        sha = (getattr(ns, "sha", "") or env.get("PF_MIGRAR_SHA") or "").strip()
        if ns.subcomando == "aplicar":
            resultado = executar_aplicar(ns.banco, familia=familia, sha=sha, env=env)
        elif ns.subcomando == "marcar-base":
            resultado = executar_marcar_base(ns.banco, ns.corte, familia=familia, sha=sha, env=env)
        elif ns.subcomando == "ensaiar":
            resultado = executar_ensaiar(
                ns.banco,
                card=ns.bancada,
                base_rascunho=ns.base,
                manter=bool(ns.manter),
                env=env,
            )
        else:
            resultado = executar_estado(ns.banco, familia=familia, sha=sha, env=env)
    except ErroMigracao as exc:
        return _emitir_erro(exc, env)

    if ns.json:
        verbo = (env.get("VERBO_ATUAL") or "ops").strip() or "ops"
        ato = (env.get("ATO_ATUAL") or "migrar").strip() or "migrar"
        envelope = anexar_desfecho_sucesso(resultado, verbo=verbo, ato=ato)
        sys.stdout.write(json.dumps(envelope, ensure_ascii=False) + "\n")
    else:
        _imprimir_resultado_texto(resultado, verbo_nome)
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
