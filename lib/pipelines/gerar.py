"""gerar — compila `configuracao:<slug>` em `registro/pipelines/<slug>.yaml` na promoção (card #4472).

Lê as fichas `pipeline:<slug>` e `configuracao:<slug>` na Olaria (identidade, ligações e caminho do
arquivo `.yaml`), valida cada configuração em passada única contra:
1. o esquema literal `registro/esquemas/pipeline.schema.json` (versão 2);
2. o registro de verbos e atos (`registro/porta.yaml`);
3. a identidade da ficha `pipeline:<slug>` no fichário.

Quando tudo confere, grava o artefato canônico imutável em `registro/pipelines/<slug>.yaml` com
metadados de procedência (`ficha`, `configuracao`, `fornada`, `sha`, `compilado_em`, `digest`).
Em qualquer divergência, não grava nada, relata pipeline, instrução e regra, e sai `4`.
Quando a Olaria não responde, relata a indisponibilidade e sai `3`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import yaml
except ModuleNotFoundError:  # pragma: no cover - python do sistema sem PyYAML na promoção
    if os.environ.get("PF_PIPELINES_REEXEC") != "1":
        _raiz_rel = Path(os.environ.get("PF_RELEASE_RAIZ") or "/opt/platafirma")
        _cands = [
            _raiz_rel / "current" / "venv" / "harness" / "bin" / "python",
            _raiz_rel / "current" / "venv" / "porta" / "bin" / "python",
            *sorted((_raiz_rel / "venv").glob("harness-*/bin/python")),
            *sorted((_raiz_rel / "venv").glob("porta-*/bin/python")),
        ]
        for _cand in _cands:
            if _cand.is_file() and os.access(_cand, os.X_OK) and str(_cand) != sys.executable:
                os.environ["PF_PIPELINES_REEXEC"] = "1"
                os.execv(str(_cand), [str(_cand), "-m", "pipelines.gerar", *sys.argv[1:]])
    raise

try:
    from projecoes.compilador import (
        _abrir_cliente_leitor,
        _contexto_compilador,
        _ler_classe_pelo_leitor,
    )
    from terceiros_olaria import OlariaIndisponivel
except BaseException as _exc_imp:  # pragma: no cover
    sys.stderr.write(f"release: pipelines erro import ({sys.executable}): {type(_exc_imp).__name__}: {_exc_imp}\n")
    raise

_RE_PARENTESES = re.compile(r"\([^)]*\)")
_RE_ATOS_DESCRICAO = re.compile(r"(?:^|·|\s)atos:\s*(.+)$", re.IGNORECASE | re.DOTALL)


def _extrair_atos_descricao(descricao: str) -> frozenset[str]:
    m = _RE_ATOS_DESCRICAO.search(descricao)
    if m is None:
        return frozenset()
    sem_parenteses = _RE_PARENTESES.sub("", m.group(1))
    atos: set[str] = set()
    for bruto in re.split(r"[,·;]", sem_parenteses):
        limpo = " ".join(bruto.split()).strip().rstrip(".")
        if not limpo:
            continue
        atos.add(limpo)
        atos.add(limpo.split(" ", 1)[0])
    return frozenset(atos)


SAIDA_OK = 0
SAIDA_DEPENDENCIA = 3
SAIDA_RECUSA = 4
VERSAO_ESQUEMA = 2
VERBOS_SUBSTRATO_EXTERNO = frozenset({"pesquisar"})
DESFECHO_CONCLUIU = "concluiu"
_FLAGS_DESPACHAR_COM_VALOR = frozenset({"--param", "--fan-out", "--pedido"})
_GRAFIA_ANTIGA_VEREDITO: dict[str, str] = {
    "nao_sei": "nao-sei",
    "nao_sei_na_catraca": "nao-sei-na-catraca",
}
_RE_PLACEHOLDER = re.compile(r"\{([a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)?)\}")
_OPERADORES_SHELL_SOLTOS = frozenset({"|", "||", "&&", ";", ">", ">>", "<", "2>&1", ">&2"})
_RE_OPERADOR_SHELL_COLADO = re.compile(r"(?:^|\S)(?:\d*>>?\S|\d*<&\d+|\d*>&\d+|&&|\|\|)|\S;\S")
_RE_CARACTERE_SHELL = re.compile(r"(?:\$\(|`|\n|\r|[|;&<>])")
_PADROES_ARGV_SEGREDO = re.compile(
    r"(?:^|--)(?:token|password|senha|secret|api-key)(?:=|$)|^Bearer\s+",
    re.IGNORECASE,
)
_PADROES_VALOR_SEGREDO = re.compile(
    r"(?:^|\s)(?:Bearer\s+\S+|pfdel\.\S+|pfdel_\S+|ya29\.\S+|1//\S+|"
    r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+|sk-ant-\S+)",
    re.IGNORECASE,
)
_RE_ENV_SEGREDO = re.compile(r"^(?:AUTHORIZATION|BEARER|[A-Z0-9_]*(?:_TOKEN|_SECRET|_PASSWORD|_SENHA|_KEY|_CREDENTIAL))=", re.IGNORECASE)
_CHECAR_TIPO_JSON: dict[str, Callable[[Any], bool]] = {
    "object": lambda x: isinstance(x, dict),
    "array": lambda x: isinstance(x, list),
    "string": lambda x: isinstance(x, str),
    "boolean": lambda x: isinstance(x, bool),
    "integer": lambda x: isinstance(x, int) and not isinstance(x, bool),
}

FornadaFichario = str | Mapping[str, str]
LeitorFichario = Callable[
    [],
    tuple[FornadaFichario, dict[str, dict[str, Any]], dict[str, dict[str, Any]]],
]


@dataclass(frozen=True, slots=True)
class ErroCompilacaoItem:
    """Um desvio encontrado durante a validação de um pipeline."""

    pipeline: str
    onde: str
    regra: str
    detalhe: str

    def formatar(self) -> str:
        return f"pipeline:{self.pipeline} · {self.onde} · regra={self.regra} · {self.detalhe}"


class ErroCompilacaoPipeline(Exception):
    """Recusa de compilação (saída 4) com todos os desvios encontrados."""

    def __init__(self, erros: list[ErroCompilacaoItem]) -> None:
        self.erros = tuple(erros)
        super().__init__("; ".join(e.formatar() for e in self.erros))


@dataclass(frozen=True, slots=True)
class ArtefatoCompilado:
    """Resumo de um artefato compilado com procedência e digest."""

    slug: str
    caminho: Path
    digest: str
    fornada: str


@dataclass(frozen=True, slots=True)
class _ContextoEsquema:
    """Contexto imutável da validação de um documento contra o esquema JSON."""

    slug: str
    raiz_esquema: Mapping[str, Any]
    bruto_raiz: Mapping[str, Any]

    def onde(self, trilha: tuple[str | int, ...]) -> str:
        return _onde_esquema(trilha, self.bruto_raiz)


def _resolver_ref(raiz: Mapping[str, Any], ref: str) -> Mapping[str, Any]:
    alvo: Any = raiz
    for parte in ref.removeprefix("#/").split("/"):
        alvo = alvo[parte]
    return alvo


def _onde_guarda_na_trilha(
    inst: Any,
    trilha: tuple[str | int, ...],
    pos: int,
) -> tuple[str | None, int]:
    if pos + 1 < len(trilha) and trilha[pos] == "guardas" and isinstance(trilha[pos + 1], int):
        g_idx = int(trilha[pos + 1])
        guardas = inst.get("guardas") if isinstance(inst, dict) else None
        g_obj = guardas[g_idx] if isinstance(guardas, list) and g_idx < len(guardas) else None
        id_g = g_obj.get("id") if isinstance(g_obj, dict) and isinstance(g_obj.get("id"), str) else f"#{g_idx}"
        return f"guarda:{id_g}", pos + 2
    return None, pos


def _onde_esquema(trilha: tuple[str | int, ...], bruto_raiz: Mapping[str, Any]) -> str:
    partes: list[str] = []
    instrucoes = bruto_raiz.get("instrucoes")
    i = 0
    while i < len(trilha):
        seg = trilha[i]
        if seg == "instrucoes" and i + 1 < len(trilha) and isinstance(trilha[i + 1], int):
            idx = int(trilha[i + 1])
            inst = instrucoes[idx] if isinstance(instrucoes, list) and idx < len(instrucoes) else None
            id_inst = inst.get("id") if isinstance(inst, dict) and isinstance(inst.get("id"), str) else f"#{idx}"
            partes.append(f"instrucao:{id_inst}")
            parte_guarda, i = _onde_guarda_na_trilha(inst, trilha, i + 2)
            if parte_guarda is not None:
                partes.append(parte_guarda)
            continue
        partes.append(f"[{seg}]" if isinstance(seg, int) else str(seg))
        i += 1
    return "/".join(partes) if partes else "raiz"


def _validar_escalar_no(
    ctx: _ContextoEsquema,
    tipo: str,
    instancia: Any,
    sub: Mapping[str, Any],
    trilha: tuple[str | int, ...],
) -> list[ErroCompilacaoItem]:
    erros: list[ErroCompilacaoItem] = []
    onde = ctx.onde(trilha)
    if "const" in sub and instancia != sub["const"]:
        erros.append(ErroCompilacaoItem(ctx.slug, onde, f"const:{sub['const']}", f"esperado {sub['const']!r}, recebido {instancia!r}"))
    if "enum" in sub and instancia not in sub["enum"]:
        erros.append(ErroCompilacaoItem(ctx.slug, onde, "enum", f"valor {instancia!r} fora de {sub['enum']!r}"))
    if tipo == "string":
        if "minLength" in sub and len(instancia) < int(sub["minLength"]):
            erros.append(ErroCompilacaoItem(ctx.slug, onde, f"minLength:{sub['minLength']}", f"texto muito curto: {instancia!r}"))
        if "pattern" in sub and re.fullmatch(str(sub["pattern"]), instancia) is None:
            erros.append(ErroCompilacaoItem(ctx.slug, onde, f"pattern:{sub['pattern']}", f"valor {instancia!r} fora do padrão"))
    elif tipo == "integer":
        if "minimum" in sub and instancia < int(sub["minimum"]):
            erros.append(ErroCompilacaoItem(ctx.slug, onde, f"minimum:{sub['minimum']}", f"inteiro {instancia} < {sub['minimum']}"))
        if "maximum" in sub and instancia > int(sub["maximum"]):
            erros.append(ErroCompilacaoItem(ctx.slug, onde, f"maximum:{sub['maximum']}", f"inteiro {instancia} > {sub['maximum']}"))
    return erros


def _validar_array_no(
    ctx: _ContextoEsquema,
    instancia: list[Any],
    sub: Mapping[str, Any],
    trilha: tuple[str | int, ...],
) -> list[ErroCompilacaoItem]:
    erros: list[ErroCompilacaoItem] = []
    if "minItems" in sub and len(instancia) < int(sub["minItems"]):
        erros.append(ErroCompilacaoItem(ctx.slug, ctx.onde(trilha), f"minItems:{sub['minItems']}", f"lista vazia ou abaixo de {sub['minItems']}"))
    if "maxItems" in sub and len(instancia) > int(sub["maxItems"]):
        erros.append(
            ErroCompilacaoItem(
                ctx.slug,
                ctx.onde(trilha),
                f"maxItems:{sub['maxItems']}",
                f"lista excede o máximo de {sub['maxItems']} item(ns) (recebido {len(instancia)})",
            )
        )
    esquema_item = sub.get("items")
    if isinstance(esquema_item, Mapping):
        for idx, elem in enumerate(instancia):
            erros.extend(_validar_no(ctx, elem, esquema_item, (*trilha, idx)))
    return erros


def _validar_objeto_no(
    ctx: _ContextoEsquema,
    instancia: dict[str, Any],
    sub: Mapping[str, Any],
    trilha: tuple[str | int, ...],
) -> list[ErroCompilacaoItem]:
    erros: list[ErroCompilacaoItem] = []
    props = sub.get("properties") or {}
    for obrig in sub.get("required") or ():
        if obrig not in instancia:
            erros.append(ErroCompilacaoItem(ctx.slug, ctx.onde((*trilha, obrig)), f"required:{obrig}", f"campo obrigatório '{obrig}' ausente"))
    if sub.get("additionalProperties") is False:
        for ch in sorted(instancia):
            if ch not in props:
                erros.append(ErroCompilacaoItem(ctx.slug, ctx.onde((*trilha, ch)), "additionalProperties:false", f"chave não permitida '{ch}'"))
    for ch, val in instancia.items():
        if ch in props:
            erros.extend(_validar_no(ctx, val, props[ch], (*trilha, ch)))
    return erros


def _validar_no(
    ctx: _ContextoEsquema,
    instancia: Any,
    sub: Mapping[str, Any],
    trilha: tuple[str | int, ...],
) -> list[ErroCompilacaoItem]:
    if "$ref" in sub:
        return _validar_no(ctx, instancia, _resolver_ref(ctx.raiz_esquema, str(sub["$ref"])), trilha)
    if "oneOf" in sub:
        ramos = [_validar_no(ctx, instancia, r, trilha) for r in sub["oneOf"]]
        if sum(1 for r in ramos if not r) == 1:
            return []
        return [ErroCompilacaoItem(ctx.slug, ctx.onde(trilha), "oneOf", f"valor fora de oneOf: {instancia!r}")]

    tipo = str(sub.get("type") or "")
    if tipo in _CHECAR_TIPO_JSON and not _CHECAR_TIPO_JSON[tipo](instancia):
        return [ErroCompilacaoItem(ctx.slug, ctx.onde(trilha), f"type:{tipo}", f"esperado {tipo}, recebido {type(instancia).__name__}")]

    erros = _validar_escalar_no(ctx, tipo, instancia, sub, trilha)
    if tipo == "array":
        erros.extend(_validar_array_no(ctx, instancia, sub, trilha))
    elif tipo == "object":
        erros.extend(_validar_objeto_no(ctx, instancia, sub, trilha))
    return erros


def _extrair_atos_registro_verbo(porta_yaml: Path, slug: str) -> frozenset[str]:
    arq = porta_yaml.parent / "verbos" / f"{slug}.yaml"
    if not arq.is_file():
        return frozenset()
    try:
        bruto = yaml.safe_load(arq.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return frozenset()
    if not isinstance(bruto, dict):
        return frozenset()
    operacoes = bruto.get("operacoes")
    if not isinstance(operacoes, list):
        return frozenset()
    atos: set[str] = set()
    for op in operacoes:
        if not isinstance(op, dict):
            continue
        nome = str(op.get("nome") or "").strip()
        if nome:
            atos.add(nome)
        aliases = op.get("aliases")
        if isinstance(aliases, list):
            for alias in aliases:
                limpo = str(alias or "").strip()
                if limpo:
                    atos.add(limpo)
    return frozenset(atos)


def _carregar_mapa_verbos(porta_yaml: Path) -> dict[str, frozenset[str]]:
    bruto = yaml.safe_load(porta_yaml.read_text(encoding="utf-8"))
    verbos = bruto.get("verbos") if isinstance(bruto, dict) else None
    if not isinstance(verbos, dict):
        return {}
    out: dict[str, frozenset[str]] = {}
    for nome, entrada in verbos.items():
        slug = str(nome)
        if isinstance(entrada, dict) and isinstance(entrada.get("atos"), list):
            atos = frozenset(str(a).strip() for a in entrada["atos"] if str(a).strip())
        else:
            desc = str(entrada.get("descricao") or "") if isinstance(entrada, dict) else ""
            atos = _extrair_atos_descricao(desc)
            if not atos:
                atos = _extrair_atos_registro_verbo(porta_yaml, slug)
        out[slug] = atos
    return out


def _validar_placeholders_tokens(
    slug: str,
    tokens: list[Any],
    nomes_parametros: frozenset[str],
    saidas_disponiveis: Mapping[str, frozenset[str]],
    onde_campo: str,
) -> list[ErroCompilacaoItem]:
    erros: list[ErroCompilacaoItem] = []
    for tok in tokens:
        if not isinstance(tok, str):
            continue
        for m in _RE_PLACEHOLDER.finditer(tok):
            nome = m.group(1)
            if "." in nome:
                passo_ref, saida_ref = nome.split(".", 1)
                if passo_ref not in saidas_disponiveis:
                    erros.append(
                        ErroCompilacaoItem(
                            slug,
                            onde_campo,
                            "saida-passo-anterior",
                            f"placeholder '{{{nome}}}' referencia passo '{passo_ref}' ausente ou posterior",
                        )
                    )
                elif saida_ref not in saidas_disponiveis[passo_ref]:
                    erros.append(
                        ErroCompilacaoItem(
                            slug,
                            onde_campo,
                            "saida-declarada",
                            f"saída '{saida_ref}' não declarada no passo '{passo_ref}'",
                        )
                    )
            elif nome not in nomes_parametros:
                erros.append(
                    ErroCompilacaoItem(
                        slug,
                        onde_campo,
                        "parametro-declarado",
                        f"parâmetro '{nome}' não declarado em parametros",
                    )
                )
    return erros


def _coletar_saidas_instrucao(
    slug: str,
    inst: Mapping[str, Any],
    onde_inst: str,
) -> tuple[list[ErroCompilacaoItem], frozenset[str]]:
    erros: list[ErroCompilacaoItem] = []
    saidas_set: set[str] = set()
    saidas_raw = inst.get("saidas")
    if isinstance(saidas_raw, list):
        for s in saidas_raw:
            if not isinstance(s, str):
                continue
            if s in saidas_set:
                erros.append(
                    ErroCompilacaoItem(
                        slug,
                        f"{onde_inst}/saidas",
                        "saida-unica",
                        f"saída '{s}' declarada em duplicidade na instrução '{inst.get('id')}'",
                    )
                )
            saidas_set.add(s)
    return erros, frozenset(saidas_set)


def _validar_guardas_semantica(
    slug: str,
    inst: Mapping[str, Any],
    parametros_validos: frozenset[str],
    saidas_para_guarda: Mapping[str, frozenset[str]],
) -> list[ErroCompilacaoItem]:
    erros: list[ErroCompilacaoItem] = []
    onde_inst = f"instrucao:{inst.get('id') or '?'}"
    for g in inst.get("guardas") or ():
        if not isinstance(g, Mapping):
            continue
        onde_g = f"{onde_inst}/guarda:{g.get('id') or '?'}"
        erros.extend(
            _validar_placeholders_tokens(
                slug, [g.get("substrato")], parametros_validos, saidas_para_guarda, f"{onde_g}/substrato"
            )
        )
        g_args = g.get("args")
        if isinstance(g_args, list):
            erros.extend(
                _validar_placeholders_tokens(slug, g_args, parametros_validos, saidas_para_guarda, f"{onde_g}/args")
            )
    return erros


def _validar_instrucao_semantica(
    slug: str,
    inst: Mapping[str, Any],
    parametros_validos: frozenset[str],
    saidas_anteriores: Mapping[str, frozenset[str]],
) -> tuple[list[ErroCompilacaoItem], frozenset[str]]:
    id_inst = str(inst.get("id") or "?")
    onde_inst = f"instrucao:{id_inst}"
    erros, saidas_inst = _coletar_saidas_instrucao(slug, inst, onde_inst)
    duto = inst.get("duto")
    if isinstance(duto, str) and duto not in saidas_anteriores:
        erros.append(
            ErroCompilacaoItem(slug, f"{onde_inst}/duto", "duto-aponta-passo-anterior", f"duto '{duto}' não aponta para passo anterior")
        )
    erros.extend(
        _validar_placeholders_tokens(slug, [inst.get("substrato")], parametros_validos, saidas_anteriores, f"{onde_inst}/substrato")
    )
    args_inst = inst.get("args")
    if isinstance(args_inst, list):
        erros.extend(
            _validar_placeholders_tokens(slug, args_inst, parametros_validos, saidas_anteriores, f"{onde_inst}/args")
        )
    volta = inst.get("volta")
    if isinstance(volta, Mapping) and isinstance(volta.get("args"), list):
        erros.extend(
            _validar_placeholders_tokens(slug, list(volta["args"]), parametros_validos, saidas_anteriores, f"{onde_inst}/volta/args")
        )
    fecho = inst.get("fecho")
    if isinstance(fecho, Mapping):
        erros.extend(_validar_fecho_semantica(slug, fecho, f"{onde_inst}/fecho", parametros_validos))
    saidas_para_guarda = {**saidas_anteriores, id_inst: saidas_inst}
    erros.extend(_validar_guardas_semantica(slug, inst, parametros_validos, saidas_para_guarda))
    return erros, saidas_inst


def _token_fecho_com_operador_shell(tok: str) -> bool:
    if tok in _OPERADORES_SHELL_SOLTOS:
        return True
    return bool(_RE_OPERADOR_SHELL_COLADO.search(tok) or _RE_CARACTERE_SHELL.search(tok))


def _token_fecho_com_segredo(tok: str) -> bool:
    return bool(
        _PADROES_ARGV_SEGREDO.search(tok)
        or _PADROES_VALOR_SEGREDO.search(tok)
        or _RE_ENV_SEGREDO.search(tok)
    )


def _validar_tokens_fecho(
    slug: str,
    tokens: list[Any],
    parametros_validos: frozenset[str],
    onde_campo: str,
) -> list[ErroCompilacaoItem]:
    erros: list[ErroCompilacaoItem] = []
    for tok in tokens:
        if not isinstance(tok, str):
            continue
        if _token_fecho_com_segredo(tok):
            erros.append(ErroCompilacaoItem(slug, onde_campo, "fecho-sem-segredo", "token com segredo proibido em fecho"))
        if _token_fecho_com_operador_shell(tok):
            erros.append(ErroCompilacaoItem(slug, onde_campo, "fecho-sem-operador-shell", f"operador de shell proibido em fecho: {tok!r}"))
        for m in _RE_PLACEHOLDER.finditer(tok):
            nome = m.group(1)
            if "." in nome:
                erros.append(
                    ErroCompilacaoItem(
                        slug,
                        onde_campo,
                        "fecho-sem-placeholder-saida",
                        f"placeholder de saída '{{{nome}}}' não permitido em fecho",
                    )
                )
            elif nome not in parametros_validos:
                erros.append(
                    ErroCompilacaoItem(
                        slug,
                        onde_campo,
                        "parametro-declarado",
                        f"parâmetro '{nome}' não declarado em parametros",
                    )
                )
    return erros


def _validar_fecho_semantica(
    slug: str,
    fecho: Mapping[str, Any],
    onde_fecho: str,
    parametros_validos: frozenset[str],
) -> list[ErroCompilacaoItem]:
    erros = _validar_tokens_fecho(slug, [fecho.get("substrato")], parametros_validos, f"{onde_fecho}/substrato")
    args_fecho = fecho.get("args")
    if isinstance(args_fecho, list):
        erros.extend(_validar_tokens_fecho(slug, args_fecho, parametros_validos, f"{onde_fecho}/args"))
    return erros


def _validar_paciencia_e_grafia_guardas(slug: str, inst: Mapping[str, Any]) -> list[ErroCompilacaoItem]:
    erros: list[ErroCompilacaoItem] = []
    id_inst = str(inst.get("id") or "?")
    onde_inst = f"instrucao:{id_inst}"
    t_inst = inst.get("tempo_maximo")
    t_inst_ok = isinstance(t_inst, int) and not isinstance(t_inst, bool)
    for g in inst.get("guardas") or ():
        if not isinstance(g, Mapping):
            continue
        gid = str(g.get("id") or "?")
        onde_g = f"{onde_inst}/guarda:{gid}"
        pac = g.get("paciencia")
        if isinstance(pac, int) and not isinstance(pac, bool) and t_inst_ok and int(t_inst) <= int(pac):
            erros.append(
                ErroCompilacaoItem(
                    slug,
                    f"{onde_inst}/tempo_maximo",
                    "tempo-maximo-acima-da-paciencia-da-guarda",
                    (
                        f"tempo_maximo ({t_inst}s) da instrução '{id_inst}' deve ser maior que "
                        f"a paciência ({pac}s) da guarda '{gid}'; aumente tempo_maximo acima de {pac}"
                    ),
                )
            )
        em_ver = g.get("em_veredito")
        if isinstance(em_ver, Mapping):
            for antiga, nova in _GRAFIA_ANTIGA_VEREDITO.items():
                if antiga in em_ver:
                    erros.append(
                        ErroCompilacaoItem(
                            slug,
                            f"{onde_g}/em_veredito/{antiga}",
                            "grafia-em-veredito",
                            f"chave '{antiga}' usa a grafia antiga; troque por '{nova}' em em_veredito",
                        )
                    )
    return erros


def _eh_passo_de_cadeirinha(inst: Mapping[str, Any]) -> bool:
    """Diz se o passo despacha uma delegação, em `delegacao <slug>` ou em `delegacao:<slug>`."""
    args = inst.get("args")
    if inst.get("ato") != "despachar" or not isinstance(args, list):
        return False
    posicionais: list[str] = []
    tokens = iter([str(a) for a in args])
    for tok in tokens:
        if tok == "--":
            posicionais.extend(tokens)
        elif not tok.startswith("-"):
            posicionais.append(tok)
        elif tok in _FLAGS_DESPACHAR_COM_VALOR:
            next(tokens, None)
    if len(posicionais) > 1:
        return posicionais[0].strip() == "delegacao"
    return bool(posicionais) and posicionais[0].strip().startswith("delegacao:")


def _validar_desfechos_semantica(slug: str, instrucoes: list[Mapping[str, Any]]) -> list[ErroCompilacaoItem]:
    """Confere `em_desfecho` no passo de cadeirinha e o vazio no passo que recebe o duto dela."""
    erros: list[ErroCompilacaoItem] = []
    seguem_sem_concluir: set[str] = set()
    for inst in instrucoes:
        id_inst = str(inst.get("id") or "?")
        onde_inst = f"instrucao:{id_inst}"
        em_desfecho = inst.get("em_desfecho")
        if _eh_passo_de_cadeirinha(inst):
            if em_desfecho is None:
                erros.append(
                    ErroCompilacaoItem(
                        slug,
                        f"{onde_inst}/em_desfecho",
                        "desfecho-com-reacao",
                        f"o passo de cadeirinha '{id_inst}' não declara a reação a cada desfecho em em_desfecho",
                    )
                )
            elif isinstance(em_desfecho, Mapping) and any(
                reacao == "segue" for desfecho, reacao in em_desfecho.items() if desfecho != DESFECHO_CONCLUIU
            ):
                seguem_sem_concluir.add(id_inst)
        elif em_desfecho is not None:
            erros.append(
                ErroCompilacaoItem(
                    slug,
                    f"{onde_inst}/em_desfecho",
                    "desfecho-so-em-passo-de-cadeirinha",
                    f"a instrução '{id_inst}' declara em_desfecho e não despacha delegação",
                )
            )
        duto = inst.get("duto")
        if isinstance(duto, str) and duto in seguem_sem_concluir and inst.get("aceita_vazio") is not True:
            erros.append(
                ErroCompilacaoItem(
                    slug,
                    f"{onde_inst}/aceita_vazio",
                    "duto-de-cadeirinha-aceita-vazio",
                    f"'{duto}' pode seguir sem concluir; declare aceita_vazio: true em '{id_inst}'",
                )
            )
    return erros


def _validar_semantica_pipeline(slug: str, dados: Mapping[str, Any]) -> list[ErroCompilacaoItem]:
    erros: list[ErroCompilacaoItem] = []
    parametros_validos = frozenset(
        p["nome"] for p in (dados.get("parametros") or ()) if isinstance(p, Mapping) and isinstance(p.get("nome"), str)
    )
    fecho_raiz = dados.get("fecho")
    if isinstance(fecho_raiz, Mapping):
        erros.extend(_validar_fecho_semantica(slug, fecho_raiz, "fecho", parametros_validos))
    saidas_anteriores: dict[str, frozenset[str]] = {}
    for inst in dados.get("instrucoes") or ():
        if not isinstance(inst, Mapping):
            continue
        id_inst = str(inst.get("id") or "?")
        erros_inst, saidas_inst = _validar_instrucao_semantica(slug, inst, parametros_validos, saidas_anteriores)
        erros.extend(erros_inst)
        erros.extend(_validar_paciencia_e_grafia_guardas(slug, inst))
        saidas_anteriores[id_inst] = saidas_inst
    erros.extend(
        _validar_desfechos_semantica(slug, [i for i in dados.get("instrucoes") or () if isinstance(i, Mapping)])
    )
    return erros


def _validar_guardas_verbos(
    slug: str,
    inst: Mapping[str, Any],
    onde_inst: str,
    verbos: Mapping[str, frozenset[str]],
) -> list[ErroCompilacaoItem]:
    erros: list[ErroCompilacaoItem] = []
    for g in inst.get("guardas") or ():
        if not isinstance(g, Mapping):
            continue
        gid = str(g.get("id") or "?")
        onde_g = f"{onde_inst}/guarda:{gid}"
        g_verbo = str(g.get("verbo") or "")
        if g_verbo not in verbos:
            erros.append(ErroCompilacaoItem(slug, onde_g, "verbo-registrado", f"verbo '{g_verbo}' da guarda ausente em registro/porta.yaml"))
        elif "verificar" not in verbos[g_verbo] and "ler" not in verbos[g_verbo]:
            erros.append(ErroCompilacaoItem(slug, onde_g, "ato-declarado-no-verbo", f"verbo '{g_verbo}' da guarda não declara 'verificar' nem 'ler'"))
    return erros


def _validar_fecho_verbo(
    slug: str,
    fecho: Mapping[str, Any],
    onde_fecho: str,
    verbos: Mapping[str, frozenset[str]],
) -> list[ErroCompilacaoItem]:
    verbo = str(fecho.get("verbo") or "")
    ato = str(fecho.get("ato") or "")
    if verbo in VERBOS_SUBSTRATO_EXTERNO:
        return [ErroCompilacaoItem(slug, onde_fecho, "substrato-externo-vedado", f"verbo externo '{verbo}' vedado em fecho")]
    if verbo not in verbos:
        return [ErroCompilacaoItem(slug, onde_fecho, "verbo-registrado", f"verbo '{verbo}' ausente em registro/porta.yaml")]
    if ato not in verbos[verbo]:
        return [ErroCompilacaoItem(slug, onde_fecho, "ato-declarado-no-verbo", f"ato '{ato}' não declarado no verbo '{verbo}'")]
    return []


def _validar_registro_verbos(
    slug: str,
    dados: Mapping[str, Any],
    verbos: Mapping[str, frozenset[str]],
) -> list[ErroCompilacaoItem]:
    erros: list[ErroCompilacaoItem] = []
    entra_por = str(dados.get("entra_por") or "")
    if entra_por not in verbos:
        erros.append(ErroCompilacaoItem(slug, "entra_por", "verbo-registrado", f"verbo '{entra_por}' ausente em registro/porta.yaml"))
    elif "despachar" not in verbos[entra_por]:
        erros.append(ErroCompilacaoItem(slug, "entra_por", "verbo-declara-despachar", f"verbo '{entra_por}' não declara o ato 'despachar'"))

    fecho_raiz = dados.get("fecho")
    if isinstance(fecho_raiz, Mapping):
        erros.extend(_validar_fecho_verbo(slug, fecho_raiz, "fecho", verbos))

    for inst in dados.get("instrucoes") or ():
        if not isinstance(inst, Mapping):
            continue
        onde_inst = f"instrucao:{inst.get('id') or '?'}"
        verbo = str(inst.get("verbo") or "")
        ato = str(inst.get("ato") or "")
        if verbo in VERBOS_SUBSTRATO_EXTERNO:
            erros.append(ErroCompilacaoItem(slug, onde_inst, "substrato-externo-vedado", f"verbo externo '{verbo}' vedado em pipeline"))
        elif verbo not in verbos:
            erros.append(ErroCompilacaoItem(slug, onde_inst, "verbo-registrado", f"verbo '{verbo}' ausente em registro/porta.yaml"))
        elif ato not in verbos[verbo]:
            erros.append(ErroCompilacaoItem(slug, onde_inst, "ato-declarado-no-verbo", f"ato '{ato}' não declarado no verbo '{verbo}'"))
        erros.extend(_validar_guardas_verbos(slug, inst, onde_inst, verbos))
        fecho_inst = inst.get("fecho")
        if isinstance(fecho_inst, Mapping):
            erros.extend(_validar_fecho_verbo(slug, fecho_inst, f"{onde_inst}/fecho", verbos))
    return erros


def _calcular_digest_corpo(dados: Mapping[str, Any]) -> str:
    corpo = {k: v for k, v in dados.items() if k != "procedencia"}
    canonico = json.dumps(corpo, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return "sha256:" + hashlib.sha256(canonico).hexdigest()


def _extrair_mapa_fichas(resp: Mapping[str, Any], prefixo: str) -> dict[str, dict[str, Any]]:
    mapa: dict[str, dict[str, Any]] = {}
    for f in resp.get("fichas") or ():
        if isinstance(f, Mapping):
            chave_f = str(f.get("chave") or f.get("slug") or "")
            slug = chave_f.removeprefix(prefixo)
            if slug:
                mapa[slug] = dict(f)
    return mapa


def _consultar_fichario_olaria(
    env: Mapping[str, str],
) -> tuple[dict[str, str], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    del env
    try:
        leitor = _abrir_cliente_leitor()
        ctx = _contexto_compilador()
        fornada_pip, brutos_pip = _ler_classe_pelo_leitor(leitor, ctx, "pipeline")
        fornada_cfg, brutos_cfg = _ler_classe_pelo_leitor(leitor, ctx, "configuracao")
    except Exception as exc:  # noqa: BLE001
        raise OlariaIndisponivel(f"leitor único indisponível ao compilar pipelines: {exc}") from exc

    pipelines = _extrair_mapa_fichas({"fichas": brutos_pip}, "pipeline:")
    configs = _extrair_mapa_fichas({"fichas": brutos_cfg}, "configuracao:")
    fornada_olaria = str(fornada_pip or fornada_cfg or "").strip()

    fornadas: dict[str, str] = {}
    for slug, ficha_pip in pipelines.items():
        versao_pip = str(ficha_pip.get("versao") or "").strip()
        versao_cfg = str((configs.get(slug) or {}).get("versao") or "").strip()
        fornadas[slug] = fornada_olaria or versao_pip or versao_cfg or "desconhecida"

    return fornadas, pipelines, configs


def _resolver_fornada_pipeline(
    slug: str,
    fornada_lida: FornadaFichario,
    ficha_pip: Mapping[str, Any],
    ficha_cfg: Mapping[str, Any] | None,
) -> str:
    if isinstance(fornada_lida, Mapping):
        por_slug = str(fornada_lida.get(slug) or "").strip()
        if por_slug:
            return por_slug
    elif isinstance(fornada_lida, str) and fornada_lida.strip():
        return fornada_lida.strip()
    versao_pip = str(ficha_pip.get("versao") or "").strip()
    versao_cfg = str((ficha_cfg or {}).get("versao") or "").strip()
    return versao_pip or versao_cfg or "desconhecida"


def _caminho_fonte_config(slug: str, ficha_cfg: Mapping[str, Any] | None, arvore: Path) -> Path:
    if isinstance(ficha_cfg, Mapping):
        dados_f = ficha_cfg.get("dados") if isinstance(ficha_cfg.get("dados"), Mapping) else ficha_cfg
        bruto_cam = dados_f.get("caminho")
        if isinstance(bruto_cam, list) and len(bruto_cam) == 1:
            bruto_cam = bruto_cam[0]
        cam = str(bruto_cam or "").strip() if not isinstance(bruto_cam, list) else ""
        if cam:
            p = Path(cam)
            return p if p.is_absolute() else (arvore / p)
    return arvore / "registro" / "pipelines" / "fontes" / f"{slug}.yaml"


def _gravar_artefato_yaml(destino: Path, corpo: Mapping[str, Any]) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    payload = yaml.safe_dump(dict(corpo), allow_unicode=True, sort_keys=False).encode("utf-8")
    fd, caminho_tmp = tempfile.mkstemp(dir=destino.parent, prefix=f".{destino.stem}.")
    try:
        os.write(fd, payload)
        os.fsync(fd)
        os.fchmod(fd, 0o644)
    finally:
        os.close(fd)
    os.replace(caminho_tmp, destino)


@dataclass(frozen=True, slots=True)
class _InsumosCompilacao:
    """Insumos compartilhados na compilação de todos os pipelines de uma árvore."""

    arvore_real: Path
    esquema: Mapping[str, Any]
    verbos: Mapping[str, frozenset[str]]
    fornada_lida: FornadaFichario
    fichas_pipeline: Mapping[str, Mapping[str, Any]]
    fichas_config: Mapping[str, Mapping[str, Any]]
    slugs_fontes: frozenset[str]
    sha: str
    compilado_em: str


def _motivo_par_incompleto(slug: str, insumos: _InsumosCompilacao) -> str | None:
    """Devolve o motivo quando falta ficha no fichário ou arquivo fonte do pipeline."""
    if slug not in insumos.fichas_pipeline:
        return f"arquivo fonte '{slug}.yaml' sem ficha pipeline:{slug} no fichário"
    ficha_cfg = insumos.fichas_config.get(slug)
    if ficha_cfg is None:
        return f"pipeline:{slug} sem ficha configuracao:{slug} no fichário"
    arq_fonte = _caminho_fonte_config(slug, ficha_cfg, insumos.arvore_real)
    if not arq_fonte.is_file():
        return f"arquivo '{arq_fonte}' não encontrado para pipeline:{slug}"
    return None


def _compilar_um_pipeline(
    slug: str,
    insumos: _InsumosCompilacao,
) -> tuple[list[ErroCompilacaoItem], tuple[str, dict[str, Any], str, str] | None]:
    ficha_pip = insumos.fichas_pipeline[slug]
    ficha_cfg = insumos.fichas_config[slug]
    arq_fonte = _caminho_fonte_config(slug, ficha_cfg, insumos.arvore_real)

    try:
        bruto = yaml.safe_load(arq_fonte.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return [ErroCompilacaoItem(slug, "sintaxe", "yaml-valido", str(exc))], None

    if not isinstance(bruto, dict):
        return [ErroCompilacaoItem(slug, "raiz", "type:object", "configuração de pipeline deve ser mapeamento YAML")], None

    fornada_slug = _resolver_fornada_pipeline(slug, insumos.fornada_lida, ficha_pip, ficha_cfg)
    compilado = dict(bruto)
    compilado["versao_esquema"] = VERSAO_ESQUEMA
    digest = _calcular_digest_corpo(compilado)
    compilado["procedencia"] = {
        "ficha": f"pipeline:{slug}",
        "configuracao": f"configuracao:{slug}",
        "fornada": fornada_slug,
        "sha": insumos.sha,
        "compilado_em": insumos.compilado_em,
        "digest": digest,
    }

    ctx = _ContextoEsquema(slug=slug, raiz_esquema=insumos.esquema, bruto_raiz=compilado)
    erros_item = _validar_no(ctx, compilado, insumos.esquema, ())
    if compilado.get("pipeline") != slug:
        erros_item.append(ErroCompilacaoItem(slug, "pipeline", "identidade-do-pipeline", f"campo pipeline='{compilado.get('pipeline')}' diverge de '{slug}'"))
    erros_item.extend(_validar_semantica_pipeline(slug, compilado))
    erros_item.extend(_validar_registro_verbos(slug, compilado, insumos.verbos))
    if erros_item:
        return erros_item, None
    return [], (slug, compilado, digest, fornada_slug)


def compilar_pipelines(
    *,
    arvore: Path,
    sha: str,
    saida_dir: Path | None = None,
    ensaio: bool = False,
    consultar_fichario: LeitorFichario | None = None,
) -> list[ArtefatoCompilado]:
    """Valida todas as configurações de pipeline e compila `registro/pipelines/<slug>.yaml`."""
    arvore_real = Path(arvore).resolve()
    esquema = json.loads((arvore_real / "registro" / "esquemas" / "pipeline.schema.json").read_text(encoding="utf-8"))
    verbos = _carregar_mapa_verbos(arvore_real / "registro" / "porta.yaml")
    leitor_fichario = consultar_fichario or (lambda: _consultar_fichario_olaria(os.environ))
    fornada_lida, fichas_pipeline, fichas_config = leitor_fichario()

    fontes_dir = arvore_real / "registro" / "pipelines" / "fontes"
    slugs_fontes = frozenset(p.stem for p in sorted(fontes_dir.glob("*.yaml"))) if fontes_dir.is_dir() else frozenset()
    insumos = _InsumosCompilacao(
        arvore_real=arvore_real,
        esquema=esquema,
        verbos=verbos,
        fornada_lida=fornada_lida,
        fichas_pipeline=fichas_pipeline,
        fichas_config=fichas_config,
        slugs_fontes=slugs_fontes,
        sha=sha,
        compilado_em=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )

    erros: list[ErroCompilacaoItem] = []
    prontos: list[tuple[str, dict[str, Any], str, str]] = []
    for slug in sorted(set(fichas_pipeline) | slugs_fontes):
        motivo_incompleto = _motivo_par_incompleto(slug, insumos)
        if motivo_incompleto is not None:
            sys.stderr.write(f"pipelines: aviso: {slug} fora da compilação ({motivo_incompleto})\n")
            continue
        erros_slug, pronto = _compilar_um_pipeline(slug, insumos)
        erros.extend(erros_slug)
        if pronto is not None:
            prontos.append(pronto)

    if erros:
        raise ErroCompilacaoPipeline(erros)

    destino_dir = Path(saida_dir) if saida_dir is not None else (arvore_real / "registro" / "pipelines")
    compilados: list[ArtefatoCompilado] = []
    for slug, corpo, digest, fornada_slug in prontos:
        alvo = destino_dir / f"{slug}.yaml"
        if not ensaio:
            _gravar_artefato_yaml(alvo, corpo)
        compilados.append(ArtefatoCompilado(slug=slug, caminho=alvo, digest=digest, fornada=fornada_slug))
    return compilados


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m pipelines.gerar")
    parser.add_argument("--arvore", required=True, help="raiz da árvore do harness")
    parser.add_argument("--sha", required=True, help="SHA da revisão em promoção")
    parser.add_argument("--saida", default="", help="diretório de saída dos artefatos compilados")
    parser.add_argument("--ensaio", action="store_true", help="valida sem gravar artefatos")
    ns = parser.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        itens = compilar_pipelines(
            arvore=Path(ns.arvore),
            sha=ns.sha,
            saida_dir=Path(ns.saida) if ns.saida else None,
            ensaio=bool(ns.ensaio),
        )
    except OlariaIndisponivel as exc:
        sys.stderr.write(f"pipelines: dependência indisponível (fichário): {exc}\n")
        return SAIDA_DEPENDENCIA
    except ErroCompilacaoPipeline as exc:
        for err in exc.erros:
            sys.stderr.write(f"pipelines: recusa: {err.formatar()}\n")
        return SAIDA_RECUSA
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write(f"release: pipelines erro interno: {type(exc).__name__}: {exc}\n")
        return 1

    modo = "ensaio" if ns.ensaio else "compilados"
    if not itens:
        sys.stdout.write(f"pipelines: 0 artefatos ({modo})\n")
    else:
        for item in itens:
            sys.stdout.write(f"pipelines: {modo} {item.slug} -> {item.caminho} ({item.digest[:19]})\n")
    return SAIDA_OK


if __name__ == "__main__":
    raise SystemExit(main())
