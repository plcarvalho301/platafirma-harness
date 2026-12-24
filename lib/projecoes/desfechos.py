"""Compilação do retrato imutável de desfechos (`projecoes/current/desfechos.json`).

Cruza as fichas de situação e de parada da Olaria com o catálogo comum
(`registro/atos.yaml`) e os registros dos verbos compilados. Confere cada arquivo
contra o esquema dele, com leitor YAML que recusa chave duplicada, e resolve cada
código nesta ordem:

1. situação apontada pelo código (saída, quem resolve, frase, gatilho e parada);
2. código comum em `registro/atos.yaml`;
3. código próprio no registro do verbo;
4. sobrescrita por ato no registro do verbo.
"""
from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jsonschema
import referencing
import referencing.jsonschema
import yaml

from .compilador import (
    VERBOS_COM_GATILHO,
    _alvos_ligacao,
    _escalar,
    _primeiro_campo,
    _slug_da_ficha,
)

CLASSES_SAIDA_ORDEM: tuple[str, ...] = (
    "fez",
    "engano",
    "erro",
    "quebra",
    "bloqueio",
    "indeterminavel",
)
CLASSE_PARA_SAIDA: dict[str, int] = {slug: idx for idx, slug in enumerate(CLASSES_SAIDA_ORDEM)}
FRASE_CONTROLE_PROIBIDA: str = "corrija e tente novamente"
SITUACAO_SEM_SAIDA: str = "nao-rodou"
_QUEM_RESOLVE = frozenset({"cadeira", "dono", "casa", "ninguem"})
_FATOS_DE_TODA_CHAMADA = frozenset({"verbo", "ato", "operacao"})
_CAMPOS_TEXTO = ("regra", "diagnostico", "cura", "proximo")
_CAMPOS_MOLDE: dict[str, type] = {"fatos": dict, "traduz": list, "base_basta": list, "moldes": list}
_CAMPOS_POR_ATO = (
    "situacao",
    "saida",
    "classe_saida",
    "quem_resolve",
    "dispara",
    "frase",
    "gatilho_de_retorno",
    *_CAMPOS_TEXTO,
)
_RE_COMANDO_VERBO = re.compile(r"^[a-z][a-z0-9_-]*$")
_RE_MARCADOR = re.compile(r"\{([a-zA-Z0-9_-]+)\}")
_RE_CHAVES_EXTRAS = re.compile(r"'([^']+)'")

_CAMINHO_ATOS = Path("registro/atos.yaml")
_CAMINHO_FLUXOS = Path("registro/fluxos")
_CAMINHO_ESQUEMA_ATOS = Path("registro/esquemas/atos.schema.json")
_CAMINHO_ESQUEMA_VERBO = Path("registro/esquemas/atendente.schema.json")
_CAMINHO_ESQUEMA_MOLDE = Path("registro/esquemas/desfechante/molde/v1.schema.json")
_CAMINHO_ESQUEMA_PROJECAO = Path("registro/esquemas/projecao-desfechos.schema.json")


class ErroCompilacaoDesfechos(RuntimeError):
    """Recusa fechada na compilação de desfechos apontando arquivo e chave."""

    def __init__(self, erros: Sequence[str]) -> None:
        self.erros = tuple(erros)
        super().__init__("; ".join(self.erros))


@dataclass(frozen=True, slots=True)
class AvisoDesfecho:
    """Aviso informativo apurado na compilação (não bloqueia a promoção)."""

    codigo: str
    verbo: str
    lugar: str
    detalhe: str

    def como_dict(self) -> dict[str, str]:
        return {
            "codigo": self.codigo,
            "verbo": self.verbo,
            "lugar": self.lugar,
            "detalhe": self.detalhe,
        }


@dataclass(frozen=True, slots=True)
class Situacao:
    """Ficha de situação lida da Olaria."""

    slug: str
    classe_saida: str | None
    quem_resolve: str
    frase: str
    gatilho: str
    paradas: tuple[str, ...]

    def como_dict(self) -> dict[str, Any]:
        return {
            "classe_saida": self.classe_saida,
            "saida": CLASSE_PARA_SAIDA[self.classe_saida] if self.classe_saida else None,
            "quem_resolve": self.quem_resolve,
            "frase": self.frase,
            "gatilho_de_retorno": self.gatilho,
            "dispara": list(self.paradas),
        }


@dataclass(frozen=True, slots=True)
class _Contexto:
    arvore: Path
    situacoes: Mapping[str, Situacao]
    paradas: frozenset[str]
    verbos: frozenset[str]
    esquemas: referencing.Registry


@dataclass(slots=True)
class _Tabela:
    """Códigos resolvidos de um escopo (`comum` ou um verbo), com erros e avisos."""

    ctx: _Contexto
    escopo: str
    rel: str
    codigos: dict[str, dict[str, Any]] = field(default_factory=dict)
    gerais: set[str] = field(default_factory=set)
    operacoes: dict[str, str] = field(default_factory=dict)
    avisos: list[AvisoDesfecho] = field(default_factory=list)
    erros: list[str] = field(default_factory=list)

    def recusar(self, onde: str, detalhe: str) -> None:
        self.erros.append(f"{self.rel}:{onde}: {detalhe}")


class _CarregadorYamlEstrito(yaml.SafeLoader):
    """Leitor YAML que recusa chaves duplicadas no mesmo mapeamento."""


def _construir_mapa_sem_duplicata(
    loader: _CarregadorYamlEstrito,
    node: yaml.MappingNode,
) -> dict[Any, Any]:
    mapa: dict[Any, Any] = {}
    for chave_node, valor_node in node.value:
        chave = loader.construct_object(chave_node)
        if chave in mapa:
            linha = chave_node.start_mark.line + 1
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"chave duplicada {chave!r} na linha {linha}",
                chave_node.start_mark,
            )
        mapa[chave] = loader.construct_object(valor_node, deep=True)
    return mapa


_CarregadorYamlEstrito.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construir_mapa_sem_duplicata,
)


def _carregar_yaml_estrito(arvore: Path, rel: Path) -> Any:
    try:
        texto = (arvore / rel).read_text(encoding="utf-8")
        return yaml.load(texto, Loader=_CarregadorYamlEstrito)  # noqa: S506
    except OSError as exc:
        raise ErroCompilacaoDesfechos([f"{rel}: arquivo ausente ou ilegível: {exc}"]) from exc
    except yaml.YAMLError as exc:
        raise ErroCompilacaoDesfechos([f"{rel}: YAML inválido: {exc}"]) from exc


def _carregar_esquema_json(arvore: Path, rel: Path) -> dict[str, Any]:
    try:
        dados = json.loads((arvore / rel).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ErroCompilacaoDesfechos([f"{rel}: esquema ausente ou inválido: {exc}"]) from exc
    if not isinstance(dados, dict):
        raise ErroCompilacaoDesfechos([f"{rel}: raiz do esquema deve ser objeto"])
    return dados


def _ponteiro(partes: Sequence[Any]) -> str:
    return "/" + "/".join(str(p) for p in partes)


def _traduzir_erro_esquema(rel: str, erro: jsonschema.ValidationError) -> list[str]:
    trilha = list(erro.absolute_path)
    if erro.validator in ("additionalProperties", "unevaluatedProperties") and erro.validator_value is False:
        extras = _RE_CHAVES_EXTRAS.findall(erro.message)
        return [f"{rel}:{_ponteiro([*trilha, ch])}: chave não permitida {ch!r}" for ch in extras]
    if erro.validator == "required":
        return [f"{rel}:{_ponteiro(trilha)}: campo obrigatório ausente ({erro.message})"]
    if erro.validator in ("oneOf", "anyOf"):
        return [f"{rel}:{_ponteiro(trilha)}: entrada fora das formas aceitas pelo esquema"]
    return [f"{rel}:{_ponteiro(trilha)}: {erro.message}"]


def _conferir_esquema(
    rel: str,
    instancia: Any,
    esquema: Mapping[str, Any],
    esquemas: referencing.Registry,
) -> list[str]:
    validador = jsonschema.Draft202012Validator(dict(esquema), registry=esquemas)
    achados = sorted(validador.iter_errors(instancia), key=lambda e: [str(p) for p in e.absolute_path])
    # A raiz fecha por additionalProperties e por unevaluatedProperties: a mesma chave sai uma vez só.
    return list(dict.fromkeys(m for erro in achados for m in _traduzir_erro_esquema(rel, erro)))


def _registro_de_esquemas(arvore: Path) -> referencing.Registry:
    molde = _carregar_esquema_json(arvore, _CAMINHO_ESQUEMA_MOLDE)
    recurso = referencing.jsonschema.DRAFT202012.create_resource(molde)
    return referencing.Registry().with_resource(str(molde.get("$id") or ""), recurso)


def conferir_documento(arvore_harness: Path | str, documento: Mapping[str, Any]) -> None:
    """Recusa o retrato pronto que não cumpre o esquema da projeção."""
    esquema = _carregar_esquema_json(Path(arvore_harness), _CAMINHO_ESQUEMA_PROJECAO)
    erros = _conferir_esquema("desfechos.json", documento, esquema, referencing.Registry())
    if erros:
        raise ErroCompilacaoDesfechos(erros)


def _ler_situacoes(
    fichas: Sequence[Mapping[str, Any]],
    paradas: frozenset[str],
) -> dict[str, Situacao]:
    """Traduz as fichas de `situacao` da Olaria e recusa a que não serve de fonte."""
    erros: list[str] = []
    situacoes: dict[str, Situacao] = {}
    for ficha in fichas:
        slug = _slug_da_ficha(ficha, "situacao")
        if not slug:
            continue
        classe = str(_escalar(_primeiro_campo(ficha, "classe-de-saida")) or "").strip()
        sit = Situacao(
            slug=slug,
            classe_saida=classe or None,
            quem_resolve=str(_escalar(_primeiro_campo(ficha, "quem-resolve")) or "").strip(),
            frase=str(_escalar(_primeiro_campo(ficha, "frase")) or "").strip(),
            gatilho=str(_escalar(_primeiro_campo(ficha, "gatilho-de-retorno")) or "").strip(),
            paradas=tuple(sorted(a for a in _alvos_ligacao(ficha, "dispara") if a.startswith("parada:"))),
        )
        situacoes[slug] = sit
        onde = f"situacao:{slug}"
        sem_saida = slug == SITUACAO_SEM_SAIDA
        if sem_saida != (sit.classe_saida is None) or (classe and classe not in CLASSE_PARA_SAIDA):
            erros.append(f"{onde}: classe-de-saida inválida: {classe!r}")
        if sit.quem_resolve not in _QUEM_RESOLVE:
            erros.append(f"{onde}: quem-resolve inválido: {sit.quem_resolve!r}")
        if not sit.frase:
            erros.append(f"{onde}: frase ausente")
        if not sit.gatilho and not sem_saida:
            erros.append(f"{onde}: gatilho-de-retorno ausente")
        erros.extend(f"{onde}: parada inexistente: {p!r}" for p in sit.paradas if p not in paradas)
    if erros:
        raise ErroCompilacaoDesfechos(erros)
    return dict(sorted(situacoes.items()))


def _textos(valor: Any) -> Iterator[str]:
    if isinstance(valor, str):
        yield valor
    elif isinstance(valor, Mapping):
        for sub in valor.values():
            yield from _textos(sub)
    elif isinstance(valor, list):
        for sub in valor:
            yield from _textos(sub)


def _conferir_moldes(tab: _Tabela, onde: str, entrada: Mapping[str, Any]) -> None:
    declarados = set(entrada["fatos"])
    vistos: set[str] = set()
    for idx, molde in enumerate(entrada["moldes"]):
        if not isinstance(molde, Mapping):
            continue
        aqui = f"{onde}/moldes/{idx}"
        ident = str(molde.get("id") or "")
        if ident in vistos:
            tab.recusar(f"{aqui}/id", f"molde duplicado {ident!r}")
        vistos.add(ident)
        exigidos = {str(f) for f in molde.get("exige_fatos") or ()}
        partes = [molde.get(campo) for campo in ("onde", "regra", "cura", "proximo")]
        usados = {m for texto in _textos(partes) for m in _RE_MARCADOR.findall(texto)}
        faltam = sorted((exigidos | usados - _FATOS_DE_TODA_CHAMADA) - declarados)
        if faltam:
            tab.recusar(aqui, f"fato usado no molde sem declaração em fatos: {', '.join(faltam)}")
        if FRASE_CONTROLE_PROIBIDA in str(molde.get("cura") or "").lower():
            tab.recusar(f"{aqui}/cura", f"frase de controle proibida ({FRASE_CONTROLE_PROIBIDA!r})")


def _avisar_proximo(tab: _Tabela, codigo: str, proximo: str) -> None:
    primeiro = (proximo.split() or [""])[0]
    if _RE_COMANDO_VERBO.fullmatch(primeiro) and primeiro not in tab.ctx.verbos:
        tab.avisos.append(
            AvisoDesfecho(
                codigo="proximo-verbo-fora-dos-nove",
                verbo=tab.escopo,
                lugar=f"{tab.rel}#{codigo}/proximo",
                detalhe=f"proximo aponta verbo fora dos nove compilados: {primeiro!r} ({proximo.strip()})",
            )
        )


def _resolver_situacao(
    tab: _Tabela,
    onde: str,
    item: Mapping[str, Any],
    base: Mapping[str, Any] | None,
) -> Situacao | None:
    slug = item.get("situacao") or (base["situacao"] if base is not None else None)
    if not slug:
        tab.recusar(f"{onde}/situacao", "código sem situação")
        return None
    sit = tab.ctx.situacoes.get(str(slug))
    if sit is None:
        tab.recusar(f"{onde}/situacao", f"situação inexistente na Olaria: {slug!r}")
        return None
    if sit.classe_saida is None:
        tab.recusar(f"{onde}/situacao", f"{slug!r} vale só para item de lote e não recebe código")
        return None
    saida = CLASSE_PARA_SAIDA[sit.classe_saida]
    if item.get("classe_saida", sit.classe_saida) != sit.classe_saida or item.get("saida", saida) != saida:
        tab.recusar(onde, f"saída declarada diverge da situação {slug!r} ({sit.classe_saida}, {saida})")
        return None
    return sit


def _resolver_parada(
    tab: _Tabela,
    onde: str,
    item: Mapping[str, Any],
    base: Mapping[str, Any] | None,
    sit: Situacao,
) -> str | None:
    aqui = f"{onde}/dispara"
    if "dispara" in item:
        parada = item["dispara"]
    elif base is not None and base["situacao"] == sit.slug:
        parada = base["dispara"]
    elif len(sit.paradas) > 1:
        tab.recusar(aqui, f"a situação {sit.slug!r} admite {', '.join(sit.paradas)}; o código precisa dizer qual")
        return None
    else:
        parada = sit.paradas[0] if sit.paradas else None

    if parada is None:
        if sit.classe_saida == "bloqueio":
            tab.recusar(aqui, "saída 4 exige parada")
    elif parada not in tab.ctx.paradas:
        tab.recusar(aqui, f"parada inexistente na Olaria: {parada!r}")
    elif parada not in sit.paradas:
        tab.recusar(aqui, f"a situação {sit.slug!r} não dispara {parada!r}")
    return parada


def _resolver_item(
    tab: _Tabela,
    onde: str,
    item: Mapping[str, Any],
    base: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Resolve uma entrada; o que ela não declara vem da base e, na falta dela, da situação."""
    sit = _resolver_situacao(tab, onde, item, base)
    if sit is None or sit.classe_saida is None:
        return None
    if FRASE_CONTROLE_PROIBIDA in str(item.get("cura") or "").lower():
        tab.recusar(f"{onde}/cura", f"frase de controle proibida ({FRASE_CONTROLE_PROIBIDA!r})")
    codigo = str(item.get("codigo") or "")
    herda_frase = base is not None and base["situacao"] == sit.slug
    entrada: dict[str, Any] = {
        "codigo": codigo,
        "escopo": base["escopo"] if base is not None else tab.escopo,
        "situacao": sit.slug,
        "saida": CLASSE_PARA_SAIDA[sit.classe_saida],
        "classe_saida": sit.classe_saida,
        "quem_resolve": sit.quem_resolve,
        "dispara": _resolver_parada(tab, onde, item, base, sit),
        "frase": str(item.get("frase") or (base["frase"] if base is not None and herda_frase else sit.frase)),
        "gatilho_de_retorno": sit.gatilho,
    }
    for campo in _CAMPOS_TEXTO:
        entrada[campo] = str(item[campo]) if campo in item else (base[campo] if base is not None else "")
    for campo, tipo in _CAMPOS_MOLDE.items():
        entrada[campo] = tipo(item[campo]) if campo in item else (base[campo] if base is not None else tipo())
    _conferir_moldes(tab, onde, entrada)
    _avisar_proximo(tab, codigo, entrada["proximo"])
    return entrada


def _registrar_por_ato(tab: _Tabela, onde: str, item: Mapping[str, Any], entrada: Mapping[str, Any]) -> None:
    codigo = entrada["codigo"]
    por_ato = tab.codigos.setdefault(codigo, {**entrada, "por_ato": {}})["por_ato"]
    campos = (*_CAMPOS_POR_ATO, *(c for c in _CAMPOS_MOLDE if c in item))
    for ato in item["atos"]:
        if ato in por_ato:
            tab.recusar(f"{onde}/atos", f"sobrescrita duplicada de {codigo!r} para ato {ato!r}")
        else:
            por_ato[ato] = {campo: entrada[campo] for campo in campos}


def _registrar_geral(
    tab: _Tabela,
    onde: str,
    entrada: Mapping[str, Any],
    comuns: Mapping[str, Mapping[str, Any]],
) -> None:
    codigo = entrada["codigo"]
    if codigo in tab.gerais:
        tab.recusar(f"{onde}/codigo", f"entrada geral duplicada para {codigo!r}")
        return
    if codigo in comuns and entrada["dispara"] == comuns[codigo]["dispara"]:
        tab.avisos.append(
            AvisoDesfecho(
                codigo="codigo-comum-repetido",
                verbo=tab.escopo,
                lugar=f"{tab.rel}#{onde}",
                detalhe=f"código comum {codigo!r} repetido em {tab.escopo} sem sobrescrita de ato ou destino",
            )
        )
    tab.gerais.add(codigo)
    tab.codigos[codigo] = {**entrada, "por_ato": {}}


def _processar_codigos(
    tab: _Tabela,
    raiz: str,
    itens: Sequence[Mapping[str, Any]],
    comuns: Mapping[str, Mapping[str, Any]],
) -> None:
    # As entradas gerais entram antes das sobrescritas por ato, que partem delas.
    for idx, item in sorted(enumerate(itens), key=lambda par: bool(par[1].get("atos"))):
        onde = f"/{raiz}/{idx}"
        codigo = str(item["codigo"])
        base = tab.codigos.get(codigo) if item.get("atos") else None
        entrada = _resolver_item(tab, onde, item, base or comuns.get(codigo))
        if entrada is None:
            continue
        if item.get("atos"):
            _registrar_por_ato(tab, onde, item, entrada)
        else:
            _registrar_geral(tab, onde, entrada, comuns)
    tab.codigos = dict(sorted(tab.codigos.items()))


def _anotar_operacao(tab: _Tabela, onde: str, ato: str, bruto: Mapping[str, Any]) -> None:
    operacao = str(bruto.get("operacao") or "").strip()
    if operacao:
        tab.operacoes[ato] = operacao
    else:
        tab.recusar(f"{onde}/operacao", f"falta a operação {ato!r} em palavras do dono")


def _compilar_comuns(ctx: _Contexto) -> _Tabela:
    tab = _Tabela(ctx=ctx, escopo="comum", rel=_CAMINHO_ATOS.as_posix())
    esquema = _carregar_esquema_json(ctx.arvore, _CAMINHO_ESQUEMA_ATOS)
    bruto = _carregar_yaml_estrito(ctx.arvore, _CAMINHO_ATOS)
    tab.erros.extend(_conferir_esquema(tab.rel, bruto, esquema, ctx.esquemas))
    if tab.erros:
        return tab
    for ato, bloco in bruto["atos"].items():
        for forma, spec in bloco["formas"].items():
            _anotar_operacao(tab, f"/atos/{ato}/formas/{forma}", forma, spec)
    _processar_codigos(tab, "codigos_comuns", bruto["codigos_comuns"], {})
    return tab


def _compilar_verbo(
    ctx: _Contexto,
    verbo: str,
    esquema: Mapping[str, Any],
    comuns: Mapping[str, Mapping[str, Any]],
) -> _Tabela:
    rel = Path("registro/verbos") / f"{verbo}.yaml"
    tab = _Tabela(ctx=ctx, escopo=verbo, rel=rel.as_posix())
    try:
        bruto = _carregar_yaml_estrito(ctx.arvore, rel)
    except ErroCompilacaoDesfechos as exc:
        tab.erros.extend(exc.erros)
        return tab
    tab.erros.extend(_conferir_esquema(tab.rel, bruto, esquema, ctx.esquemas))
    if tab.erros:
        return tab
    if bruto["verbo"] != verbo:
        tab.recusar("/verbo", f"valor {bruto['verbo']!r} diverge do nome do arquivo {verbo!r}")
    for idx, oper in enumerate(bruto.get("operacoes") or ()):
        _anotar_operacao(tab, f"/operacoes/{idx}", oper["nome"], oper)
    itens = bruto.get("codigos") or ()
    if not itens:
        tab.avisos.append(
            AvisoDesfecho(
                codigo="verbo-sem-tabela",
                verbo=verbo,
                lugar=tab.rel,
                detalhe=f"verbo {verbo!r} ainda não declara tabela de desfechos",
            )
        )
    _processar_codigos(tab, "codigos", itens, comuns)
    return tab


def _compilar_listas_fechadas(arvore: Path) -> dict[str, Any]:
    """Listas que só mudam com release: verbos da porta, fluxos por nível e motivos por estágio."""
    fluxos: dict[str, set[str]] = {}
    motivos: dict[str, dict[str, list[str]]] = {}
    for arq in sorted((arvore / _CAMINHO_FLUXOS).glob("*.yaml")):
        doc = _carregar_yaml_estrito(arvore, arq.relative_to(arvore))
        slug = str(doc["identificador"])
        for nivel in (doc["nivel"], *(doc.get("niveis_suportados") or ())):
            fluxos.setdefault(str(nivel), set()).add(slug)
        por_estagio = {
            str(est["id"]): sorted(str(m["codigo"]) for m in est["motivos_fixos"])
            for est in doc.get("estagios") or ()
            if est.get("motivos_fixos")
        }
        if por_estagio:
            motivos[slug] = por_estagio
    return {
        "verbos_da_porta": sorted(VERBOS_COM_GATILHO),
        "fluxos_por_nivel": {nivel: sorted(slugs) for nivel, slugs in fluxos.items()},
        "motivos_por_fluxo_e_estagio": motivos,
    }


def _detectar_codigos_removidos(
    retrato_anterior: Mapping[str, Any] | None,
    escopos_novos: Mapping[str, Mapping[str, Any]],
) -> list[AvisoDesfecho]:
    escopos_ant = (retrato_anterior or {}).get("escopos")
    if not isinstance(escopos_ant, Mapping):
        return []
    return [
        AvisoDesfecho(
            codigo="codigo-removido",
            verbo=str(escopo),
            lugar=f"desfechos:{escopo}:{codigo}",
            detalhe=f"código {escopo}:{codigo} presente no retrato anterior sumiu",
        )
        for escopo, tabela in sorted(escopos_ant.items())
        if isinstance(tabela, Mapping)
        for codigo in sorted(set(tabela) - set(escopos_novos.get(escopo, {})))
    ]


def compilar_desfechos(
    arvore_harness: Path | str,
    *,
    verbos_compilados: Collection[str],
    fichas_situacao: Sequence[Mapping[str, Any]],
    fichas_parada: Sequence[Mapping[str, Any]],
    retrato_anterior: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compila o conteúdo do retrato para `comum` e `verbos_compilados`, ou recusa sem gravar nada."""
    paradas = frozenset(f"parada:{s}" for f in fichas_parada if (s := _slug_da_ficha(f, "parada")))
    if not paradas or not fichas_situacao:
        raise ErroCompilacaoDesfechos(["Olaria: a lista de situações ou a de paradas veio vazia"])
    arvore = Path(arvore_harness)
    situacoes = _ler_situacoes(fichas_situacao, paradas)
    verbos = sorted(set(verbos_compilados))
    ctx = _Contexto(
        arvore=arvore,
        situacoes=situacoes,
        paradas=paradas,
        verbos=frozenset(verbos),
        esquemas=_registro_de_esquemas(arvore),
    )
    comuns = _compilar_comuns(ctx)
    esquema_verbo = _carregar_esquema_json(arvore, _CAMINHO_ESQUEMA_VERBO)
    tabelas = [comuns, *(_compilar_verbo(ctx, v, esquema_verbo, comuns.codigos) for v in verbos)]
    erros = [e for tab in tabelas for e in tab.erros]
    if erros:
        raise ErroCompilacaoDesfechos(erros)

    escopos = {tab.escopo: tab.codigos for tab in tabelas}
    avisos = [a for tab in tabelas for a in tab.avisos]
    avisos.extend(_detectar_codigos_removidos(retrato_anterior, escopos))
    return {
        "classes_saida": dict(CLASSE_PARA_SAIDA),
        "verbos_compilados": verbos,
        "situacoes": {slug: sit.como_dict() for slug, sit in situacoes.items()},
        "escopos": escopos,
        "listas_fechadas": _compilar_listas_fechadas(arvore),
        "operacoes": {tab.escopo: dict(sorted(tab.operacoes.items())) for tab in tabelas},
        "avisos": [a.como_dict() for a in sorted(avisos, key=lambda x: (x.verbo, x.codigo, x.lugar))],
    }
