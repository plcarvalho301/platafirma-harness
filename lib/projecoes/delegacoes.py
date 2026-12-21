"""Compilação da projeção imutável de delegações e fronteiras duras (story #4830).

Cruza em passada única as fichas da Olaria (`delegacao`, `perfil`, `cadeirinha`,
`persona`, `modelo`, `verbo`, `substrato`, `instrucao`) com as configurações operacionais em
`registro/delegacoes/fontes/*.yaml` validadas por esquema JSON estrito, aplica
exclusivamente as fronteiras duras de `2026.4777.r8` e materializa em
`projecoes/<digest>/delegacoes/` um `<slug>.yaml` por delegação ativa e um
`indice.json` com delegações, perfis e cadeirinhas.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jsonschema
import yaml

from .desfechos import _CarregadorYamlEstrito

VERSAO_FORMATO_DELEGACOES: int = 1
_CAMINHO_ESQUEMA = Path("registro/esquemas/delegacao.schema.json")
_CAMINHO_FONTES = Path("registro/delegacoes/fontes")
_CAMINHO_PORTA = Path("registro/porta.yaml")
_CAMINHO_VERBOS = Path("registro/verbos")

VERBOS_VEDADOS_R8: frozenset[str] = frozenset({"expediente", "malote"})
ATOS_CATALOGO_VEDADOS_R8: frozenset[str] = frozenset({"despachar"})
ATOS_SEG_EXCLUSIVOS_PESSOA: frozenset[str] = frozenset(
    {"conceder", "revogar", "desligar", "importar", "segredo", "keycloak"}
)
PECAS_REGIME_ESPECIAL: frozenset[str] = frozenset(
    {
        "armario-especial",
        "tunel-ops",
        "tunel-recuperacao",
        "tunel-wiki",
        "platafirma-leitor-escritor",
        "leitor-escritor",
        "cofre-externo",
    }
)
PERFIS_BACKLOG: frozenset[str] = frozenset({"pesquisador", "executor"})
INSTRUMENTOS_ADMITIDOS: frozenset[str] = frozenset({"pedido-de-parecer"})
FORCAS_PARECER_VALIDAS: frozenset[str] = frozenset({"facultativa", "obrigatoria", "vinculante"})
EXECUTOR_POR_MODELO: Mapping[str, str] = {
    "claude": "claude-cli",
    "qwen": "ollama",
    "gemini": "agy",
}
SAIDAS_OBRIGATORIAS_FECHO: tuple[str, ...] = (
    "concluiu",
    "parou-no-teto",
    "parou-por-decisao-de-negocio",
)
FORMA_CADEIRA = "cadeira"
_OPS_LEITURA: frozenset[str] = frozenset(
    {"ler", "listar", "buscar", "consultar", "estado", "diff", "historico", "comentarios", "modelos", "estados", "carteira", "status", "tipos"}
)
_OPS_VERIFICACAO: frozenset[str] = frozenset({"verificar", "ensaiar", "decidir", "oscap", "ssg", "isolacao"})
_OPS_APAGAR: frozenset[str] = frozenset({"apagar", "retirar", "descartar"})
_OPS_DESPACHAR: frozenset[str] = frozenset({"despachar", "promover", "subir"})


@dataclass(frozen=True, slots=True)
class ErroDelegacaoItem:
    """Um desvio encontrado na validação de uma delegação."""

    delegacao: str
    onde: str
    regra: str
    detalhe: str

    def formatar(self) -> str:
        return f"delegacao:{self.delegacao} · {self.onde} · regra={self.regra} · {self.detalhe}"


class ErroCompilacaoDelegacao(RuntimeError):
    """Recusa fechada na compilação de delegações (saída 4 na promoção)."""

    def __init__(self, erros: Sequence[ErroDelegacaoItem]) -> None:
        self.erros = tuple(erros)
        super().__init__("; ".join(item.formatar() for item in self.erros))


@dataclass(frozen=True, slots=True)
class PedidoCompilacaoDelegacoes:
    """Insumos de entrada para compilar a projeção de delegações."""

    arvore_harness: Path
    saida_dir: Path
    por_classe: Mapping[str, Sequence[Mapping[str, Any]]]
    fornada: str
    revisao: str
    compilado_em: str


@dataclass(frozen=True, slots=True)
class ArtefatoDelegacaoCompilado:
    """Resumo de um artefato `<slug>.yaml` compilado."""

    slug: str
    caminho: Path
    digest: str


@dataclass(frozen=True, slots=True)
class ResultadoCompilacaoDelegacoes:
    """Resultado completo da compilação da pasta `delegacoes/`."""

    delegacoes: tuple[ArtefatoDelegacaoCompilado, ...]
    indice_caminho: Path
    digest: str


@dataclass(frozen=True, slots=True)
class _InsumosDelegacao:
    arvore: Path
    esquema: Mapping[str, Any]
    verbos_vigentes: frozenset[str]
    verbos_retirados: frozenset[str]
    ops_por_verbo: Mapping[str, Mapping[str, str]]
    delegacoes_ativas: Mapping[str, Mapping[str, Any]]
    perfis: Mapping[str, Mapping[str, Any]]
    cadeirinhas: Mapping[str, Mapping[str, Any]]
    personas: Mapping[str, Mapping[str, Any]]
    motores: Mapping[str, Mapping[str, Any]]
    modelos: Mapping[str, Mapping[str, Any]]
    modelo_por_cadeirinha: Mapping[str, tuple[str, ...]]
    verbos_fichario: Mapping[str, Mapping[str, Any]]
    substratos: Mapping[str, Mapping[str, Any]]
    instrucoes: Mapping[str, Mapping[str, Any]]
    fornada: str
    revisao: str
    compilado_em: str


@dataclass(frozen=True, slots=True)
class _CtxDelegacao:
    slug: str
    perfil_slug: str
    ficha_del: Mapping[str, Any]
    fonte: Mapping[str, Any]
    insumos: _InsumosDelegacao


@dataclass(frozen=True, slots=True)
class _AtorResolvido:
    ator: dict[str, Any]
    modelo_slug: str | None
    instrumento: str | None
    forca: str | None
    fichas_ator: tuple[str, ...]


def _carregar_yaml_estrito(caminho: Path) -> Any:
    return yaml.load(caminho.read_text(encoding="utf-8"), Loader=_CarregadorYamlEstrito)  # noqa: S506


def _digest_canonico(dados: Any) -> str:
    serializado = json.dumps(dados, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serializado.encode("utf-8")).hexdigest()


def _slug_ficha(ficha: Mapping[str, Any], prefixo: str) -> str:
    slug = str(ficha.get("slug") or "").strip()
    if slug:
        return slug.removeprefix(f"{prefixo}:")
    chave = str(ficha.get("chave") or "").strip()
    if chave:
        return chave.removeprefix(f"{prefixo}:")
    return ""


def _indexar(classe: str, fichas: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    mapa: dict[str, dict[str, Any]] = {}
    for item in fichas:
        slug = _slug_ficha(item, classe)
        if slug:
            mapa[slug] = dict(item)
    return mapa


def _dado_escalar(ficha: Mapping[str, Any], campo: str, padrao: str = "") -> str:
    dados = ficha.get("dados") if isinstance(ficha.get("dados"), Mapping) else {}
    valor = dados.get(campo, ficha.get(campo))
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
    saida: list[str] = []
    for elem in itens:
        if isinstance(elem, str) and elem.strip():
            saida.append(elem.strip())
        elif isinstance(elem, Mapping):
            alvo = str(elem.get("alvo") or elem.get("chave") or "").strip()
            if alvo:
                saida.append(alvo)
    return saida


_RE_CAMPO_REQUIRED = re.compile(r"^'([^']+)' is a required property")
_RE_CHAVES_EXTRAS = re.compile(r"'([^']+)'")
_VALIDADORES_VALOR = frozenset({"minLength", "pattern", "minimum", "maximum", "minItems", "uniqueItems"})


def _formatar_trilha(trilha: Sequence[Any]) -> str:
    return "/".join(str(p) for p in trilha) if trilha else "raiz"


def _traduzir_erro_valor(
    slug: str,
    onde: str,
    erro: jsonschema.ValidationError,
) -> ErroDelegacaoItem:
    validador = erro.validator
    if validador == "type":
        tipos = [erro.validator_value] if isinstance(erro.validator_value, str) else list(erro.validator_value)
        detalhe = f"esperado {'|'.join(tipos)}, recebido {type(erro.instance).__name__}"
        return ErroDelegacaoItem(slug, onde, f"type:{'|'.join(tipos)}", detalhe)
    if validador == "const":
        regra = f"const:{erro.validator_value}"
    elif validador == "enum":
        regra = "enum"
    elif validador in _VALIDADORES_VALOR:
        regra = f"{validador}:{erro.validator_value}"
    else:
        regra = str(validador or "schema")
    return ErroDelegacaoItem(slug, onde, regra, erro.message)


def _traduzir_erro_schema(
    slug: str,
    erro: jsonschema.ValidationError,
) -> list[ErroDelegacaoItem]:
    trilha = tuple(erro.absolute_path)
    onde = _formatar_trilha(trilha)
    validador = erro.validator
    if validador == "required":
        m = _RE_CAMPO_REQUIRED.match(erro.message)
        campo = m.group(1) if m else ""
        onde_req = _formatar_trilha((*trilha, campo)) if campo else onde
        detalhe = f"campo obrigatório '{campo}' ausente" if campo else erro.message
        return [ErroDelegacaoItem(slug, onde_req, "2026.4777.r2", detalhe)]
    if validador in ("additionalProperties", "unevaluatedProperties"):
        chaves = _RE_CHAVES_EXTRAS.findall(erro.message)
        itens = [
            ErroDelegacaoItem(
                slug,
                _formatar_trilha((*trilha, chave)),
                "2026.4777.r2:additionalProperties",
                f"chave não permitida ou duplicada da Olaria: '{chave}'",
            )
            for chave in sorted(chaves)
        ]
        return itens or [ErroDelegacaoItem(slug, onde, "2026.4777.r2:additionalProperties", erro.message)]
    if erro.schema is False:
        detalhe = f"chave não permitida neste executor: '{onde}'"
        return [ErroDelegacaoItem(slug, onde, "2026.4777.r2:additionalProperties", detalhe)]
    return [_traduzir_erro_valor(slug, onde, erro)]


def _validar_fonte_contra_schema(
    slug: str,
    instancia: Mapping[str, Any],
    esquema: Mapping[str, Any],
) -> list[ErroDelegacaoItem]:
    validador = jsonschema.Draft202012Validator(dict(esquema))
    ordenados = sorted(
        validador.iter_errors(instancia),
        key=lambda e: ([str(p) for p in e.absolute_path], str(e.validator or ""), e.message),
    )
    erros: list[ErroDelegacaoItem] = []
    for erro in ordenados:
        erros.extend(_traduzir_erro_schema(slug, erro))
    return erros


def _carregar_porta_e_verbos(
    arvore: Path,
) -> tuple[frozenset[str], frozenset[str], dict[str, dict[str, str]]]:
    porta_arq = arvore / _CAMINHO_PORTA
    if not porta_arq.is_file():
        raise ErroCompilacaoDelegacao(
            [ErroDelegacaoItem("*", "porta.yaml", "porta-existente", f"arquivo ausente: {porta_arq}")]
        )
    doc = _carregar_yaml_estrito(porta_arq)
    if not isinstance(doc, Mapping) or not isinstance(doc.get("verbos"), Mapping):
        raise ErroCompilacaoDelegacao(
            [ErroDelegacaoItem("*", "porta.yaml", "porta-valida", "registro/porta.yaml sem mapa `verbos`")]
        )
    vigentes = frozenset(
        str(nome)
        for nome, cfg in doc["verbos"].items()
        if not isinstance(cfg, Mapping) or cfg.get("modelo", True)
    )
    retirados_raw = doc.get("retirados")
    retirados = (
        frozenset(str(k) for k in retirados_raw)
        if isinstance(retirados_raw, Mapping)
        else frozenset()
    )
    dir_verbos = arvore / _CAMINHO_VERBOS
    ops_por_verbo = {
        verbo: _carregar_operacoes_verbo(dir_verbos / f"{verbo}.yaml")
        for verbo in sorted(vigentes)
    }
    return vigentes, retirados, ops_por_verbo


def _inferir_ato_catalogo(nome_op: str, *, escrita: bool) -> str:
    if nome_op in _OPS_LEITURA:
        return "ler"
    if nome_op in _OPS_VERIFICACAO:
        return "verificar"
    if nome_op in _OPS_APAGAR:
        return "apagar"
    if nome_op in _OPS_DESPACHAR:
        return "despachar"
    return "escrever" if escrita else "ler"


def _carregar_operacoes_verbo(arq: Path) -> dict[str, str]:
    if not arq.is_file():
        return {}
    doc = _carregar_yaml_estrito(arq)
    operacoes = doc.get("operacoes") if isinstance(doc, Mapping) else None
    if not isinstance(operacoes, list):
        return {}
    mapa: dict[str, str] = {}
    for op in operacoes:
        if not isinstance(op, Mapping):
            continue
        nome = str(op.get("nome") or "").strip()
        if not nome:
            continue
        ato_cat = str(op.get("ato_catalogo") or "").strip()
        if not ato_cat:
            ato_cat = _inferir_ato_catalogo(nome, escrita=bool(op.get("escrita", False)))
        mapa[nome] = ato_cat
    return mapa


def _indexar_modelos_por_cadeirinha(
    modelos: Mapping[str, Mapping[str, Any]],
) -> dict[str, tuple[str, ...]]:
    por_cad: dict[str, list[str]] = {}
    for mod_slug, ficha_mod in sorted(modelos.items()):
        for alvo in _alvos_ligacao(ficha_mod, "representa"):
            if alvo.startswith("cadeirinha:"):
                cad_slug = alvo.removeprefix("cadeirinha:")
                por_cad.setdefault(cad_slug, []).append(mod_slug)
    return {cad: tuple(sorted(set(mods))) for cad, mods in por_cad.items()}


def _separar_delegacoes_ativas(
    fichas_delegacao: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, dict[str, Any]], list[ErroDelegacaoItem]]:
    ativas: dict[str, dict[str, Any]] = {}
    erros: list[ErroDelegacaoItem] = []
    for ficha in fichas_delegacao:
        slug = _slug_ficha(ficha, "delegacao")
        if not slug:
            continue
        estado = str(ficha.get("estado") or "").strip()
        if estado == "desligada":
            continue
        if estado and estado != "declarada":
            erros.append(
                ErroDelegacaoItem(slug, "estado", "shape:delegacao", f"estado desconhecido: {estado!r}")
            )
            continue
        ativas[slug] = dict(ficha)
    return ativas, erros


def _carregar_fontes_operacionais(
    arvore: Path,
    esquema: Mapping[str, Any],
) -> tuple[dict[str, dict[str, Any]], list[ErroDelegacaoItem]]:
    pasta = arvore / _CAMINHO_FONTES
    fontes: dict[str, dict[str, Any]] = {}
    erros: list[ErroDelegacaoItem] = []
    if not pasta.is_dir():
        return fontes, erros
    for arq in sorted(pasta.glob("*.yaml")):
        slug = arq.stem
        try:
            bruto = _carregar_yaml_estrito(arq)
        except (OSError, yaml.YAMLError) as exc:
            erros.append(ErroDelegacaoItem(slug, arq.name, "yaml-estrito", str(exc)))
            continue
        if not isinstance(bruto, dict):
            erros.append(
                ErroDelegacaoItem(slug, "raiz", "type:object", "configuração operacional deve ser mapeamento YAML")
            )
            continue
        erros_arq = _validar_fonte_contra_schema(slug, bruto, esquema)
        if bruto.get("delegacao") != slug:
            erros_arq.append(
                ErroDelegacaoItem(
                    slug,
                    "delegacao",
                    "slug-igual-arquivo",
                    f"campo delegacao ({bruto.get('delegacao')!r}) diverge do arquivo '{arq.name}'",
                )
            )
        if erros_arq:
            erros.extend(erros_arq)
            continue
        fontes[slug] = bruto
    return fontes, erros


def _eh_peca_regime_especial(alvo: str) -> bool:
    limpo = alvo.strip().lower()
    if limpo in PECAS_REGIME_ESPECIAL:
        return True
    parte = limpo.rsplit(":", 1)[-1]
    return parte in PECAS_REGIME_ESPECIAL or parte.startswith("tunel-")


def _validar_substrato_interno(
    slug: str,
    onde: str,
    substrato_chave: str,
    substratos: Mapping[str, Mapping[str, Any]],
) -> list[ErroDelegacaoItem]:
    sub_slug = substrato_chave.removeprefix("substrato:")
    ficha_sub = substratos.get(sub_slug)
    if ficha_sub is None:
        return [
            ErroDelegacaoItem(
                slug, onde, "2026.4777.r8:politica-0007", f"substrato '{substrato_chave}' sem ficha no fichário"
            )
        ]
    perimetro = _dado_escalar(ficha_sub, "perimetro")
    if not perimetro:
        return [
            ErroDelegacaoItem(
                slug,
                onde,
                "2026.4777.r8:politica-0007",
                f"substrato '{substrato_chave}' sem lado de perímetro declarado",
            )
        ]
    if perimetro != "interno":
        return [
            ErroDelegacaoItem(
                slug,
                onde,
                "2026.4777.r8:politica-0007",
                f"saída para substrato '{substrato_chave}' (perimetro={perimetro!r}) vedada sem concessão formal",
            )
        ]
    return []


def _validar_ator_cadeirinha(
    ctx: _CtxDelegacao,
    cad_slug: str,
) -> tuple[_AtorResolvido | None, list[ErroDelegacaoItem]]:
    erros: list[ErroDelegacaoItem] = []
    if ctx.fonte.get("ator_dinamico"):
        erros.append(
            ErroDelegacaoItem(
                ctx.slug, "ator_dinamico", "2026.4777.r2", "delegação com cadeirinha fixa não pode declarar ator_dinamico"
            )
        )
    ficha_cad = ctx.insumos.cadeirinhas.get(cad_slug)
    if ficha_cad is None:
        erros.append(
            ErroDelegacaoItem(ctx.slug, "conta-com", "2026.4777.r2", f"cadeirinha:{cad_slug} ausente na Olaria")
        )
        return None, erros
    mods_cad = ctx.insumos.modelo_por_cadeirinha.get(cad_slug, ())
    if len(mods_cad) != 1:
        erros.append(
            ErroDelegacaoItem(
                ctx.slug,
                "conta-com",
                "2026.4777.r2",
                f"cadeirinha:{cad_slug} exige exatamente 1 modelo via representa (encontrados: {list(mods_cad)})",
            )
        )
        return None, erros
    modelo_slug = mods_cad[0]
    modelo_alvos = _modelos_da_delegacao(ctx.ficha_del)
    if modelo_alvos and modelo_alvos != [modelo_slug]:
        erros.append(
            ErroDelegacaoItem(
                ctx.slug,
                "usa",
                "2026.4777.r2",
                f"modelo em usa/roda ({modelo_alvos}) diverge do modelo da cadeirinha:{cad_slug} ({modelo_slug})",
            )
        )
    veste = {a.removeprefix("perfil:") for a in _alvos_ligacao(ficha_cad, "veste") if a.startswith("perfil:")}
    if veste and ctx.perfil_slug not in veste:
        erros.append(
            ErroDelegacaoItem(
                ctx.slug,
                "usa",
                "2026.4777.r2",
                f"cadeirinha:{cad_slug} não declara vestir perfil:{ctx.perfil_slug}",
            )
        )
    if erros:
        return None, erros
    ator = {
        "tipo": "cadeirinha",
        "chave": f"cadeirinha:{cad_slug}",
        "slug": cad_slug,
        "rotulo": _dado_escalar(ficha_cad, "rotulo", cad_slug),
        "dinamico": False,
        "parametro": None,
    }
    return _AtorResolvido(ator, modelo_slug, None, None, (f"cadeirinha:{cad_slug}",)), []


def _validar_instrumento_e_forca(
    slug: str,
    ficha_del: Mapping[str, Any],
) -> tuple[str, str, list[ErroDelegacaoItem]]:
    erros: list[ErroDelegacaoItem] = []
    instrumento = _dado_escalar(ficha_del, "instrumento-de-delegacao")
    if not instrumento:
        erros.append(
            ErroDelegacaoItem(
                slug, "instrumento-de-delegacao", "2026.4777.r9", "especialista exige instrumento-de-delegacao declarado"
            )
        )
    elif instrumento not in INSTRUMENTOS_ADMITIDOS:
        erros.append(
            ErroDelegacaoItem(
                slug,
                "instrumento-de-delegacao",
                "2026.4777.r9",
                f"instrumento {instrumento!r} fora dos admitidos ({sorted(INSTRUMENTOS_ADMITIDOS)})",
            )
        )
    forca = _dado_escalar(ficha_del, "forca-do-parecer")
    if not forca:
        erros.append(
            ErroDelegacaoItem(
                slug, "forca-do-parecer", "2026.4777.r9", "pedido-de-parecer exige forca-do-parecer declarada"
            )
        )
    elif forca not in FORCAS_PARECER_VALIDAS:
        erros.append(
            ErroDelegacaoItem(slug, "forca-do-parecer", "2026.4777.r9", f"forca-do-parecer inválida: {forca!r}")
        )
    return instrumento, forca, erros


def _modelos_da_delegacao(ficha_del: Mapping[str, Any]) -> list[str]:
    """Lê o modelo em `usa` (mapa novo) com convivência em `roda` (mapa antigo)."""
    em_usa = [a.removeprefix("modelo:") for a in _alvos_ligacao(ficha_del, "usa") if a.startswith("modelo:")]
    if em_usa:
        return list(dict.fromkeys(em_usa))
    em_roda = [a.removeprefix("modelo:") for a in _alvos_ligacao(ficha_del, "roda") if a.startswith("modelo:")]
    return list(dict.fromkeys(em_roda))


def _validar_ator_especialista(
    ctx: _CtxDelegacao,
    persona_slug: str | None,
) -> tuple[_AtorResolvido | None, list[ErroDelegacaoItem]]:
    erros: list[ErroDelegacaoItem] = []
    if persona_slug is not None:
        if ctx.fonte.get("ator_dinamico"):
            erros.append(
                ErroDelegacaoItem(
                    ctx.slug, "ator_dinamico", "2026.4777.r2", "delegação com persona fixa não pode declarar ator_dinamico"
                )
            )
        if persona_slug not in ctx.insumos.personas:
            erros.append(
                ErroDelegacaoItem(ctx.slug, "conta-com", "2026.4777.r2", f"persona:{persona_slug} ausente na Olaria")
            )
    instrumento, forca, err_inst = _validar_instrumento_e_forca(ctx.slug, ctx.ficha_del)
    erros.extend(err_inst)
    modelo_alvos = _modelos_da_delegacao(ctx.ficha_del)
    if len(modelo_alvos) != 1 or modelo_alvos[0] not in ctx.insumos.modelos:
        erros.append(
            ErroDelegacaoItem(
                ctx.slug,
                "usa",
                "2026.4777.r2",
                f"especialista exige exatamente 1 modelo válido em usa/roda (recebido: {modelo_alvos})",
            )
        )
        return None, erros
    if erros:
        return None, erros
    modelo_slug = modelo_alvos[0]
    if persona_slug is not None:
        ficha_p = ctx.insumos.personas[persona_slug]
        ator = {
            "tipo": "especialista",
            "chave": f"persona:{persona_slug}",
            "slug": persona_slug,
            "rotulo": _dado_escalar(ficha_p, "rotulo", persona_slug),
            "dinamico": False,
            "parametro": None,
        }
        return _AtorResolvido(ator, modelo_slug, instrumento, forca, (f"persona:{persona_slug}",)), []
    ator = {
        "tipo": "especialista",
        "chave": None,
        "slug": None,
        "rotulo": "especialista em cadeira",
        "dinamico": True,
        "parametro": "cadeira",
    }
    return _AtorResolvido(ator, modelo_slug, instrumento, forca, ()), []


def _indexar_motores(fichas: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    mapa: dict[str, dict[str, Any]] = {}
    for item in fichas:
        chave = str(item.get("chave") or "").strip()
        if chave.startswith("motor:"):
            mapa[chave.removeprefix("motor:")] = dict(item)
        slug = _slug_ficha(item, "motor")
        if slug and slug not in mapa:
            mapa[slug] = dict(item)
    return mapa


def _validar_ator_motor(
    ctx: _CtxDelegacao,
    motor_slug: str,
) -> tuple[_AtorResolvido | None, list[ErroDelegacaoItem]]:
    ficha_m = ctx.insumos.motores.get(motor_slug)
    if ficha_m is None:
        return None, [
            ErroDelegacaoItem(ctx.slug, "conta-com", "2026.4777.r2", f"motor:{motor_slug} ausente na Olaria")
        ]
    executor = str(ctx.fonte.get("executor") or "")
    if executor != "motor":
        return None, [
            ErroDelegacaoItem(
                ctx.slug,
                "executor",
                "2026.4777.r2",
                f"executor {executor!r} diverge do ator motor:{motor_slug} (esperado 'motor')",
            )
        ]
    ator = {
        "tipo": "motor",
        "chave": f"motor:{motor_slug}",
        "slug": motor_slug,
        "rotulo": _dado_escalar(ficha_m, "rotulo", motor_slug),
        "dinamico": False,
        "parametro": None,
    }
    return _AtorResolvido(ator, None, None, None, (f"motor:{motor_slug}",)), []


def _resolver_ator_e_modelo(
    ctx: _CtxDelegacao,
) -> tuple[_AtorResolvido | None, list[ErroDelegacaoItem]]:
    conta_com = _alvos_ligacao(ctx.ficha_del, "conta-com")
    if len(conta_com) > 1:
        return None, [
            ErroDelegacaoItem(ctx.slug, "conta-com", "2026.4777.r2", f"mais de um ator em conta-com: {conta_com}")
        ]
    if conta_com:
        alvo = conta_com[0]
        if alvo.startswith("cadeirinha:"):
            res, erros = _validar_ator_cadeirinha(ctx, alvo.removeprefix("cadeirinha:"))
        elif alvo.startswith("persona:"):
            res, erros = _validar_ator_especialista(ctx, alvo.removeprefix("persona:"))
        elif alvo.startswith("motor:"):
            res, erros = _validar_ator_motor(ctx, alvo.removeprefix("motor:"))
        else:
            return None, [
                ErroDelegacaoItem(ctx.slug, "conta-com", "2026.4777.r2", f"ator não suportado nesta entrega: {alvo!r}")
            ]
    elif ctx.fonte.get("ator_dinamico") == "persona":
        res, erros = _validar_ator_especialista(ctx, None)
    else:
        return None, [
            ErroDelegacaoItem(ctx.slug, "conta-com", "2026.4777.r2", "delegação sem ator declarado (conta-com ou ator_dinamico)")
        ]
    if res is not None and res.modelo_slug is not None:
        executor_esperado = EXECUTOR_POR_MODELO.get(res.modelo_slug)
        executor = str(ctx.fonte.get("executor") or "")
        if executor_esperado and executor != executor_esperado:
            erros.append(
                ErroDelegacaoItem(
                    ctx.slug,
                    "executor",
                    "2026.4777.r2",
                    f"executor {executor!r} diverge do modelo:{res.modelo_slug} (esperado {executor_esperado!r})",
                )
            )
            return None, erros
    return res, erros


def _validar_verbo_alcanca(
    slug: str,
    onde: str,
    v_slug: str,
    insumos: _InsumosDelegacao,
) -> list[ErroDelegacaoItem]:
    if v_slug in VERBOS_VEDADOS_R8:
        return [ErroDelegacaoItem(slug, onde, "2026.4777.r8", f"verbo {v_slug!r} vedado em delegação")]
    if v_slug in insumos.verbos_retirados or v_slug not in insumos.verbos_vigentes:
        return [
            ErroDelegacaoItem(slug, onde, "2026.4777.r8", f"verbo aposentado ou fora dos nove vigentes: {v_slug!r}")
        ]
    erros: list[ErroDelegacaoItem] = []
    ficha_verbo = insumos.verbos_fichario.get(v_slug)
    if ficha_verbo is None:
        return erros
    for ctrl in _alvos_ligacao(ficha_verbo, "controla"):
        if _eh_peca_regime_especial(ctrl):
            erros.append(
                ErroDelegacaoItem(
                    slug,
                    f"{onde}/{v_slug}",
                    "2026.4777.r8:politica-0007",
                    f"verbo '{v_slug}' controla peça do regime especial: {ctrl!r}",
                )
            )
        elif ctrl.startswith("substrato:"):
            erros.extend(_validar_substrato_interno(slug, f"{onde}/{v_slug}", ctrl, insumos.substratos))
    return erros


def _validar_alvos_alcanca(
    slug: str,
    onde: str,
    alvos: Sequence[str],
    insumos: _InsumosDelegacao,
) -> tuple[set[str], list[ErroDelegacaoItem]]:
    verbos: set[str] = set()
    erros: list[ErroDelegacaoItem] = []
    for alvo in alvos:
        if _eh_peca_regime_especial(alvo):
            erros.append(
                ErroDelegacaoItem(
                    slug, onde, "2026.4777.r8:politica-0007", f"peça do regime especial vedada em delegação: {alvo!r}"
                )
            )
        elif alvo.startswith("substrato:"):
            erros.extend(_validar_substrato_interno(slug, onde, alvo, insumos.substratos))
        elif alvo.startswith("verbo:"):
            v_slug = alvo.removeprefix("verbo:")
            err_v = _validar_verbo_alcanca(slug, onde, v_slug, insumos)
            if err_v:
                erros.extend(err_v)
            else:
                verbos.add(v_slug)
    return verbos, erros


def _validar_atos_catalogo(
    slug: str,
    onde: str,
    alvos: Sequence[str],
) -> tuple[set[str], list[ErroDelegacaoItem]]:
    atos: set[str] = set()
    erros: list[ErroDelegacaoItem] = []
    for alvo in alvos:
        if not alvo.startswith("ato:"):
            continue
        a_slug = alvo.removeprefix("ato:")
        if a_slug in ATOS_CATALOGO_VEDADOS_R8:
            erros.append(
                ErroDelegacaoItem(
                    slug, onde, "2026.4777.r8", f"ato {a_slug!r} vedado (despacho recursivo em subsessão)"
                )
            )
            continue
        atos.add(a_slug)
    return atos, erros


def _validar_atos_permitidos_fonte(
    slug: str,
    verbos_efetivos: Sequence[str],
    atos_permitidos: Mapping[str, Any] | None,
    ops_por_verbo: Mapping[str, Mapping[str, str]],
) -> tuple[dict[str, list[str]], list[ErroDelegacaoItem]]:
    if not isinstance(atos_permitidos, Mapping):
        return {}, []
    erros: list[ErroDelegacaoItem] = []
    restricoes: dict[str, list[str]] = {}
    for v_key, lista in sorted(atos_permitidos.items()):
        v_slug = str(v_key)
        if v_slug in VERBOS_VEDADOS_R8:
            erros.append(
                ErroDelegacaoItem(slug, f"atos_permitidos/{v_slug}", "2026.4777.r8", f"verbo {v_slug!r} vedado")
            )
            continue
        if v_slug not in verbos_efetivos:
            erros.append(
                ErroDelegacaoItem(
                    slug, f"atos_permitidos/{v_slug}", "2026.4777.r2", f"verbo {v_slug!r} fora da superfície do perfil"
                )
            )
            continue
        validados, err_ops = _validar_lista_atos_verbo(slug, v_slug, lista, ops_por_verbo.get(v_slug, {}))
        erros.extend(err_ops)
        restricoes[v_slug] = validados
    return restricoes, erros


def _validar_lista_atos_verbo(
    slug: str,
    v_slug: str,
    lista: Sequence[Any],
    ops_verbo: Mapping[str, str],
) -> tuple[list[str], list[ErroDelegacaoItem]]:
    erros: list[ErroDelegacaoItem] = []
    validados: list[str] = []
    for ato_raw in lista:
        ato_op = str(ato_raw)
        if ato_op == "despachar":
            erros.append(
                ErroDelegacaoItem(slug, f"atos_permitidos/{v_slug}", "2026.4777.r8", "despachar vedado em subsessão")
            )
        elif v_slug == "seg" and ato_op in ATOS_SEG_EXCLUSIVOS_PESSOA:
            erros.append(
                ErroDelegacaoItem(
                    slug,
                    f"atos_permitidos/seg/{ato_op}",
                    "2026.4777.r8:politica-0004",
                    f"ato exclusivo de pessoa vedado em delegação: seg {ato_op}",
                )
            )
        elif ops_verbo and ato_op not in ops_verbo:
            erros.append(
                ErroDelegacaoItem(
                    slug,
                    f"atos_permitidos/{v_slug}/{ato_op}",
                    "2026.4777.r2",
                    f"ato {ato_op!r} não declarado em registro/verbos/{v_slug}.yaml",
                )
            )
        else:
            validados.append(ato_op)
    return sorted(set(validados)), erros


def _resolver_atos_por_verbo(
    slug: str,
    verbos_efetivos: Sequence[str],
    atos_efetivos: frozenset[str],
    atos_permitidos: Mapping[str, Any] | None,
    insumos: _InsumosDelegacao,
) -> tuple[dict[str, list[str]], list[ErroDelegacaoItem]]:
    restricoes, erros = _validar_atos_permitidos_fonte(
        slug, verbos_efetivos, atos_permitidos, insumos.ops_por_verbo
    )
    mapa: dict[str, list[str]] = {}
    for v_slug in verbos_efetivos:
        if v_slug == "seg" and v_slug not in restricoes and ({"escrever", "apagar"} & atos_efetivos):
            erros.append(
                ErroDelegacaoItem(
                    slug,
                    "superficie/seg",
                    "2026.4777.r8:politica-0004",
                    "seg com ato escrever/apagar sem restrição alcança atos exclusivos de pessoa",
                )
            )
            continue
        if v_slug in restricoes:
            mapa[v_slug] = restricoes[v_slug]
            continue
        ops_verbo = insumos.ops_por_verbo.get(v_slug, {})
        mapa[v_slug] = [
            nome_op
            for nome_op, ato_cat in sorted(ops_verbo.items())
            if ato_cat in atos_efetivos
            and nome_op != "despachar"
            and not (v_slug == "seg" and nome_op in ATOS_SEG_EXCLUSIVOS_PESSOA)
        ]
    return mapa, erros


def _superficie_da_cadeira(ctx: _CtxDelegacao) -> tuple[dict[str, Any], list[ErroDelegacaoItem]]:
    """Todos os verbos servidos: a cadeira delegada alcança o mesmo que quem a chamou.

    A recusa de delegar de novo é da porta, no pré-voo do despacho, e não um recorte daqui.
    """
    erros: list[ErroDelegacaoItem] = []
    if ctx.fonte.get("atos_permitidos"):
        erros.append(
            ErroDelegacaoItem(
                ctx.slug, "atos_permitidos", "2026.5153.r1", "delegação de forma cadeira não leva recorte de atos"
            )
        )
    ops_por_verbo = ctx.insumos.ops_por_verbo
    return {
        "verbos": sorted(ops_por_verbo),
        "atos_catalogo": sorted({ato for ops in ops_por_verbo.values() for ato in ops.values()}),
        "atos_por_verbo": {verbo: sorted(ops) for verbo, ops in sorted(ops_por_verbo.items())},
    }, erros


def _validar_superficie_e_fronteiras(
    ctx: _CtxDelegacao,
    ficha_perfil: Mapping[str, Any],
) -> tuple[dict[str, Any], list[ErroDelegacaoItem]]:
    if ctx.fonte.get("forma") == FORMA_CADEIRA:
        return _superficie_da_cadeira(ctx)
    erros: list[ErroDelegacaoItem] = []
    verbos_perf, err_vp = _validar_alvos_alcanca(
        ctx.slug, "perfil/alcanca", _alvos_ligacao(ficha_perfil, "alcanca"), ctx.insumos
    )
    erros.extend(err_vp)
    atos_perf, err_ap = _validar_atos_catalogo(ctx.slug, "perfil/aceita", _alvos_ligacao(ficha_perfil, "aceita"))
    erros.extend(err_ap)

    verbos_del, err_vd = _validar_alvos_alcanca(
        ctx.slug, "delegacao/alcanca", _alvos_ligacao(ctx.ficha_del, "alcanca"), ctx.insumos
    )
    erros.extend(err_vd)
    atos_del, err_ad = _validar_atos_catalogo(ctx.slug, "delegacao/aceita", _alvos_ligacao(ctx.ficha_del, "aceita"))
    erros.extend(err_ad)

    pre_voo = ctx.fonte.get("pre_voo") if isinstance(ctx.fonte.get("pre_voo"), Mapping) else {}
    for peca in pre_voo.get("pecas") or ():
        peca_str = str(peca)
        if _eh_peca_regime_especial(peca_str):
            erros.append(
                ErroDelegacaoItem(
                    ctx.slug, "pre_voo/pecas", "2026.4777.r8:politica-0007", f"peça do regime especial vedada: {peca_str!r}"
                )
            )
        elif peca_str.startswith("substrato:"):
            erros.extend(_validar_substrato_interno(ctx.slug, "pre_voo/pecas", peca_str, ctx.insumos.substratos))

    extras_v = verbos_del - verbos_perf
    if extras_v:
        erros.append(
            ErroDelegacaoItem(
                ctx.slug, "delegacao/alcanca", "2026.4777.r2", f"verbo(s) fora do perfil: {sorted(extras_v)}"
            )
        )
    extras_a = atos_del - atos_perf
    if extras_a:
        erros.append(
            ErroDelegacaoItem(
                ctx.slug, "delegacao/aceita", "2026.4777.r2", f"ato(s) fora do perfil: {sorted(extras_a)}"
            )
        )

    verbos_efetivos = sorted(verbos_perf & verbos_del) if verbos_del else sorted(verbos_perf)
    atos_efetivos = frozenset((atos_perf & atos_del) if atos_del else atos_perf)
    atos_por_verbo, err_ops = _resolver_atos_por_verbo(
        ctx.slug, verbos_efetivos, atos_efetivos, ctx.fonte.get("atos_permitidos"), ctx.insumos
    )
    erros.extend(err_ops)

    return {
        "verbos": verbos_efetivos,
        "atos_catalogo": sorted(atos_efetivos),
        "atos_por_verbo": atos_por_verbo,
    }, erros


def _validar_pre_voo_instrucao(ctx: _CtxDelegacao) -> list[ErroDelegacaoItem]:
    pre_voo = ctx.fonte.get("pre_voo") if isinstance(ctx.fonte.get("pre_voo"), Mapping) else {}
    instrucao = str(pre_voo.get("instrucao") or "").strip()
    if not instrucao:
        return []

    erros: list[ErroDelegacaoItem] = []
    inst_slug = instrucao.removeprefix("instrucao:") if instrucao.startswith("instrucao:") else ""
    ficha_inst = ctx.insumos.instrucoes.get(inst_slug) if inst_slug else None
    if ficha_inst is None:
        erros.append(
            ErroDelegacaoItem(
                ctx.slug,
                "pre_voo/instrucao",
                "2026.4777.r2",
                f"{instrucao} ausente na Olaria",
            )
        )
    else:
        forma = _dado_escalar(ficha_inst, "forma")
        if forma != "injetada":
            erros.append(
                ErroDelegacaoItem(
                    ctx.slug,
                    "pre_voo/instrucao",
                    "2026.4777.r2",
                    f"{instrucao} exige forma 'injetada' (encontrada: {forma or 'ausente'!r})",
                )
            )

    skills = [str(s).strip() for s in (pre_voo.get("skills") or ()) if str(s).strip()]
    pecas = [str(p).strip() for p in (pre_voo.get("pecas") or ()) if str(p).strip()]
    if skills or pecas:
        conflitos: list[str] = []
        if skills:
            conflitos.append(f"skills={skills}")
        if pecas:
            conflitos.append(f"pecas={pecas}")
        erros.append(
            ErroDelegacaoItem(
                ctx.slug,
                "pre_voo/instrucao",
                "2026.4777.r2",
                f"pre_voo.instrucao não pode ser combinada com {', '.join(conflitos)}",
            )
        )
    return erros


def _compilar_uma_delegacao(
    slug: str,
    ficha_del: Mapping[str, Any],
    fonte: Mapping[str, Any],
    insumos: _InsumosDelegacao,
) -> tuple[dict[str, Any] | None, list[ErroDelegacaoItem]]:
    usa = [a.removeprefix("perfil:") for a in _alvos_ligacao(ficha_del, "usa") if a.startswith("perfil:")]
    if len(usa) != 1:
        return None, [ErroDelegacaoItem(slug, "usa", "2026.4777.r2", "delegação exige exatamente 1 perfil em `usa`")]
    perfil_slug = usa[0]
    if perfil_slug in PERFIS_BACKLOG:
        return None, [
            ErroDelegacaoItem(
                slug,
                "usa",
                "2026.4777.r2",
                f"perfil:{perfil_slug} permanece no backlog sem delegação operacional ativa",
            )
        ]
    ficha_perfil = insumos.perfis.get(perfil_slug)
    if ficha_perfil is None:
        return None, [ErroDelegacaoItem(slug, "usa", "2026.4777.r2", f"perfil:{perfil_slug} ausente na Olaria")]

    ctx = _CtxDelegacao(slug, perfil_slug, ficha_del, fonte, insumos)
    ator_res, err_ator = _resolver_ator_e_modelo(ctx)
    superficie, err_sup = _validar_superficie_e_fronteiras(ctx, ficha_perfil)
    err_inst = _validar_pre_voo_instrucao(ctx)
    erros = [*err_ator, *err_sup, *err_inst]
    if erros or ator_res is None:
        return None, erros

    pre_voo_raw = fonte.get("pre_voo") if isinstance(fonte.get("pre_voo"), Mapping) else {}
    corpo: dict[str, Any] = {
        "versao_formato": VERSAO_FORMATO_DELEGACOES,
        "versao_esquema": int(fonte["versao_esquema"]),
        "delegacao": slug,
        "chave": f"delegacao:{slug}",
        "rotulo": _dado_escalar(ficha_del, "rotulo", slug),
        "estado": "declarada",
        "ator": ator_res.ator,
        "instrumento_de_delegacao": ator_res.instrumento,
        "forca_do_parecer": ator_res.forca,
        "perfil": {
            "chave": f"perfil:{perfil_slug}",
            "slug": perfil_slug,
            "rotulo": _dado_escalar(ficha_perfil, "rotulo", perfil_slug),
            "resumo": _dado_escalar(ficha_perfil, "resumo"),
            "fronteira": _dado_escalar(ficha_perfil, "fronteira"),
        },
    }
    # A forma só entra na projeção de quem a declara, para não mudar o digest das outras.
    if fonte.get("forma"):
        corpo["forma"] = str(fonte["forma"])
    if ator_res.modelo_slug is not None:
        ficha_modelo = insumos.modelos[ator_res.modelo_slug]
        digest_modelo = _dado_escalar(ficha_modelo, "digest") or None
        corpo["modelo"] = {
            "chave": f"modelo:{ator_res.modelo_slug}",
            "slug": ator_res.modelo_slug,
            "rotulo": _dado_escalar(ficha_modelo, "rotulo", ator_res.modelo_slug),
            "digest": digest_modelo,
            "executor": str(fonte["executor"]),
            "modelo_execucao": str(fonte["modelo_execucao"]),
        }
        corpo["conta_pagadora"] = dict(fonte["conta_pagadora"])
        saidas_fecho = list(SAIDAS_OBRIGATORIAS_FECHO)
    else:
        corpo["executor"] = str(fonte["executor"])
        saidas_fecho = ["concluiu", "parou-no-teto"]
    corpo["superficie"] = superficie
    corpo["teto"] = dict(fonte["teto"])
    corpo["nao_faz"] = _dado_escalar(ficha_perfil, "fronteira")
    corpo["fecho"] = {"saidas_obrigatorias": saidas_fecho}
    corpo["pre_voo"] = {
        "skills": list(pre_voo_raw.get("skills") or ()),
        "pecas": list(pre_voo_raw.get("pecas") or ()),
        "parametros_obrigatorios": list(pre_voo_raw.get("parametros_obrigatorios") or ()),
    }
    # A instrução injetada, quando declarada, é todo o texto de sistema que o modelo recebe
    # (o montador deixa de fora ator, perfil e fecho). Só entra na projeção de quem a declara,
    # para não mudar o digest das outras delegações.
    instrucao = str(pre_voo_raw.get("instrucao") or "").strip()
    if instrucao:
        corpo["pre_voo"]["instrucao"] = instrucao
    digest = "sha256:" + _digest_canonico(corpo)
    fichas_proc = [
        f"delegacao:{slug}",
        f"perfil:{perfil_slug}",
        *ator_res.fichas_ator,
    ]
    if ator_res.modelo_slug is not None:
        fichas_proc.append(f"modelo:{ator_res.modelo_slug}")
    if instrucao:
        fichas_proc.append(instrucao)
    artefato = {
        "versao_formato": VERSAO_FORMATO_DELEGACOES,
        "versao_esquema": int(fonte["versao_esquema"]),
        "procedencia": {
            "versao_formato": VERSAO_FORMATO_DELEGACOES,
            "ficha": fichas_proc,
            "fonte_operacional": f"registro/delegacoes/fontes/{slug}.yaml",
            "fornada": insumos.fornada,
            "revisao": insumos.revisao,
            "compilado_em": insumos.compilado_em,
            "digest": digest,
        },
        **{k: v for k, v in corpo.items() if k not in ("versao_formato", "versao_esquema")},
    }
    return artefato, []


def _gravar_atomico(destino: Path, payload: bytes) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=destino.parent, prefix=f".{destino.stem}.")
    try:
        os.write(fd, payload)
        os.fsync(fd)
        os.fchmod(fd, 0o644)
    finally:
        os.close(fd)
    os.replace(tmp_path, destino)


def _montar_indice(
    compiladas: Mapping[str, Mapping[str, Any]],
    insumos: _InsumosDelegacao,
) -> dict[str, Any]:
    delegacoes_por_perfil: dict[str, list[str]] = {}
    delegacoes_por_cad: dict[str, list[str]] = {}
    lista_delegacoes: list[dict[str, Any]] = []
    for slug in sorted(compiladas):
        art = compiladas[slug]
        perf_slug = art["perfil"]["slug"]
        delegacoes_por_perfil.setdefault(perf_slug, []).append(slug)
        if art["ator"]["tipo"] == "cadeirinha" and art["ator"]["slug"]:
            delegacoes_por_cad.setdefault(art["ator"]["slug"], []).append(slug)
        entrada_idx: dict[str, Any] = {
            "slug": slug,
            "chave": art["chave"],
            "rotulo": art["rotulo"],
            "estado": art["estado"],
            "ator": art["ator"],
            "instrumento_de_delegacao": art["instrumento_de_delegacao"],
            "forca_do_parecer": art["forca_do_parecer"],
            "perfil": perf_slug,
        }
        if "modelo" in art:
            entrada_idx["modelo"] = art["modelo"]
            entrada_idx["conta_pagadora"] = art["conta_pagadora"]
        else:
            entrada_idx["executor"] = art.get("executor", "motor")
        entrada_idx.update(
            {
                "verbos": art["superficie"]["verbos"],
                "atos_catalogo": art["superficie"]["atos_catalogo"],
                "teto": art["teto"],
                "arquivo": f"{slug}.yaml",
                "digest": art["procedencia"]["digest"],
            }
        )
        lista_delegacoes.append(entrada_idx)

    lista_perfis = [
        {
            "slug": slug,
            "chave": f"perfil:{slug}",
            "rotulo": _dado_escalar(ficha, "rotulo", slug),
            "resumo": _dado_escalar(ficha, "resumo"),
            "fronteira": _dado_escalar(ficha, "fronteira"),
            "verbos": sorted(a.removeprefix("verbo:") for a in _alvos_ligacao(ficha, "alcanca") if a.startswith("verbo:")),
            "atos": sorted(a.removeprefix("ato:") for a in _alvos_ligacao(ficha, "aceita") if a.startswith("ato:")),
            "ativo": slug not in PERFIS_BACKLOG,
            "delegacoes": delegacoes_por_perfil.get(slug, []),
        }
        for slug, ficha in sorted(insumos.perfis.items())
    ]

    lista_cadeirinhas = [
        {
            "slug": slug,
            "chave": f"cadeirinha:{slug}",
            "rotulo": _dado_escalar(ficha, "rotulo", slug),
            "modelo": (
                {"chave": f"modelo:{mods[0]}", "slug": mods[0]}
                if (mods := insumos.modelo_por_cadeirinha.get(slug, ()))
                else None
            ),
            "perfis": sorted(a.removeprefix("perfil:") for a in _alvos_ligacao(ficha, "veste") if a.startswith("perfil:")),
            "delegacoes": delegacoes_por_cad.get(slug, []),
        }
        for slug, ficha in sorted(insumos.cadeirinhas.items())
    ]

    conteudo = {
        "delegacoes": lista_delegacoes,
        "perfis": lista_perfis,
        "cadeirinhas": lista_cadeirinhas,
        "totais": {
            "delegacoes": len(lista_delegacoes),
            "perfis": len(lista_perfis),
            "cadeirinhas": len(lista_cadeirinhas),
        },
    }
    digest = _digest_canonico(conteudo)
    return {
        "versao_formato": VERSAO_FORMATO_DELEGACOES,
        "procedencia": {
            "versao_formato": VERSAO_FORMATO_DELEGACOES,
            "ficha": [
                "classe:delegacao",
                "classe:perfil",
                "classe:cadeirinha",
                "classe:modelo",
            ],
            "fornada": insumos.fornada,
            "revisao": insumos.revisao,
            "compilado_em": insumos.compilado_em,
            "digest": digest,
        },
        **conteudo,
    }


def _carregar_esquema(arvore: Path) -> Mapping[str, Any]:
    esquema_arq = arvore / _CAMINHO_ESQUEMA
    if not esquema_arq.is_file():
        raise ErroCompilacaoDelegacao(
            [ErroDelegacaoItem("*", "esquema", "esquema-existente", f"esquema ausente: {esquema_arq}")]
        )
    try:
        esquema = json.loads(esquema_arq.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ErroCompilacaoDelegacao([ErroDelegacaoItem("*", "esquema", "esquema-valido", str(exc))]) from exc
    if not isinstance(esquema, Mapping):
        raise ErroCompilacaoDelegacao([ErroDelegacaoItem("*", "esquema", "esquema-valido", "raiz deve ser objeto")])
    return esquema


def _conferir_paridade_fontes(
    ativas: Mapping[str, Any],
    fontes: Mapping[str, Any],
    slugs_com_erro: frozenset[str],
) -> list[ErroDelegacaoItem]:
    erros: list[ErroDelegacaoItem] = []
    for slug in sorted(set(ativas) | set(fontes)):
        if slug in slugs_com_erro:
            continue
        if slug not in ativas:
            erros.append(
                ErroDelegacaoItem(
                    slug, "fichario", "2026.4777.r2", f"YAML operacional '{slug}.yaml' sem ficha declarada na Olaria"
                )
            )
        elif slug not in fontes:
            erros.append(
                ErroDelegacaoItem(
                    slug,
                    "fonte_operacional",
                    "2026.4777.r2",
                    f"delegacao:{slug} declarada sem YAML em registro/delegacoes/fontes/{slug}.yaml",
                )
            )
    return erros


def compilar_delegacoes(pedido: PedidoCompilacaoDelegacoes) -> ResultadoCompilacaoDelegacoes:
    """Valida, cruza e materializa a projeção compilada em `pedido.saida_dir`."""
    esquema = _carregar_esquema(pedido.arvore_harness)
    vigentes, retirados, ops_por_verbo = _carregar_porta_e_verbos(pedido.arvore_harness)
    ativas, erros = _separar_delegacoes_ativas(pedido.por_classe.get("delegacao", ()))
    fontes, erros_fontes = _carregar_fontes_operacionais(pedido.arvore_harness, esquema)
    erros.extend(erros_fontes)
    erros.extend(_conferir_paridade_fontes(ativas, fontes, frozenset(e.delegacao for e in erros_fontes)))

    modelos = _indexar("modelo", pedido.por_classe.get("modelo", ()))
    insumos = _InsumosDelegacao(
        arvore=pedido.arvore_harness,
        esquema=esquema,
        verbos_vigentes=vigentes,
        verbos_retirados=retirados,
        ops_por_verbo=ops_por_verbo,
        delegacoes_ativas=ativas,
        perfis=_indexar("perfil", pedido.por_classe.get("perfil", ())),
        cadeirinhas=_indexar("cadeirinha", pedido.por_classe.get("cadeirinha", ())),
        personas=_indexar("persona", pedido.por_classe.get("persona", ())),
        motores=_indexar_motores(pedido.por_classe.get("motor", ())),
        modelos=modelos,
        modelo_por_cadeirinha=_indexar_modelos_por_cadeirinha(modelos),
        verbos_fichario=_indexar("verbo", pedido.por_classe.get("verbo", ())),
        substratos=_indexar("substrato", pedido.por_classe.get("substrato", ())),
        instrucoes=_indexar("instrucao", pedido.por_classe.get("instrucao", ())),
        fornada=pedido.fornada,
        revisao=pedido.revisao,
        compilado_em=pedido.compilado_em,
    )

    compiladas: dict[str, dict[str, Any]] = {}
    for slug in sorted(set(ativas) & set(fontes)):
        art, err_item = _compilar_uma_delegacao(slug, ativas[slug], fontes[slug], insumos)
        erros.extend(err_item)
        if art is not None:
            compiladas[slug] = art

    if erros:
        raise ErroCompilacaoDelegacao(erros)

    artefatos: list[ArtefatoDelegacaoCompilado] = []
    for slug in sorted(compiladas):
        destino = pedido.saida_dir / f"{slug}.yaml"
        payload = yaml.safe_dump(compiladas[slug], allow_unicode=True, sort_keys=False).encode("utf-8")
        _gravar_atomico(destino, payload)
        artefatos.append(
            ArtefatoDelegacaoCompilado(
                slug=slug,
                caminho=destino,
                digest=str(compiladas[slug]["procedencia"]["digest"]),
            )
        )

    indice = _montar_indice(compiladas, insumos)
    indice_arq = pedido.saida_dir / "indice.json"
    _gravar_atomico(
        indice_arq,
        (json.dumps(indice, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"),
    )
    return ResultadoCompilacaoDelegacoes(
        delegacoes=tuple(artefatos),
        indice_caminho=indice_arq,
        digest=str(indice["procedencia"]["digest"]),
    )
