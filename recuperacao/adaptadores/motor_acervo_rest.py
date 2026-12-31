"""Cliente das rotas de catálogo do acervo apoiado em `ClienteAcervo` (`api:acervo`).

Substitui chamadas antigas à guarda pelas rotas oficiais `/api/obras`, `/api/arquivos`
e `/api/tesauro/conceitos`, traduzindo `ErroAPI` para `FonteIndisponivel` para manter a
assinatura esperada por `recuperacao/situacao.py` e demais chamadores.
"""
from __future__ import annotations

import os
import urllib.parse
from collections.abc import Mapping
from typing import Any

from acervo.cliente import ClienteAcervo, ErroAPI, resolver_url_base

from ..envelope import Causa
from .base import FonteIndisponivel

BASE = resolver_url_base()
TOKEN = ""
_TIMEOUT_PADRAO_S = 10.0
_LIMITE_PAGINA = 200
_MAX_PAGINAS = 50
_SAIDA_ACESSO = 4
_HTTP_NAO_ENCONTRADO = 404


def timeout_padrao_s() -> float:
    """Resolve `ACERVO_TIMEOUT_S` na chamada, com padrão de 10 segundos."""
    try:
        return float(os.environ.get("ACERVO_TIMEOUT_S", str(_TIMEOUT_PADRAO_S)))
    except ValueError:
        return _TIMEOUT_PADRAO_S


def causa_de_erro_api(exc: ErroAPI) -> Causa:
    """Traduz `ErroAPI` de `ClienteAcervo` para `Causa` do envelope de recuperação."""
    if exc.saida == _SAIDA_ACESSO:
        return Causa.SEM_CONCESSAO
    causa_txt = str(exc.fatos.get("causa") or "")
    if causa_txt == "timeout":
        return Causa.TIMEOUT
    if causa_txt == "conexao-recusada":
        return Causa.SEM_ROTA
    return Causa.FORA_DO_AR


def _cliente() -> ClienteAcervo:
    return ClienteAcervo(prazo_s=timeout_padrao_s())


def _paginar(buscar_pagina: Any, params_base: Mapping[str, Any]) -> dict[str, Any]:
    itens: list[Any] = []
    cursor: str | None = None
    for _ in range(_MAX_PAGINAS):
        params = dict(params_base)
        params.setdefault("limite", _LIMITE_PAGINA)
        if cursor is not None:
            params["cursor"] = cursor
        try:
            dados = buscar_pagina(params).dados
        except ErroAPI as exc:
            raise FonteIndisponivel(causa_de_erro_api(exc), str(exc)) from exc
        if not isinstance(dados, Mapping):
            break
        itens.extend(dados.get("itens") or ())
        prox = dados.get("proximo")
        if prox is None:
            return {"itens": itens, "proximo": None}
        cursor = str(prox)
    return {"itens": itens, "proximo": cursor}


def situacao_obra(obra: str, *, http: Any = None) -> dict[str, Any] | None:
    """Consulta a situação viva de uma obra em `api:acervo`; devolve `None` em 404."""
    if http is not None:
        return http(f"/api/obras/{urllib.parse.quote(obra, safe='')}", aceita_ausente=True)
    try:
        dados = _cliente().ler_obra(obra).dados
    except ErroAPI as exc:
        if exc.status == _HTTP_NAO_ENCONTRADO or exc.codigo == "obra-inexistente":
            return None
        raise FonteIndisponivel(causa_de_erro_api(exc), str(exc)) from exc
    if not isinstance(dados, Mapping):
        return None
    situacao = str(dados.get("situacao") or "")
    impressao = dados.get("impressao") if isinstance(dados.get("impressao"), Mapping) else {}
    servivel = situacao == "com-texto" and bool(impressao.get("hash"))
    return {
        "servida_inteira": servivel,
        "servivel": servivel,
        "desde": str(dados.get("atualizado_em") or dados.get("criado_em") or ""),
        "impressao_id": str(impressao.get("hash") or ""),
        "degrau": situacao,
        "objeto": str(dados.get("arquivo") or dados.get("codigo") or ""),
        "carimbo": str(dados.get("versao") or ""),
        "casamento": "exato",
    }


def obras(campos: list[str], *, http: Any = None) -> dict[str, Any]:
    """Lista obras de `api:acervo` com projeção de campos."""
    if http is not None:
        qs = urllib.parse.urlencode({"campos": ",".join(campos)}) if campos else ""
        return http(f"/api/obras?{qs}" if qs else "/api/obras")
    params: dict[str, Any] = {"campos": ",".join(campos)} if campos else {}
    return _paginar(_cliente().listar_obras, params)


def baldes_objetos(colecao: str, prefixo: str | None = None, *, http: Any = None) -> dict[str, Any]:
    """Lista arquivos sob guarda em `api:acervo` via `/api/arquivos`."""
    del colecao
    if http is not None:
        qs = f"?{urllib.parse.urlencode({'prefixo': prefixo})}" if prefixo else ""
        return http(f"/api/arquivos{qs}")
    res = _paginar(_cliente().listar_arquivos, {})
    itens = [
        {
            "objeto": str(it.get("sha256") or ""),
            "bytes": int(it.get("tamanho_bytes") or 0),
            "modificado_em": str(it.get("criado_em") or ""),
        }
        for it in res.get("itens") or ()
        if isinstance(it, Mapping) and (not prefixo or str(it.get("sha256") or "").startswith(prefixo))
    ]
    return {"itens": itens, "proximo": res.get("proximo")}


def descoberta(assunto: str, eixos: list[str], k: int, *, http: Any = None) -> dict[str, Any]:
    """Pesquisa obras por termo em `api:acervo`."""
    del eixos
    if http is not None:
        qs = urllib.parse.urlencode({"termo": assunto, "limite": k})
        return http(f"/api/obras?{qs}")
    try:
        dados = _cliente().listar_obras({"termo": assunto, "limite": k}).dados
    except ErroAPI as exc:
        raise FonteIndisponivel(causa_de_erro_api(exc), str(exc)) from exc
    return dict(dados) if isinstance(dados, Mapping) else {"itens": [], "proximo": None}


def conceitos(*, http: Any = None) -> dict[str, Any]:
    """Lista o catálogo completo de conceitos do tesauro em `api:acervo`."""
    if http is not None:
        return http("/api/tesauro/conceitos")
    return _paginar(_cliente().listar_conceitos, {"campos": "codigo,ficha,nomes,versao,estado"})
