"""Compilação da projeção de delegações a partir da ficha da cadeirinha (story #5257).

Cruza a ficha da cadeirinha, a ficha do perfil que ela veste e a fonte operacional em
`registro/delegacoes/fontes/<slug>.yaml`, e materializa em `projecoes/<digest>/delegacoes/`
um `<slug>.yaml` por cadeirinha, um `senior.yaml` vindo do bloco `senior` de `formas.yaml`
e um `indice.json` com a lista, os máximos por papel e senioridade e os tetos padrão. A senioridade
decide a abertura: a sênior abre a cadeira inteira, e a júnior e a pleno recebem só o encargo.

Só entra a cadeirinha que declara `senioridade` e só o perfil que declara `maximos`. A ficha
`delegacao:senior` fornece o rótulo da entrada genérica `senior.yaml`. Todos os desvios voltam
de uma vez; um só já barra a
compilação, e a projeção anterior continua servindo.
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
from .ferramentas_curtas import (
    compor_ferramentas_anunciadas,
    detalhes_por_ato,
    payload_mcp_para_tokens,
)
from .formas_de_alvo import ErroFormaDeAlvo, formas_por_ato

VERSAO_FORMATO_DELEGACOES: int = 1
_CAMINHO_ESQUEMA = Path("registro/esquemas/delegacao.schema.json")
_CAMINHO_FONTES = Path("registro/delegacoes/fontes")
_CAMINHO_PORTA = Path("registro/porta.yaml")
_CAMINHO_VERBOS = Path("registro/verbos")

REGRA_FONTE = "declaracao:fontes-de-delegacao"
REGRA_FRONTEIRA = "2026.4777.r8"
VERBOS_VEDADOS_R8: frozenset[str] = frozenset({"expediente", "malote"})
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
# O código do diagrama monta a tarefa destas duas: compilam sem instrução nem parâmetros.
CADEIRINHAS_SEM_INSTRUCAO: frozenset[str] = frozenset({"auditor-de-plano", "critico-de-figura"})
SAIDAS_OBRIGATORIAS_FECHO: tuple[str, ...] = (
    "concluiu",
    "parou-no-teto",
    "faltou-informacao",
)
SENIORIDADE_SENIOR = "senior"
BLOCO_JUNIOR_E_PLENO = "junior_e_pleno"
FONTE_FORMAS = "formas"
EXECUTOR_LOCAL = "ollama"
ATOS_QUE_GRAVAM: frozenset[str] = frozenset({"escrever", "apagar"})
MARCADOR_ALVO = "{alvo}"
_RE_PARAMETRO_NO_ALVO = re.compile(r"\{([^{}]+)\}")
_RE_CLASSE_OU_CHAVE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*(?::[A-Za-z0-9][A-Za-z0-9._/:-]*)?")
# Chave da fonte que já mora na ficha da cadeirinha: a recusa aponta a ficha.
_CHAVES_DA_FICHA: frozenset[str] = frozenset(
    {
        "atos_permitidos",
        "contexto_local",
        "frase",
        "instrucao",
        "memoria_de_video_mib",
        "num_ctx",
        "padrao",
        "papel",
        "parametros_obrigatorios",
        "perfil",
        "pre_voo",
        "recorte",
        "senioridade",
        "teto",
        "vram_max_mib",
    }
)
_OPS_LEITURA: frozenset[str] = frozenset(
    {"ler", "listar", "buscar", "consultar", "estado", "diff", "historico", "comentarios", "modelos", "estados", "carteira", "status", "tipos"}
)
_OPS_VERIFICACAO: frozenset[str] = frozenset({"verificar", "ensaiar", "decidir", "oscap", "ssg", "isolacao"})
_OPS_APAGAR: frozenset[str] = frozenset({"apagar", "retirar", "descartar"})
_OPS_DESPACHAR: frozenset[str] = frozenset({"despachar", "promover", "subir"})


@dataclass(frozen=True, slots=True)
class ErroDelegacaoItem:
    """Um desvio encontrado na validação de uma cadeirinha ou fonte."""

    delegacao: str
    onde: str
    regra: str
    detalhe: str

    def formatar(self) -> str:
        return f"cadeirinha:{self.delegacao} · {self.onde} · regra={self.regra} · {self.detalhe}"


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
class _Insumos:
    verbos_vigentes: frozenset[str]
    verbos_retirados: frozenset[str]
    ops_por_verbo: Mapping[str, Mapping[str, str]]
    atos_com_alvo: Mapping[str, frozenset[str]]
    formas_por_verbo: Mapping[str, Mapping[str, Mapping[str, Any]]]
    detalhes_por_verbo: Mapping[str, Mapping[str, Mapping[str, Any]]]
    perfis: Mapping[str, Mapping[str, Any]]
    delegacoes: Mapping[str, Mapping[str, Any]]
    modelos: Mapping[str, Mapping[str, Any]]
    verbos_fichario: Mapping[str, Mapping[str, Any]]
    substratos: Mapping[str, Mapping[str, Any]]
    instrucoes: Mapping[str, Mapping[str, Any]]
    formas: Mapping[str, Any]
    fornada: str
    revisao: str
    compilado_em: str


@dataclass(frozen=True, slots=True)
class _Maximos:
    """O que um perfil permite a uma senioridade."""

    teto: Mapping[str, int]
    modelos: tuple[str, ...]
    recorte: tuple[tuple[str, str], ...]


def _carregar_yaml_estrito(caminho: Path) -> Any:
    return yaml.load(caminho.read_text(encoding="utf-8"), Loader=_CarregadorYamlEstrito)  # noqa: S506


def _digest_canonico(dados: Any) -> str:
    serializado = json.dumps(dados, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serializado.encode("utf-8")).hexdigest()


# --- leitura das fichas -----------------------------------------------------------------------


def _slug_ficha(ficha: Mapping[str, Any], prefixo: str) -> str:
    for campo in ("slug", "chave"):
        valor = str(ficha.get(campo) or "").strip()
        if valor:
            return valor.removeprefix(f"{prefixo}:")
    return ""


def _indexar(classe: str, fichas: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    return {slug: dict(item) for item in fichas if (slug := _slug_ficha(item, classe))}


def _valores(ficha: Mapping[str, Any], campo: str) -> list[Any]:
    dados = ficha.get("dados") if isinstance(ficha.get("dados"), Mapping) else {}
    valor = dados.get(campo, ficha.get(campo))
    if valor is None:
        return []
    return list(valor) if isinstance(valor, list) else [valor]


def _escalar(ficha: Mapping[str, Any], campo: str, padrao: str = "") -> str:
    valores = _valores(ficha, campo)
    return str(valores[0]).strip() if valores else padrao


def _linhas(ficha: Mapping[str, Any], campo: str) -> list[Mapping[str, Any]]:
    return [linha for linha in _valores(ficha, campo) if isinstance(linha, Mapping)]


def _alvos_ligacao(ficha: Mapping[str, Any], nome: str) -> list[str]:
    ligs = ficha.get("ligacoes")
    if not isinstance(ligs, Mapping):
        return []
    bruto = ligs.get(nome)
    if bruto is None and isinstance(ligs.get("saida"), Mapping):
        bruto = ligs["saida"].get(nome)
    if bruto is None:
        return []
    saida: list[str] = []
    for elem in bruto if isinstance(bruto, list) else [bruto]:
        if isinstance(elem, str) and elem.strip():
            saida.append(elem.strip())
        elif isinstance(elem, Mapping):
            alvo = str(elem.get("alvo") or elem.get("chave") or "").strip()
            if alvo:
                saida.append(alvo)
    return saida


def _alvos_da_classe(ficha: Mapping[str, Any], ligacao: str, classe: str) -> list[str]:
    prefixo = f"{classe}:"
    achados = [a.removeprefix(prefixo) for a in _alvos_ligacao(ficha, ligacao) if a.startswith(prefixo)]
    return list(dict.fromkeys(achados))


def _inteiro(valor: Any) -> int | None:
    try:
        return int(str(valor).strip())
    except ValueError:
        return None


def cadeirinhas_prontas(fichas: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """As cadeirinhas que se despacham: declaram senioridade e não estão desligadas."""
    return {
        slug: ficha
        for slug, ficha in _indexar("cadeirinha", fichas).items()
        if _escalar(ficha, "senioridade") and str(ficha.get("estado") or "") != "desligada"
    }


def instrucoes_em_uso(fichas_cadeirinha: Sequence[Mapping[str, Any]]) -> tuple[str, ...]:
    """Slugs das instruções que as cadeirinhas prontas levam por padrão."""
    usadas = {
        inst
        for ficha in cadeirinhas_prontas(fichas_cadeirinha).values()
        for inst in _alvos_da_classe(ficha, "usa", "instrucao")
    }
    return tuple(sorted(usadas))


# --- esquema e fontes -------------------------------------------------------------------------

_RE_CAMPO_REQUIRED = re.compile(r"^'([^']+)' is a required property")
_RE_CHAVES_EXTRAS = re.compile(r"'([^']+)'")


def _formatar_trilha(trilha: Sequence[Any]) -> str:
    return "/".join(str(p) for p in trilha) if trilha else "raiz"


def _traduzir_erro_schema(slug: str, erro: jsonschema.ValidationError) -> list[ErroDelegacaoItem]:
    trilha = tuple(erro.absolute_path)
    onde = _formatar_trilha(trilha)
    if erro.validator == "required":
        m = _RE_CAMPO_REQUIRED.match(erro.message)
        campo = m.group(1) if m else ""
        onde_req = _formatar_trilha((*trilha, campo)) if campo else onde
        return [ErroDelegacaoItem(slug, onde_req, REGRA_FONTE, f"campo obrigatório '{campo}' ausente")]
    if erro.validator == "additionalProperties":
        itens = []
        for chave in sorted(_RE_CHAVES_EXTRAS.findall(erro.message)):
            detalhe = f"chave desconhecida: '{chave}'"
            if slug != FONTE_FORMAS and chave in _CHAVES_DA_FICHA:
                detalhe = f"'{chave}' mora na ficha cadeirinha:{slug}; tire da fonte e declare na ficha"
            itens.append(ErroDelegacaoItem(slug, _formatar_trilha((*trilha, chave)), REGRA_FONTE, detalhe))
        return itens
    return [ErroDelegacaoItem(slug, onde, f"{REGRA_FONTE}:{erro.validator}", erro.message)]


def _validar_fonte(slug: str, instancia: Any, esquema: Mapping[str, Any]) -> list[ErroDelegacaoItem]:
    definicao = "fonte_formas" if slug == FONTE_FORMAS else "fonte_cadeirinha"
    validador = jsonschema.Draft202012Validator(
        {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$ref": f"#/$defs/{definicao}",
            "$defs": esquema["$defs"],
        }
    )
    ordenados = sorted(
        validador.iter_errors(instancia),
        key=lambda e: ([str(p) for p in e.absolute_path], str(e.validator or ""), e.message),
    )
    return [item for erro in ordenados for item in _traduzir_erro_schema(slug, erro)]


def _carregar_esquema(arvore: Path) -> Mapping[str, Any]:
    arq = arvore / _CAMINHO_ESQUEMA
    try:
        esquema = json.loads(arq.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ErroCompilacaoDelegacao([ErroDelegacaoItem("*", "esquema", REGRA_FONTE, str(exc))]) from exc
    if not isinstance(esquema, Mapping) or not isinstance(esquema.get("$defs"), Mapping):
        raise ErroCompilacaoDelegacao([ErroDelegacaoItem("*", "esquema", REGRA_FONTE, "esquema sem $defs")])
    return esquema


def _carregar_fontes(
    arvore: Path,
    esquema: Mapping[str, Any],
) -> tuple[dict[str, dict[str, Any]], list[ErroDelegacaoItem]]:
    fontes: dict[str, dict[str, Any]] = {}
    erros: list[ErroDelegacaoItem] = []
    for arq in sorted((arvore / _CAMINHO_FONTES).glob("*.yaml")):
        slug = arq.stem
        try:
            bruto = _carregar_yaml_estrito(arq)
        except (OSError, yaml.YAMLError) as exc:
            erros.append(ErroDelegacaoItem(slug, arq.name, f"{REGRA_FONTE}:yaml", str(exc)))
            continue
        erros_arq = _validar_fonte(slug, bruto, esquema)
        if not erros_arq and slug != FONTE_FORMAS and bruto["cadeirinha"] != slug:
            erros_arq.append(
                ErroDelegacaoItem(
                    slug, "cadeirinha", REGRA_FONTE, f"{bruto['cadeirinha']!r} diverge do arquivo '{arq.name}'"
                )
            )
        erros.extend(erros_arq)
        if not erros_arq:
            fontes[slug] = bruto
    return fontes, erros


# --- verbos e fronteiras duras ----------------------------------------------------------------


def _carregar_porta_e_verbos(
    arvore: Path,
) -> tuple[
    frozenset[str],
    frozenset[str],
    dict[str, dict[str, str]],
    dict[str, dict[str, dict[str, Any]]],
    dict[str, dict[str, dict[str, Any]]],
]:
    porta_arq = arvore / _CAMINHO_PORTA
    doc = _carregar_yaml_estrito(porta_arq) if porta_arq.is_file() else None
    if not isinstance(doc, Mapping) or not isinstance(doc.get("verbos"), Mapping):
        raise ErroCompilacaoDelegacao(
            [ErroDelegacaoItem("*", "porta.yaml", "porta-valida", "registro/porta.yaml ausente ou sem mapa `verbos`")]
        )
    vigentes = frozenset(
        str(nome)
        for nome, cfg in doc["verbos"].items()
        if not isinstance(cfg, Mapping) or cfg.get("modelo", True)
    )
    retirados_raw = doc.get("retirados")
    retirados = frozenset(str(k) for k in retirados_raw) if isinstance(retirados_raw, Mapping) else frozenset()
    dir_verbos = arvore / _CAMINHO_VERBOS
    ops_por_verbo: dict[str, dict[str, str]] = {}
    formas_por_verbo: dict[str, dict[str, dict[str, Any]]] = {}
    detalhes_por_verbo: dict[str, dict[str, dict[str, Any]]] = {}
    for verbo in sorted(vigentes):
        ops_por_verbo[verbo], formas_por_verbo[verbo], detalhes_por_verbo[verbo] = _carregar_operacoes_verbo(
            dir_verbos / f"{verbo}.yaml"
        )
    return vigentes, retirados, ops_por_verbo, formas_por_verbo, detalhes_por_verbo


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


def _carregar_operacoes_verbo(
    arq: Path,
) -> tuple[dict[str, str], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Ato do catálogo, formas de alvo e detalhes curtos de cada operação do verbo."""
    doc = _carregar_yaml_estrito(arq) if arq.is_file() else None
    operacoes = doc.get("operacoes") if isinstance(doc, Mapping) else None
    mapa: dict[str, str] = {}
    for op in operacoes if isinstance(operacoes, list) else ():
        nome = str(op.get("nome") or "").strip() if isinstance(op, Mapping) else ""
        if nome:
            mapa[nome] = str(op.get("ato_catalogo") or "").strip() or _inferir_ato_catalogo(
                nome, escrita=bool(op.get("escrita", False))
            )
    try:
        return mapa, formas_por_ato(arq.stem, doc), detalhes_por_ato(doc)
    except ErroFormaDeAlvo as exc:
        raise ErroCompilacaoDelegacao(
            [ErroDelegacaoItem("*", arq.name, "declaracao:registro-de-verbos", str(exc))]
        ) from exc


def _eh_peca_regime_especial(alvo: str) -> bool:
    parte = alvo.strip().lower().rsplit(":", 1)[-1]
    return parte in PECAS_REGIME_ESPECIAL or parte.startswith("tunel-")


def _validar_verbo(slug: str, verbo: str, ins: _Insumos) -> list[ErroDelegacaoItem]:
    onde = f"recorte/{verbo}"
    if verbo in VERBOS_VEDADOS_R8:
        return [ErroDelegacaoItem(slug, onde, REGRA_FRONTEIRA, f"verbo {verbo!r} vedado em delegação")]
    if verbo in ins.verbos_retirados or verbo not in ins.verbos_vigentes:
        return [ErroDelegacaoItem(slug, onde, REGRA_FRONTEIRA, f"verbo fora dos vigentes: {verbo!r}")]
    erros: list[ErroDelegacaoItem] = []
    regra = f"{REGRA_FRONTEIRA}:politica-0007"
    for alvo in _alvos_ligacao(ins.verbos_fichario.get(verbo, {}), "controla"):
        if _eh_peca_regime_especial(alvo):
            erros.append(ErroDelegacaoItem(slug, onde, regra, f"controla peça do regime especial: {alvo!r}"))
        elif alvo.startswith("substrato:"):
            ficha = ins.substratos.get(alvo.removeprefix("substrato:"), {})
            perimetro = _escalar(ficha, "perimetro")
            if perimetro != "interno":
                erros.append(
                    ErroDelegacaoItem(slug, onde, regra, f"{alvo} fora do perímetro interno ({perimetro or 'sem lado'})")
                )
    return erros


def _conferir_alvo(verbo: str, ato: str, alvo: str, parametros: Sequence[str], ins: _Insumos, *, grava: bool) -> str:
    """O que impede a portinha de conferir este alvo; vazio quando nada impede."""
    if grava and not alvo:
        return "ato de escrita sem alvo no recorte da ficha"
    if grava and ato not in ins.atos_com_alvo.get(verbo, ()):
        return f"{verbo} {ato} grava e não tem forma de `alvo` em registro/verbos/{verbo}.yaml"
    if not alvo:
        return ""
    if marcador := _RE_PARAMETRO_NO_ALVO.fullmatch(alvo):
        return "" if marcador.group(1) in parametros else f"alvo {alvo!r} não é parâmetro obrigatório da ficha"
    if _RE_CLASSE_OU_CHAVE.fullmatch(alvo):
        return ""
    return f"alvo {alvo!r} não é classe, chave nem parâmetro obrigatório"


def superficie_do_recorte(
    slug: str,
    recorte: Sequence[Mapping[str, Any]],
    parametros: Sequence[str],
    ins: _Insumos,
) -> tuple[dict[str, Any], list[ErroDelegacaoItem]]:
    """Verbos, atos, alvos e frases de fronteira de um recorte, já conferidos.

    Recebe o recorte avulso, e não a ficha: a cadeirinha feita na hora passa pela mesma conferência.
    """
    erros: list[ErroDelegacaoItem] = []
    atos_por_verbo: dict[str, list[str]] = {}
    alvos: dict[str, dict[str, list[str]]] = {}
    fronteiras: dict[str, dict[str, str]] = {}
    catalogo: set[str] = set()
    for linha in recorte:
        verbo = str(linha.get("verbo") or "").removeprefix("verbo:").strip()
        ato = str(linha.get("ato") or "").strip()
        onde = f"recorte/{verbo}/{ato}"
        if verbo not in atos_por_verbo:
            err_v = _validar_verbo(slug, verbo, ins)
            erros.extend(err_v)
            if err_v:
                continue
        ato_catalogo = ins.ops_por_verbo.get(verbo, {}).get(ato)
        if ato == "despachar" or ato_catalogo == "despachar":
            erros.append(ErroDelegacaoItem(slug, onde, REGRA_FRONTEIRA, "quem foi delegado não delega"))
            continue
        if verbo == "seg" and ato in ATOS_SEG_EXCLUSIVOS_PESSOA:
            erros.append(
                ErroDelegacaoItem(slug, onde, f"{REGRA_FRONTEIRA}:politica-0004", "ato exclusivo de pessoa")
            )
            continue
        if ato_catalogo is None:
            erros.append(
                ErroDelegacaoItem(slug, onde, REGRA_FONTE, f"ato {ato!r} não declarado em registro/verbos/{verbo}.yaml")
            )
            continue
        alvo = str(linha.get("alvo") or "").strip()
        motivo = _conferir_alvo(verbo, ato, alvo, parametros, ins, grava=ato_catalogo in ATOS_QUE_GRAVAM)
        if motivo:
            erros.append(ErroDelegacaoItem(slug, onde, REGRA_FONTE, motivo))
            continue
        atos_por_verbo.setdefault(verbo, []).append(ato)
        catalogo.add(ato_catalogo)
        if alvo:
            alvos.setdefault(verbo, {}).setdefault(ato, []).append(alvo)
        if fronteira := str(linha.get("fronteira") or "").strip():
            fronteiras.setdefault(verbo, {})[ato] = fronteira
    return {
        "verbos": sorted(atos_por_verbo),
        "atos_catalogo": sorted(catalogo),
        "atos_por_verbo": {v: sorted(set(atos)) for v, atos in sorted(atos_por_verbo.items())},
        "alvos_por_verbo": {v: dict(sorted(m.items())) for v, m in sorted(alvos.items())},
        "fronteiras_por_verbo": {v: dict(sorted(m.items())) for v, m in sorted(fronteiras.items())},
    }, erros


def _superficie_da_senior(ins: _Insumos) -> dict[str, Any]:
    """Todos os verbos servidos: a sênior alcança o mesmo que quem a chamou.

    A recusa de delegar de novo é da porta, no pré-voo do despacho, e não um recorte daqui.
    """
    ops = ins.ops_por_verbo
    return {
        "verbos": sorted(ops),
        "atos_catalogo": sorted({ato for atos in ops.values() for ato in atos.values()}),
        "atos_por_verbo": {verbo: sorted(atos) for verbo, atos in sorted(ops.items())},
    }


# --- modelos, teto e máximos ------------------------------------------------------------------


def _recorte_somente_leitura(superficie: Mapping[str, Any]) -> bool:
    """Verdadeiro quando o recorte tem atos declarados e nenhum grava, apaga ou despacha."""
    atos = superficie.get("atos_catalogo") or ()
    return bool(atos) and all(a not in ATOS_QUE_GRAVAM and a != "despachar" for a in atos)


def _modelos_das_formas(ins: _Insumos) -> tuple[Mapping[str, Any], ...]:
    """Catálogo de modelos declarados nos dois blocos de formas.yaml."""
    return (
        *(ins.formas[SENIORIDADE_SENIOR].get("modelos") or ()),
        *(ins.formas[BLOCO_JUNIOR_E_PLENO].get("modelos") or ()),
    )


def _compilar_modelos(
    slug: str,
    declarados: Sequence[Mapping[str, Any]],
    ins: _Insumos,
    *,
    ferramentas_local: bool = False,
    padrao_esperado: str | None = None,
) -> tuple[list[dict[str, Any]], list[ErroDelegacaoItem]]:
    erros: list[ErroDelegacaoItem] = []
    linhas: list[dict[str, Any]] = []
    vistos: set[str] = set()
    precos = {
        (str(m["modelo"]), str(m["modelo_execucao"])): m["preco"]
        for m in _modelos_das_formas(ins)
        if m.get("preco")
    }
    for item in declarados:
        mod = str(item["modelo"])
        onde = f"modelos/{mod}"
        ficha = ins.modelos.get(mod)
        if mod in vistos:
            erros.append(ErroDelegacaoItem(slug, onde, REGRA_FONTE, "modelo repetido na fonte"))
            continue
        vistos.add(mod)
        if ficha is None:
            erros.append(ErroDelegacaoItem(slug, onde, REGRA_FONTE, f"llm:{mod} ausente na Olaria"))
            continue
        digest = _escalar(ficha, "digest") or None
        local = item["executor"] == EXECUTOR_LOCAL
        if local and digest is None:
            erros.append(ErroDelegacaoItem(slug, onde, REGRA_FONTE, f"llm:{mod} local sem digest na ficha"))
            continue
        linha: dict[str, Any] = {
            "chave": f"llm:{mod}",
            "slug": mod,
            "rotulo": _escalar(ficha, "rotulo", mod),
            "digest": digest,
            "executor": str(item["executor"]),
            "modelo_execucao": str(item["modelo_execucao"]),
            "conta_pagadora": dict(item["conta_pagadora"]),
            "ferramentas": ferramentas_local if local else True,
        }
        if preco := precos.get((mod, linha["modelo_execucao"])):
            linha["preco"] = dict(preco)
        if contas := (ins.formas.get("contas") or {}).get(linha["executor"]):
            linha["contas"] = {nome: dict(conta) for nome, conta in contas.items()}
            if linha["conta_pagadora"] not in linha["contas"].values():
                detalhe = f"conta do modelo fora de contas/{linha['executor']} em {FONTE_FORMAS}.yaml"
                erros.append(ErroDelegacaoItem(slug, f"{onde}/conta_pagadora", REGRA_FONTE, detalhe))
        if (mod == padrao_esperado) if padrao_esperado is not None else bool(item.get("padrao")):
            linha["padrao"] = True
        linhas.append(linha)
    erros.extend(_conferir_padrao_modelos(slug, declarados, linhas, padrao_esperado))
    return linhas, erros


def _conferir_padrao_modelos(
    slug: str,
    declarados: Sequence[Mapping[str, Any]],
    linhas: Sequence[Mapping[str, Any]],
    padrao_esperado: str | None,
) -> list[ErroDelegacaoItem]:
    if padrao_esperado is None:
        padroes = [str(m["modelo"]) for m in declarados if m.get("padrao")]
        if len(padroes) != 1:
            return [
                ErroDelegacaoItem(slug, "modelos", REGRA_FONTE, f"exatamente um modelo padrão, e a fonte marca {padroes}")
            ]
        return []
    if padrao_esperado and not any(linha.get("padrao") for linha in linhas):
        return [
            ErroDelegacaoItem(
                slug,
                "modelos",
                REGRA_FONTE,
                f"modelo padrão '{padrao_esperado}' ausente nos modelos compilados da fonte",
            )
        ]
    return []


def _modelo_padrao(linhas: Sequence[Mapping[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    """O par `modelo` e `conta_pagadora` que a porta usa quando a chamada não escolhe."""
    padrao = next(linha for linha in linhas if linha.get("padrao"))
    fora = {"conta_pagadora", "contas", "padrao", "ferramentas"}
    return {k: v for k, v in padrao.items() if k not in fora}, dict(padrao["conta_pagadora"])


def _limites_locais(
    declarados: Sequence[Mapping[str, Any]],
    num_ctx: int | None,
    vram_max_mib: int | None = None,
) -> dict[str, int]:
    locais = [m for m in declarados if m["executor"] == EXECUTOR_LOCAL]
    if not locais:
        return {}
    limites: dict[str, int] = {}
    if num_ctx:
        limites["num_ctx"] = num_ctx
    if vram_max_mib:
        limites["vram_max_mib"] = vram_max_mib
    return limites


def _ler_teto(
    slug: str,
    onde: str,
    linhas: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, int], list[ErroDelegacaoItem]]:
    if len(linhas) != 1:
        return {}, [ErroDelegacaoItem(slug, onde, REGRA_FONTE, f"exatamente um teto, e a ficha traz {len(linhas)}")]
    teto: dict[str, int] = {}
    erros: list[ErroDelegacaoItem] = []
    for campo, nome in (("turnos", "turnos"), ("chamadas", "chamadas"), ("segundos", "tempo_maximo")):
        valor = _inteiro(linhas[0].get(campo))
        if valor is None:
            erros.append(
                ErroDelegacaoItem(slug, f"{onde}/{campo}", REGRA_FONTE, f"não é inteiro: {linhas[0].get(campo)!r}")
            )
        else:
            teto[nome] = valor
    return teto, erros


def _ler_maximos(papel: str, ficha: Mapping[str, Any], senioridade: str) -> _Maximos | None:
    def da_senioridade(campo: str) -> list[Mapping[str, Any]]:
        return [linha for linha in _linhas(ficha, campo) if linha.get("senioridade") == senioridade]

    teto, erros = _ler_teto(f"perfil:{papel}", "maximos", da_senioridade("maximos"))
    if erros:
        return None
    modelos = sorted(da_senioridade("modelos-maximos"), key=lambda m: _inteiro(m.get("ordem")) or 0)
    recorte = {
        (str(r.get("verbo") or "").removeprefix("verbo:"), str(r.get("ato") or ""))
        for r in da_senioridade("recorte-maximo")
    }
    return _Maximos(teto, tuple(str(m["modelo"]).removeprefix("llm:") for m in modelos), tuple(sorted(recorte)))


def _conferir_maximos(
    slug: str,
    maximos: _Maximos,
    teto: Mapping[str, int],
    modelos: Sequence[str],
    recorte: Sequence[Mapping[str, Any]],
) -> list[ErroDelegacaoItem]:
    erros = [
        ErroDelegacaoItem(slug, f"teto/{campo}", REGRA_FONTE, f"{valor} acima do máximo do perfil ({maximos.teto[campo]})")
        for campo, valor in teto.items()
        if valor > maximos.teto[campo]
    ]
    for mod in modelos:
        if mod not in maximos.modelos:
            erros.append(
                ErroDelegacaoItem(slug, f"modelos/{mod}", REGRA_FONTE, f"fora do máximo do perfil: {list(maximos.modelos)}")
            )
    for linha in recorte:
        par = (str(linha.get("verbo") or "").removeprefix("verbo:"), str(linha.get("ato") or ""))
        if par not in maximos.recorte:
            maximo = [f"{v} {a}" for v, a in maximos.recorte]
            erros.append(
                ErroDelegacaoItem(slug, f"recorte/{par[0]}/{par[1]}", REGRA_FONTE, f"fora do máximo do perfil: {maximo}")
            )
    return erros


# --- instrução --------------------------------------------------------------------------------


def _ler_encargo(
    slug: str,
    ficha: Mapping[str, Any],
    ins: _Insumos,
) -> tuple[str, str, list[str], list[ErroDelegacaoItem]]:
    """Chave e texto da instrução padrão, e os parâmetros obrigatórios da ficha."""
    parametros = [str(p).strip() for p in _valores(ficha, "parametros-obrigatorios") if str(p).strip()]
    instrucoes = _alvos_da_classe(ficha, "usa", "instrucao")
    if slug in CADEIRINHAS_SEM_INSTRUCAO and not instrucoes:
        return "", "", parametros or ["tarefa"], []
    erros: list[ErroDelegacaoItem] = []
    if not parametros:
        erros.append(ErroDelegacaoItem(slug, "parametros-obrigatorios", REGRA_FONTE, "ficha sem parâmetro obrigatório"))
    if len(instrucoes) != 1:
        erros.append(
            ErroDelegacaoItem(slug, "usa", REGRA_FONTE, f"exatamente uma instrução padrão, e a ficha liga {instrucoes}")
        )
        return "", "", parametros, erros
    chave = f"instrucao:{instrucoes[0]}"
    ficha_inst = ins.instrucoes.get(instrucoes[0])
    texto = str((ficha_inst or {}).get("texto") or "").strip()
    if ficha_inst is None or not texto:
        erros.append(ErroDelegacaoItem(slug, "usa", REGRA_FONTE, f"{chave} sem ficha ou sem texto no fichário"))
    elif (forma := _escalar(ficha_inst, "forma")) != "injetada":
        erros.append(ErroDelegacaoItem(slug, "usa", REGRA_FONTE, f"{chave} tem forma {forma!r}, e não 'injetada'"))
    return chave, texto, parametros, erros


# --- artefatos --------------------------------------------------------------------------------


def _fechar_artefato(corpo: Mapping[str, Any], fichas: Sequence[str], fonte: str, ins: _Insumos) -> dict[str, Any]:
    cabeca = {"versao_formato": VERSAO_FORMATO_DELEGACOES, "versao_esquema": 2}
    return {
        **cabeca,
        "procedencia": {
            "versao_formato": VERSAO_FORMATO_DELEGACOES,
            "ficha": list(fichas),
            "fonte_operacional": f"registro/delegacoes/fontes/{fonte}.yaml",
            "fornada": ins.fornada,
            "revisao": ins.revisao,
            "compilado_em": ins.compilado_em,
            "digest": "sha256:" + _digest_canonico({**cabeca, **corpo}),
        },
        **corpo,
    }


def _conferir_modelos_da_fonte(
    slug: str, aceitos: Sequence[str], fonte: Mapping[str, Any]
) -> list[ErroDelegacaoItem]:
    na_fonte = {str(m["modelo"]) for m in fonte["modelos"]}
    if set(aceitos) == na_fonte:
        return []
    so_ficha, so_fonte = sorted(set(aceitos) - na_fonte), sorted(na_fonte - set(aceitos))
    return [ErroDelegacaoItem(slug, "modelos", REGRA_FONTE, f"só na ficha: {so_ficha}; só na fonte: {so_fonte}")]


def _ler_padrao_e_vram_ficha(
    slug: str,
    ficha: Mapping[str, Any],
    aceitos: Sequence[str],
    linhas_teto: Sequence[Mapping[str, Any]],
) -> tuple[str, int | None, list[ErroDelegacaoItem]]:
    erros: list[ErroDelegacaoItem] = []
    padroes_ficha = _alvos_da_classe(ficha, "usa-por-padrao", "llm")
    padrao_ficha = ""
    if len(padroes_ficha) != 1:
        erros.append(
            ErroDelegacaoItem(
                slug,
                "usa-por-padrao",
                REGRA_FONTE,
                f"exatamente um modelo padrão em usa-por-padrao, e a ficha liga {padroes_ficha}",
            )
        )
    else:
        padrao_ficha = padroes_ficha[0]
        if padrao_ficha not in aceitos:
            erros.append(
                ErroDelegacaoItem(
                    slug,
                    "usa-por-padrao",
                    REGRA_FONTE,
                    f"modelo padrão '{padrao_ficha}' fora dos modelos aceitos em usa: {aceitos}",
                )
            )
    vram_ficha: int | None = None
    bruto_vram = linhas_teto[0].get("memoria-de-video-mib") if linhas_teto else None
    if bruto_vram not in (None, ""):
        vram_ficha = _inteiro(bruto_vram)
        if vram_ficha is None or vram_ficha < 1:
            erros.append(
                ErroDelegacaoItem(
                    slug,
                    "teto/memoria-de-video-mib",
                    REGRA_FONTE,
                    f"não é inteiro positivo: {bruto_vram!r}",
                )
            )
    return padrao_ficha, vram_ficha, erros


def _compilar_cadeirinha(
    slug: str,
    ficha: Mapping[str, Any],
    fonte: Mapping[str, Any],
    ins: _Insumos,
) -> tuple[dict[str, Any] | None, list[ErroDelegacaoItem]]:
    from delegacao.montador import montar_instrucao
    from tokenizador import medir_tokens

    senioridade = _escalar(ficha, "senioridade")
    frase = _escalar(ficha, "frase")
    recorte = _linhas(ficha, "recorte")
    erros: list[ErroDelegacaoItem] = []
    if not frase:
        erros.append(ErroDelegacaoItem(slug, "frase", REGRA_FONTE, "ficha sem frase"))

    aceitos = _alvos_da_classe(ficha, "usa", "llm")
    erros.extend(_conferir_modelos_da_fonte(slug, aceitos, fonte))
    linhas_teto = _linhas(ficha, "teto")
    teto, err_teto = _ler_teto(slug, "teto", linhas_teto)
    padrao_ficha, vram_ficha, err_ficha = _ler_padrao_e_vram_ficha(slug, ficha, aceitos, linhas_teto)
    erros.extend(err_ficha)
    chave_inst, texto_inst, parametros, err_inst = _ler_encargo(slug, ficha, ins)
    superficie, err_sup = superficie_do_recorte(slug, recorte, parametros, ins)
    modelos, err_mod = _compilar_modelos(
        slug,
        fonte["modelos"],
        ins,
        ferramentas_local=_recorte_somente_leitura(superficie),
        padrao_esperado=padrao_ficha,
    )
    erros.extend([*err_mod, *err_sup, *err_teto, *err_inst])

    papeis = _alvos_da_classe(ficha, "veste", "perfil")
    ficha_perfil = ins.perfis.get(papeis[0]) if len(papeis) == 1 else None
    maximos = _ler_maximos(papeis[0], ficha_perfil, senioridade) if ficha_perfil is not None else None
    if maximos is None:
        erros.append(
            ErroDelegacaoItem(
                slug, "veste", REGRA_FONTE, f"exatamente um perfil com máximos para {senioridade!r}, e a ficha veste {papeis}"
            )
        )
    elif not err_teto:
        erros.extend(_conferir_maximos(slug, maximos, teto, aceitos, recorte))

    ferramentas, sem_resumo = compor_ferramentas_anunciadas(
        atos_por_verbo=superficie["atos_por_verbo"],
        alvos_por_verbo=superficie["alvos_por_verbo"],
        fronteiras_por_verbo=superficie["fronteiras_por_verbo"],
        detalhes_por_verbo=ins.detalhes_por_verbo,
        formas_por_verbo=ins.formas_por_verbo,
    )
    for verbo_falta, ato_falta in sem_resumo:
        erros.append(
            ErroDelegacaoItem(
                slug,
                f"recorte/{verbo_falta}/{ato_falta}",
                REGRA_FONTE,
                f"{verbo_falta} {ato_falta} sem resumo em registro/verbos/{verbo_falta}.yaml",
            )
        )
    if erros or ficha_perfil is None:
        return None, erros

    teto_padrao_local = ins.formas[BLOCO_JUNIOR_E_PLENO]["teto"]
    contexto_local = _inteiro(linhas_teto[0].get("contexto-local")) or teto_padrao_local.get("num_ctx")
    vram_max_mib = vram_ficha or teto_padrao_local.get("vram_max_mib")
    modelo, conta = _modelo_padrao(modelos)
    corpo: dict[str, Any] = {
        "delegacao": slug,
        "chave": f"delegacao:{slug}",
        "rotulo": _escalar(ficha, "rotulo", slug),
        "estado": "declarada",
        "papel": papeis[0],
        "senioridade": senioridade,
        "frase": frase,
        "ator": {
            "tipo": "cadeirinha",
            "chave": f"cadeirinha:{slug}",
            "slug": slug,
            "rotulo": _escalar(ficha, "rotulo", slug),
            "dinamico": False,
            "parametro": None,
        },
        "perfil": {
            "chave": f"perfil:{papeis[0]}",
            "slug": papeis[0],
            "rotulo": _escalar(ficha_perfil, "rotulo", papeis[0]),
            "resumo": _escalar(ficha_perfil, "resumo"),
        },
        "modelos": modelos,
        "modelo": modelo,
        "conta_pagadora": conta,
        "superficie": superficie,
        "teto": {**teto, **_limites_locais(fonte["modelos"], contexto_local, vram_max_mib)},
        "parametros_obrigatorios": parametros,
        "fecho": {"saidas_obrigatorias": list(SAIDAS_OBRIGATORIAS_FECHO)},
        "pre_voo": {"parametros_obrigatorios": parametros, **({"instrucao": chave_inst} if chave_inst else {})},
    }
    corpo["instrucao_montada"] = montar_instrucao(corpo, corpo_instrucao=texto_inst)
    corpo["ferramentas_anunciadas"] = ferramentas
    medida = medir_tokens(corpo["instrucao_montada"])
    payload_ferr = payload_mcp_para_tokens(ferramentas)
    tokens_ferr = medir_tokens(payload_ferr).tokens if payload_ferr else 0
    corpo["tamanho_tokens"] = {
        "instrucao": medida.tokens,
        "ferramentas": tokens_ferr,
        "contador": medida.metodo,
    }
    fichas = [f"cadeirinha:{slug}", f"perfil:{papeis[0]}", *(m["chave"] for m in modelos)]
    return _fechar_artefato(corpo, [*fichas, *([chave_inst] if chave_inst else [])], slug, ins), []


def _compilar_senior(
    ins: _Insumos,
    slug: str = SENIORIDADE_SENIOR,
    ficha: Mapping[str, Any] | None = None,
    fonte: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, list[ErroDelegacaoItem]]:
    """A sênior: abre a cadeira dita no despacho, no alcance de quem chamou.

    Sem ficha, sai inteira do bloco `senior` de formas.yaml, e o despacho escolhe uma das instruções
    fichadas. A cadeirinha pronta que declara senioridade sênior troca dele o rótulo, a frase, os
    modelos e o teto, e a instrução dela é o prompt.
    """
    bloco = ins.formas[SENIORIDADE_SENIOR]
    declarados = (fonte or bloco)["modelos"]
    modelos, erros = _compilar_modelos(slug if ficha else FONTE_FORMAS, declarados, ins, ferramentas_local=False)
    parametros, chave_inst = list(bloco["pre_voo"]["parametros_obrigatorios"]), ""
    teto = {k: v for k, v in bloco["teto"].items() if k != "num_ctx"}
    ficha_delegacao = ins.delegacoes.get(slug) if ficha is None else None
    rotulo = _escalar(ficha_delegacao, "rotulo", slug) if ficha_delegacao is not None else slug
    frase = str(bloco["frase"])
    if ficha is not None and fonte is not None:
        rotulo, frase = _escalar(ficha, "rotulo", slug), _escalar(ficha, "frase", frase)
        erros.extend(_conferir_modelos_da_fonte(slug, _alvos_da_classe(ficha, "usa", "llm"), fonte))
        if _linhas(ficha, "recorte"):
            erros.append(ErroDelegacaoItem(slug, "recorte", REGRA_FONTE, "a sênior alcança o mesmo que quem a chamou"))
        if linhas_teto := _linhas(ficha, "teto"):
            teto_da_ficha, err_teto = _ler_teto(slug, "teto", linhas_teto)
            teto.update(teto_da_ficha)
            erros.extend(err_teto)
        if _alvos_da_classe(ficha, "usa", "instrucao"):
            chave_inst, _, do_encargo, err_inst = _ler_encargo(slug, ficha, ins)
            parametros = list(dict.fromkeys(["cadeira", *do_encargo]))
            erros.extend(err_inst)
    if erros:
        return None, erros
    modelo, conta = _modelo_padrao(modelos)
    corpo: dict[str, Any] = {
        "delegacao": slug,
        "chave": f"delegacao:{slug}",
        "rotulo": rotulo,
        "estado": "declarada",
        "senioridade": SENIORIDADE_SENIOR,
        "frase": frase,
        "ator": {
            "tipo": "especialista",
            "chave": f"cadeirinha:{slug}" if ficha else None,
            "slug": None,
            "rotulo": "especialista em cadeira",
            "dinamico": True,
            "parametro": "cadeira",
        },
        "modelos": modelos,
        "modelo": modelo,
        "conta_pagadora": conta,
        "superficie": _superficie_da_senior(ins),
        "teto": {**teto, **_limites_locais(declarados, bloco["teto"].get("num_ctx"), bloco["teto"].get("vram_max_mib"))},
        "parametros_obrigatorios": parametros,
        "pre_voo": {"parametros_obrigatorios": parametros, **({"instrucao": chave_inst} if chave_inst else {})},
    }
    if not chave_inst:
        corpo["instrucoes"] = [f"instrucao:{inst}" for inst in sorted(ins.instrucoes)]
    origem_ficha = [f"cadeirinha:{slug}"] if ficha else ([f"delegacao:{slug}"] if ficha_delegacao is not None else [])
    fichas = [*origem_ficha, *(m["chave"] for m in modelos)]
    if chave_inst:
        fichas.append(chave_inst)
    return _fechar_artefato(corpo, fichas, slug if ficha else FONTE_FORMAS, ins), []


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


def _superficie_do_maximo(
    onde: str, recorte: Sequence[tuple[str, str]], ins: _Insumos
) -> tuple[dict[str, Any], list[ErroDelegacaoItem]]:
    """O recorte máximo já conferido, com o alvo do despacho como marcador em cada ato que grava."""
    linhas = [
        {
            "verbo": verbo,
            "ato": ato,
            "alvo": MARCADOR_ALVO if ins.ops_por_verbo.get(verbo, {}).get(ato) in ATOS_QUE_GRAVAM else "",
        }
        for verbo, ato in recorte
    ]
    return superficie_do_recorte(onde, linhas, ("alvo",), ins)


def _modelos_do_maximo(
    onde: str, slugs: Sequence[str], superficie: Mapping[str, Any], ins: _Insumos
) -> tuple[list[dict[str, Any]], dict[str, int], list[ErroDelegacaoItem]]:
    """Modelos do papel com o executor e a conta declarados em formas.yaml; o primeiro da ordem é o padrão."""
    catalogo = {str(m["modelo"]): m for m in _modelos_das_formas(ins)}
    erros = [
        ErroDelegacaoItem(onde, f"modelos/{slug}", REGRA_FONTE, f"sem executor em {_CAMINHO_FONTES}/{FONTE_FORMAS}.yaml")
        for slug in slugs
        if slug not in catalogo
    ]
    if erros:
        return [], {}, erros
    declarados = [{**catalogo[slug], "padrao": ordem == 0} for ordem, slug in enumerate(slugs)]
    linhas, erros = _compilar_modelos(
        onde, declarados, ins, ferramentas_local=_recorte_somente_leitura(superficie)
    )
    teto_local = ins.formas[BLOCO_JUNIOR_E_PLENO]["teto"]
    return linhas, _limites_locais(declarados, teto_local.get("num_ctx"), teto_local.get("vram_max_mib")), erros


def _bloco_maximos(ins: _Insumos) -> tuple[list[dict[str, Any]], list[ErroDelegacaoItem]]:
    """O recorte, os modelos e o teto de cada par de papel e senioridade.

    A cadeirinha feita na hora sai daqui: `superficie`, `modelos_aceitos` e `limites_locais` já
    passaram pela mesma conferência da pronta.
    """
    blocos: list[dict[str, Any]] = []
    erros: list[ErroDelegacaoItem] = []
    for papel, ficha in sorted(ins.perfis.items()):
        for senioridade in sorted({str(linha.get("senioridade")) for linha in _linhas(ficha, "maximos")}):
            maximos = _ler_maximos(papel, ficha, senioridade)
            if maximos is None:
                continue
            recorte: dict[str, list[str]] = {}
            for verbo, ato in maximos.recorte:
                recorte.setdefault(verbo, []).append(ato)
            onde = f"feita-na-hora-{papel}-{senioridade}"
            superficie, err_superficie = _superficie_do_maximo(onde, maximos.recorte, ins)
            modelos, limites, err_modelos = _modelos_do_maximo(onde, maximos.modelos, superficie, ins)
            erros.extend([*err_superficie, *err_modelos])
            blocos.append(
                {
                    "papel": papel,
                    "senioridade": senioridade,
                    "resumo": _escalar(ficha, "resumo"),
                    "atos_por_verbo": recorte,
                    "modelos": list(maximos.modelos),
                    "teto": dict(maximos.teto),
                    "superficie": superficie,
                    "modelos_aceitos": modelos,
                    "limites_locais": limites,
                }
            )
    return blocos, erros


def _montar_indice(
    compiladas: Mapping[str, Mapping[str, Any]], maximos: Sequence[Mapping[str, Any]], ins: _Insumos
) -> dict[str, Any]:
    copiados = (
        "chave", "rotulo", "estado", "papel", "senioridade", "frase", "ator", "modelos", "modelo",
        "conta_pagadora", "teto", "parametros_obrigatorios", "tamanho_tokens",
    )  # fmt: skip
    lista = [
        {
            "slug": slug,
            **{campo: art[campo] for campo in copiados if campo in art},
            "verbos": art["superficie"]["verbos"],
            "atos_catalogo": art["superficie"]["atos_catalogo"],
            "arquivo": f"{slug}.yaml",
            "digest": art["procedencia"]["digest"],
        }
        for slug, art in sorted(compiladas.items())
    ]
    teto_do_encargo, teto_da_senior = (ins.formas[b]["teto"] for b in (BLOCO_JUNIOR_E_PLENO, SENIORIDADE_SENIOR))
    conteudo = {
        "delegacoes": lista,
        "maximos": list(maximos),
        "padroes": {
            "junior": dict(teto_do_encargo),
            "pleno": dict(teto_do_encargo),
            SENIORIDADE_SENIOR: dict(teto_da_senior),
        },
        "totais": {"delegacoes": len(lista)},
    }
    return {
        "versao_formato": VERSAO_FORMATO_DELEGACOES,
        "procedencia": {
            "versao_formato": VERSAO_FORMATO_DELEGACOES,
            "ficha": ["classe:cadeirinha", "classe:perfil", "classe:llm", "classe:instrucao"],
            "fornada": ins.fornada,
            "revisao": ins.revisao,
            "compilado_em": ins.compilado_em,
            "digest": _digest_canonico(conteudo),
        },
        **conteudo,
    }


def _conferir_paridade(
    prontas: Mapping[str, Any],
    fontes: Mapping[str, Any],
    com_erro: frozenset[str],
) -> list[ErroDelegacaoItem]:
    erros: list[ErroDelegacaoItem] = []
    if FONTE_FORMAS not in fontes and FONTE_FORMAS not in com_erro:
        erros.append(ErroDelegacaoItem(FONTE_FORMAS, "fonte", REGRA_FONTE, f"falta {_CAMINHO_FONTES}/{FONTE_FORMAS}.yaml"))
    for slug in sorted((set(prontas) ^ set(fontes)) - com_erro - {FONTE_FORMAS}):
        if slug in fontes:
            detalhe = f"fonte '{slug}.yaml' sem ficha de cadeirinha com senioridade na Olaria"
        else:
            detalhe = f"ficha sem fonte em {_CAMINHO_FONTES}/{slug}.yaml"
        erros.append(ErroDelegacaoItem(slug, "fonte", REGRA_FONTE, detalhe))
    return erros


def compilar_delegacoes(pedido: PedidoCompilacaoDelegacoes) -> ResultadoCompilacaoDelegacoes:
    """Valida, cruza e materializa a projeção compilada em `pedido.saida_dir`."""
    esquema = _carregar_esquema(pedido.arvore_harness)
    vigentes, retirados, ops_por_verbo, formas_por_verbo, detalhes_por_verbo = _carregar_porta_e_verbos(
        pedido.arvore_harness
    )
    prontas = cadeirinhas_prontas(pedido.por_classe.get("cadeirinha", ()))
    fontes, erros = _carregar_fontes(pedido.arvore_harness, esquema)
    erros.extend(_conferir_paridade(prontas, fontes, frozenset(e.delegacao for e in erros)))
    if FONTE_FORMAS not in fontes:
        raise ErroCompilacaoDelegacao(erros)

    perfis = _indexar("perfil", pedido.por_classe.get("perfil", ()))
    insumos = _Insumos(
        verbos_vigentes=vigentes,
        verbos_retirados=retirados,
        ops_por_verbo=ops_por_verbo,
        atos_com_alvo={v: frozenset(f) for v, f in formas_por_verbo.items()},
        formas_por_verbo=formas_por_verbo,
        detalhes_por_verbo=detalhes_por_verbo,
        perfis={slug: ficha for slug, ficha in perfis.items() if _linhas(ficha, "maximos")},
        delegacoes=_indexar("delegacao", pedido.por_classe.get("delegacao", ())),
        modelos=_indexar("llm", pedido.por_classe.get("llm", ())),
        verbos_fichario=_indexar("verbo", pedido.por_classe.get("verbo", ())),
        substratos=_indexar("substrato", pedido.por_classe.get("substrato", ())),
        instrucoes=_indexar("instrucao", pedido.por_classe.get("instrucao", ())),
        formas=fontes[FONTE_FORMAS],
        fornada=pedido.fornada,
        revisao=pedido.revisao,
        compilado_em=pedido.compilado_em,
    )

    compiladas: dict[str, dict[str, Any]] = {}
    senior, err_senior = _compilar_senior(insumos)
    erros.extend(err_senior)
    if senior is not None:
        compiladas[SENIORIDADE_SENIOR] = senior
    for slug in sorted(set(prontas) & set(fontes)):
        ficha, fonte = prontas[slug], fontes[slug]
        if _escalar(ficha, "senioridade") == SENIORIDADE_SENIOR:
            art, err_item = _compilar_senior(insumos, slug, ficha, fonte)
        else:
            art, err_item = _compilar_cadeirinha(slug, ficha, fonte, insumos)
        erros.extend(err_item)
        if art is not None:
            compiladas[slug] = art
    maximos, err_maximos = _bloco_maximos(insumos)
    erros.extend(err_maximos)
    if erros:
        raise ErroCompilacaoDelegacao(erros)

    artefatos: list[ArtefatoDelegacaoCompilado] = []
    for slug, art in sorted(compiladas.items()):
        destino = pedido.saida_dir / f"{slug}.yaml"
        _gravar_atomico(destino, _emitir_yaml(art))
        artefatos.append(ArtefatoDelegacaoCompilado(slug, destino, str(art["procedencia"]["digest"])))

    indice = _montar_indice(compiladas, maximos, insumos)
    indice_arq = pedido.saida_dir / "indice.json"
    _gravar_atomico(
        indice_arq,
        (json.dumps(indice, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"),
    )
    return ResultadoCompilacaoDelegacoes(tuple(artefatos), indice_arq, str(indice["procedencia"]["digest"]))


class _EmissorSemAncora(yaml.SafeDumper):
    """Repete a lista em vez de apontar para ela, e deixa o texto montado legível em bloco."""

    def ignore_aliases(self, data: Any) -> bool:  # noqa: ARG002
        return True


def _representar_texto(emissor: yaml.SafeDumper, texto: str) -> yaml.ScalarNode:
    return emissor.represent_scalar("tag:yaml.org,2002:str", texto, style="|" if "\n" in texto else None)


_EmissorSemAncora.add_representer(str, _representar_texto)


def _emitir_yaml(artefato: Mapping[str, Any]) -> bytes:
    texto = yaml.dump(dict(artefato), Dumper=_EmissorSemAncora, allow_unicode=True, sort_keys=False)
    return texto.encode("utf-8")
