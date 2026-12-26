"""Snapshot de terceiro — consulta somente leitura ao Wayback Machine (2026.4473.r4, r8, r12).

  sem --em     : lista capturas do Wayback (CDX) sob a guarda única de rede
  --em AAAA-MM-DD : (quem chama) lê a captura por `ler`, origem = arquivo
  --salvar     : recusado por padrão (`acao-no-mundo-desligada`, 2026.4473.r8)

`fetch` é injetável para testes. Redirecionamentos passam pela guarda única
(`follow_redirects=False`). Toda ida ao Wayback corre sob o prazo total do ato.
"""

from __future__ import annotations

import json
from typing import Any, Callable

from . import manifesto as M
from .envelope import FalhaFonte
from .guarda import RegistradorConexao, Resolvedor, UrlRecusada, buscar_url_guardada, verifica_url
from .prazo import CONEXAO_S, com_prazo

Fetch = Callable[[str, dict], tuple[int, bytes]]
CDX = "https://web.archive.org/cdx/search/cdx"
SPN = "https://web.archive.org/save/"
MAX_CAPTURAS = 20


def _fetch_guardado(
    url: str,
    headers: dict[str, str],
    *,
    resolvedor: Resolvedor | None = None,
    registrar_conexao: RegistradorConexao | None = None,
    trabalho: str | None = None,
) -> tuple[int, bytes]:
    try:
        status, corpo, _, _ = buscar_url_guardada(
            url,
            headers={"User-Agent": M.UA, **headers},
            timeout=30.0,
            connect_timeout=CONEXAO_S,
            resolvedor=resolvedor,
            registrar_conexao=registrar_conexao,
            trabalho=trabalho,
        )
        return status, corpo
    except UrlRecusada as rec:
        raise FalhaFonte(f"guarda-de-rede:{rec.causa}", url=url, alvo=url) from rec
    except Exception as exc:  # noqa: BLE001
        raise FalhaFonte(f"wayback-fora:{type(exc).__name__}", url=url, alvo=url) from exc


def _fetch_httpx(url: str, headers: dict) -> tuple[int, bytes]:
    return _fetch_guardado(url, headers)


def _pede(
    fetch: Fetch | None,
    url: str,
    headers: dict[str, str],
    *,
    resolvedor: Resolvedor | None = None,
    registrar_conexao: RegistradorConexao | None = None,
    trabalho: str | None = None,
) -> tuple[int, bytes]:
    if fetch is not None:
        try:
            verifica_url(
                url,
                resolvedor=resolvedor,
                cabecalhos=headers,
                registrar_conexao=registrar_conexao,
                trabalho=trabalho,
            )
        except UrlRecusada as rec:
            raise FalhaFonte(f"guarda-de-rede:{rec.causa}", url=url, alvo=url) from rec
        return com_prazo(lambda: fetch(url, headers), onde="wayback")
    return com_prazo(
        lambda: _fetch_guardado(
            url,
            headers,
            resolvedor=resolvedor,
            registrar_conexao=registrar_conexao,
            trabalho=trabalho,
        ),
        onde="wayback",
    )


def capturas(
    url: str,
    *,
    fetch: Fetch | None = None,
    resolvedor: Resolvedor | None = None,
    registrar_conexao: RegistradorConexao | None = None,
    trabalho: str | None = None,
) -> dict[str, Any]:
    """Lista capturas conhecidas (CDX). Vazio não é erro — é não-achado."""

    q = (
        f"{CDX}?url={url}&output=json&fl=timestamp,original,statuscode,digest"
        f"&collapse=digest&limit=-{MAX_CAPTURAS}"
    )
    try:
        status, corpo = _pede(
            fetch,
            q,
            {},
            resolvedor=resolvedor,
            registrar_conexao=registrar_conexao,
            trabalho=trabalho,
        )
    except FalhaFonte as exc:
        extra = {"url": url, "alvo": url, **exc.extra}
        raise FalhaFonte(exc.causa, **extra) from exc
    if not (200 <= status < 300):
        raise FalhaFonte(f"cdx-status-{status}", url=url, alvo=url, status=status)
    linhas = json.loads(corpo.decode("utf-8", "replace") or "[]")
    caps = [dict(zip(linhas[0], row)) for row in linhas[1:]] if linhas else []
    caps.sort(key=lambda c: c.get("timestamp") or "", reverse=True)
    return {
        "capturas": caps,
        "total": len(caps),
        "ordem": "mais recente primeiro",
        "teto": MAX_CAPTURAS,
    }


def url_captura(url: str, data: str) -> str:
    """URL de leitura da captura naquela data (o fluxo de `ler` lê daqui)."""
    ts = data.replace("-", "") + "000000"
    return f"https://web.archive.org/web/{ts}id_/{url}"


def salvar(url: str, *, fetch: Fetch | None = None) -> dict[str, Any]:
    """Recusa arquivamento ativo no Internet Archive por padrão (2026.4473.r8)."""
    del fetch
    raise FalhaFonte(
        "acao-no-mundo-desligada",
        url=url,
        alvo=url,
        detalhe="Arquivamento ativo no Internet Archive (--salvar) está desligado por padrão (2026.4473.r8).",
    )
