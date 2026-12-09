"""Compilação do retrato imutável de desfechos (`projecoes/current/desfechos.json`).

Lê o mapa padrão de destino (`registro/desfechos/mapa-padrao-de-destino.yaml`),
o catálogo comum (`registro/atos.yaml`) e apenas os registros dos nove verbos
compilados (`VERBOS_COM_GATILHO`), valida cada arquivo contra seu esquema JSON
estrito com leitor YAML que recusa chaves duplicadas e resolve a precedência fixa:

1. mapa padrão de destino por classe de saída;
2. código comum em `registro/atos.yaml`;
3. código próprio (ou sobrescrita geral) no registro do verbo;
4. sobrescrita por ato no registro do verbo (com supressão explícita `dispara: null`).
"""
from __future__ import annotations

import json
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

CLASSES_SAIDA_ORDEM: tuple[str, ...] = (
    "fez",
    "engano",
    "erro",
    "quebra",
    "bloqueio",
    "indeterminavel",
)
CLASSE_PARA_SAIDA: dict[str, int] = {slug: idx for idx, slug in enumerate(CLASSES_SAIDA_ORDEM)}
SAIDA_PARA_CLASSE: dict[int, str] = {idx: slug for idx, slug in enumerate(CLASSES_SAIDA_ORDEM)}
FRASE_CONTROLE_PROIBIDA: str = "corrija e tente novamente"
_RE_PARADA = re.compile(r"^parada:[a-z0-9]+(-[a-z0-9]+)*$")
_RE_COMANDO_VERBO = re.compile(r"^[a-z][a-z0-9_-]*$")

_CAMINHO_MAPA = Path("registro/desfechos/mapa-padrao-de-destino.yaml")
_CAMINHO_ESQUEMA_MAPA = Path("registro/esquemas/mapa-padrao-de-destino.schema.json")
_CAMINHO_ATOS = Path("registro/atos.yaml")
_CAMINHO_ESQUEMA_ATOS = Path("registro/esquemas/atos.schema.json")
_CAMINHO_ESQUEMA_VERBO = Path("registro/esquemas/atendente.schema.json")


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
class _CtxCompilacaoVerbo:
    arvore: Path
    esquema_verbo: Mapping[str, Any]
    mapa_padrao: Mapping[str, str | None]
    comuns: Mapping[str, Mapping[str, Any]]
    paradas_validas: frozenset[str] | None
    verbos_set: frozenset[str]


@dataclass(slots=True)
class _EstadoVerbo:
    verbo: str
    rel: str
    tabela: dict[str, dict[str, Any]] = field(default_factory=dict)
    gerais_vistos: set[str] = field(default_factory=set)
    avisos: list[AvisoDesfecho] = field(default_factory=list)
    erros: list[str] = field(default_factory=list)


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
        mapa[chave] = loader.construct_object(valor_node)
    return mapa


_CarregadorYamlEstrito.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construir_mapa_sem_duplicata,
)


def _carregar_yaml_estrito(caminho: Path, rel: str) -> Any:
    if not caminho.is_file():
        raise ErroCompilacaoDesfechos([f"{rel}: arquivo ausente"])
    try:
        return yaml.load(caminho.read_text(encoding="utf-8"), Loader=_CarregadorYamlEstrito)  # noqa: S506
    except (OSError, yaml.YAMLError) as exc:
        raise ErroCompilacaoDesfechos([f"{rel}: YAML inválido: {exc}"]) from exc


def _carregar_esquema_json(caminho: Path, rel: str) -> dict[str, Any]:
    if not caminho.is_file():
        raise ErroCompilacaoDesfechos([f"{rel}: esquema ausente"])
    try:
        dados = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ErroCompilacaoDesfechos([f"{rel}: esquema JSON inválido: {exc}"]) from exc
    if not isinstance(dados, dict):
        raise ErroCompilacaoDesfechos([f"{rel}: raiz do esquema deve ser objeto"])
    return dados


def _resolver_ref(raiz: Mapping[str, Any], ref: str) -> Mapping[str, Any]:
    alvo: Any = raiz
    for parte in ref.removeprefix("#/").split("/"):
        alvo = alvo[parte]
    return alvo


def _tipo_bate(instancia: Any, tipo: str) -> bool:
    checar = {
        "null": instancia is None,
        "boolean": isinstance(instancia, bool),
        "integer": isinstance(instancia, int) and not isinstance(instancia, bool),
        "string": isinstance(instancia, str),
        "array": isinstance(instancia, list),
        "object": isinstance(instancia, Mapping),
    }
    return checar.get(tipo, True)


def _validar_tipo(rel: str, onde: str, instancia: Any, tipo_spec: Any) -> list[str]:
    if tipo_spec is None:
        return []
    tipos = [tipo_spec] if isinstance(tipo_spec, str) else list(tipo_spec)
    if not any(_tipo_bate(instancia, t) for t in tipos):
        esperado = " ou ".join(tipos)
        return [f"{rel}:{onde}: esperado {esperado}, recebido {type(instancia).__name__}"]
    return []


def _validar_escalar(
    rel: str,
    onde: str,
    instancia: Any,
    sub: Mapping[str, Any],
) -> list[str]:
    erros: list[str] = []
    if "const" in sub and instancia != sub["const"]:
        erros.append(f"{rel}:{onde}: esperado {sub['const']!r}, recebido {instancia!r}")
    if "enum" in sub and instancia not in sub["enum"]:
        erros.append(f"{rel}:{onde}: valor {instancia!r} fora de {sub['enum']!r}")
    if isinstance(instancia, str):
        if "minLength" in sub and len(instancia) < int(sub["minLength"]):
            erros.append(f"{rel}:{onde}: texto vazio ou menor que {sub['minLength']}")
        if "pattern" in sub and re.search(str(sub["pattern"]), instancia) is None:
            erros.append(f"{rel}:{onde}: valor {instancia!r} fora do padrão {sub['pattern']!r}")
    elif isinstance(instancia, int) and not isinstance(instancia, bool):
        if "minimum" in sub and instancia < int(sub["minimum"]):
            erros.append(f"{rel}:{onde}: inteiro {instancia} < {sub['minimum']}")
        if "maximum" in sub and instancia > int(sub["maximum"]):
            erros.append(f"{rel}:{onde}: inteiro {instancia} > {sub['maximum']}")
    return erros


def _validar_objeto(
    rel: str,
    trilha: tuple[str | int, ...],
    instancia: Mapping[str, Any],
    sub: Mapping[str, Any],
    raiz: Mapping[str, Any],
) -> list[str]:
    erros: list[str] = []
    props = sub.get("properties") if isinstance(sub.get("properties"), Mapping) else {}
    add_props = sub.get("additionalProperties")
    for obrig in sub.get("required") or ():
        if obrig not in instancia:
            onde_ob = "/" + "/".join(str(p) for p in (*trilha, obrig))
            erros.append(f"{rel}:{onde_ob}: campo obrigatório '{obrig}' ausente")
    for ch, val in instancia.items():
        nova_trilha = (*trilha, ch)
        if ch in props:
            erros.extend(_validar_no(rel, val, props[ch], raiz, nova_trilha))
        elif add_props is False:
            onde_ch = "/" + "/".join(str(p) for p in nova_trilha)
            erros.append(f"{rel}:{onde_ch}: chave não permitida '{ch}'")
        elif isinstance(add_props, Mapping):
            erros.extend(_validar_no(rel, val, add_props, raiz, nova_trilha))
    return erros


def _validar_lista(
    rel: str,
    trilha: tuple[str | int, ...],
    instancia: list[Any],
    sub: Mapping[str, Any],
    raiz: Mapping[str, Any],
) -> list[str]:
    onde = "/" + "/".join(str(p) for p in trilha) if trilha else "/"
    erros: list[str] = []
    if "minItems" in sub and len(instancia) < int(sub["minItems"]):
        erros.append(f"{rel}:{onde}: lista com menos de {sub['minItems']} item(ns)")
    if "maxItems" in sub and len(instancia) > int(sub["maxItems"]):
        erros.append(f"{rel}:{onde}: lista excede {sub['maxItems']} item(ns)")
    esquema_item = sub.get("items")
    if isinstance(esquema_item, Mapping):
        for idx, elem in enumerate(instancia):
            erros.extend(_validar_no(rel, elem, esquema_item, raiz, (*trilha, idx)))
    return erros


def _validar_no(
    rel: str,
    instancia: Any,
    sub: Mapping[str, Any],
    raiz: Mapping[str, Any],
    trilha: tuple[str | int, ...] = (),
) -> list[str]:
    if "$ref" in sub:
        return _validar_no(rel, instancia, _resolver_ref(raiz, str(sub["$ref"])), raiz, trilha)

    onde = "/" + "/".join(str(p) for p in trilha) if trilha else "/"
    erros_tipo = _validar_tipo(rel, onde, instancia, sub.get("type"))
    if erros_tipo:
        return erros_tipo

    erros: list[str] = []
    if instancia is not None:
        erros.extend(_validar_escalar(rel, onde, instancia, sub))
    if isinstance(instancia, Mapping):
        erros.extend(_validar_objeto(rel, trilha, instancia, sub, raiz))
    elif isinstance(instancia, list):
        erros.extend(_validar_lista(rel, trilha, instancia, sub, raiz))

    if isinstance(sub.get("not"), Mapping) and not _validar_no(rel, instancia, sub["not"], raiz, trilha):
        erros.append(f"{rel}:{onde}: valor viola restrição proibida no esquema")

    any_of = sub.get("anyOf")
    if isinstance(any_of, list) and not any(not _validar_no(rel, instancia, alt, raiz, trilha) for alt in any_of):
        erros.append(f"{rel}:{onde}: entrada não satisfaz nenhuma forma aceita pelo esquema")
    return erros


def _validar_cura_sem_frase_controle(rel: str, onde: str, cura: Any) -> list[str]:
    if isinstance(cura, str) and FRASE_CONTROLE_PROIBIDA in cura.lower():
        return [f"{rel}:{onde}: cura contém frase de controle proibida ({FRASE_CONTROLE_PROIBIDA!r})"]
    return []


def _validar_destino_parada(
    rel: str,
    onde: str,
    destino: Any,
    paradas_validas: frozenset[str] | None,
) -> list[str]:
    if destino is None:
        return []
    if not isinstance(destino, str) or _RE_PARADA.fullmatch(destino) is None:
        return [f"{rel}:{onde}: destino inválido {destino!r}; esperado null ou parada:<slug>"]
    if paradas_validas is not None and destino not in paradas_validas:
        return [f"{rel}:{onde}: parada inexistente no fichário: {destino!r}"]
    return []


def _validar_proximo_aviso(
    verbo: str,
    codigo: str,
    proximo: str,
    verbos_set: frozenset[str],
) -> AvisoDesfecho | None:
    limpo = proximo.strip()
    if not limpo:
        return None
    primeiro = limpo.split()[0]
    if "{" in primeiro or "}" in primeiro:
        return None
    if _RE_COMANDO_VERBO.fullmatch(primeiro) and primeiro not in verbos_set:
        return AvisoDesfecho(
            codigo="proximo-verbo-fora-dos-nove",
            verbo=verbo,
            lugar=f"registro/verbos/{verbo}.yaml#codigos/{codigo}/proximo",
            detalhe=f"proximo aponta verbo fora dos nove compilados: {primeiro!r} ({limpo})",
        )
    return None


def _carregar_mapa_padrao(
    arvore: Path,
    paradas_validas: frozenset[str] | None,
) -> dict[str, str | None]:
    rel_mapa = _CAMINHO_MAPA.as_posix()
    esquema = _carregar_esquema_json(arvore / _CAMINHO_ESQUEMA_MAPA, _CAMINHO_ESQUEMA_MAPA.as_posix())
    bruto = _carregar_yaml_estrito(arvore / _CAMINHO_MAPA, rel_mapa)
    erros = _validar_no(rel_mapa, bruto, esquema, esquema)
    if erros:
        raise ErroCompilacaoDesfechos(erros)

    destinos_bruto = bruto["destinos_por_classe"]
    erros_dest: list[str] = []
    mapa: dict[str, str | None] = {}
    for classe in CLASSES_SAIDA_ORDEM:
        if classe not in destinos_bruto:
            erros_dest.append(f"{rel_mapa}:/destinos_por_classe/{classe}: classe obrigatória ausente")
            continue
        val = destinos_bruto[classe]
        erros_dest.extend(_validar_destino_parada(rel_mapa, f"/destinos_por_classe/{classe}", val, paradas_validas))
        mapa[classe] = val
    if erros_dest:
        raise ErroCompilacaoDesfechos(erros_dest)
    return mapa


def _carregar_comuns(
    arvore: Path,
    mapa_padrao: Mapping[str, str | None],
    paradas_validas: frozenset[str] | None,
    verbos_set: frozenset[str],
) -> tuple[dict[str, dict[str, Any]], list[AvisoDesfecho]]:
    rel_atos = _CAMINHO_ATOS.as_posix()
    esquema = _carregar_esquema_json(arvore / _CAMINHO_ESQUEMA_ATOS, _CAMINHO_ESQUEMA_ATOS.as_posix())
    bruto = _carregar_yaml_estrito(arvore / _CAMINHO_ATOS, rel_atos)
    erros = _validar_no(rel_atos, bruto, esquema, esquema)

    comuns: dict[str, dict[str, Any]] = {}
    avisos: list[AvisoDesfecho] = []
    itens = bruto.get("codigos_comuns") if isinstance(bruto, Mapping) else None
    if isinstance(itens, list):
        for idx, item in enumerate(itens):
            if not isinstance(item, Mapping):
                continue
            onde = f"/codigos_comuns/{idx}"
            erros.extend(_validar_cura_sem_frase_controle(rel_atos, f"{onde}/cura", item.get("cura")))
            if "dispara" in item:
                erros.extend(_validar_destino_parada(rel_atos, f"{onde}/dispara", item.get("dispara"), paradas_validas))
            codigo = str(item.get("codigo") or "")
            classe = str(item.get("classe_saida") or "")
            if codigo in comuns:
                erros.append(f"{rel_atos}:{onde}/codigo: código comum duplicado {codigo!r}")
                continue
            if classe not in CLASSE_PARA_SAIDA:
                continue
            dispara = item.get("dispara", mapa_padrao[classe])
            proximo = str(item.get("proximo") or "")
            aviso_prox = _validar_proximo_aviso("comum", codigo, proximo, verbos_set)
            if aviso_prox is not None:
                avisos.append(aviso_prox)
            comuns[codigo] = {
                "saida": CLASSE_PARA_SAIDA[classe],
                "classe_saida": classe,
                "escopo": "comum",
                "codigo": codigo,
                "dispara": dispara,
                "regra": str(item.get("regra") or ""),
                "diagnostico": str(item.get("diagnostico") or ""),
                "cura": str(item.get("cura") or ""),
                "proximo": proximo,
                "por_ato": {},
            }

    if erros:
        raise ErroCompilacaoDesfechos(erros)
    return comuns, avisos


def _resolver_classe_item_verbo(
    estado: _EstadoVerbo,
    onde: str,
    item: Mapping[str, Any],
    base_comum: Mapping[str, Any] | None,
) -> str | None:
    classe = item.get("classe_saida")
    saida_num = item.get("saida")
    if classe is not None:
        if classe not in CLASSE_PARA_SAIDA:
            estado.erros.append(f"{estado.rel}:{onde}/classe_saida: classe inválida {classe!r}")
            return None
        if saida_num is not None and int(saida_num) != CLASSE_PARA_SAIDA[classe]:
            estado.avisos.append(
                AvisoDesfecho(
                    codigo="saida-divergente",
                    verbo=estado.verbo,
                    lugar=f"{estado.rel}#{onde}",
                    detalhe=f"saida={saida_num} diverge de classe_saida={classe!r} ({CLASSE_PARA_SAIDA[classe]})",
                )
            )
        return str(classe)
    if saida_num is not None:
        if int(saida_num) not in SAIDA_PARA_CLASSE:
            estado.erros.append(f"{estado.rel}:{onde}/saida: saída fora de 0..5 ({saida_num!r})")
            return None
        return SAIDA_PARA_CLASSE[int(saida_num)]
    if base_comum is not None:
        return str(base_comum["classe_saida"])
    estado.erros.append(f"{estado.rel}:{onde}: entrada sem classe_saida e código ausente no catálogo comum")
    return None


def _montar_entrada_resolvida(
    ctx: _CtxCompilacaoVerbo,
    verbo: str,
    classe: str,
    item: Mapping[str, Any],
    base: Mapping[str, Any] | None,
) -> dict[str, Any]:
    codigo = str(item.get("codigo") or "")
    dispara_base = base["dispara"] if base is not None else ctx.mapa_padrao[classe]
    dispara = item.get("dispara", dispara_base)
    regra = str(item["regra"]) if "regra" in item else str(base["regra"] if base is not None else "")
    diagnostico = (
        str(item["diagnostico"])
        if "diagnostico" in item
        else str(base["diagnostico"] if base is not None else "")
    )
    cura = str(item["cura"]) if "cura" in item else str(base["cura"] if base is not None else "")
    proximo = (
        str(item["proximo"])
        if "proximo" in item
        else str(base["proximo"] if base is not None else "")
    )
    return {
        "saida": CLASSE_PARA_SAIDA[classe],
        "classe_saida": classe,
        "escopo": "comum" if (base is not None and base.get("escopo") == "comum") else verbo,
        "codigo": codigo,
        "dispara": dispara,
        "regra": regra,
        "diagnostico": diagnostico,
        "cura": cura,
        "proximo": proximo,
    }


def _registrar_entrada_por_ato(
    estado: _EstadoVerbo,
    onde: str,
    codigo: str,
    atos: Sequence[str],
    resolvida: Mapping[str, Any],
) -> None:
    if codigo not in estado.tabela:
        estado.tabela[codigo] = {**resolvida, "por_ato": {}}
    por_ato = estado.tabela[codigo]["por_ato"]
    entrada_ato = {
        "saida": resolvida["saida"],
        "classe_saida": resolvida["classe_saida"],
        "dispara": resolvida["dispara"],
        "regra": resolvida["regra"],
        "diagnostico": resolvida["diagnostico"],
        "cura": resolvida["cura"],
        "proximo": resolvida["proximo"],
    }
    for ato in atos:
        if ato in por_ato:
            estado.erros.append(f"{estado.rel}:{onde}/atos: sobrescrita duplicada de {codigo!r} para ato {ato!r}")
        else:
            por_ato[ato] = dict(entrada_ato)


def _processar_item_codigo(
    ctx: _CtxCompilacaoVerbo,
    estado: _EstadoVerbo,
    idx: int,
    item: Mapping[str, Any],
) -> None:
    onde = f"/codigos/{idx}"
    estado.erros.extend(_validar_cura_sem_frase_controle(estado.rel, f"{onde}/cura", item.get("cura")))
    if "dispara" in item:
        estado.erros.extend(
            _validar_destino_parada(estado.rel, f"{onde}/dispara", item.get("dispara"), ctx.paradas_validas)
        )

    codigo = str(item.get("codigo") or "")
    atos = [str(a) for a in (item.get("atos") or ())]
    eh_sobrescrita_pura = "classe_saida" not in item and "saida" not in item
    if eh_sobrescrita_pura and codigo not in ctx.comuns and codigo not in estado.tabela:
        estado.erros.append(f"{estado.rel}:{onde}/codigo: sobrescrita aponta código comum inexistente {codigo!r}")
        return

    base = estado.tabela.get(codigo) if atos and codigo in estado.tabela else ctx.comuns.get(codigo)
    classe = _resolver_classe_item_verbo(estado, onde, item, base)
    if classe is None:
        return

    resolvida = _montar_entrada_resolvida(ctx, estado.verbo, classe, item, base)
    aviso_prox = _validar_proximo_aviso(estado.verbo, codigo, resolvida["proximo"], ctx.verbos_set)
    if aviso_prox is not None:
        estado.avisos.append(aviso_prox)

    if not atos:
        if codigo in estado.gerais_vistos:
            estado.erros.append(f"{estado.rel}:{onde}/codigo: entrada geral duplicada para {codigo!r}")
            return
        if codigo in ctx.comuns and resolvida["dispara"] == ctx.comuns[codigo]["dispara"]:
            estado.avisos.append(
                AvisoDesfecho(
                    codigo="codigo-comum-repetido",
                    verbo=estado.verbo,
                    lugar=f"{estado.rel}#{onde}",
                    detalhe=f"código comum {codigo!r} repetido em {estado.verbo} sem sobrescrita de ato ou destino",
                )
            )
        estado.gerais_vistos.add(codigo)
        estado.tabela[codigo] = {**resolvida, "por_ato": {}}
    else:
        _registrar_entrada_por_ato(estado, onde, codigo, atos, resolvida)


def _compilar_verbo(ctx: _CtxCompilacaoVerbo, verbo: str) -> _EstadoVerbo:
    rel = f"registro/verbos/{verbo}.yaml"
    estado = _EstadoVerbo(verbo=verbo, rel=rel)
    caminho = ctx.arvore / rel
    if not caminho.is_file():
        estado.erros.append(f"{rel}: registro ausente para verbo compilado {verbo!r}")
        return estado
    try:
        bruto = _carregar_yaml_estrito(caminho, rel)
    except ErroCompilacaoDesfechos as exc:
        estado.erros.extend(exc.erros)
        return estado

    estado.erros.extend(_validar_no(rel, bruto, ctx.esquema_verbo, ctx.esquema_verbo))
    if isinstance(bruto, Mapping) and str(bruto.get("verbo") or "") != verbo:
        estado.erros.append(f"{rel}:/verbo: valor {bruto.get('verbo')!r} diverge do nome do arquivo {verbo!r}")
    if estado.erros:
        return estado

    codigos_brutos = bruto.get("codigos") if isinstance(bruto, Mapping) else None
    if not codigos_brutos:
        estado.avisos.append(
            AvisoDesfecho(
                codigo="verbo-sem-tabela",
                verbo=verbo,
                lugar=rel,
                detalhe=f"verbo {verbo!r} ainda não declara tabela de desfechos",
            )
        )
        return estado

    # Processa primeiro entradas gerais (degrau 3) e depois sobrescritas por ato (degrau 4).
    ordenados = sorted(enumerate(codigos_brutos), key=lambda par: 1 if par[1].get("atos") else 0)
    for idx, item in ordenados:
        _processar_item_codigo(ctx, estado, idx, item)

    estado.tabela = dict(sorted(estado.tabela.items()))
    return estado


def _detectar_codigos_removidos(
    retrato_anterior: Mapping[str, Any] | None,
    escopos_novos: Mapping[str, Mapping[str, Any]],
) -> list[AvisoDesfecho]:
    if not isinstance(retrato_anterior, Mapping):
        return []
    escopos_ant = retrato_anterior.get("escopos")
    if not isinstance(escopos_ant, Mapping):
        return []
    avisos: list[AvisoDesfecho] = []
    for escopo, tabela_ant in sorted(escopos_ant.items()):
        if not isinstance(tabela_ant, Mapping):
            continue
        tabela_nova = escopos_novos.get(escopo, {})
        for codigo in sorted(tabela_ant):
            if codigo not in tabela_nova:
                avisos.append(
                    AvisoDesfecho(
                        codigo="codigo-removido",
                        verbo=str(escopo),
                        lugar=f"desfechos:{escopo}:{codigo}",
                        detalhe=f"código {escopo}:{codigo} presente no retrato anterior sumiu",
                    )
                )
    return avisos


def compilar_desfechos(
    arvore_harness: Path | str,
    *,
    verbos_compilados: Collection[str],
    paradas_validas: Collection[str] | None = None,
    retrato_anterior: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compila o mapa de desfechos restrito a `comum` e a `verbos_compilados`."""
    arvore = Path(arvore_harness)
    verbos_ord = tuple(sorted({str(v).strip() for v in verbos_compilados if str(v).strip()}))
    verbos_set = frozenset(verbos_ord)
    paradas_set = (
        frozenset(str(p).strip() for p in paradas_validas if str(p).strip())
        if paradas_validas is not None
        else None
    )

    mapa_padrao = _carregar_mapa_padrao(arvore, paradas_set)
    comuns, avisos = _carregar_comuns(arvore, mapa_padrao, paradas_set, verbos_set)
    esquema_verbo = _carregar_esquema_json(arvore / _CAMINHO_ESQUEMA_VERBO, _CAMINHO_ESQUEMA_VERBO.as_posix())
    ctx = _CtxCompilacaoVerbo(
        arvore=arvore,
        esquema_verbo=esquema_verbo,
        mapa_padrao=mapa_padrao,
        comuns=comuns,
        paradas_validas=paradas_set,
        verbos_set=verbos_set,
    )

    escopos: dict[str, dict[str, dict[str, Any]]] = {"comum": dict(sorted(comuns.items()))}
    erros_totais: list[str] = []
    for verbo in verbos_ord:
        est = _compilar_verbo(ctx, verbo)
        avisos.extend(est.avisos)
        erros_totais.extend(est.erros)
        escopos[verbo] = est.tabela

    if erros_totais:
        raise ErroCompilacaoDesfechos(erros_totais)

    avisos.extend(_detectar_codigos_removidos(retrato_anterior, escopos))
    avisos_dicts = [a.como_dict() for a in sorted(avisos, key=lambda x: (x.verbo, x.codigo, x.lugar))]

    return {
        "mapa_padrao": dict(mapa_padrao),
        "classes_saida": dict(CLASSE_PARA_SAIDA),
        "verbos_compilados": list(verbos_ord),
        "escopos": escopos,
        "avisos": avisos_dicts,
    }
