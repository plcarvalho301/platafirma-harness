"""Compilador da projeção `vistas-canal.json` a partir das fichas `vista-de-canal` (#4842).

Valida cada ato declarado por cada vista de canal contra `registro/porta.yaml` e os
manifestos `registro/verbos/<verbo>.yaml`, bloqueia explicitamente `motor trocar` e
verifica consistência entre os verbos declarados em `atos` e a ligação `usa` quando
esta listar interfaces de verbo. Com zero fichas `vista-de-canal`, produz `vistas: {}`
sem barrar a promoção.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .compilador import (
    _alvos_ligacao,
    _escalar,
    _primeiro_campo,
    _slug_da_ficha,
)

VERSAO_FORMATO_VISTAS_CANAL: int = 1
ATOS_PROIBIDOS_CANAL: frozenset[tuple[str, str]] = frozenset({("motor", "trocar")})
_ATOS_CATALOGO_ESCRITA: frozenset[str] = frozenset({"escrever", "apagar", "despachar"})
_MIN_TOKENS_ATO = 2
_MAX_TOKENS_ATO = 3


class ErroCompilacaoVistasCanal(RuntimeError):
    """Recusa fechada na compilação de vistas de canal (saída 4 na promoção)."""


@dataclass(frozen=True, slots=True)
class _CtxValidacaoVista:
    arvore_harness: Path
    verbos_porta: frozenset[str]
    cache_ops: dict[str, dict[str, dict[str, Any]]]


def _carregar_verbos_porta(arvore_harness: Path) -> frozenset[str]:
    arq = arvore_harness / "registro" / "porta.yaml"
    try:
        doc = yaml.safe_load(arq.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ErroCompilacaoVistasCanal(
            f"registro/porta.yaml ilegível em {arq}: {exc}"
        ) from exc
    if not isinstance(doc, Mapping) or not isinstance(doc.get("verbos"), Mapping):
        raise ErroCompilacaoVistasCanal(
            f"registro/porta.yaml inválido em {arq}: mapa `verbos` ausente"
        )
    return frozenset(str(k).strip() for k in doc["verbos"] if str(k).strip())


def _classificar_modo_operacao(op: Mapping[str, Any]) -> tuple[bool, str]:
    modo_raw = str(op.get("modo") or "").strip().lower()
    if modo_raw == "leitura|escrita":
        return False, "leitura|escrita"
    if "escrita" in op:
        eh_escrita = bool(op["escrita"])
        return eh_escrita, ("escrita" if eh_escrita else "leitura")
    if modo_raw in {"escrita", "leitura"}:
        return (modo_raw == "escrita"), modo_raw
    eh_escrita = str(op.get("ato_catalogo") or "").strip().lower() in _ATOS_CATALOGO_ESCRITA
    return eh_escrita, ("escrita" if eh_escrita else "leitura")


def _extrair_info_operacao(op: Mapping[str, Any]) -> tuple[str, dict[str, Any], list[str]] | None:
    nome = str(op.get("nome") or "").strip()
    if not nome:
        return None
    sub_raw = op.get("subcomandos")
    subcomandos = (
        frozenset(str(s).strip() for s in sub_raw if str(s).strip())
        if isinstance(sub_raw, Sequence) and not isinstance(sub_raw, (str, bytes))
        else frozenset()
    )
    eh_escrita, modo = _classificar_modo_operacao(op)
    aliases_raw = op.get("aliases")
    aliases = (
        [str(a).strip() for a in aliases_raw if str(a or "").strip()]
        if isinstance(aliases_raw, Sequence) and not isinstance(aliases_raw, (str, bytes))
        else []
    )
    return (
        nome,
        {"nome": nome, "escrita": eh_escrita, "modo": modo, "subcomandos": subcomandos},
        aliases,
    )


def _carregar_operacoes_verbo(
    ctx: _CtxValidacaoVista,
    verbo: str,
) -> dict[str, dict[str, Any]]:
    if verbo in ctx.cache_ops:
        return ctx.cache_ops[verbo]
    arq = ctx.arvore_harness / "registro" / "verbos" / f"{verbo}.yaml"
    if not arq.is_file():
        raise ErroCompilacaoVistasCanal(
            f"verbo {verbo!r} sem manifesto em registro/verbos/{verbo}.yaml"
        )
    try:
        doc = yaml.safe_load(arq.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ErroCompilacaoVistasCanal(
            f"registro/verbos/{verbo}.yaml ilegível: {exc}"
        ) from exc
    ops_raw = doc.get("operacoes") if isinstance(doc, Mapping) else None
    if not isinstance(ops_raw, Sequence) or isinstance(ops_raw, (str, bytes)):
        raise ErroCompilacaoVistasCanal(
            f"registro/verbos/{verbo}.yaml sem lista `operacoes`"
        )
    indice: dict[str, dict[str, Any]] = {}
    for op in ops_raw:
        if not isinstance(op, Mapping):
            continue
        extraido = _extrair_info_operacao(op)
        if extraido is None:
            continue
        nome, info, aliases = extraido
        indice[nome] = info
        for alias in aliases:
            indice[alias] = info
    ctx.cache_ops[verbo] = indice
    return indice


def _parsear_ato_bruto(item: Any, chave_ficha: str) -> tuple[str, str, str | None]:
    if isinstance(item, str):
        tokens = item.strip().split()
        if len(tokens) < _MIN_TOKENS_ATO or len(tokens) > _MAX_TOKENS_ATO:
            raise ErroCompilacaoVistasCanal(
                f"{chave_ficha}: declaração de ato fora da forma {item!r} "
                "(esperado '<verbo> <ato> [<subcomando>]')"
            )
        sub = tokens[2] if len(tokens) == _MAX_TOKENS_ATO else None
        return tokens[0], tokens[1], sub
    if isinstance(item, Mapping):
        verbo = str(item.get("verbo") or "").strip()
        ato = str(item.get("ato") or "").strip()
        sub_raw = item.get("subcomando")
        sub = str(sub_raw).strip() if sub_raw not in (None, "") else None
        if not verbo or not ato:
            raise ErroCompilacaoVistasCanal(
                f"{chave_ficha}: ato estruturado exige `verbo` e `ato` não vazios ({item!r})"
            )
        return verbo, ato, sub
    raise ErroCompilacaoVistasCanal(
        f"{chave_ficha}: item de `atos` inválido ({type(item).__name__})"
    )


def _verbos_em_usa(ficha: Mapping[str, Any]) -> frozenset[str]:
    verbos: set[str] = set()
    for alvo in _alvos_ligacao(ficha, "usa"):
        if alvo.startswith("interface-de-verbo:"):
            slug = alvo.removeprefix("interface-de-verbo:").strip()
            if slug:
                verbos.add(slug)
        elif alvo.startswith("verbo:"):
            slug = alvo.removeprefix("verbo:").strip()
            if slug:
                verbos.add(slug)
    return frozenset(verbos)


def _resolver_tela_e_canal(ficha: Mapping[str, Any]) -> tuple[str | None, str | None]:
    telas = [
        a
        for a in (_alvos_ligacao(ficha, "faz-parte-de") + _alvos_ligacao(ficha, "publicada-em"))
        if a.startswith("tela:")
    ]
    tela_val = (
        telas[0]
        if telas
        else str(_escalar(_primeiro_campo(ficha, "tela", padrao=""), "") or "").strip()
    )
    if tela_val and not tela_val.startswith("tela:"):
        tela_val = f"tela:{tela_val}"

    canais = _alvos_ligacao(ficha, "atende-em")
    canal_val = (
        canais[0]
        if canais
        else str(_escalar(_primeiro_campo(ficha, "canal", padrao=""), "") or "").strip()
    )
    if canal_val and not canal_val.startswith("canal:"):
        canal_val = f"canal:{canal_val}"

    return (tela_val or None), (canal_val or None)


def _extrair_lista_atos(ficha: Mapping[str, Any], chave_ficha: str) -> list[Any]:
    atos_brutos = _primeiro_campo(
        ficha, "atos", "atos-declarados", "atos_declarados", padrao=[]
    )
    if atos_brutos is None:
        return []
    if isinstance(atos_brutos, str):
        return [atos_brutos]
    if isinstance(atos_brutos, Sequence):
        return list(atos_brutos)
    raise ErroCompilacaoVistasCanal(f"{chave_ficha}: propriedade `atos` deve ser lista")


def _validar_ato_vista(
    ctx: _CtxValidacaoVista,
    chave_ficha: str,
    verbos_usa: frozenset[str],
    tupla: tuple[str, str, str | None],
) -> dict[str, Any]:
    verbo, ato, subcomando = tupla
    if (verbo, ato) in ATOS_PROIBIDOS_CANAL:
        raise ErroCompilacaoVistasCanal(
            f"{chave_ficha}: ato proibido em vistas de canal: `{verbo} {ato}`"
        )
    if verbo not in ctx.verbos_porta:
        raise ErroCompilacaoVistasCanal(
            f"{chave_ficha}: verbo {verbo!r} ausente em registro/porta.yaml"
        )
    if verbos_usa and verbo not in verbos_usa:
        raise ErroCompilacaoVistasCanal(
            f"{chave_ficha}: verbo {verbo!r} declarado em `atos` sem ligação "
            f"correspondente em `usa` ({sorted(verbos_usa)})"
        )
    ops = _carregar_operacoes_verbo(ctx, verbo)
    op_info = ops.get(ato)
    if op_info is None:
        raise ErroCompilacaoVistasCanal(
            f"{chave_ficha}: ato {ato!r} inexistente em registro/verbos/{verbo}.yaml"
        )
    if subcomando is not None and subcomando not in op_info["subcomandos"]:
        raise ErroCompilacaoVistasCanal(
            f"{chave_ficha}: subcomando {subcomando!r} inexistente em "
            f"registro/verbos/{verbo}.yaml ({verbo} {ato})"
        )
    entrada = {
        "verbo": verbo,
        "ato": ato,
        "subcomando": subcomando,
        "escrita": bool(op_info["escrita"]),
    }
    if op_info.get("modo") == "leitura|escrita":
        entrada["modo"] = "leitura|escrita"
    return entrada


def _compilar_uma_vista(
    ficha: Mapping[str, Any],
    ctx: _CtxValidacaoVista,
) -> tuple[str, dict[str, Any]] | None:
    slug = _slug_da_ficha(ficha, "vista-de-canal")
    if not slug:
        return None
    chave_ficha = str(ficha.get("chave") or f"vista-de-canal:{slug}").strip()
    tela, canal = _resolver_tela_e_canal(ficha)
    verbos_usa = _verbos_em_usa(ficha)
    atos_lista = _extrair_lista_atos(ficha, chave_ficha)

    vistos: set[tuple[str, str, str | None]] = set()
    atos_norm: list[dict[str, Any]] = []
    for item in atos_lista:
        tupla = _parsear_ato_bruto(item, chave_ficha)
        entrada = _validar_ato_vista(ctx, chave_ficha, verbos_usa, tupla)
        if tupla not in vistos:
            vistos.add(tupla)
            atos_norm.append(entrada)

    atos_norm.sort(key=lambda a: (a["verbo"], a["ato"], a["subcomando"] or ""))
    return slug, {
        "ficha": chave_ficha,
        "tela": tela,
        "canal": canal,
        "atos": atos_norm,
    }


def compilar_vistas_canal(
    fichas_vistas: Sequence[Mapping[str, Any]],
    *,
    arvore_harness: Path | str,
) -> dict[str, Any]:
    """Compila e valida a lista fechada de atos das vistas de canal."""
    arvore = Path(arvore_harness)
    ctx = _CtxValidacaoVista(
        arvore_harness=arvore,
        verbos_porta=_carregar_verbos_porta(arvore),
        cache_ops={},
    )
    vistas: dict[str, dict[str, Any]] = {}

    for ficha in fichas_vistas:
        item = _compilar_uma_vista(ficha, ctx)
        if item is None:
            continue
        slug, dados = item
        if slug in vistas:
            raise ErroCompilacaoVistasCanal(
                f"vista-de-canal:{slug}: ficha duplicada na compilação"
            )
        vistas[slug] = dados

    return {"vistas": dict(sorted(vistas.items()))}
