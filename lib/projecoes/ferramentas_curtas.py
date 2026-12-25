"""Composição da lista curta de ferramentas da portinha (regras 2026.5153.r7 e r17).

Extrai de `registro/verbos/<verbo>.yaml` o resumo e o uso de entrada padrão por ato e monta,
sobre qualquer recorte efetivo (atos, alvos e frases de fronteira), a descrição curta, a forma
de uso concisa apenas para atos com alvo declarado e o esquema de entrada podado da portinha.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

JSON_SCHEMA_DRAFT_2020_12 = "https://json-schema.org/draft/2020-12/schema"
SCHEMA_ID_BASE = "https://ops.platafirma.org/schemas/recepcao"
SCHEMA_VERSAO_MAIOR = "v1"

_RE_REDIRECIONAMENTO = re.compile(r"(?:^|\s)<\s+[^\s<>]")
_RE_LINHA_STDIN = re.compile(r"^\s*# stdin:", re.MULTILINE)
_RE_LENDO_STDIN = re.compile(r"\blendo\b[^\n.;]*\bentrada padrão\b", re.IGNORECASE)


def _flag_usa_stdin(decl: Mapping[str, Any]) -> bool:
    nomes: list[str] = []
    principal = str(decl.get("flag") or "").strip().split(" ", 1)[0]
    if principal:
        nomes.append(principal)
    for alias in decl.get("aliases") or ():
        tok = str(alias or "").strip().split(" ", 1)[0]
        if tok:
            nomes.append(tok)
    return any(tok == "--stdin" or tok.endswith("-stdin") for tok in nomes)


def operacao_usa_stdin(op: Mapping[str, Any]) -> bool:
    """Indica se a operação do registro de verbos aceita entrada padrão."""
    for forma in op.get("alvo") or ():
        if isinstance(forma, Mapping) and forma.get("entrada"):
            return True
    blocos = [op, *(b for b in (op.get("subcomandos_detalhe") or ()) if isinstance(b, Mapping))]
    for bloco in blocos:
        for decl in bloco.get("flags") or ():
            if isinstance(decl, Mapping) and _flag_usa_stdin(decl):
                return True
        for linha in bloco.get("uso") or ():
            texto = str(linha or "")
            if "|->" in texto or _RE_REDIRECIONAMENTO.search(texto):
                return True
        exemplo = str(bloco.get("exemplo") or "")
        if exemplo and (_RE_REDIRECIONAMENTO.search(exemplo) or _RE_LINHA_STDIN.search(exemplo)):
            return True
    resumo = str(op.get("resumo") or "")
    return bool(resumo and _RE_LENDO_STDIN.search(resumo))


def detalhes_por_ato(doc: Any) -> dict[str, dict[str, Any]]:
    """Mapa ordenado `ato -> {resumo, usa_stdin}` extraído de `registro/verbos/<verbo>.yaml`."""
    operacoes = doc.get("operacoes") if isinstance(doc, Mapping) else None
    if not isinstance(operacoes, Sequence) or isinstance(operacoes, (str, bytes)):
        return {}
    saida: dict[str, dict[str, Any]] = {}
    for op in operacoes:
        if not isinstance(op, Mapping):
            continue
        resumo = str(op.get("resumo") or "").strip()
        if not resumo:
            continue
        usa_stdin = operacao_usa_stdin(op)
        nomes = [
            str(n).strip()
            for n in (op.get("nome"), *(op.get("aliases") or ()))
            if str(n or "").strip()
        ]
        for nome in nomes:
            saida[nome] = {"resumo": resumo, "usa_stdin": usa_stdin}
    return dict(sorted(saida.items()))


def formatar_forma_alvo(forma: Mapping[str, Any]) -> str:
    """Forma de uso concisa de um padrão de `alvo` sem listar opções de erro."""
    partes = [str(a).strip() for a in (forma.get("argumentos") or ()) if str(a or "").strip()]
    for item in forma.get("opcoes") or ():
        if not isinstance(item, Mapping):
            continue
        opcao = str(item.get("opcao") or "").strip()
        valores = [str(v).strip() for v in (item.get("valores") or ()) if str(v or "").strip()]
        if opcao:
            partes.append(" ".join([opcao, *valores]))
    entrada = forma.get("entrada")
    if entrada:
        fmt = str(entrada.get("formato") or "").strip() if isinstance(entrada, Mapping) else ""
        partes.append(f"- (stdin {fmt})" if fmt else "- (stdin)")
    return " ".join(partes)


def _forma_compativel_com_classes(forma: Mapping[str, Any], classes: frozenset[str]) -> bool:
    if not classes:
        return True
    classe_fixa = str(forma.get("classe") or "").strip()
    if classe_fixa:
        return classe_fixa in classes
    entrada = forma.get("entrada")
    if isinstance(entrada, Mapping) and isinstance(entrada.get("listas"), list) and entrada["listas"]:
        listas = [it for it in entrada["listas"] if isinstance(it, Mapping)]
        if any(str(it.get("campo_classe") or "").strip() for it in listas):
            return True
        classes_entrada = {
            str(it.get("classe") or "").strip()
            for it in listas
            if str(it.get("classe") or "").strip()
        }
        if classes_entrada:
            return bool(classes_entrada & classes)
    return True


def formas_de_uso_do_ato(
    formas_ato: Mapping[str, Any] | None,
    alvos: Sequence[str],
) -> list[str]:
    """Formas de uso concisas para um ato com alvo declarado no recorte."""
    if not alvos or not isinstance(formas_ato, Mapping):
        return []
    formas = formas_ato.get("formas")
    if not isinstance(formas, Sequence) or isinstance(formas, (str, bytes)):
        return []
    tem_marcador = any(str(a).strip().startswith("{") and str(a).strip().endswith("}") for a in alvos)
    classes = (
        frozenset()
        if tem_marcador
        else frozenset(str(a).strip().split(":", 1)[0] for a in alvos if str(a or "").strip())
    )
    saida: list[str] = []
    for forma in formas:
        if not isinstance(forma, Mapping) or not _forma_compativel_com_classes(forma, classes):
            continue
        texto = formatar_forma_alvo(forma)
        if texto and texto not in saida:
            saida.append(texto)
    return saida


def formatar_linha_ato(
    ato: str,
    resumo: str,
    fronteira: str = "",
    forma_uso: Sequence[str] = (),
) -> str:
    """Linha determinística de um ato na descrição curta da portinha."""
    if resumo:
        linha = f"{ato}: {resumo}"
        if fronteira:
            linha = f"{linha} — {fronteira}"
    elif fronteira:
        linha = f"{ato}: {fronteira}"
    else:
        linha = ato
    if forma_uso:
        linha = f"{linha} [uso: {' | '.join(forma_uso)}]"
    return linha


def esquema_entrada_portinha(
    nome: str,
    atos: Sequence[str],
    *,
    usa_stdin: bool,
) -> dict[str, Any]:
    """InputSchema podado anunciado pela portinha para um verbo do recorte."""
    atos_limpos = list(dict.fromkeys(str(a).strip() for a in atos if str(a or "").strip()))
    props: dict[str, Any] = {
        "ato": {"type": "string", "enum": atos_limpos},
        "args": {"type": "array", "items": {"type": "string"}},
    }
    if usa_stdin:
        props["stdin"] = {"type": "string"}
    slug = (nome or "verbo").strip() or "verbo"
    return {
        "$schema": JSON_SCHEMA_DRAFT_2020_12,
        "$id": f"{SCHEMA_ID_BASE}/{slug}/{SCHEMA_VERSAO_MAIOR}/input.json",
        "type": "object",
        "additionalProperties": False,
        "properties": props,
        "required": ["ato"],
    }


def compor_ferramentas_anunciadas(
    *,
    atos_por_verbo: Mapping[str, Sequence[str]],
    alvos_por_verbo: Mapping[str, Mapping[str, Sequence[str]]],
    fronteiras_por_verbo: Mapping[str, Mapping[str, str]],
    detalhes_por_verbo: Mapping[str, Mapping[str, Mapping[str, Any]]],
    formas_por_verbo: Mapping[str, Mapping[str, Mapping[str, Any]]],
) -> tuple[list[dict[str, Any]], list[tuple[str, str]]]:
    """Monta `ferramentas_anunciadas` ordenada por verbo e devolve `(ferramentas, atos_sem_resumo)`."""
    ferramentas: list[dict[str, Any]] = []
    faltando: list[tuple[str, str]] = []
    for verbo in sorted(atos_por_verbo):
        atos = sorted({str(a).strip() for a in (atos_por_verbo.get(verbo) or ()) if str(a or "").strip()})
        if not atos:
            continue
        det_verbo = detalhes_por_verbo.get(verbo) or {}
        formas_verbo = formas_por_verbo.get(verbo) or {}
        alvos_verbo = alvos_por_verbo.get(verbo) or {}
        front_verbo = fronteiras_por_verbo.get(verbo) or {}
        linhas_desc: list[str] = []
        atos_meta: list[dict[str, Any]] = []
        aceita_stdin = False
        for ato in atos:
            det = det_verbo.get(ato)
            resumo = str(det.get("resumo") or "").strip() if isinstance(det, Mapping) else ""
            if not resumo:
                faltando.append((verbo, ato))
            usa_stdin = bool(det.get("usa_stdin", False)) if isinstance(det, Mapping) else False
            if usa_stdin:
                aceita_stdin = True
            fronteira = str(front_verbo.get(ato) or "").strip()
            alvos = [str(a).strip() for a in (alvos_verbo.get(ato) or ()) if str(a or "").strip()]
            forma_uso = formas_de_uso_do_ato(formas_verbo.get(ato), alvos)
            linhas_desc.append(formatar_linha_ato(ato, resumo, fronteira, forma_uso))
            atos_meta.append(
                {
                    "ato": ato,
                    "resumo": resumo,
                    "fronteira": fronteira,
                    "alvos": alvos,
                    "forma_uso": forma_uso,
                }
            )
        campos = ["ato", "args", *(["stdin"] if aceita_stdin else [])]
        ferramentas.append(
            {
                "nome": verbo,
                "descricao": "\n".join(linhas_desc),
                "atos": atos_meta,
                "campos": campos,
                "esquema_entrada": esquema_entrada_portinha(verbo, atos, usa_stdin=aceita_stdin),
            }
        )
    return ferramentas, faltando


def payload_mcp_para_tokens(ferramentas: Sequence[Mapping[str, Any]]) -> str:
    """JSON canônico da lista MCP (`name`, `description`, `inputSchema`) para contagem de tokens."""
    if not ferramentas:
        return ""
    lista = [
        {
            "name": str(item["nome"]),
            "description": str(item["descricao"]),
            "inputSchema": item["esquema_entrada"],
        }
        for item in ferramentas
    ]
    return json.dumps(lista, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


__all__ = [
    "JSON_SCHEMA_DRAFT_2020_12",
    "SCHEMA_ID_BASE",
    "SCHEMA_VERSAO_MAIOR",
    "compor_ferramentas_anunciadas",
    "detalhes_por_ato",
    "esquema_entrada_portinha",
    "formatar_forma_alvo",
    "formatar_linha_ato",
    "formas_de_uso_do_ato",
    "operacao_usa_stdin",
    "payload_mcp_para_tokens",
]
