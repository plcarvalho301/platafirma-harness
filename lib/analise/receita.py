"""Admissão do cabeçalho, do arquivo das origens e do SQL antes de abrir conexão."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path

from . import Falha, exigir, nome_seguro, relativo

TIPOS = {"texto", "inteiro", "real", "decimal", "booleano", "instante", "data", "uuid"}
METODOS = {"linear", "agrupamento-hierarquico"}
CASO_PADRAO = "instrucao-cumprida"
CURA_SUBSTRATO_SEM_FICHA = (
    "caso o banco exista e não esteja fichado, fiche-o e tente novamente"
)
_CAMINHO_ESQUEMA = (
    Path(__file__).resolve().parents[2]
    / "registro/esquemas/receita-de-analise.schema.json"
)


def _esquema_receita() -> dict:
    try:
        dados = json.loads(_CAMINHO_ESQUEMA.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Falha(3, "esquema-receita-ausente") from None
    if not isinstance(dados, dict) or not isinstance(dados.get("$defs"), dict):
        raise Falha(3, "esquema-receita-ausente")
    return dados


def _validar_json_schema(instancia: object, esquema: dict, prefixo: str = "") -> None:
    try:
        import jsonschema
    except ImportError:
        raise Falha(3, "biblioteca-jsonschema-ausente") from None
    validador = jsonschema.Draft202012Validator(esquema)
    erros = sorted(
        validador.iter_errors(instancia),
        key=lambda e: ([str(p) for p in e.absolute_path], str(e.validator or ""), e.message),
    )
    if erros:
        primeiro = erros[0]
        trilha = ".".join(str(p) for p in primeiro.absolute_path) or "raiz"
        onde = f"{prefixo}.{trilha}" if prefixo else trilha
        raise Falha(
            2,
            f"cabecalho-ausente-ou-invalido:{onde}",
            f"Corrija o campo {onde}: {primeiro.message}",
        )


def carregar_origens(caminho: Path) -> dict[str, dict]:
    """Lê e valida o arquivo único de origens contra #/$defs/arquivo_das_origens."""
    try:
        import yaml
    except ImportError:
        raise Falha(3, "biblioteca-yaml-ausente") from None
    if not caminho.is_file():
        raise Falha(
            3,
            "arquivo-das-origens-ausente",
            "Publique platafirma-conhecimento@analise/origens.yaml antes de preparar a receita.",
        )
    try:
        dados = yaml.safe_load(caminho.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        raise Falha(2, "cabecalho-ausente-ou-invalido:origens.yaml") from None
    esquema = _esquema_receita()
    _validar_json_schema(
        dados,
        {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$ref": "#/$defs/arquivo_das_origens",
            "$defs": esquema["$defs"],
        },
        prefixo="origens",
    )
    return dados["origens"]


def _tabelas_da_receita(receita: dict) -> list[dict]:
    return [
        {
            "origem": bloco["origem"],
            "substrato": bloco.get("substrato", ""),
            "tabela": t["tabela"],
            "colunas": t["colunas"],
        }
        for bloco in receita.get("origens", [])
        for t in bloco.get("tabelas", [])
    ]


def _resolver_origens_preparacao(
    r: dict,
    catalogo_origens: dict[str, dict],
    por_substrato: dict[str, dict],
) -> tuple[dict[str, dict], dict[str, str]]:
    declaradas: dict[str, dict] = {}
    substrato_por_origem: dict[str, str] = {}
    for bloco in r["origens"]:
        nome_origem = bloco["origem"]
        if nome_origem not in catalogo_origens:
            raise Falha(
                2,
                "origem-desconhecida:" + nome_origem,
                f"Acrescente a origem {nome_origem} em analise/origens.yaml ou corrija o nome citado na receita.",
            )
        spec = catalogo_origens[nome_origem]
        substrato = spec["substrato"]
        if substrato not in por_substrato:
            raise Falha(
                2,
                "substrato-sem-ficha:" + substrato,
                CURA_SUBSTRATO_SEM_FICHA,
            )
        bloco["conjunto_de_dados"] = spec["conjunto_de_dados"]
        bloco["distribuicao"] = spec["distribuicao"]
        bloco["substrato"] = substrato
        substrato_por_origem[nome_origem] = substrato
        for t in bloco["tabelas"]:
            entrada_tab = {
                "origem": nome_origem,
                "substrato": substrato,
                "tabela": t["tabela"],
                "colunas": t["colunas"],
            }
            oid = origem_id(entrada_tab)
            exigir(oid not in declaradas, "origem-duplicada")
            declaradas[oid] = entrada_tab
    return declaradas, substrato_por_origem


def _validar_corte_preparacao(r: dict, declaradas: dict[str, dict]) -> None:
    r["corte"] = normalizar_corte(r["corte"], declaradas)
    exigir(set(r["corte"]) == set(declaradas), "corte-por-origem-ausente")
    for oid, corte in r["corte"].items():
        t = declaradas[oid]
        if corte.get("por") == "snapshot":
            # Tabela sem coluna de tempo: vale o snapshot da transação, sem recorte.
            corte.setdefault("garantia", "snapshot")
            corte.setdefault("margem_estimada", False)
            exigir(corte["garantia"] == "snapshot", "corte-invalido")
            continue
        if "." not in corte.get("coluna", ""):
            corte["coluna"] = t["tabela"] + "." + corte.get("coluna", "")
        # A coluna do corte pode ser de outra tabela da mesma origem (o giro se corta
        # pelo ts do log a que se liga), nunca de outra origem.
        todas = {
            o["tabela"] + "." + c
            for o in declaradas.values()
            if o["origem"] == t["origem"]
            for c in o["colunas"]
        }
        exigir(corte["coluna"] in todas, "coluna-corte-nao-declarada")
        if "janela" in corte:
            m = re.fullmatch(r"(\d+)(s|min|h|d)", str(corte["janela"]))
            exigir(
                corte.get("por") == "instante" and bool(m) and int(m[1]) >= 1,
                "janela-invalida",
            )


def _validar_consultas_preparacao(
    pasta: Path,
    r: dict,
    substrato_por_origem: dict[str, str],
) -> None:
    nomes = set()
    for q in r["consultas"]:
        nome_seguro(q["nome"])
        exigir(q["nome"] not in nomes, "consulta-duplicada")
        nomes.add(q["nome"])
        arq_sql = relativo(pasta, q["arquivo"])
        exigir(arq_sql.is_file(), "consulta-ausente")
        sql = arq_sql.read_text(encoding="utf-8")
        q["origem"] = banco_da_consulta(q, sql, r)
        q["substrato"] = substrato_por_origem[q["origem"]]
        validar_sql(sql, r, q["origem"])


def _carregar_preparacao(
    pasta: Path,
    r: dict,
    origens_arquivo: Path | None,
) -> None:
    if origens_arquivo is None:
        local = pasta / "origens.yaml"
        origens_arquivo = local if local.is_file() else pasta.parent / "origens.yaml"
    declaradas, substrato_por_origem = _resolver_origens_preparacao(
        r, carregar_origens(origens_arquivo), bancos_por_substrato()
    )
    _validar_corte_preparacao(r, declaradas)
    _validar_consultas_preparacao(pasta, r, substrato_por_origem)
    if r["populacao"]["objeto"] == "turno":
        chave = r.get("chave_do_turno", {})
        exigir(
            chave.get("chave") == "ordem_id"
            or (chave.get("chave") and chave.get("equivalencia"))
            or (
                isinstance(chave.get("reconstruido"), dict)
                and chave["reconstruido"].get("metodo")
                and chave["reconstruido"].get("chave")
            ),
            "chave-do-turno-ausente",
        )
        if chave.get("equivalencia"):
            exigir(
                relativo(pasta, chave["equivalencia"]).is_file(),
                "equivalencia-ausente",
            )


def carregar(
    pasta: Path,
    ato: str | None = None,
    origens_arquivo: Path | None = None,
) -> dict:
    """Lê, valida contra o esquema e aplica padrões e conferências da receita."""
    try:
        import yaml
    except ImportError:
        raise Falha(3, "biblioteca-yaml-ausente") from None
    try:
        r = yaml.safe_load((pasta / "receita.yaml").read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        raise Falha(2, "cabecalho-ausente-ou-invalido") from None
    _validar_json_schema(r, _esquema_receita())
    if ato:
        exigir(
            r["tipo"] == {"preparar": "preparacao", "montar": "analise"}[ato],
            "tipo-trocado",
        )
    r.setdefault("caso", CASO_PADRAO)
    r.setdefault("le_fala_do_dono", False)
    r.setdefault("entrega", "todos")
    r.setdefault("guarda", {"dias": 7})
    if r["tipo"] == "preparacao":
        _carregar_preparacao(pasta, r, origens_arquivo)
    else:
        for t in r["base"]["tabelas"]:
            nome_seguro(t)
    saidas = r["saidas"]
    nomes = set()
    for t in saidas.get("tabelas", []):
        nome_seguro(t["nome"])
        exigir(t["nome"] not in nomes, "saida-duplicada")
        nomes.add(t["nome"])
        cols = t.get("colunas", [])
        exigir(
            cols and all(c.get("tipo") in TIPOS for c in cols), "tipo-coluna-invalido"
        )
        for c in cols:
            nome_seguro(c["nome"])
        exigir(len({c["nome"] for c in cols}) == len(cols), "coluna-duplicada")
        exigir(
            t.get("ordem") and set(t["ordem"]) <= {c["nome"] for c in cols},
            "ordem-total-ausente",
        )
    for p in saidas.get("projecoes", []):
        nome = p if isinstance(p, str) else p["nome"]
        nome_seguro(nome)
        exigir(nome not in nomes, "saida-duplicada")
        nomes.add(nome)
    exigir(bool(nomes), "saidas-ausentes")
    ser = r["serializacao"]
    exigir(ser["nulo"] != ser["nan"], "serializacao-invalida")
    exigir(relativo(pasta, r["codigo"]).is_file(), "codigo-ausente")
    return r


# SQL deliberadamente restrito a SELECT simples. A fronteira não tenta reconhecer
# linguagem arbitrária com expressões regulares: recusa subconsultas, funções,
# operadores de escape, literais de identificador e comandos compostos.
_TOKEN = re.compile(
    r"\s+|--[^\n]*|/\*[\s\S]*?\*/|'(?:''|[^'])*'|:(?:corte|inicio)\b|[a-zA-Z_][a-zA-Z_0-9]*|[0-9]+|[.,;()<>=*+-]"
)
_PALAVRAS = set(
    [
        "select",
        "from",
        "join",
        "inner",
        "left",
        "right",
        "full",
        "outer",
        "on",
        "using",
        "where",
        "and",
        "order",
        "by",
        "asc",
        "desc",
        "nulls",
        "first",
        "last",
        "is",
        "not",
        "null",
        "true",
        "false",
        "as",
        "distinct",
    ]
)


def bancos_registrados() -> dict:
    """Os Postgres da casa, da projeção de bancos (`projecoes/current/bancos.json`, política 0012)."""
    override = os.getenv("PF_ANALISE_BANCOS")
    if override:
        arq = Path(override)
    else:
        proj_dir = os.getenv("PF_PROJECOES_DIR") or str(
            Path(os.getenv("PF_RELEASE_RAIZ") or "/opt/platafirma") / "projecoes"
        )
        arq = Path(proj_dir) / "current" / "bancos.json"
    try:
        dados = json.loads(arq.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Falha(3, "registro-de-bancos-ausente") from None
    if isinstance(dados, dict) and isinstance(dados.get("procedencia"), dict):
        if dados["procedencia"].get("versao_formato") != 1:
            raise Falha(3, "versao-projecao-bancos-desconhecida")
    mapa = (
        dados.get("bancos")
        if isinstance(dados, dict) and isinstance(dados.get("bancos"), dict)
        else dados
    )
    if not isinstance(mapa, dict):
        raise Falha(3, "registro-de-bancos-ausente")
    return {k: v for k, v in mapa.items() if not k.startswith("_")}


def bancos_por_substrato() -> dict[str, dict]:
    """Os Postgres da casa indexados pelo slug da ficha de substrato em `bancos.json`."""
    por_substrato: dict[str, dict] = {}
    for slug, banco in bancos_registrados().items():
        if not isinstance(banco, dict):
            continue
        substrato = banco.get("substrato")
        if isinstance(substrato, str) and substrato:
            por_substrato[substrato] = {**banco, "banco_slug": slug}
    return por_substrato


def origem_id(t: dict) -> str:
    """Identificador único `<origem>/<schema>.<tabela>` de uma tabela de origem."""
    return t["origem"] + "/" + t["tabela"]


def normalizar_corte(corte: dict, declaradas: dict) -> dict:
    """Chave do corte: `<origem>/<schema>.<tabela>`, ou só `<schema>.<tabela>` quando única."""
    exigir(isinstance(corte, dict), "corte-invalido")
    saida = {}
    for chave, valor in corte.items():
        if chave in declaradas:
            oid = chave
        else:
            achadas = [o for o, t in declaradas.items() if t["tabela"] == chave]
            exigir(bool(achadas), "corte-de-origem-nao-declarada")
            exigir(len(achadas) == 1, "corte-ambiguo:" + chave)
            oid = achadas[0]
        exigir(oid not in saida, "corte-duplicado")
        exigir(isinstance(valor, dict), "corte-invalido")
        saida[oid] = valor
    return saida


def _tokens(sql: str) -> list[str]:
    tokens, fim = [], 0
    for m in _TOKEN.finditer(sql):
        exigir(m.start() == fim, "sql-fora-do-contrato", 4)
        fim = m.end()
        s = m.group()
        if not s.isspace() and not s.startswith(("--", "/*")):
            tokens.append(s.lower())
    exigir(fim == len(sql), "sql-fora-do-contrato", 4)
    if tokens and tokens[-1] == ";":
        tokens.pop()
    return tokens


def _tabelas_usadas(tokens: list[str]) -> set[str]:
    usadas = set()
    for i, t in enumerate(tokens):
        if t in {"from", "join"}:
            exigir(
                i + 3 < len(tokens) and tokens[i + 2] == ".", "origem-nao-declarada", 4
            )
            usadas.add(tokens[i + 1] + "." + tokens[i + 3])
    return usadas


def banco_da_consulta(q: dict, sql: str, receita: dict) -> str:
    """Resolve a origem de uma consulta SQL; o cruzamento entre origens fica no script."""
    usadas = _tabelas_usadas(_tokens(sql))
    exigir(bool(usadas), "origem-ausente")
    tabelas = _tabelas_da_receita(receita)
    if q.get("origem"):
        exigir(
            any(t["origem"] == q["origem"] for t in tabelas),
            "origem-da-consulta-nao-declarada",
        )
        return q["origem"]
    comuns: set[str] | None = None
    for tabela in usadas:
        tem = {t["origem"] for t in tabelas if t["tabela"] == tabela}
        exigir(bool(tem), "origem-nao-declarada", 4)
        comuns = tem if comuns is None else comuns & tem
    exigir(bool(comuns), "consulta-cruza-origens")
    exigir(len(comuns) == 1, "origem-da-consulta-ambigua")
    return next(iter(comuns))


def validar_sql(sql: str, receita: dict, origem: str | None = None) -> list[str]:
    """Confere sintaxe restrita, tabelas, colunas e recorte obrigatório de um SQL."""
    if origem is None:
        origem = banco_da_consulta({}, sql, receita)
    tabelas = [t for t in _tabelas_da_receita(receita) if t["origem"] == origem]
    cortes = {
        t["tabela"]: receita["corte"].get(
            origem_id(t), receita["corte"].get(t["tabela"], {})
        )
        for t in tabelas
    }
    return _validar_sql(sql, tabelas, cortes)


def _validar_sql(sql: str, origens: list[dict], cortes: dict) -> list[str]:
    tokens = _tokens(sql)
    exigir(
        bool(tokens)
        and tokens[0] == "select"
        and tokens.count("select") == 1
        and ";" not in tokens,
        "sql-somente-select",
        4,
    )
    declaradas = {t["tabela"]: set(t["colunas"]) for t in origens}
    usadas_aqui = _tabelas_usadas(tokens)
    recortadas = {
        tab: c
        for tab, c in cortes.items()
        if tab in usadas_aqui and c.get("por") != "snapshot"
    }
    com_janela = {tab: c for tab, c in recortadas.items() if c.get("janela")}
    if recortadas:
        exigir(":corte" in tokens, "consulta-sem-corte")
    if com_janela:
        exigir(":inicio" in tokens, "consulta-sem-inicio")
    aliases, usados = {}, set()
    for i, t in enumerate(tokens):
        if t in {"from", "join"}:
            exigir(
                i + 3 < len(tokens) and tokens[i + 2] == ".", "origem-nao-declarada", 4
            )
            tabela = tokens[i + 1] + "." + tokens[i + 3]
            exigir(tabela in declaradas, "origem-nao-declarada", 4)
            usados.add(tabela)
            j = i + 4
            if j < len(tokens) and tokens[j] == "as":
                j += 1
            alias = (
                tokens[j]
                if j < len(tokens)
                and re.fullmatch(r"[a-z_][a-z_0-9]*", tokens[j])
                and tokens[j] not in _PALAVRAS
                else tabela.split(".")[1]
            )
            aliases[alias] = tabela
    exigir(bool(usados), "origem-ausente")
    permitidas = _PALAVRAS | {":corte", ":inicio"} | set(aliases)
    for tabela, cols in declaradas.items():
        permitidas.update(tabela.split("."))
        permitidas.update(cols)
    for i, t in enumerate(tokens):
        if re.fullmatch(r"[a-z_][a-z_0-9]*", t):
            exigir(t in permitidas, "coluna-ou-funcao-nao-declarada", 4)
            if i + 1 < len(tokens) and tokens[i + 1] == "(":
                exigir(t == "using", "funcao-nao-declarada", 4)
        if t == "." and i and i + 1 < len(tokens) and tokens[i - 1] in aliases:
            exigir(
                tokens[i + 1] in declaradas[aliases[tokens[i - 1]]],
                "coluna-nao-declarada",
                4,
            )
    if not recortadas:
        return tokens
    _exigir_predicados_corte(tokens, aliases, recortadas, com_janela)
    return tokens


def _exigir_predicados_corte(
    tokens: list[str],
    aliases: dict[str, str],
    recortadas: dict[str, dict],
    com_janela: dict[str, dict],
) -> None:
    exigir("where" in tokens, "consulta-sem-recorte", 4)
    wi = tokens.index("where")
    for coluna in {v["coluna"] for v in recortadas.values()}:
        tab, col = coluna.rsplit(".", 1)
        achou = any(
            tokens[i : i + 5] == [alias, ".", col, "<", ":corte"]
            and tokens[i - 1] in {"where", "and"}
            and (i + 5 == len(tokens) or tokens[i + 5] in {"and", "order"})
            for alias, t in aliases.items()
            if t == tab
            for i in range(wi + 1, len(tokens) - 4)
        )
        exigir(achou, "recorte-nao-imposto", 4)
    for coluna in {v["coluna"] for v in com_janela.values()}:
        tab, col = coluna.rsplit(".", 1)
        achou_inicio = any(
            tokens[i : i + 6] == [alias, ".", col, ">", "=", ":inicio"]
            and tokens[i - 1] in {"where", "and"}
            and (i + 6 == len(tokens) or tokens[i + 6] in {"and", "order"})
            for alias, t in aliases.items()
            if t == tab
            for i in range(wi + 1, len(tokens) - 5)
        )
        exigir(achou_inicio, "recorte-nao-imposto", 4)


def parametros(receita: dict, entradas: list[str]) -> dict:
    """Converte e valida parâmetros nomeados declarados pela receita."""
    declarados = {p["nome"]: p["tipo"] for p in receita.get("parametros", [])}
    saida = {}
    for item in entradas:
        nome, sep, valor = item.partition("=")
        exigir(
            bool(sep) and nome in declarados and nome not in saida,
            "parametro-desconhecido",
        )
        tipo = declarados[nome]
        try:
            if tipo == "inteiro":
                valor = int(valor)
            elif tipo in {"real", "decimal"}:
                valor = float(valor)
                import math

                exigir(math.isfinite(valor), "parametro-invalido")
            elif tipo == "booleano":
                exigir(valor in {"true", "false"}, "parametro-invalido")
                valor = valor == "true"
            elif tipo == "instante":
                dt = datetime.fromisoformat(valor.replace("Z", "+00:00"))
                exigir(dt.tzinfo is not None, "parametro-sem-fuso")
                valor = dt.isoformat()
            else:
                exigir(tipo == "texto", "tipo-parametro-invalido")
        except ValueError:
            raise Falha(2, "parametro-mal-tipado") from None
        saida[nome] = valor
    return saida


def pre_voo(receita: dict, n: int | None = None) -> int:
    """Estima memória do método antes de executar e recusa acima de 1 GiB."""
    n = receita["populacao"]["n"] if n is None else n
    estimativa = (
        n * (n - 1) // 2 * 8 if receita["metodo"] == "agrupamento-hierarquico" else 0
    )
    exigir(estimativa <= 1024**3, "pre-voo-memoria:" + str(estimativa), 5)
    return estimativa
