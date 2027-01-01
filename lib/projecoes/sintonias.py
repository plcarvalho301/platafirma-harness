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
_BALDE_FRASES = "frases-da-pratica"
_VERSAO_MAIOR_SINTONIA = "1"
_CHAVE_EXECUTOR_PADRAO = "servico:sintonia:sintonia"
_LIMITE_PADRAO = 5
_TIMEOUT_EVENTOS_S = 30.0
_HTTP_OK = 200
_HTTP_ERRO_SERVIDOR = 500
_METODOS_LEGADOS = frozenset({"hnsw", "gin"})
_EXTENSOES_RECEITA = frozenset({".yaml", ".yml"})
_RE_SLUG = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_REGISTRO_EMBEDDERS = Path("registro") / "embedders.toml"
_REGISTRO_EMBEDDERS_LEGADO = Path("rag") / "motor_acervo" / "config" / "embedders.toml"
_MODULOS_SINTONIA: dict[Path, ModuleType] = {}

LeitorBalde = Callable[[str, Mapping[str, str]], list[dict[str, Any]]]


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


def _caminho_embedders(arvore_motor: Path) -> Path:
    novo = arvore_motor / _REGISTRO_EMBEDDERS
    if novo.is_file():
        return novo
    legado = arvore_motor / _REGISTRO_EMBEDDERS_LEGADO
    if legado.is_file():
        return legado
    return novo


def digest_das_receitas(arvore_motor: Path | None) -> str:
    """Calcula o digest determinístico das receitas de índice e do registro de embedders."""
    if arvore_motor is None:
        return ""
    raiz = arvore_motor.resolve()
    pasta = raiz / "registro" / "receitas-de-indice"
    embedders = _caminho_embedders(raiz)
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


def compilar_sintonias(
    por_classe: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    arvore_motor: Path,
    env: Mapping[str, str] | None = None,
    leitor_balde: LeitorBalde | None = None,
) -> dict[str, Any]:
    """Valida receitas contra a biblioteca da sintonia e o catálogo e monta `sintonias.json`.

    Levanta `ErroCompilacaoProjecao` listando todos os desvios encontrados de uma vez quando há
    erro de receita, catálogo, teto de embedders ou recorte vazio. Levanta
    `ErroLeitorIndisponivel` em falha de transporte ou resposta 5xx da API de eventos. Sem
    receitas para `frases-da-pratica`, não consulta a API de eventos e devolve `{"sintonias": []}`.
    """
    modulo = carregar_biblioteca_sintonia(arvore_motor)
    pasta_receitas = arvore_motor / "registro" / "receitas-de-indice"
    caminho_embedders = _caminho_embedders(arvore_motor)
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
    sintonias, desvios_montagem = _montar_sintonias_validas(
        leitura.receitas, leitura.origens, catalogo.indices, frases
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
    if not any(_eh_origem_frases(r, origens) for r in receitas):
        return None
    ler = leitor_balde if leitor_balde is not None else _criar_leitor_eventos(env)
    try:
        return _carregar_frases_do_balde(ler)
    except ErroLeitorIndisponivel:
        if desvios_previos:
            raise ErroCompilacaoProjecao(_formatar_desvios(desvios_previos)) from None
        raise


def _montar_sintonias_validas(
    receitas: Sequence[Mapping[str, Any]],
    origens: Mapping[str, Mapping[str, str]],
    indices: Mapping[str, Mapping[str, Any]],
    frases: _FrasesDoBalde | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    sintonias: list[dict[str, Any]] = []
    desvios: list[dict[str, Any]] = []
    for receita in sorted(receitas, key=lambda r: str(r.get("indice") or "")):
        ficha = indices.get(str(receita["indice"]))
        if ficha is None:
            continue
        if not _eh_origem_frases(receita, origens):
            desvios.append(
                _desvio(
                    str(receita["arquivo"]),
                    "origem",
                    receita.get("origem"),
                    "origem-nao-suportada",
                    f"Origem {receita.get('origem')!r} ainda não tem leitor no compilador de sintonias.",
                )
            )
            continue
        if frases is None:
            continue
        sintonia, erro = _montar_sintonia(receita, ficha, frases)
        if erro is not None:
            desvios.append(erro)
        elif sintonia is not None:
            sintonias.append(sintonia)
    return sintonias, desvios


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


def _eh_origem_frases(receita: Mapping[str, Any], origens: Mapping[str, Mapping[str, str]]) -> bool:
    nome = str(receita.get("origem") or "")
    info = origens.get(nome)
    return nome == _BALDE_FRASES or bool(info and info.get("conjunto_de_dados") == _BALDE_FRASES)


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

    receita_digest = str(receita["receita_digest"])
    geracao_canon = json.dumps({"receita_digest": receita_digest, "unidades": unidades}, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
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
        "unidades": unidades,
    }
    prazo_ms = _extrair_prazo_ms(ficha)
    if prazo_ms is not None:
        sintonia["prazo_ms"] = prazo_ms
    return sintonia, None


def _formatar_desvios(desvios: Sequence[Mapping[str, Any]]) -> str:
    linhas = [
        f"[{d.get('codigo', 'desvio')}] {d.get('arquivo', '?')}:{d.get('campo', '?')} — {d.get('correcao', '')}"
        for d in desvios
    ]
    return "sintonias: receitas inválidas (" + "; ".join(linhas) + ")"
