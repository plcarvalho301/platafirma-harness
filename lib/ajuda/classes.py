"""Ajuda por classe: os campos da ficha, lidos do catálogo na hora em que se pede.

A leitura vai pelo leitor único, e não por cópia compilada, porque a classe muda a cada fornada.
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from typing import Any

import yaml

from cliente_io.leitor import ClienteLeitor, ContextoChamada, ErroClienteLeitor
from cliente_io.recusa import Recusa

from .degraus import TETO_ATO_BYTES

_RE_SLUG = re.compile(r"[a-z][a-z0-9-]*")
_PRAZO_DA_LEITURA_MS = 2_500
_SAIDA_NAO_EXISTE = 1
_SAIDA_PARTE_FALHOU = 3
_MAX_POR_EXTENSO = 6
# Do texto inteiro ao mais curto, até caber no teto.
_ENCOLHER_NADA, _ENCOLHER_TEXTO_LIVRE, _ENCOLHER_OPCIONAIS = range(3)


def renderizar_ajuda_classe(verbo: str, classe: str, *, ato: str = "") -> str | None:
    """Campos da ficha de `classe`, ou None quando o catálogo não tem essa classe.

    `ato` é o ato a cuja ajuda o texto aponta. Levanta `Recusa` quando o leitor não responde ou nega.
    """
    if _RE_SLUG.fullmatch(classe) is None:
        return None
    onde = f"{verbo} {ato} {classe} --help" if ato else f"{verbo} --help {classe}"
    lido = _ler_catalogo("shape", classe, onde)
    if lido is None:
        return None
    restricoes = _restricoes_da_ficha(lido)
    dicionarios = {str(r["dicionario"]) for r in restricoes if r.get("dicionario")}
    valores = {slug: _valores_do_dicionario(slug, onde) for slug in sorted(dicionarios)}
    texto = ""
    for encolher in (_ENCOLHER_NADA, _ENCOLHER_TEXTO_LIVRE, _ENCOLHER_OPCIONAIS):
        linhas = [
            f"campos da ficha de {classe} (a classe inteira: busca ler shape:{classe})",
            *_linhas_dos_campos(restricoes, valores, encolher),
            "",
            f"ajuda do ato: {verbo} {ato or '<ato>'} --help",
        ]
        texto = "\n".join(linhas) + "\n"
        if len(texto.encode("utf-8")) <= TETO_ATO_BYTES:
            break
    return texto


def _ler_catalogo(tipo: str, slug: str, onde: str) -> Mapping[str, Any] | None:
    # Sem a sessão: com ela, o leitor pode responder só que o texto já foi lido.
    contexto = ContextoChamada(
        sujeito=os.environ.get("PF_SUJEITO") or "",
        verbo="busca",
        origem_autenticada=onde,
        origem_declarada=onde,
        prazo_ms=_PRAZO_DA_LEITURA_MS,
    )
    try:
        resposta = ClienteLeitor().enviar_pedido(contexto, "ler_catalogo", {"tipo": tipo, "slug": slug})
    except ErroClienteLeitor as erro:
        raise erro.recusa from erro
    resultado = resposta.get("resultado")
    if isinstance(resultado, Mapping):
        return resultado
    saida = int(resposta.get("exit_code") or _SAIDA_PARTE_FALHOU)
    if saida == _SAIDA_NAO_EXISTE:
        return None
    recusa = resposta.get("recusa") or {}
    # Os códigos de indisponibilidade do leitor não estão declarados nos verbos; este é o deles.
    codigo = "olaria-indisponivel" if saida == _SAIDA_PARTE_FALHOU else str(recusa.get("codigo") or "nao-declarado")
    raise Recusa(saida, codigo, onde, str(recusa.get("cura") or ""))


def _restricoes_da_ficha(lido: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Restrições que a ficha preenche: a própria vence a herdada de mesmo nome, e a de chegada fica fora."""
    definicao = (yaml.safe_load(str(lido["yaml"])).get("classes") or [{}])[0]
    por_nome: dict[str, Mapping[str, Any]] = {}
    for restricao in (*(definicao.get("restricoes") or ()), *(lido.get("herdadas") or ())):
        if restricao.get("sentido", "saida") == "saida":
            por_nome.setdefault(str(restricao["propriedade"]), restricao)
    return list(por_nome.values())


def _valores_do_dicionario(slug: str, onde: str) -> tuple[str, ...]:
    lido = _ler_catalogo("dicionario", slug, onde)
    if lido is None:
        return ()
    definicao = (yaml.safe_load(str(lido["yaml"])).get("dicionarios") or [{}])[0]
    return tuple(str(valor["slug"]) for valor in definicao.get("valores") or ())


def _linhas_dos_campos(
    restricoes: Sequence[Mapping[str, Any]], valores: Mapping[str, Sequence[str]], encolher: int
) -> list[str]:
    campos = [r for r in restricoes if r.get("tipo_de_valor") != "secao"]
    secoes = [r for r in restricoes if r.get("tipo_de_valor") == "secao"]
    opcionais = [r for r in campos if not r.get("minimo")]
    so_nome = [
        r
        for r in opcionais
        if encolher == _ENCOLHER_OPCIONAIS
        or (encolher == _ENCOLHER_TEXTO_LIVRE and r.get("tipo_de_valor") == "texto")
    ]
    linhas: list[str] = []
    for titulo, grupo in (
        ("obrigatórios", [r for r in campos if r.get("minimo")]),
        ("opcionais", [r for r in opcionais if r not in so_nome]),
    ):
        if grupo:
            largura = max(len(str(r["propriedade"])) for r in grupo)
            curto = encolher == _ENCOLHER_OPCIONAIS
            linhas += ["", f"{titulo}:"]
            linhas += [f"  {r['propriedade']!s:<{largura}}  {_aceita(r, valores, curto=curto)}" for r in grupo]
    if so_nome:
        rotulo = "outros opcionais" if encolher == _ENCOLHER_OPCIONAIS else "opcionais de texto livre"
        linhas += ["", f"{rotulo}: {', '.join(str(r['propriedade']) for r in so_nome)}"]
    if secoes:
        nomes = ", ".join(f"{r['propriedade']}{' (obrigatória)' if r.get('minimo') else ''}" for r in secoes)
        linhas += ["", f"seções do documento, fora da ficha: {nomes}"]
    return linhas


def _aceita(restricao: Mapping[str, Any], valores: Mapping[str, Sequence[str]], *, curto: bool) -> str:
    tipo = str(restricao.get("tipo_de_valor") or "texto")
    texto = tipo
    if tipo == "dicionario":
        slug = str(restricao.get("dicionario") or "")
        lista = valores.get(slug) or ()
        if not lista or (curto and len(lista) > _MAX_POR_EXTENSO):
            texto = f"valor de dicionario:{slug}"
        else:
            texto = "|".join(lista)
    elif tipo == "ligacao":
        destinos = [str(d) for d in restricao.get("destinos") or ()]
        categorias = [str(c) for c in restricao.get("categorias_de_destino") or ()]
        partes = []
        if destinos:
            por_extenso = len(destinos) <= _MAX_POR_EXTENSO
            partes.append("|".join(destinos) if por_extenso else f"uma de {len(destinos)} classes")
        if categorias:
            partes.append(f"categoria {'|'.join(categorias)}")
        texto = f"ligação com {' ou '.join(partes) or 'qualquer ficha'}"
    maximo = restricao.get("maximo")
    if maximo is None:
        return f"{texto} · aceita vários"
    return texto if maximo == 1 else f"{texto} · até {maximo}"
