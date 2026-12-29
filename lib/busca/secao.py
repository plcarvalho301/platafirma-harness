"""Recorte de seção Markdown pela âncora `#<secao>` em `busca ler`."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from cliente_io.fatiar import teto_pagina_leitura
from cliente_io.recusa import Recusa

_REGRA_LEITURA = "interface-de-verbo:busca#leitura-pela-chave"
_TETO_SECOES_NA_CURA = 20
_RE_CERCA = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_RE_TITULO_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*))?$")
_RE_FECHO_ATX = re.compile(r"(?:^|[ \t])#+[ \t]*$")
_RE_ANCORA_HTML = re.compile(r'<a\b[^>]*(?:\bid|\bname)\s*=\s*["\']([^"\']+)["\'][^>]*>', re.IGNORECASE)
_RE_TAG_HTML = re.compile(r"<[^>]+>")
_RE_LINK_MD = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_RE_PAR_FINAL = re.compile(r"\s*\([^()]*\)\s*$")
_RE_NAO_SLUG = re.compile(r"[^a-z0-9]+")
_CONTINUACAO_UTF8 = range(0x80, 0xC0)


@dataclass(frozen=True, slots=True)
class SecaoMarkdown:
    """Seção delimitada por título ATX em documento Markdown (linhas 1-indexadas)."""

    nivel: int
    titulo: str
    slug: str
    linha_inicio: int
    linha_fim: int
    aliases: tuple[str, ...] = ()


def separar_secao(chave: str) -> tuple[str, str | None]:
    """Separa `<chave>#<secao>` em chave base e âncora, ou devolve `(chave, None)`."""
    if "#" not in chave:
        return chave, None
    base, secao = chave.split("#", 1)
    return base, secao


def dobrar_texto(texto: str) -> str:
    """Tira acento e caixa, para comparar texto como a pessoa o digita."""
    sem_acento = "".join(
        ch for ch in unicodedata.normalize("NFKD", texto) if unicodedata.category(ch) != "Mn"
    )
    return sem_acento.lower()


def slug_secao(texto: str) -> str:
    """Normaliza um título Markdown ou âncora para slug ASCII em kebab-case."""
    limpo = _RE_LINK_MD.sub(r"\1", texto)
    limpo = _RE_TAG_HTML.sub(" ", limpo)
    limpo = limpo.replace("`", "").replace("*", "").replace("_", "").replace("~", "")
    return _RE_NAO_SLUG.sub("-", dobrar_texto(limpo)).strip("-")


def _limpar_titulo_atx(bruto: str) -> str:
    texto = bruto.strip()
    if not texto:
        return ""
    m = _RE_FECHO_ATX.search(texto)
    if m and not texto[: m.start()].endswith("\\"):
        texto = texto[: m.start()].rstrip(" \t")
    return texto.replace(r"\#", "#").strip()


def _atualizar_cerca(linha: str, cerca: tuple[str, int] | None) -> tuple[tuple[str, int] | None, bool]:
    m = _RE_CERCA.match(linha)
    if not m:
        return cerca, False
    marca, resto = m.group(1), m.group(2)
    ch = marca[0]
    if cerca is None:
        if ch == "`" and "`" in resto:
            return None, False
        return (ch, len(marca)), True
    if ch == cerca[0] and len(marca) >= cerca[1] and not resto.strip():
        return None, True
    return cerca, False


def _extrair_titulo_linha(linha: str) -> tuple[int, str, list[str]] | None:
    m = _RE_TITULO_ATX.match(linha)
    if not m:
        return None
    nivel = len(m.group(1))
    bruto = _limpar_titulo_atx(m.group(2) or "")
    ancoras_html = [slug_secao(a) for a in _RE_ANCORA_HTML.findall(bruto)]
    visivel = _RE_TAG_HTML.sub("", bruto).strip()
    return nivel, visivel, [a for a in ancoras_html if a]


def _fim_sem_linhas_vazias(linhas: Sequence[str], inicio: int, fim: int) -> int:
    atual = fim
    while atual > inicio and not linhas[atual - 1].strip():
        atual -= 1
    return atual


def _extrair_titulos_atx(linhas: Sequence[str]) -> list[tuple[int, int, str, list[str]]]:
    brutos: list[tuple[int, int, str, list[str]]] = []
    cerca: tuple[str, int] | None = None
    for idx, linha in enumerate(linhas, start=1):
        cerca, alternou = _atualizar_cerca(linha, cerca)
        if alternou or cerca is not None:
            continue
        extraido = _extrair_titulo_linha(linha)
        if extraido is not None:
            nivel, visivel, ancoras_html = extraido
            brutos.append((idx, nivel, visivel, ancoras_html))
    return brutos


def _fim_secao(
    linhas: Sequence[str],
    inicio: int,
    nivel: int,
    seguintes: Sequence[tuple[int, int, str, list[str]]],
) -> int:
    fim = len(linhas)
    for prox_inicio, prox_nivel, _, _ in seguintes:
        if prox_nivel <= nivel:
            fim = prox_inicio - 1
            break
    return _fim_sem_linhas_vazias(linhas, inicio, fim)


def _aliases_titulo(visivel: str, slug: str, ancoras_html: Sequence[str]) -> tuple[str, ...]:
    aliases = list(ancoras_html)
    if _RE_PAR_FINAL.search(visivel):
        sem_par = slug_secao(_RE_PAR_FINAL.sub("", visivel))
        if sem_par:
            aliases.append(sem_par)
    return tuple(dict.fromkeys(a for a in aliases if a and a != slug))


def listar_secoes(texto: str) -> list[SecaoMarkdown]:
    """Varre títulos ATX fora de blocos cercados de código e calcula o alcance de cada seção."""
    linhas = texto.splitlines()
    brutos = _extrair_titulos_atx(linhas)
    vistos: dict[str, int] = {}
    secoes: list[SecaoMarkdown] = []
    for pos, (inicio, nivel, visivel, ancoras_html) in enumerate(brutos):
        slug_base = slug_secao(visivel) or (ancoras_html[0] if ancoras_html else "")
        if not slug_base:
            continue
        cont = vistos.get(slug_base, 0)
        vistos[slug_base] = cont + 1
        slug = slug_base if cont == 0 else f"{slug_base}-{cont}"
        secoes.append(
            SecaoMarkdown(
                nivel=nivel,
                titulo=visivel,
                slug=slug,
                linha_inicio=inicio,
                linha_fim=_fim_secao(linhas, inicio, nivel, brutos[pos + 1 :]),
                aliases=_aliases_titulo(visivel, slug, ancoras_html),
            )
        )
    return secoes


def encontrar_secao(texto: str, ancora: str) -> tuple[SecaoMarkdown | None, list[SecaoMarkdown]]:
    """Localiza a seção correspondente à âncora pedida, devolvendo também todas as seções lidas."""
    secoes = listar_secoes(texto)
    alvo = slug_secao(ancora)
    if not alvo:
        return None, secoes
    for sec in secoes:
        if sec.slug == alvo:
            return sec, secoes
    for sec in secoes:
        if alvo in sec.aliases:
            return sec, secoes
    return None, secoes


def _rotulo_ancora_visivel(sec: SecaoMarkdown, contagem_aliases: Mapping[str, int]) -> str:
    if _RE_PAR_FINAL.search(sec.titulo):
        sem_par = slug_secao(_RE_PAR_FINAL.sub("", sec.titulo))
        if sem_par and contagem_aliases.get(sem_par, 0) == 1:
            return sem_par
    return sec.slug


def _resumo_secoes_disponiveis(secoes: Sequence[SecaoMarkdown]) -> str:
    contagem: dict[str, int] = {}
    for sec in secoes:
        contagem[sec.slug] = contagem.get(sec.slug, 0) + 1
        for alias in sec.aliases:
            contagem[alias] = contagem.get(alias, 0) + 1
    rotulos = [_rotulo_ancora_visivel(sec, contagem) for sec in secoes]
    if len(rotulos) <= _TETO_SECOES_NA_CURA:
        return ", ".join(rotulos)
    extras = len(rotulos) - _TETO_SECOES_NA_CURA
    return f"{', '.join(rotulos[:_TETO_SECOES_NA_CURA])} (+{extras})"


def _recusa_secao_inexistente(
    chave_base: str, ancora: str, chave_original: str, secoes: Sequence[SecaoMarkdown]
) -> Recusa:
    fatos: dict[str, Any] = {"chave": chave_base, "secao": ancora}
    if secoes:
        lista = _resumo_secoes_disponiveis(secoes)
        fatos["secoes"] = lista
        cura = f"A seção #{ancora} não existe em {chave_base}. Seções disponíveis: {lista}."
    else:
        cura = f"A seção #{ancora} não existe porque {chave_base} não tem títulos de seção Markdown."
    return Recusa(
        saida=1,
        codigo="secao-inexistente",
        onde="busca ler",
        recebido=chave_original,
        regra=_REGRA_LEITURA,
        cura=cura,
        proximo=f"busca ler {chave_base}",
        fatos=fatos,
    )


def _recortar_bytes_utf8(dados: bytes, inicio: int, limite: int) -> tuple[bytes, int, int]:
    total = len(dados)
    ini = min(max(0, inicio), total)
    while ini < total and dados[ini] in _CONTINUACAO_UTF8:
        ini += 1
    fim = min(ini + max(1, limite), total)
    while fim > ini and fim < total and dados[fim] in _CONTINUACAO_UTF8:
        fim -= 1
    return dados[ini:fim], ini, fim


def _aplicar_seletor_secao(
    chave_base: str,
    ancora: str,
    linhas_doc: Sequence[str],
    sec: SecaoMarkdown,
    seletor: Any,
) -> tuple[str, str, bool, str | None]:
    total_doc = len(linhas_doc)
    trecho = linhas_doc[sec.linha_inicio - 1 : sec.linha_fim]
    termo = getattr(seletor, "termo", None) if seletor is not None else None
    if termo:
        alvo = dobrar_texto(str(termo))
        achadas = [
            f"L{sec.linha_inicio + off}: {ln}"
            for off, ln in enumerate(trecho)
            if alvo in dobrar_texto(ln)
        ]
        parte = f"seção #{ancora} · termo {termo!r} ({len(achadas)} ocorrência(s))"
        conteudo = "\n".join(achadas) + ("\n" if achadas else "")
        return conteudo, parte, False, None

    inteiro = bool(getattr(seletor, "inteiro", False)) if seletor is not None else False
    teto = int(getattr(seletor, "max_bytes", 0) or 0) if seletor is not None else 0
    limite_bytes = 0 if inteiro else (teto if teto > 0 else teto_pagina_leitura())

    offset = getattr(seletor, "offset", None) if seletor is not None else None
    if offset is not None:
        bruto = ("\n".join(trecho) + ("\n" if trecho else "")).encode("utf-8")
        teto_efetivo = limite_bytes or len(bruto) or 1
        pedaco, ini_b, fim_b = _recortar_bytes_utf8(bruto, int(offset), teto_efetivo)
        parcial = fim_b < len(bruto)
        parte = f"seção #{ancora} · bytes {ini_b}-{fim_b} de {len(bruto)}" + (" (parcial)" if parcial else "")
        proximo = f"busca ler {chave_base}#{ancora} --offset {fim_b}" if parcial else "fim"
        return pedaco.decode("utf-8", "replace"), parte, parcial, proximo

    ini_rel, fim_rel = 1, len(trecho)
    cauda = getattr(seletor, "cauda_linhas", None) if seletor is not None else None
    faixa = getattr(seletor, "linhas", None) if seletor is not None else None
    if cauda:
        ini_rel = max(1, len(trecho) - int(cauda) + 1)
    elif faixa:
        l_ini, l_fim = faixa
        ini_rel = max(1, int(l_ini))
        fim_rel = len(trecho) if l_fim is None else min(len(trecho), int(l_fim))

    selecionadas: list[str] = []
    usado = 0
    ultimo_rel = ini_rel - 1
    for rel in range(ini_rel, fim_rel + 1):
        if rel > len(trecho):
            break
        ln = trecho[rel - 1]
        custo = len(ln.encode("utf-8")) + 1
        if limite_bytes and selecionadas and usado + custo > limite_bytes:
            break
        selecionadas.append(ln)
        usado += custo
        ultimo_rel = rel

    ini_doc = sec.linha_inicio + ini_rel - 1
    ultimo_doc = sec.linha_inicio + ultimo_rel - 1 if selecionadas else ini_doc
    fim_doc = sec.linha_inicio + fim_rel - 1
    parcial = ultimo_rel < fim_rel and ultimo_rel < len(trecho)
    parte = f"seção #{ancora} · linhas {ini_doc}-{ultimo_doc} de {total_doc}" + (" (parcial)" if parcial else "")
    proximo = f"busca ler {chave_base} --linhas {ultimo_doc + 1}-{fim_doc}" if parcial else "fim"
    conteudo = "\n".join(selecionadas) + ("\n" if selecionadas else "")
    return conteudo, parte, parcial, proximo


def recortar_secao(
    res: Mapping[str, Any],
    ancora: str,
    *,
    chave_original: str,
    seletor: Any = None,
) -> tuple[dict[str, Any] | None, Recusa | None]:
    """Recorta o resultado de `busca ler` para a seção `#<ancora>`, ou devolve `secao-inexistente`."""
    chave_base = str(res.get("chave") or separar_secao(chave_original)[0])
    texto = str(res.get("conteudo") or "")
    achada, secoes = encontrar_secao(texto, ancora)
    if achada is None:
        return None, _recusa_secao_inexistente(chave_base, ancora, chave_original, secoes)

    conteudo, parte, parcial, proximo = _aplicar_seletor_secao(
        chave_base, ancora, texto.splitlines(), achada, seletor
    )
    chave_exibida = f"{chave_base}#{ancora}"
    versao = str(res.get("versao") or "")
    cabecalho = f"{chave_exibida} · versão {versao} · {parte}" if versao else f"{chave_exibida} · {parte}"
    out = dict(res)
    out.update(
        {
            "chave": chave_exibida,
            "cabecalho": cabecalho,
            "conteudo": conteudo,
            "parte": parte,
            "parcial": parcial,
            "proximo": proximo,
            "secao": achada.slug,
            "linhas_secao": [achada.linha_inicio, achada.linha_fim],
        }
    )
    return out, None
