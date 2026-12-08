"""Compilador da projeção `vistas-canal.json` a partir das fichas `vista-de-canal` (#4842).

Valida cada ato declarado por cada vista de canal contra `registro/porta.yaml` e os
manifestos `registro/verbos/<verbo>.yaml`, bloqueia explicitamente `motor trocar` e
verifica consistência entre os verbos declarados em `atos` e a ligação `usa` quando
esta listar interfaces de verbo. Com zero fichas `vista-de-canal`, produz `vistas: {}`
sem barrar a promoção.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

VERSAO_FORMATO_VISTAS_CANAL: int = 1
ATOS_PROIBIDOS_CANAL: frozenset[tuple[str, str]] = frozenset({("motor", "trocar")})
_ATOS_CATALOGO_ESCRITA: frozenset[str] = frozenset({"escrever", "apagar", "despachar"})


class ErroCompilacaoVistasCanal(RuntimeError):
    """Recusa fechada na compilação de vistas de canal (saída 4 na promoção)."""


def _slug_da_ficha(ficha: Mapping[str, Any], prefixo: str) -> str:
    slug = str(ficha.get("slug") or "").strip()
    if slug:
        return slug.removeprefix(f"{prefixo}:")
    chave = str(ficha.get("chave") or "").strip()
    if chave:
        return chave.removeprefix(f"{prefixo}:")
    return ""


def _primeiro_campo(ficha: Mapping[str, Any], *nomes: str, padrao: Any = None) -> Any:
    fontes: list[Mapping[str, Any]] = [ficha]
    for sub in ("dados", "propriedades"):
        bloco = ficha.get(sub)
        if isinstance(bloco, Mapping):
            fontes.append(bloco)
    for fonte in fontes:
        for nome in nomes:
            if nome in fonte and fonte[nome] is not None:
                return fonte[nome]
    return padrao


def _escalar(valor: Any, padrao: str = "") -> str:
    if isinstance(valor, list):
        valor = valor[0] if valor else None
    if valor is None:
        return padrao
    return str(valor).strip()


def _alvos_ligacao(ficha: Mapping[str, Any], nome: str) -> list[str]:
    ligs = ficha.get("ligacoes")
    if not isinstance(ligs, Mapping):
        return []
    bruto = ligs.get(nome)
    if bruto is None and isinstance(ligs.get("saida"), Mapping):
        bruto = ligs["saida"].get(nome)
    if bruto is None:
        return []
    itens = bruto if isinstance(bruto, list) else [bruto]
    alvos: list[str] = []
    for elem in itens:
        if isinstance(elem, str) and elem.strip():
            alvos.append(elem.strip())
        elif isinstance(elem, Mapping):
            alvo = str(elem.get("alvo") or elem.get("chave") or "").strip()
            if alvo:
                alvos.append(alvo)
    return alvos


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


def _carregar_operacoes_verbo(
    arvore_harness: Path,
    verbo: str,
    cache: dict[str, dict[str, dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    if verbo in cache:
        return cache[verbo]
    arq = arvore_harness / "registro" / "verbos" / f"{verbo}.yaml"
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
        nome = str(op.get("nome") or "").strip()
        if not nome:
            continue
        sub_raw = op.get("subcomandos")
        subcomandos = (
            frozenset(str(s).strip() for s in sub_raw if str(s).strip())
            if isinstance(sub_raw, Sequence) and not isinstance(sub_raw, (str, bytes))
            else frozenset()
        )
        if "escrita" in op:
            eh_escrita = bool(op["escrita"])
        elif str(op.get("modo") or "").strip().lower() == "escrita":
            eh_escrita = True
        else:
            eh_escrita = (
                str(op.get("ato_catalogo") or "").strip().lower()
                in _ATOS_CATALOGO_ESCRITA
            )
        info = {"nome": nome, "escrita": eh_escrita, "subcomandos": subcomandos}
        indice[nome] = info
        aliases = op.get("aliases")
        if isinstance(aliases, Sequence) and not isinstance(aliases, (str, bytes)):
            for alias_raw in aliases:
                alias = str(alias_raw or "").strip()
                if alias:
                    indice[alias] = info
    cache[verbo] = indice
    return indice


def _parsear_ato_bruto(
    item: Any, chave_ficha: str
) -> tuple[str, str, str | None]:
    if isinstance(item, str):
        tokens = item.strip().split()
        if len(tokens) < 2 or len(tokens) > 3:
            raise ErroCompilacaoVistasCanal(
                f"{chave_ficha}: declaração de ato fora da forma {item!r} "
                "(esperado '<verbo> <ato> [<subcomando>]')"
            )
        return tokens[0], tokens[1], (tokens[2] if len(tokens) == 3 else None)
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
    tela_val = telas[0] if telas else _escalar(_primeiro_campo(ficha, "tela", padrao=""))
    if tela_val and not tela_val.startswith("tela:"):
        tela_val = f"tela:{tela_val}"

    canais = _alvos_ligacao(ficha, "atende-em")
    canal_val = canais[0] if canais else _escalar(_primeiro_campo(ficha, "canal", padrao=""))
    if canal_val and not canal_val.startswith("canal:"):
        canal_val = f"canal:{canal_val}"

    return (tela_val or None), (canal_val or None)


def _compilar_uma_vista(
    ficha: Mapping[str, Any],
    *,
    arvore_harness: Path,
    verbos_porta: frozenset[str],
    cache_ops: dict[str, dict[str, dict[str, Any]]],
) -> tuple[str, dict[str, Any]] | None:
    slug = _slug_da_ficha(ficha, "vista-de-canal")
    if not slug:
        return None
    chave_ficha = str(ficha.get("chave") or f"vista-de-canal:{slug}").strip()
    tela, canal = _resolver_tela_e_canal(ficha)
    verbos_usa = _verbos_em_usa(ficha)

    atos_brutos = _primeiro_campo(
        ficha, "atos", "atos-declarados", "atos_declarados", padrao=[]
    )
    if atos_brutos is None:
        atos_lista: list[Any] = []
    elif isinstance(atos_brutos, str):
        atos_lista = [atos_brutos]
    elif isinstance(atos_brutos, Sequence):
        atos_lista = list(atos_brutos)
    else:
        raise ErroCompilacaoVistasCanal(
            f"{chave_ficha}: propriedade `atos` deve ser lista"
        )

    vistos: set[tuple[str, str, str | None]] = set()
    atos_norm: list[dict[str, Any]] = []
    for item in atos_lista:
        verbo, ato, subcomando = _parsear_ato_bruto(item, chave_ficha)
        if (verbo, ato) in ATOS_PROIBIDOS_CANAL:
            raise ErroCompilacaoVistasCanal(
                f"{chave_ficha}: ato proibido em vistas de canal: `{verbo} {ato}`"
            )
        if verbo not in verbos_porta:
            raise ErroCompilacaoVistasCanal(
                f"{chave_ficha}: verbo {verbo!r} ausente em registro/porta.yaml"
            )
        if verbos_usa and verbo not in verbos_usa:
            raise ErroCompilacaoVistasCanal(
                f"{chave_ficha}: verbo {verbo!r} declarado em `atos` sem ligação "
                f"correspondente em `usa` ({sorted(verbos_usa)})"
            )
        ops = _carregar_operacoes_verbo(arvore_harness, verbo, cache_ops)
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
        tupla = (verbo, ato, subcomando)
        if tupla in vistos:
            continue
        vistos.add(tupla)
        atos_norm.append(
            {
                "verbo": verbo,
                "ato": ato,
                "subcomando": subcomando,
                "escrita": bool(op_info["escrita"]),
            }
        )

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
    verbos_porta = _carregar_verbos_porta(arvore)
    cache_ops: dict[str, dict[str, dict[str, Any]]] = {}
    vistas: dict[str, dict[str, Any]] = {}

    for ficha in fichas_vistas:
        item = _compilar_uma_vista(
            ficha,
            arvore_harness=arvore,
            verbos_porta=verbos_porta,
            cache_ops=cache_ops,
        )
        if item is None:
            continue
        slug, dados = item
        if slug in vistas:
            raise ErroCompilacaoVistasCanal(
                f"vista-de-canal:{slug}: ficha duplicada na compilação"
            )
        vistas[slug] = dados

    return {"vistas": dict(sorted(vistas.items()))}
