"""Compilador da projeção `sintonias.json` a partir das receitas de índice e do catálogo.

Integra `biblioteca:sintonia` (`ler_receitas`) dinamicamente a partir da árvore de release de
`platafirma-motor`, confere o cruzamento com as fichas do catálogo da Olaria, lê o balde
`frases-da-pratica` pela API de eventos sem vazamento de prova e emite cada sintonia no formato
exigido por `platafirma-motor@sintonia/api/universos.py`.
"""
from __future__ import annotations

import hashlib
import http.client
import importlib.util
import json
import os
import re
import sys
import unicodedata
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

from .compilador import (
    ErroCompilacaoProjecao,
    ErroLeitorIndisponivel,
    _alvos_ligacao,
    _escalar,
    _lista_texto,
    _primeiro_campo,
    _slug_da_ficha,
)

FICHAS_DA_PROJECAO: tuple[str, ...] = (
    "classe:indice",
    "classe:distribuicao",
    "classe:conjunto-de-dados",
    "classe:substrato",
    "declaracao:receitas-de-indice",
)
EVENTOS_API_PADRAO = "http://127.0.0.1:8111"
ACERVO_API_PADRAO = "http://127.0.0.1:8105"
_BALDE_FRASES = "frases-da-pratica"
_ORIGEM_CASA = "casa"
_ORIGEM_TESAURO = "tesauro"
_VERSAO_MAIOR_SINTONIA = "1"
_CHAVE_EXECUTOR_PADRAO = "servico:sintonia:sintonia"
_LIMITE_PADRAO = 5
_TIMEOUT_EVENTOS_S = 30.0
_TIMEOUT_ACERVO_S = 30.0
_LIMITE_PAGINA_TESAURO = 200
_MAX_PAGINAS_TESAURO = 50
_TETO_RESUMO_CHARS = 240
_MAX_LINHAS_DOC_CASA = 40
_MAX_ALCANCA_ROTULO = 20
_HTTP_OK = 200
_HTTP_ERRO_SERVIDOR = 500
_METODOS_LEGADOS = frozenset({"hnsw", "gin"})
_EXTENSOES_RECEITA = frozenset({".yaml", ".yml"})
_RE_SLUG = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_RE_CABECALHO_MD = re.compile(r"^#{1,6}\s+(.+?)\s*#*$")
_RE_MARCA_MD = re.compile(r"`([^`]+)`|\[([^\]]+)\]\([^)\s]+\)|\*\*(.+?)\*\*")
_REGISTRO_EMBEDDERS = Path("registro") / "embedders.toml"
_MODULOS_SINTONIA: dict[Path, ModuleType] = {}
_CLASSES_CATALOGO_CHAVES: tuple[str, ...] = (
    "shape",
    "verbo",
    "ato",
    "procedimento",
    "instrucao",
    "exploracao",
    "missao",
    "cadeira",
    "produto",
    "capacidade",
    "alavanca",
    "politica",
    "bateria",
    "gabarito",
    "biblioteca",
    "stack",
    "servico",
    "componente",
    "pipeline",
    "tela",
    "vista",
    "distribuicao",
    "conjunto-de-dados",
    "indice",
    "repositorio",
    "substrato",
)

LeitorBalde = Callable[[str, Mapping[str, str]], list[dict[str, Any]]]
LeitorTesauro = Callable[[], list[dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class _CatalogoSintonias:
    indices: Mapping[str, Mapping[str, Any]]
    conjuntos: Mapping[str, Mapping[str, Any]]
    distribuicoes: Mapping[str, Mapping[str, Any]]
    substratos: Mapping[str, Mapping[str, Any]]


@dataclass(frozen=True, slots=True)
class _FrasesDoBalde:
    exemplos: tuple[Mapping[str, Any], ...]
    falas_de_prova: frozenset[str]
    chaves_de_prova: frozenset[str]
    textos_de_prova: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class _FontesSintonias:
    por_classe: Mapping[str, Sequence[Mapping[str, Any]]]
    frases: _FrasesDoBalde | None = None
    conceitos: tuple[Mapping[str, Any], ...] | None = None
    arvore_casa: Path | None = None
    nomes_por_chave: Mapping[str, Sequence[str]] | None = None


def carregar_biblioteca_sintonia(arvore_motor: Path) -> ModuleType:
    """Importa `biblioteca:sintonia` da árvore do motor e confere `VERSAO_CONTRATO` maior 1.

    Usa `importlib.util.spec_from_file_location` com `submodule_search_locations`, limpa
    `sintonia` e `sintonia.*` de `sys.modules` no `finally` e reaproveita o módulo já carregado
    para o mesmo caminho no processo.
    """
    alvo = arvore_motor / "sintonia" / "__init__.py"
    try:
        caminho = alvo.resolve(strict=True)
    except OSError as exc:
        raise ErroCompilacaoProjecao(f"biblioteca:sintonia ausente em {alvo}: {exc}") from exc

    carregado = _MODULOS_SINTONIA.get(caminho)
    if carregado is not None:
        return carregado

    nome = "sintonia"
    spec = importlib.util.spec_from_file_location(
        nome, caminho, submodule_search_locations=[str(caminho.parent)]
    )
    if spec is None or spec.loader is None:
        raise ErroCompilacaoProjecao(f"não há carregador para biblioteca:sintonia em {caminho}")

    anteriores = {
        mod: sys.modules[mod]
        for mod in list(sys.modules)
        if mod == nome or mod.startswith(f"{nome}.")
    }
    modulo = importlib.util.module_from_spec(spec)
    sys.modules[nome] = modulo
    try:
        spec.loader.exec_module(modulo)
    except Exception as exc:
        raise ErroCompilacaoProjecao(f"falha ao importar biblioteca:sintonia em {caminho}: {exc}") from exc
    finally:
        for mod in [m for m in sys.modules if m == nome or m.startswith(f"{nome}.")]:
            del sys.modules[mod]
        sys.modules.update(anteriores)

    versao = getattr(modulo, "VERSAO_CONTRATO", None)
    if not isinstance(versao, str) or versao.split(".", 1)[0] != _VERSAO_MAIOR_SINTONIA:
        raise ErroCompilacaoProjecao(
            f"VERSAO_CONTRATO incompatível em biblioteca:sintonia: esperado {_VERSAO_MAIOR_SINTONIA}.x, recebido {versao!r}"
        )
    if not callable(getattr(modulo, "ler_receitas", None)):
        raise ErroCompilacaoProjecao("biblioteca:sintonia não expõe `ler_receitas`")

    _MODULOS_SINTONIA[caminho] = modulo
    return modulo


def _ler_hash_arquivo(caminho: Path) -> str | None:
    try:
        return hashlib.sha256(caminho.read_bytes()).hexdigest()
    except OSError:
        return None


def digest_das_receitas(arvore_motor: Path | None) -> str:
    """Calcula o digest determinístico das receitas de índice e do registro de embedders."""
    if arvore_motor is None:
        return ""
    raiz = arvore_motor.resolve()
    pasta = raiz / "registro" / "receitas-de-indice"
    embedders = raiz / _REGISTRO_EMBEDDERS
    partes: dict[str, str] = {}
    try:
        candidatos = sorted(pasta.iterdir())
    except OSError:
        candidatos = []
    for arq in candidatos:
        if arq.suffix.lower() in _EXTENSOES_RECEITA:
            digest = _ler_hash_arquivo(arq)
            if digest is not None:
                partes[f"receitas/{arq.name}"] = digest
    digest_emb = _ler_hash_arquivo(embedders)
    if digest_emb is not None:
        partes["embedders.toml"] = digest_emb
    if not partes:
        return ""
    canonico = json.dumps(partes, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonico.encode("utf-8")).hexdigest()


def compilar_sintonias(  # noqa: PLR0913 -- injeções explícitas para compilação e ensaio
    por_classe: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    arvore_motor: Path,
    arvore_casa: Path | None = None,
    env: Mapping[str, str] | None = None,
    leitor_balde: LeitorBalde | None = None,
    leitor_tesauro: LeitorTesauro | None = None,
    nomes_por_chave: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, Any]:
    """Valida receitas contra a biblioteca da sintonia e o catálogo e monta `sintonias.json`.

    Suporta receitas das origens `frases-da-pratica`, `casa` e `tesauro`. Levanta
    `ErroCompilacaoProjecao` listando todos os desvios encontrados de uma vez quando há
    erro de receita, catálogo, teto de embedders ou recorte vazio. Levanta
    `ErroLeitorIndisponivel` em falha de transporte ou resposta 5xx da API de eventos ou
    da API do acervo.
    """
    modulo = carregar_biblioteca_sintonia(arvore_motor)
    pasta_receitas = arvore_motor / "registro" / "receitas-de-indice"
    caminho_embedders = arvore_motor / _REGISTRO_EMBEDDERS
    leitura = modulo.ler_receitas(
        pasta=pasta_receitas,
        caminho_embedders=caminho_embedders,
        max_embedders=2,
    )
    catalogo = _CatalogoSintonias(
        indices=_indexar(por_classe.get("indice", ()), "indice"),
        conjuntos=_indexar(por_classe.get("conjunto-de-dados", ()), "conjunto-de-dados"),
        distribuicoes=_indexar(por_classe.get("distribuicao", ()), "distribuicao"),
        substratos=_indexar(por_classe.get("substrato", ()), "substrato"),
    )

    desvios: list[dict[str, Any]] = [dict(d) for d in leitura.desvios]
    desvios.extend(_conferir_origens_no_catalogo(leitura.origens, catalogo))
    desvios.extend(_conferir_receitas_no_catalogo(leitura.receitas, catalogo, pasta_receitas))

    frases = _carregar_frases_para_receitas(
        leitura.receitas, leitura.origens, desvios, env=env, leitor_balde=leitor_balde
    )
    conceitos = _carregar_tesauro_para_receitas(
        leitura.receitas, leitura.origens, desvios, env=env, leitor_tesauro=leitor_tesauro
    )
    fontes = _FontesSintonias(
        por_classe=por_classe,
        frases=frases,
        conceitos=conceitos,
        arvore_casa=arvore_casa,
        nomes_por_chave=nomes_por_chave,
    )
    sintonias, desvios_montagem = _montar_sintonias_validas(
        leitura.receitas, leitura.origens, catalogo.indices, fontes
    )
    desvios.extend(desvios_montagem)

    if desvios:
        raise ErroCompilacaoProjecao(_formatar_desvios(desvios))
    return {"sintonias": sintonias}


def _carregar_frases_para_receitas(
    receitas: Sequence[Mapping[str, Any]],
    origens: Mapping[str, Mapping[str, str]],
    desvios_previos: Sequence[Mapping[str, Any]],
    *,
    env: Mapping[str, str] | None,
    leitor_balde: LeitorBalde | None,
) -> _FrasesDoBalde | None:
    if not any(_tipo_origem(r, origens) == _BALDE_FRASES for r in receitas):
        return None
    ler = leitor_balde if leitor_balde is not None else _criar_leitor_eventos(env)
    try:
        return _carregar_frases_do_balde(ler)
    except ErroLeitorIndisponivel:
        if desvios_previos:
            raise ErroCompilacaoProjecao(_formatar_desvios(desvios_previos)) from None
        raise


def _carregar_tesauro_para_receitas(
    receitas: Sequence[Mapping[str, Any]],
    origens: Mapping[str, Mapping[str, str]],
    desvios_previos: Sequence[Mapping[str, Any]],
    *,
    env: Mapping[str, str] | None,
    leitor_tesauro: LeitorTesauro | None,
) -> tuple[Mapping[str, Any], ...] | None:
    if not any(_tipo_origem(r, origens) == _ORIGEM_TESAURO for r in receitas):
        return None
    ler = leitor_tesauro if leitor_tesauro is not None else _criar_leitor_tesauro(env)
    try:
        return tuple(ler())
    except ErroLeitorIndisponivel:
        if desvios_previos:
            raise ErroCompilacaoProjecao(_formatar_desvios(desvios_previos)) from None
        raise


def _montar_sintonias_validas(
    receitas: Sequence[Mapping[str, Any]],
    origens: Mapping[str, Mapping[str, str]],
    indices: Mapping[str, Mapping[str, Any]],
    fontes: _FontesSintonias,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    sintonias: list[dict[str, Any]] = []
    desvios: list[dict[str, Any]] = []
    for receita in sorted(receitas, key=lambda r: str(r.get("indice") or "")):
        ficha = indices.get(str(receita["indice"]))
        if ficha is None:
            continue
        tipo = _tipo_origem(receita, origens)
        sintonia, erro = _despachar_montagem_sintonia(tipo, receita, ficha, fontes)
        if erro is not None:
            desvios.append(erro)
        elif sintonia is not None:
            sintonias.append(sintonia)
    return sintonias, desvios


def _despachar_montagem_sintonia(
    tipo: str,
    receita: Mapping[str, Any],
    ficha: Mapping[str, Any],
    fontes: _FontesSintonias,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if tipo == _BALDE_FRASES:
        if fontes.frases is None:
            return None, None
        return _montar_sintonia(receita, ficha, fontes.frases)
    if tipo == _ORIGEM_CASA:
        return _montar_sintonia_casa(receita, ficha, fontes)
    if tipo == _ORIGEM_TESAURO:
        if fontes.conceitos is None:
            return None, None
        return _montar_sintonia_tesauro(receita, ficha, fontes.conceitos)
    return None, _desvio(
        str(receita["arquivo"]),
        "origem",
        receita.get("origem"),
        "origem-nao-suportada",
        f"Origem {receita.get('origem')!r} ainda não tem leitor no compilador de sintonias.",
    )


def _indexar(fichas: Sequence[Mapping[str, Any]], classe: str) -> dict[str, Mapping[str, Any]]:
    return {slug: ficha for ficha in fichas if (slug := _slug_da_ficha(ficha, classe))}


def _desvio(arquivo: str, campo: str, valor: Any, codigo: str, correcao: str) -> dict[str, Any]:
    return {
        "arquivo": arquivo,
        "campo": campo,
        "valor_recebido": valor,
        "codigo": codigo,
        "regra": "declaracao:receitas-de-indice",
        "correcao": correcao,
    }


def _conferir_origens_no_catalogo(
    origens: Mapping[str, Mapping[str, str]],
    catalogo: _CatalogoSintonias,
) -> list[dict[str, Any]]:
    desvios: list[dict[str, Any]] = []
    for nome, corpo in sorted(origens.items()):
        conj = str(corpo.get("conjunto_de_dados") or "")
        dist = str(corpo.get("distribuicao") or "")
        sub = str(corpo.get("substrato") or "")
        if conj not in catalogo.conjuntos:
            desvios.append(_desvio("origens.yaml", f"origens.{nome}.conjunto_de_dados", conj, "referencia-inexistente", f"Crie ou corrija conjunto-de-dados:{conj}."))
        ficha_dist = catalogo.distribuicoes.get(dist)
        if ficha_dist is None:
            desvios.append(_desvio("origens.yaml", f"origens.{nome}.distribuicao", dist, "referencia-inexistente", f"Crie ou corrija distribuicao:{dist}."))
        if sub not in catalogo.substratos:
            desvios.append(_desvio("origens.yaml", f"origens.{nome}.substrato", sub, "referencia-inexistente", f"Crie ou corrija substrato:{sub}."))
        if ficha_dist is not None:
            if f"conjunto-de-dados:{conj}" not in _alvos_ligacao(ficha_dist, "distribui"):
                desvios.append(_desvio("origens.yaml", f"origens.{nome}.distribuicao", dist, "amarracao-divergente", f"distribuicao:{dist} não aponta conjunto-de-dados:{conj} em distribui."))
            if f"substrato:{sub}" not in _alvos_ligacao(ficha_dist, "mora-em"):
                desvios.append(_desvio("origens.yaml", f"origens.{nome}.substrato", sub, "amarracao-divergente", f"distribuicao:{dist} não aponta substrato:{sub} em mora-em."))
    return desvios


def _conferir_recorte(arquivo: str, recorte: Any) -> list[dict[str, Any]]:
    if recorte is None or recorte == []:
        return []
    if not isinstance(recorte, (list, tuple)):
        return [_desvio(arquivo, "recorte", recorte, "violacao-de-esquema", "Informe recorte como lista de pares {atributo, valor}.")]
    desvios: list[dict[str, Any]] = []
    for idx, par in enumerate(recorte):
        if not isinstance(par, Mapping) or set(par.keys()) != {"atributo", "valor"}:
            desvios.append(_desvio(arquivo, f"recorte[{idx}]", par, "violacao-de-esquema", "Cada item de recorte deve ter exatamente atributo e valor."))
            continue
        attr, val = par.get("atributo"), par.get("valor")
        if not isinstance(attr, str) or not _RE_SLUG.fullmatch(attr):
            desvios.append(_desvio(arquivo, f"recorte[{idx}].atributo", attr, "violacao-de-esquema", "Use slug válido em recorte[].atributo."))
        if not ((isinstance(val, str) and bool(val.strip())) or isinstance(val, bool) or type(val) is int):
            desvios.append(_desvio(arquivo, f"recorte[{idx}].valor", val, "violacao-de-esquema", "Use texto não vazio, booleano ou inteiro em recorte[].valor."))
    return desvios


def _conferir_receitas_no_catalogo(
    receitas: Sequence[Mapping[str, Any]],
    catalogo: _CatalogoSintonias,
    pasta_receitas: Path,
) -> list[dict[str, Any]]:
    desvios: list[dict[str, Any]] = []
    slugs_receitas: set[str] = set()
    for receita in receitas:
        slug, arquivo = str(receita["indice"]), str(receita["arquivo"])
        slugs_receitas.add(slug)
        if Path(arquivo).stem != slug:
            desvios.append(_desvio(arquivo, "indice", slug, "nome-divergente", f"Nome do arquivo ({Path(arquivo).stem}) deve coincidir com indice ({slug})."))
        desvios.extend(_conferir_recorte(arquivo, receita.get("recorte")))
        ficha = catalogo.indices.get(slug)
        if ficha is None:
            desvios.append(_desvio(arquivo, "indice", slug, "referencia-inexistente", f"Crie a ficha indice:{slug} no catálogo antes de subir a receita."))
            continue
        emb = str(receita["embedder"]).strip().lower()
        usa = [a.removeprefix("embedder:").strip().lower() for a in _alvos_ligacao(ficha, "usa") if a.strip()]
        if usa != [emb]:
            desvios.append(_desvio(arquivo, "embedder", emb, "embedder-divergente", f"Iguale embedder da receita à ligação usa de indice:{slug} ({usa or ['ausente']})."))

    existentes = (
        {p.stem for p in pasta_receitas.iterdir() if p.is_file() and p.suffix.lower() in _EXTENSOES_RECEITA and p.name != "origens.yaml"}
        if pasta_receitas.is_dir()
        else set()
    )
    for slug, ficha in sorted(catalogo.indices.items()):
        metodo = str(_escalar(_primeiro_campo(ficha, "metodo-de-acesso"), "")).strip().lower()
        if metodo in _METODOS_LEGADOS:
            continue
        if (_CHAVE_EXECUTOR_PADRAO in _alvos_ligacao(ficha, "chega-por") or _alvos_ligacao(ficha, "usa")) and slug not in slugs_receitas and slug not in existentes:
            desvios.append(_desvio(f"{slug}.yaml", "indice", slug, "receita-inexistente", f"Crie a receita {slug}.yaml correspondente à ficha indice:{slug}."))
    return desvios


def _tipo_origem(receita: Mapping[str, Any], origens: Mapping[str, Mapping[str, str]]) -> str:
    nome = str(receita.get("origem") or "").strip()
    info = origens.get(nome)
    conjunto = str(info.get("conjunto_de_dados") or "").strip() if isinstance(info, Mapping) else ""
    for candidato in (_BALDE_FRASES, _ORIGEM_CASA, _ORIGEM_TESAURO):
        if nome == candidato or conjunto == candidato:
            return candidato
    return ""


def _decodificar_pagina_tesauro(bruto: bytes, rota: str) -> tuple[list[dict[str, Any]], str | None]:
    try:
        doc = json.loads(bruto.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ErroLeitorIndisponivel(f"API do acervo devolveu JSON inválido em {rota}: {exc}") from exc
    itens = doc.get("itens") if isinstance(doc, Mapping) else None
    if not isinstance(itens, list):
        raise ErroLeitorIndisponivel(f"API do acervo devolveu formato inesperado em {rota}")
    proximo = doc.get("proximo")
    prox_str = str(proximo) if proximo is not None and str(proximo).strip() else None
    return [item for item in itens if isinstance(item, dict)], prox_str


def _requisitar_pagina_tesauro(
    partes: urllib.parse.SplitResult,
    prefixo: str,
    cursor: str | None,
) -> tuple[list[dict[str, Any]], str | None]:
    params: dict[str, str] = {
        "campos": "codigo,estado,ficha,nomes",
        "limite": str(_LIMITE_PAGINA_TESAURO),
    }
    if cursor is not None:
        params["cursor"] = cursor
    rota = f"{prefixo}/api/tesauro/conceitos"
    alvo = f"{rota}?{urllib.parse.urlencode(sorted(params.items()))}"
    conn_cls = http.client.HTTPSConnection if partes.scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(partes.hostname or "", partes.port, timeout=_TIMEOUT_ACERVO_S)
    try:
        conn.request("GET", alvo, headers={"Accept": "application/json"})
        resp = conn.getresponse()
        bruto, status = resp.read(), resp.status
    except (OSError, TimeoutError, http.client.HTTPException) as exc:
        raise ErroLeitorIndisponivel(f"API do acervo indisponível em {rota}: {exc}") from exc
    finally:
        conn.close()
    if status >= _HTTP_ERRO_SERVIDOR:
        raise ErroLeitorIndisponivel(f"API do acervo respondeu {status} em {rota}")
    if status != _HTTP_OK:
        raise ErroCompilacaoProjecao(f"API do acervo recusou leitura em {alvo} (HTTP {status})")
    return _decodificar_pagina_tesauro(bruto, rota)


def _criar_leitor_tesauro(env: Mapping[str, str] | None) -> LeitorTesauro:
    amb = os.environ if env is None else env
    base_url = (amb.get("ACERVO_API_URL") or ACERVO_API_PADRAO).strip().rstrip("/")
    partes = urllib.parse.urlsplit(base_url)
    if partes.scheme not in ("http", "https") or not partes.hostname:
        raise ErroCompilacaoProjecao(f"ACERVO_API_URL inválida: {base_url!r}")
    prefixo = partes.path.rstrip("/")

    def _ler_todos() -> list[dict[str, Any]]:
        acumulado: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(_MAX_PAGINAS_TESAURO):
            pagina, cursor = _requisitar_pagina_tesauro(partes, prefixo, cursor)
            acumulado.extend(pagina)
            if cursor is None or not pagina:
                break
        return acumulado

    return _ler_todos


def _criar_leitor_eventos(env: Mapping[str, str] | None) -> LeitorBalde:
    amb = os.environ if env is None else env
    base_url = (amb.get("EVENTOS_API_URL") or EVENTOS_API_PADRAO).strip().rstrip("/")
    partes = urllib.parse.urlsplit(base_url)
    if partes.scheme not in ("http", "https") or not partes.hostname:
        raise ErroCompilacaoProjecao(f"EVENTOS_API_URL inválida: {base_url!r}")
    prefixo = partes.path.rstrip("/")

    def _ler(balde: str, filtros: Mapping[str, str]) -> list[dict[str, Any]]:
        query = urllib.parse.urlencode(sorted(filtros.items()))
        rota = f"{prefixo}/eventos/baldes/{urllib.parse.quote(balde, safe='')}"
        alvo = f"{rota}?{query}" if query else rota
        conn_cls = http.client.HTTPSConnection if partes.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(partes.hostname or "", partes.port, timeout=_TIMEOUT_EVENTOS_S)
        try:
            conn.request("GET", alvo, headers={"Accept": "application/json"})
            resp = conn.getresponse()
            bruto, status = resp.read(), resp.status
        except (OSError, TimeoutError, http.client.HTTPException) as exc:
            raise ErroLeitorIndisponivel(f"API de eventos indisponível em {rota}: {exc}") from exc
        finally:
            conn.close()
        if status >= _HTTP_ERRO_SERVIDOR:
            raise ErroLeitorIndisponivel(f"API de eventos respondeu {status} em {rota}")
        if status != _HTTP_OK:
            raise ErroCompilacaoProjecao(f"API de eventos recusou leitura em {alvo} (HTTP {status})")
        try:
            doc = json.loads(bruto.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ErroLeitorIndisponivel(f"API de eventos devolveu JSON inválido em {rota}: {exc}") from exc
        itens = doc.get("itens") if isinstance(doc, Mapping) else None
        if not isinstance(itens, list):
            raise ErroLeitorIndisponivel(f"API de eventos devolveu formato inesperado em {rota}")
        return [item for item in itens if isinstance(item, dict)]

    return _ler


def _normalizar_texto(texto: str) -> str:
    sem_acento = "".join(
        ch for ch in unicodedata.normalize("NFD", texto.lower()) if unicodedata.category(ch) != "Mn"
    )
    return re.sub(r"\s+", " ", sem_acento).strip()


def _textos_de_itens_prova(provas: Sequence[Mapping[str, Any]]) -> frozenset[str]:
    textos: set[str] = set()
    for item in provas:
        bruto = str(item.get("texto") or "").strip()
        if bruto:
            textos.add(_normalizar_texto(bruto))
        dados = item.get("dados")
        if isinstance(dados, Mapping):
            txt_d = str(dados.get("texto") or "").strip()
            if txt_d:
                textos.add(_normalizar_texto(txt_d))
    return frozenset(textos)


def _carregar_frases_do_balde(ler: LeitorBalde) -> _FrasesDoBalde:
    exemplos = tuple(ler(_BALDE_FRASES, {"exemplo": "sim"}))
    provas = ler(_BALDE_FRASES, {"uso": "prova"})
    falas_prova = frozenset(
        str(dados["fala"]).strip()
        for item in provas
        if isinstance(dados := item.get("dados"), Mapping) and str(dados.get("fala") or "").strip()
    )
    chaves_prova = frozenset(str(item["chave"]).strip() for item in provas if str(item.get("chave") or "").strip())
    textos_prova = _textos_de_itens_prova(provas)
    return _FrasesDoBalde(
        exemplos=exemplos,
        falas_de_prova=falas_prova,
        chaves_de_prova=chaves_prova,
        textos_de_prova=textos_prova,
    )


def _valor_campo_frase(dados: Mapping[str, Any], nome: str) -> Any:
    return dados[nome] if nome in dados else dados.get(nome.replace("-", "_"))


def _frase_cumpre_recorte(dados: Mapping[str, Any], recorte: Sequence[Mapping[str, Any]]) -> bool:
    for par in recorte:
        if not isinstance(par, Mapping):
            return False
        atual = _valor_campo_frase(dados, str(par.get("atributo") or ""))
        esperado = par.get("valor")
        if atual is None:
            return False
        if isinstance(atual, list):
            if str(esperado) not in {str(x) for x in atual}:
                return False
        elif isinstance(esperado, bool):
            atual_bool = atual if isinstance(atual, bool) else str(atual).strip().lower() == "sim"
            if atual_bool != esperado:
                return False
        elif str(atual) != str(esperado):
            return False
    return True


def _serializar_rotulo(valor: Any) -> str | None:
    if valor is None:
        return None
    if isinstance(valor, str):
        return valor if valor.strip() else None
    if isinstance(valor, bool):
        return "true" if valor else "false"
    if isinstance(valor, (int, float)):
        return str(valor)
    if isinstance(valor, (list, tuple, Mapping)):
        return json.dumps(valor, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    texto = str(valor).strip()
    return texto or None


def _extrair_rotulos(dados: Mapping[str, Any], rotulos_ao_lado: Sequence[str]) -> dict[str, str]:
    nomes = list(rotulos_ao_lado) if rotulos_ao_lado else sorted(str(k) for k in dados)
    saida: dict[str, str] = {}
    for nome in nomes:
        serializado = _serializar_rotulo(_valor_campo_frase(dados, nome))
        if serializado is not None:
            saida[nome] = serializado
    return saida


def _extrair_prazo_ms(ficha: Mapping[str, Any]) -> int | None:
    bruto = _escalar(_primeiro_campo(ficha, "prazo-ms"), None)
    if bruto is None or isinstance(bruto, bool):
        return None
    if isinstance(bruto, int):
        return bruto if bruto >= 1 else None
    if isinstance(bruto, str) and bruto.strip().isdigit():
        valor = int(bruto.strip())
        return valor if valor >= 1 else None
    return None


def _frase_elegivel(
    item: Mapping[str, Any],
    frases: _FrasesDoBalde,
    recorte: Sequence[Mapping[str, Any]],
) -> tuple[str, Mapping[str, Any]] | None:
    chave_item = str(item.get("chave") or "").strip()
    dados = item.get("dados")
    if not chave_item or not isinstance(dados, Mapping) or dados.get("exemplo") != "sim":
        return None
    if dados.get("uso") == "prova" or chave_item in frases.chaves_de_prova:
        return None
    fala = str(dados.get("fala") or "").strip()
    if fala and fala in frases.falas_de_prova:
        return None
    texto_item = str(item.get("texto") or "").strip()
    if texto_item and _normalizar_texto(texto_item) in frases.textos_de_prova:
        return None
    if not _frase_cumpre_recorte(dados, recorte):
        return None
    return chave_item, dados


def _deduplicar_unidades(
    candidatas: Sequence[dict[str, Any]],
    textos_de_prova: frozenset[str],
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    por_texto: dict[tuple[str, str], dict[str, Any]] = {}
    conflitos: list[dict[str, str]] = []
    for unidade in candidatas:
        norm = _normalizar_texto(str(unidade["texto"]))
        if not norm or norm in textos_de_prova:
            continue
        chave_dedup = (str(unidade["atributo"]), norm)
        existente = por_texto.get(chave_dedup)
        if existente is None:
            por_texto[chave_dedup] = unidade
            continue
        if existente["rotulos"] != unidade["rotulos"]:
            conflitos.append(
                {
                    "chave_existente": str(existente["chave"]),
                    "chave_conflitante": str(unidade["chave"]),
                    "texto": str(unidade["texto"])[:120],
                }
            )
    dedup = sorted(por_texto.values(), key=lambda u: str(u["chave"]))
    return dedup, conflitos


def _selecionar_unidades(
    frases: _FrasesDoBalde,
    recorte: Sequence[Mapping[str, Any]],
    atributos: Sequence[str],
    rotulos_ao_lado: Sequence[str],
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    por_chave: dict[str, dict[str, Any]] = {}
    for item in frases.exemplos:
        elegivel = _frase_elegivel(item, frases, recorte)
        if elegivel is None:
            continue
        chave_item, dados = elegivel
        rotulos = _extrair_rotulos(dados, rotulos_ao_lado)
        for attr in atributos:
            bruto_txt = _valor_campo_frase(dados, attr)
            if bruto_txt is None and (attr in ("texto", "oracao", "frase") or len(atributos) == 1):
                bruto_txt = item.get("texto")
            texto = str(bruto_txt or "").strip()
            if not texto:
                continue
            chave_u = chave_item if len(atributos) == 1 else f"{chave_item}#{attr}"
            por_chave[chave_u] = {"chave": chave_u, "atributo": attr, "texto": texto, "rotulos": rotulos}
    ordenadas = [por_chave[k] for k in sorted(por_chave)]
    return _deduplicar_unidades(ordenadas, frases.textos_de_prova)


def _montar_sintonia(
    receita: Mapping[str, Any],
    ficha: Mapping[str, Any],
    frases: _FrasesDoBalde,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    slug, arquivo = str(receita["indice"]), str(receita["arquivo"])
    recorte = [p for p in (receita.get("recorte") or ()) if isinstance(p, Mapping)]
    atributos = list((receita.get("vira_vetor") or {}).get("atributos") or ())
    if not atributos:
        return None, _desvio(arquivo, "vira_vetor.atributos", receita.get("vira_vetor"), "recorte-vazio", "Informe ao menos um atributo textual em vira_vetor.atributos para frases-da-pratica.")

    rotulos_ao_lado = _lista_texto(_primeiro_campo(ficha, "rotulos-ao-lado"))
    unidades, conflitos = _selecionar_unidades(frases, recorte, atributos, rotulos_ao_lado)
    if conflitos:
        primeiro = conflitos[0]
        return None, _desvio(
            arquivo,
            "rotulos",
            primeiro["texto"],
            "rotulos-conflitantes",
            f"Textos idênticos em {slug} trazem rótulos conflitantes ({primeiro['chave_existente']} vs {primeiro['chave_conflitante']}).",
        )
    if not unidades:
        return None, _desvio(arquivo, "recorte", receita.get("recorte"), "recorte-vazio", f"O recorte de {slug} devolveu zero unidades elegíveis fora da prova.")

    return _finalizar_sintonia(receita, ficha, unidades), None


def _finalizar_sintonia(
    receita: Mapping[str, Any],
    ficha: Mapping[str, Any],
    unidades: list[dict[str, Any]],
) -> dict[str, Any]:
    slug = str(receita["indice"])
    ordenadas = sorted(unidades, key=lambda u: str(u["chave"]))
    receita_digest = str(receita["receita_digest"])
    geracao_canon = json.dumps(
        {"receita_digest": receita_digest, "unidades": ordenadas},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    geracao = hashlib.sha256(geracao_canon.encode("utf-8")).hexdigest()[:16]
    chega_por = _alvos_ligacao(ficha, "chega-por")
    sintonia: dict[str, Any] = {
        "slug": slug,
        "chave": chega_por[0] if chega_por else _CHAVE_EXECUTOR_PADRAO,
        "artefato": f"sha256:{receita_digest}",
        "indice": f"indice:{slug}",
        "geracao": geracao,
        "receita": {
            "digest": receita_digest,
            "embedder": str(receita["embedder"]).strip().lower(),
            "dimensao": int(receita["dimensao"]),
            "lado_da_entrada": str(receita["lado_da_entrada"]),
        },
        "limite_padrao": _LIMITE_PADRAO,
        "unidades": ordenadas,
    }
    prazo_ms = _extrair_prazo_ms(ficha)
    if prazo_ms is not None:
        sintonia["prazo_ms"] = prazo_ms
    return sintonia


def _limpar_markdown(texto: str) -> str:
    limpo = _RE_MARCA_MD.sub(lambda m: next(g for g in m.groups() if g is not None), texto)
    return re.sub(r"\s+", " ", limpo).strip()


def _localizar_doc_casa(classe: str, slug: str, arvore_casa: Path | None) -> Path | None:
    if arvore_casa is None:
        return None
    if classe == "shape":
        cand = arvore_casa / "referencias" / "classes" / f"{slug}.md"
        return cand if cand.is_file() else None
    for base in (arvore_casa / "instancias" / classe, arvore_casa / "referencias" / "instancias" / classe):
        cand = base / f"{slug}.md"
        if cand.is_file():
            return cand
    return None


def _titulo_e_resumo_doc(classe: str, slug: str, arvore_casa: Path | None) -> tuple[str, str]:
    doc = _localizar_doc_casa(classe, slug, arvore_casa)
    if doc is None:
        return "", ""
    try:
        linhas = doc.read_text(encoding="utf-8-sig").splitlines()[:_MAX_LINHAS_DOC_CASA]
    except OSError:
        return "", ""
    titulo = ""
    resumo = ""
    for bruta in linhas:
        linha = bruta.strip()
        if not linha or linha == "---" or linha.startswith(("Entidade:", "Rev:", "```", "~~~")):
            continue
        cab = _RE_CABECALHO_MD.fullmatch(linha)
        if cab:
            if not titulo:
                titulo = _limpar_markdown(cab.group(1))
            elif resumo:
                break
            continue
        if not resumo and not linha.startswith(("|", "-", "*", ">")):
            resumo = _limpar_markdown(linha)[:_TETO_RESUMO_CHARS]
            break
    return titulo, resumo


def _extrair_nomes_curtos(ficha: Mapping[str, Any]) -> list[str]:
    bruto = _primeiro_campo(ficha, "nomes-curtos", "nomes_curtos")
    if not isinstance(bruto, list):
        return []
    nomes: list[str] = []
    for item in bruto:
        if not isinstance(item, Mapping):
            continue
        forma = str(item.get("forma") or "").strip()
        palavra = str(item.get("palavra") or "").strip()
        if forma and palavra and forma != palavra:
            nomes.append(f"{forma} {palavra}")
        if palavra:
            nomes.append(palavra)
    return nomes


def _extrair_nomes_ficha(
    ficha: Mapping[str, Any],
    chave_ficha: str,
    nomes_por_chave: Mapping[str, Sequence[str]] | None,
) -> list[str]:
    brutos: list[str] = []
    for campo in ("nomes-alternativos", "nomes_alternativos", "nomes", "apelido", "sinonimos"):
        brutos.extend(_lista_texto(_primeiro_campo(ficha, campo)))
    brutos.extend(_extrair_nomes_curtos(ficha))
    if nomes_por_chave is not None:
        brutos.extend(str(n).strip() for n in nomes_por_chave.get(chave_ficha, ()) if str(n).strip())
    vistos: set[str] = set()
    saida: list[str] = []
    for nome in brutos:
        norm = _normalizar_texto(nome)
        if norm and norm not in vistos:
            vistos.add(norm)
            saida.append(nome)
    return saida


def _filtrar_rotulos_mapa(base: Mapping[str, str], rotulos_ao_lado: Sequence[str]) -> dict[str, str]:
    if not rotulos_ao_lado:
        return {k: v for k, v in base.items() if v}
    permitidos = set(rotulos_ao_lado) | {"chave", "classe", "rotulo", "preferido"}
    return {k: v for k, v in base.items() if v and k in permitidos}


def _unidades_tipo_ligacao(
    itens: Sequence[Mapping[str, Any]],
    recorte: Sequence[Mapping[str, Any]],
    atributos: Sequence[str],
    rotulos_ao_lado: Sequence[str],
) -> list[dict[str, Any]]:
    unidades: list[dict[str, Any]] = []
    for item in itens:
        slug = _slug_da_ficha(item, "tipo-de-ligacao")
        if not slug:
            continue
        chave_lig = f"tipo-de-ligacao:{slug}"
        rotulo = str(_escalar(_primeiro_campo(item, "rotulo"), "") or "").strip() or slug.replace("-", " ")
        definicao = str(_escalar(_primeiro_campo(item, "definicao", "resumo"), "") or "").strip()
        familia = str(_escalar(_primeiro_campo(item, "familia"), "") or "").strip()
        origem = _lista_texto(_primeiro_campo(item, "origem"))
        destino = _lista_texto(_primeiro_campo(item, "destino"))
        campos_rec = {"slug": slug, "chave": chave_lig, "rotulo": rotulo, "familia": familia}
        if recorte and not _frase_cumpre_recorte(campos_rec, recorte):
            continue
        rotulos = _filtrar_rotulos_mapa(
            {
                "chave": chave_lig,
                "classe": "tipo-de-ligacao",
                "rotulo": rotulo,
                "familia": familia,
                "origem": ",".join(origem),
                "destino": ",".join(destino),
            },
            rotulos_ao_lado,
        )
        if "rotulo" in atributos:
            unidades.append({"chave": f"{chave_lig}#rotulo", "atributo": "rotulo", "texto": rotulo, "rotulos": rotulos})
        if "definicao" in atributos and definicao:
            texto_def = f"{rotulo}: {definicao[:_TETO_RESUMO_CHARS]}"
            unidades.append({"chave": f"{chave_lig}#definicao", "atributo": "definicao", "texto": texto_def, "rotulos": rotulos})
    return unidades


def _rotulos_ficha_casa(
    ficha: Mapping[str, Any],
    chave_ficha: str,
    classe: str,
    rotulo: str,
    rotulos_ao_lado: Sequence[str],
) -> dict[str, str]:
    base: dict[str, str] = {"chave": chave_ficha, "classe": classe, "rotulo": rotulo}
    aceita = _alvos_ligacao(ficha, "aceita")
    if aceita:
        base["aceita"] = ",".join(aceita)
    alcanca = _alvos_ligacao(ficha, "alcanca")
    if alcanca:
        base["alcanca"] = ",".join(alcanca[:_MAX_ALCANCA_ROTULO])
    padroniza = _alvos_ligacao(ficha, "padroniza")
    if padroniza:
        base["padroniza"] = ",".join(padroniza)
    return _filtrar_rotulos_mapa(base, rotulos_ao_lado)


def _unidades_uma_ficha_casa(
    ficha: Mapping[str, Any],
    classe: str,
    atributos: Sequence[str],
    rotulos_ao_lado: Sequence[str],
    fontes: _FontesSintonias,
) -> list[dict[str, Any]]:
    slug = _slug_da_ficha(ficha, classe)
    if not slug:
        return []
    chave_ficha = f"{classe}:{slug}"
    titulo_doc, resumo_doc = _titulo_e_resumo_doc(classe, slug, fontes.arvore_casa)
    rotulo = str(_escalar(_primeiro_campo(ficha, "rotulo"), "") or "").strip() or titulo_doc or slug.replace("-", " ")
    resumo = str(_escalar(_primeiro_campo(ficha, "resumo", "definicao"), "") or "").strip() or resumo_doc
    rotulos = _rotulos_ficha_casa(ficha, chave_ficha, classe, rotulo, rotulos_ao_lado)
    norm_rot = _normalizar_texto(rotulo)
    unidades: list[dict[str, Any]] = []
    if "rotulo" in atributos:
        unidades.append({"chave": f"{chave_ficha}#rotulo", "atributo": "rotulo", "texto": rotulo, "rotulos": rotulos})
    if "nomes-alternativos" in atributos:
        for idx, nome in enumerate(_extrair_nomes_ficha(ficha, chave_ficha, fontes.nomes_por_chave), start=1):
            if _normalizar_texto(nome) != norm_rot:
                unidades.append(
                    {"chave": f"{chave_ficha}#nome-{idx}", "atributo": "nomes-alternativos", "texto": nome, "rotulos": rotulos}
                )
    if "resumo" in atributos and resumo and _normalizar_texto(resumo) != norm_rot:
        texto_res = f"{rotulo}: {resumo[:_TETO_RESUMO_CHARS]}"
        unidades.append({"chave": f"{chave_ficha}#resumo", "atributo": "resumo", "texto": texto_res, "rotulos": rotulos})
    return unidades


def _montar_sintonia_casa(
    receita: Mapping[str, Any],
    ficha_indice: Mapping[str, Any],
    fontes: _FontesSintonias,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    slug, arquivo = str(receita["indice"]), str(receita["arquivo"])
    ficha_idx = str(receita.get("ficha_indexada") or "ficha").strip()
    recorte = [p for p in (receita.get("recorte") or ()) if isinstance(p, Mapping)]
    atributos = list((receita.get("vira_vetor") or {}).get("atributos") or ())
    if not atributos:
        return None, _desvio(arquivo, "vira_vetor.atributos", receita.get("vira_vetor"), "recorte-vazio", "Informe ao menos um atributo textual em vira_vetor.atributos para origem casa.")
    rotulos_ao_lado = _lista_texto(_primeiro_campo(ficha_indice, "rotulos-ao-lado"))
    if ficha_idx == "tipo-de-ligacao":
        unidades = _unidades_tipo_ligacao(
            fontes.por_classe.get("tipo-de-ligacao", ()), recorte, atributos, rotulos_ao_lado
        )
    else:
        classes = _CLASSES_CATALOGO_CHAVES if ficha_idx == "ficha" else (ficha_idx,)
        unidades = []
        for classe in classes:
            for item in fontes.por_classe.get(classe, ()):
                slug_item = _slug_da_ficha(item, classe)
                dados_item = item.get("dados") if isinstance(item.get("dados"), Mapping) else {}
                campos_rec = {"classe": classe, "slug": slug_item, **dados_item}
                if recorte and not _frase_cumpre_recorte(campos_rec, recorte):
                    continue
                unidades.extend(_unidades_uma_ficha_casa(item, classe, atributos, rotulos_ao_lado, fontes))
    if not unidades:
        return None, _desvio(arquivo, "recorte", receita.get("recorte"), "recorte-vazio", f"O recorte de {slug} devolveu zero unidades na origem casa.")
    return _finalizar_sintonia(receita, ficha_indice, unidades), None


def _nomes_do_conceito(item: Mapping[str, Any]) -> tuple[str, list[str]]:
    ficha = item.get("ficha") if isinstance(item.get("ficha"), Mapping) else {}
    preferido = str(ficha.get("nome_preferido") or "").strip()
    variantes: list[str] = []
    vistos: set[str] = {_normalizar_texto(preferido)} if preferido else set()
    nomes = item.get("nomes")
    if isinstance(nomes, list):
        for entrada in nomes:
            if not isinstance(entrada, Mapping):
                continue
            forma = str(entrada.get("forma") or "").strip()
            if not forma:
                continue
            tipo = str(entrada.get("tipo") or "").strip().lower()
            if tipo == "preferido" and not preferido:
                preferido = forma
                vistos.add(_normalizar_texto(forma))
                continue
            norm = _normalizar_texto(forma)
            if norm and norm not in vistos:
                vistos.add(norm)
                variantes.append(forma)
    return preferido, variantes


def _unidades_um_conceito(
    item: Mapping[str, Any],
    recorte: Sequence[Mapping[str, Any]],
    atributos: Sequence[str],
    rotulos_ao_lado: Sequence[str],
) -> list[dict[str, Any]]:
    estado = str(item.get("estado") or "ativo").strip().lower()
    codigo = str(item.get("codigo") or "").strip()
    if estado == "rascunho" or not codigo:
        return []
    preferido, variantes = _nomes_do_conceito(item)
    if not preferido:
        return []
    ficha = item.get("ficha") if isinstance(item.get("ficha"), Mapping) else {}
    estatuto = str(ficha.get("estatuto") or "").strip()
    familia = str(ficha.get("familia") or "").strip()
    if recorte and not _frase_cumpre_recorte({"codigo": codigo, "estado": estado, "estatuto": estatuto, "familia": familia}, recorte):
        return []
    chave_c = f"conceito:{codigo}"
    rotulos = _filtrar_rotulos_mapa(
        {"chave": chave_c, "classe": "conceito", "preferido": preferido, "estatuto": estatuto, "familia": familia},
        rotulos_ao_lado,
    )
    saida: list[dict[str, Any]] = []
    if "preferido" in atributos:
        saida.append({"chave": f"{chave_c}#preferido", "atributo": "preferido", "texto": preferido, "rotulos": rotulos})
    if "variante" in atributos:
        for idx, var in enumerate(variantes, start=1):
            saida.append({"chave": f"{chave_c}#var-{idx}", "atributo": "variante", "texto": var, "rotulos": rotulos})
    return saida


def _montar_sintonia_tesauro(
    receita: Mapping[str, Any],
    ficha_indice: Mapping[str, Any],
    conceitos: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    slug, arquivo = str(receita["indice"]), str(receita["arquivo"])
    recorte = [p for p in (receita.get("recorte") or ()) if isinstance(p, Mapping)]
    atributos = list((receita.get("vira_vetor") or {}).get("atributos") or ())
    if not atributos:
        return None, _desvio(arquivo, "vira_vetor.atributos", receita.get("vira_vetor"), "recorte-vazio", "Informe ao menos um atributo textual em vira_vetor.atributos para origem tesauro.")
    rotulos_ao_lado = _lista_texto(_primeiro_campo(ficha_indice, "rotulos-ao-lado"))
    unidades: list[dict[str, Any]] = []
    for item in conceitos:
        unidades.extend(_unidades_um_conceito(item, recorte, atributos, rotulos_ao_lado))
    if not unidades:
        return None, _desvio(arquivo, "recorte", receita.get("recorte"), "recorte-vazio", f"O recorte de {slug} devolveu zero unidades na origem tesauro.")
    return _finalizar_sintonia(receita, ficha_indice, unidades), None


def _formatar_desvios(desvios: Sequence[Mapping[str, Any]]) -> str:
    linhas = [
        f"[{d.get('codigo', 'desvio')}] {d.get('arquivo', '?')}:{d.get('campo', '?')} — {d.get('correcao', '')}"
        for d in desvios
    ]
    return "sintonias: receitas inválidas (" + "; ".join(linhas) + ")"
