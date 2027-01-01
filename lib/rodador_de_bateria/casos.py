"""Leitura e validação estrita do bloco de casos de uma bateria."""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from . import (
    TIPOS_CASO,
    TIPOS_FONTE,
    CasoBateria,
    CorteCriterio,
    DefinicaoBateria,
    ErroEntrada,
    FonteCaso,
    TrechoEsperado,
)
from .fontes import ler_documento_casa, ler_insumo_card

_RE_BLOCO_YAML = re.compile(r"```(?:yaml|yml|json)\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
_RE_SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]{0,80}$")

# Cortes que reproduzem exatamente as faixas da bateria trechos-do-leitor em fechar_bateria:
# - criterio_1 (34 casos com resposta): >=31 passa, 28..30 inconclusivo, <=27 reprova
# - criterio_2 (40 casos totais):      >=39 passa, 38 inconclusivo,     <=37 reprova
# - criterio_3 (6 casos sem resposta):  >=5 passa,  4 inconclusivo,      <=3 reprova
CORTES_PADRAO: dict[str, CorteCriterio] = {
    "criterio_1": CorteCriterio("criterio_1", taxa_corte=0.853, margem=0.044, amostra_minima=34),
    "criterio_2": CorteCriterio("criterio_2", taxa_corte=0.95, margem=0.015, amostra_minima=40),
    "criterio_3": CorteCriterio("criterio_3", taxa_corte=2.0 / 3.0, margem=0.10, amostra_minima=6),
}


def _slug_seguro(bruto: str) -> str:
    limpo = re.sub(r"[^a-z0-9._-]+", "-", bruto.strip().lower()).strip("-")
    return limpo[:80] or "bateria"


def _parsear_faixa_linhas(bruto: Any, contexto: str) -> tuple[int, ...]:
    """Converte inteiro, string 'a-b' ou lista de inteiros/faixas em tupla ordenada."""
    itens: list[Any]
    if isinstance(bruto, (int, str)) and not isinstance(bruto, bool):
        itens = [bruto]
    elif isinstance(bruto, list) and bruto:
        itens = bruto
    else:
        raise ErroEntrada("esperado-linhas-invalido", f"{contexto}: 'linhas' deve ser inteiro, faixa ou lista")

    resultado: list[int] = []
    for item in itens:
        if isinstance(item, int) and not isinstance(item, bool):
            if item < 1:
                raise ErroEntrada("esperado-linhas-invalido", f"{contexto}: linha deve ser >= 1 ({item})")
            resultado.append(item)
            continue
        if isinstance(item, str):
            texto = item.strip()
            if "-" in texto:
                partes = texto.split("-", 1)
                try:
                    ini, fim = int(partes[0].strip()), int(partes[1].strip())
                except ValueError as exc:
                    raise ErroEntrada(
                        "esperado-linhas-invalido", f"{contexto}: faixa inválida {texto!r}"
                    ) from exc
                if ini < 1 or fim < ini:
                    raise ErroEntrada(
                        "esperado-linhas-invalido", f"{contexto}: faixa inválida {texto!r}"
                    )
                resultado.extend(range(ini, fim + 1))
                continue
            try:
                num = int(texto)
            except ValueError as exc:
                raise ErroEntrada(
                    "esperado-linhas-invalido", f"{contexto}: linha inválida {texto!r}"
                ) from exc
            if num < 1:
                raise ErroEntrada("esperado-linhas-invalido", f"{contexto}: linha deve ser >= 1 ({num})")
            resultado.append(num)
            continue
        raise ErroEntrada("esperado-linhas-invalido", f"{contexto}: item inválido em linhas ({item!r})")

    unicos = tuple(dict.fromkeys(resultado))
    if not unicos:
        raise ErroEntrada("esperado-linhas-invalido", f"{contexto}: nenhuma linha informada")
    return unicos


def _parsear_fonte(raw: Any, contexto: str) -> FonteCaso:
    if not isinstance(raw, Mapping):
        raise ErroEntrada("fonte-mal-formada", f"{contexto}: fonte deve ser um objeto")
    tipo = str(raw.get("tipo") or "").strip().lower()
    if tipo not in TIPOS_FONTE:
        raise ErroEntrada(
            "fonte-tipo-invalido",
            f"{contexto}: tipo de fonte {tipo!r} fora de {list(TIPOS_FONTE)}",
        )
    if tipo == "codigo":
        repo = str(raw.get("repositorio") or "").strip().removeprefix("repositorio:")
        caminho = str(raw.get("caminho") or "").strip()
        revisao = str(raw.get("revisao") or "").strip()
        if not repo or not caminho or not revisao:
            raise ErroEntrada(
                "fonte-codigo-incompleta",
                f"{contexto}: fonte de código exige repositorio, caminho e revisao",
            )
        ident = str(raw.get("id") or f"{repo}@{caminho}@{revisao}").strip()
        return FonteCaso(
            tipo="codigo",
            identificador=ident,
            repositorio=repo,
            caminho=caminho,
            revisao=revisao,
        )
    chave = str(raw.get("chave") or "").strip()
    if not chave:
        raise ErroEntrada("fonte-chave-ausente", f"{contexto}: fonte '{tipo}' exige 'chave'")
    ident = str(raw.get("id") or chave).strip()
    return FonteCaso(tipo=tipo, identificador=ident, chave=chave)


def _parsear_esperado(
    raw: Any,
    *,
    tipo_caso: str,
    fontes: Sequence[FonteCaso],
    contexto: str,
) -> tuple[TrechoEsperado, ...]:
    if tipo_caso == "sem-resposta":
        if raw not in (None, [], ()):
            raise ErroEntrada(
                "esperado-em-caso-sem-resposta",
                f"{contexto}: caso sem-resposta não pode declarar trechos no esperado",
            )
        return ()
    if not isinstance(raw, list) or not raw:
        raise ErroEntrada(
            "esperado-ausente",
            f"{contexto}: caso '{tipo_caso}' exige lista não vazia em 'esperado'",
        )
    ids_fontes = {f.identificador for f in fontes}
    padrao_fonte = fontes[0].identificador if len(fontes) == 1 else ""
    trechos: list[TrechoEsperado] = []
    for idx, item in enumerate(raw, start=1):
        ctx_t = f"{contexto}/esperado[{idx}]"
        if not isinstance(item, Mapping):
            raise ErroEntrada("esperado-item-invalido", f"{ctx_t}: trecho deve ser um objeto")
        fonte_id = str(item.get("fonte") or padrao_fonte).strip()
        if not fonte_id or fonte_id not in ids_fontes:
            raise ErroEntrada(
                "esperado-fonte-desconhecida",
                f"{ctx_t}: fonte {fonte_id!r} não corresponde às fontes do caso ({sorted(ids_fontes)})",
            )
        tem_linhas = item.get("linhas") is not None
        tem_texto = isinstance(item.get("texto"), str) and bool(item["texto"].strip())
        if not tem_linhas and not tem_texto:
            raise ErroEntrada(
                "esperado-trecho-vazio",
                f"{ctx_t}: trecho exige 'linhas' ou 'texto'",
            )
        linhas = _parsear_faixa_linhas(item["linhas"], ctx_t) if tem_linhas else ()
        texto = str(item["texto"]).strip() if tem_texto else None
        desc = str(item.get("descricao") or "").strip()
        trechos.append(TrechoEsperado(fonte=fonte_id, linhas=linhas, texto=texto, descricao=desc))
    return tuple(trechos)


def _parsear_caso(raw: Any, indice: int) -> CasoBateria:
    if not isinstance(raw, Mapping):
        raise ErroEntrada("caso-mal-formado", f"caso #{indice}: esperado objeto")
    caso_id = str(raw.get("id") or "").strip()
    if not caso_id or not _RE_SLUG.fullmatch(caso_id.lower()):
        raise ErroEntrada(
            "caso-id-invalido",
            f"caso #{indice}: 'id' obrigatório em formato slug (recebido {caso_id!r})",
        )
    ctx = f"caso {caso_id}"
    tipo = str(raw.get("tipo") or "").strip().lower()
    if tipo not in TIPOS_CASO:
        raise ErroEntrada("caso-tipo-invalido", f"{ctx}: tipo {tipo!r} fora de {list(TIPOS_CASO)}")
    pergunta = str(raw.get("pergunta") or "").strip()
    if not pergunta:
        raise ErroEntrada("caso-pergunta-ausente", f"{ctx}: 'pergunta' não pode ser vazia")
    bruto_fontes = raw.get("fontes")
    if bruto_fontes is None and raw.get("fonte") is not None:
        bruto_fontes = [raw["fonte"]]
    if not isinstance(bruto_fontes, list) or not bruto_fontes:
        raise ErroEntrada("caso-sem-fontes", f"{ctx}: exige 'fontes' (ou 'fonte') não vazia")
    fontes = tuple(_parsear_fonte(f, f"{ctx}/fonte[{i}]") for i, f in enumerate(bruto_fontes, start=1))
    embolado = bool(raw.get("embolado", False))
    esperado = _parsear_esperado(raw.get("esperado"), tipo_caso=tipo, fontes=fontes, contexto=ctx)
    return CasoBateria(
        id=caso_id,
        tipo=tipo,
        embolado=embolado,
        pergunta=pergunta,
        fontes=fontes,
        esperado=esperado,
    )


def parsear_amostra_minima(raw: Any) -> int:
    """Converte `amostra_minima` (inteiro ou prefixo numérico) validando piso >= 1."""
    if raw is None:
        return 1
    if isinstance(raw, int) and not isinstance(raw, bool):
        if raw < 1:
            raise ErroEntrada("amostra-minima-invalida", f"amostra_minima deve ser >= 1 ({raw})")
        return raw
    match = re.match(r"^(\d+)", str(raw).strip())
    if not match or int(match.group(1)) < 1:
        raise ErroEntrada("amostra-minima-invalida", f"amostra_minima inválida: {raw!r}")
    return int(match.group(1))


def parsear_cortes_bateria(
    raw: Any,
    nomes_validos: Sequence[str],
    *,
    amostra_padrao: int = 1,
) -> dict[str, CorteCriterio]:
    """Lê cortes opcionais por critério sem exigir `taxa_corte` nem `margem`."""
    aceitos = set(nomes_validos)
    cortes = {
        nome: CorteCriterio(nome, taxa_corte=None, margem=None, amostra_minima=amostra_padrao)
        for nome in nomes_validos
    }
    if raw is None:
        return cortes
    if not isinstance(raw, Mapping):
        raise ErroEntrada("cortes-mal-formados", "'cortes' deve ser um objeto por critério")
    for nome, cfg in raw.items():
        chave = str(nome)
        if chave not in aceitos:
            raise ErroEntrada(
                "corte-desconhecido",
                f"critério desconhecido em cortes: {chave!r} (aceitos: {sorted(aceitos)})",
            )
        if not isinstance(cfg, Mapping):
            raise ErroEntrada("cortes-mal-formados", f"corte '{chave}' deve ser um objeto")
        try:
            taxa_raw = cfg.get("taxa_corte")
            margem_raw = cfg.get("margem")
            taxa = None if taxa_raw is None else float(taxa_raw)
            margem = None if margem_raw is None else float(margem_raw)
            amostra = parsear_amostra_minima(cfg.get("amostra_minima", amostra_padrao))
        except (TypeError, ValueError) as exc:
            raise ErroEntrada("cortes-mal-formados", f"corte '{chave}' inválido: {exc}") from exc
        if taxa is not None and not (0.0 <= taxa <= 1.0):
            raise ErroEntrada("cortes-mal-formados", f"taxa_corte fora de faixa no corte '{chave}'")
        if margem is not None and margem < 0.0:
            raise ErroEntrada("cortes-mal-formados", f"margem negativa no corte '{chave}'")
        cortes[chave] = CorteCriterio(chave, taxa_corte=taxa, margem=margem, amostra_minima=amostra)
    return cortes


def _extrair_bloco_casos_de_markdown(texto: str, origem: str) -> Mapping[str, Any]:
    """Localiza o bloco YAML/JSON com a chave `casos:` dentro de um insumo ou ficha."""
    candidatos: list[Mapping[str, Any]] = []
    ultimo_erro: str = ""
    for match in _RE_BLOCO_YAML.finditer(texto):
        corpo = match.group(1)
        if "casos" not in corpo:
            continue
        try:
            doc = yaml.safe_load(corpo)
        except yaml.YAMLError as exc:
            ultimo_erro = str(exc)
            continue
        if isinstance(doc, Mapping) and "casos" in doc:
            candidatos.append(doc)
    if len(candidatos) == 1:
        return candidatos[0]
    if len(candidatos) > 1:
        raise ErroEntrada(
            "bloco-casos-duplicado",
            f"{origem}: mais de um bloco estruturado com 'casos:' encontrado",
        )
    if ultimo_erro:
        raise ErroEntrada(
            "bloco-casos-yaml-invalido",
            f"{origem}: bloco de casos com YAML inválido: {ultimo_erro}",
        )
    raise ErroEntrada(
        "bloco-casos-ausente",
        f"{origem}: nenhum bloco cercado ```yaml com a chave 'casos:' encontrado",
    )


def _carregar_documento_bruto(fonte: str, caso_json: str | None) -> tuple[Mapping[str, Any], str]:
    if caso_json is not None:
        try:
            doc = yaml.safe_load(caso_json)
        except yaml.YAMLError as exc:
            raise ErroEntrada("casos-json-invalido", f"--caso-json inválido: {exc}") from exc
        if isinstance(doc, list):
            return {"bateria": "avulsa", "casos": doc}, "inline"
        if isinstance(doc, Mapping) and "casos" in doc:
            return doc, "inline"
        if isinstance(doc, Mapping) and "id" in doc:
            return {"bateria": "avulsa", "casos": [doc]}, "inline"
        raise ErroEntrada("casos-json-invalido", "--caso-json deve conter um caso ou objeto com 'casos'")

    origem = fonte.strip()
    if not origem:
        raise ErroEntrada("fonte-ausente", "informe --fonte <insumo:card:iid | bateria:slug | arquivo>")

    if origem.startswith("insumo:"):
        partes = origem.split(":")
        if len(partes) != 3 or not partes[1].isdigit() or not partes[2].isdigit():
            raise ErroEntrada(
                "fonte-insumo-invalida",
                f"formato esperado insumo:<card>:<iid>, recebido {origem!r}",
            )
        texto = ler_insumo_card(partes[1], partes[2])
        return _extrair_bloco_casos_de_markdown(texto, origem), origem

    if origem.startswith(("bateria:", "ficha:")):
        chave = origem.removeprefix("ficha:")
        texto = ler_documento_casa(chave)
        return _extrair_bloco_casos_de_markdown(texto, origem), origem

    caminho = Path(origem.removeprefix("arquivo:"))
    if not caminho.is_file():
        raise ErroEntrada("fonte-inexistente", f"arquivo de casos não encontrado: {origem}")
    bruto = caminho.read_text(encoding="utf-8")
    if caminho.suffix.lower() in (".md", ".markdown"):
        return _extrair_bloco_casos_de_markdown(bruto, str(caminho)), str(caminho)
    try:
        doc = json.loads(bruto) if caminho.suffix.lower() == ".json" else yaml.safe_load(bruto)
    except (ValueError, yaml.YAMLError) as exc:
        raise ErroEntrada("arquivo-casos-invalido", f"{caminho}: formato inválido: {exc}") from exc
    if not isinstance(doc, Mapping) or "casos" not in doc:
        raise ErroEntrada("arquivo-casos-invalido", f"{caminho}: esperado objeto com chave 'casos'")
    return doc, str(caminho)


def carregar_bateria(fonte: str = "", *, caso_json: str | None = None) -> DefinicaoBateria:
    """Carrega e valida toda a definição de casos e cortes de uma bateria."""
    doc, origem = _carregar_documento_bruto(fonte, caso_json)
    bruto_casos = doc.get("casos")
    if not isinstance(bruto_casos, list) or not bruto_casos:
        raise ErroEntrada("casos-vazios", f"{origem}: lista 'casos' ausente ou vazia")
    casos: list[CasoBateria] = []
    vistos: set[str] = set()
    for idx, item in enumerate(bruto_casos, start=1):
        caso = _parsear_caso(item, idx)
        if caso.id in vistos:
            raise ErroEntrada("caso-duplicado", f"{origem}: id de caso repetido '{caso.id}'")
        vistos.add(caso.id)
        casos.append(caso)
    slug = _slug_seguro(str(doc.get("bateria") or origem.replace(":", "-")))
    amostra_padrao = parsear_amostra_minima(doc.get("amostra_minima", doc.get("amostra-minima")))
    cortes = parsear_cortes_bateria(doc.get("cortes"), tuple(CORTES_PADRAO), amostra_padrao=amostra_padrao)
    return DefinicaoBateria(slug=slug, origem=origem, casos=tuple(casos), cortes=cortes)
