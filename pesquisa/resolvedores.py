"""Resolução determinística de identificador (2026.4473.r4, r12).

`resolver <tipo> <id>` consulta registro oficial sob a guarda única de rede
(`follow_redirects=False`, redirecionamento passo a passo pela guarda) e
propaga alvo, URL e resolvedor em `FalhaFonte` para registro no manifesto.

O resumo devolvido sem `--completo` preserva integralmente o recorte vigente de
CNPJ e ORCID (sem quadro de sócios no resumo de CNPJ).
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable
from urllib.parse import quote

from . import manifesto as M
from .envelope import FalhaFonte
from .guarda import RegistradorConexao, Resolvedor, UrlRecusada, buscar_url_guardada, verifica_url
from .prazo import CONEXAO_S, Relogio, com_prazo

# fetch(url, headers) -> (status:int, corpo:bytes)
Fetch = Callable[[str, dict], tuple[int, bytes]]

TIPOS = ("dominio", "doi", "isbn", "cnpj", "orcid")

_CROSSREF_SELECT = (
    "DOI,title,author,published,issued,container-title,publisher,ISSN,ISBN,type,URL"
)
DATACITE = "https://api.datacite.org/dois/"
RESOLVEDOR = {
    "dominio": "rdap",
    "doi": "crossref",
    "orcid": "orcid",
    "isbn": "openlibrary",
    "cnpj": "brasilapi",
}


def _limpa_doi(ident: str) -> str:
    return re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:)", "", ident.strip(), flags=re.IGNORECASE)


def _url_de(tipo: str, ident: str, *, completo: bool = False) -> tuple[str, dict[str, str]]:
    ident = ident.strip()
    if tipo == "dominio":
        return f"https://rdap.org/domain/{ident}", {"Accept": "application/rdap+json"}
    if tipo == "doi":
        doi = _limpa_doi(ident)
        if completo:
            return f"https://api.crossref.org/works/{doi}", {"Accept": "application/json"}
        doi_q = quote(doi, safe="/")
        return (
            f"https://api.crossref.org/works?filter=doi:{doi_q}&select={_CROSSREF_SELECT}",
            {"Accept": "application/json"},
        )
    if tipo == "orcid":
        return f"https://pub.orcid.org/v3.0/{ident}/record", {"Accept": "application/json"}
    if tipo == "isbn":
        limpo = re.sub(r"[^0-9Xx]", "", ident)
        return f"https://openlibrary.org/isbn/{limpo}.json", {"Accept": "application/json"}
    if tipo == "cnpj":
        limpo = re.sub(r"\D", "", ident)
        return f"https://brasilapi.com.br/api/cnpj/v1/{limpo}", {"Accept": "application/json"}
    raise FalhaFonte(f"tipo-desconhecido:{tipo}", alvo=f"{tipo}:{ident}")


def _fetch_guardado(
    url: str,
    headers: dict[str, str],
    *,
    resolvedor_dns: Resolvedor | None = None,
    registrar_conexao: RegistradorConexao | None = None,
    trabalho: str | None = None,
) -> tuple[int, bytes]:
    try:
        status, corpo, _, _ = buscar_url_guardada(
            url,
            headers={"User-Agent": M.UA, **headers},
            timeout=20.0,
            connect_timeout=CONEXAO_S,
            resolvedor=resolvedor_dns,
            registrar_conexao=registrar_conexao,
            trabalho=trabalho,
        )
        return status, corpo
    except UrlRecusada as rec:
        raise FalhaFonte(f"guarda-de-rede:{rec.causa}", url=url) from rec
    except Exception as exc:  # noqa: BLE001
        raise FalhaFonte(f"registro-fora:{type(exc).__name__}", url=url) from exc


def _fetch_httpx(url: str, headers: dict) -> tuple[int, bytes]:
    return _fetch_guardado(url, headers)


def _primeiro(valor: Any) -> Any:
    if isinstance(valor, list):
        return valor[0] if valor else None
    return valor


def _sem_vazios(d: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in d.items() if v not in (None, "", [], {})}


def _resumo_doi(work: dict[str, Any]) -> dict[str, Any]:
    """Extrai resumo compacto de um item Crossref sem referências."""
    autores: list[str] = []
    for a in work.get("author") or []:
        if not isinstance(a, dict):
            continue
        nome = f"{a.get('given', '')} {a.get('family', '')}".strip() or a.get("name", "")
        if nome:
            autores.append(nome)

    ano = None
    for chave_data in ("published", "issued"):
        partes = ((work.get(chave_data) or {}).get("date-parts") or [[]])[0]
        if partes and isinstance(partes[0], int):
            ano = partes[0]
            break

    ids = _sem_vazios(
        {
            "doi": work.get("DOI"),
            "issn": work.get("ISSN"),
            "isbn": work.get("ISBN"),
            "url": work.get("URL"),
        }
    )
    return _sem_vazios(
        {
            "titulo": _primeiro(work.get("title")),
            "autores": autores,
            "ano": ano,
            "veiculo": _primeiro(work.get("container-title")),
            "editora": work.get("publisher"),
            "tipo": work.get("type"),
            "identificadores": ids,
        }
    )


def _resumo_datacite(registro: dict[str, Any]) -> dict[str, Any]:
    """Resumo de um DOI da DataCite, nos mesmos campos do resumo da Crossref."""
    a = ((registro.get("data") or {}).get("attributes")) or {}
    autores = []
    for c in a.get("creators") or []:
        if isinstance(c, dict):
            nome = c.get("name") or f"{c.get('givenName', '')} {c.get('familyName', '')}".strip()
            if nome:
                autores.append(nome)
    editora = a.get("publisher")
    if isinstance(editora, dict):
        editora = editora.get("name")
    titulo = _primeiro([t.get("title") for t in a.get("titles") or [] if isinstance(t, dict)])
    return _sem_vazios(
        {
            "titulo": titulo,
            "autores": autores,
            "ano": a.get("publicationYear"),
            "veiculo": (a.get("container") or {}).get("title"),
            "editora": editora,
            "tipo": (a.get("types") or {}).get("resourceTypeGeneral"),
            "identificadores": _sem_vazios({"doi": a.get("doi"), "url": a.get("url")}),
        }
    )


def _valor(no: Any, *caminho: str) -> Any:
    for chave in caminho:
        if not isinstance(no, dict):
            return None
        no = no.get(chave)
    return no


def _resumo_orcid(rec: dict[str, Any]) -> dict[str, Any]:
    """Nome, vínculos e número de obras de um registro ORCID."""
    nome = " ".join(
        x
        for x in (
            _valor(rec, "person", "name", "given-names", "value"),
            _valor(rec, "person", "name", "family-name", "value"),
        )
        if x
    )
    vinculos = []
    for grupo in _valor(rec, "activities-summary", "employments", "affiliation-group") or []:
        for s in (grupo or {}).get("summaries") or []:
            emp = (s or {}).get("employment-summary") or {}
            org = _valor(emp, "organization", "name")
            if org:
                vinculos.append(_sem_vazios({"organizacao": org, "cargo": emp.get("role-title")}))
    obras = _valor(rec, "activities-summary", "works", "group")
    return _sem_vazios(
        {
            "orcid": _valor(rec, "orcid-identifier", "path"),
            "nome": nome,
            "vinculos": vinculos,
            "obras": len(obras) if isinstance(obras, list) else None,
        }
    )


_CNPJ_CAMPOS = (
    "cnpj",
    "razao_social",
    "nome_fantasia",
    "descricao_situacao_cadastral",
    "data_inicio_atividade",
    "cnae_fiscal_descricao",
    "natureza_juridica",
    "porte",
    "municipio",
    "uf",
)


def _resumo_cnpj(reg: dict[str, Any]) -> dict[str, Any]:
    """O que identifica a pessoa jurídica, sem o quadro de sócios (pessoas naturais)."""
    return _sem_vazios({k: reg.get(k) for k in _CNPJ_CAMPOS})


def _pede(
    fetch: Fetch | None,
    url: str,
    headers: dict[str, str],
    relogio: Relogio,
    onde: str,
    *,
    resolvedor_nome: str,
    alvo: str,
    guarda_resolvedor: Resolvedor | None = None,
    registrar_conexao: RegistradorConexao | None = None,
    trabalho: str | None = None,
) -> tuple[int, bytes]:
    if fetch is not None:
        try:
            verifica_url(
                url,
                resolvedor=guarda_resolvedor,
                cabecalhos=headers,
                registrar_conexao=registrar_conexao,
                trabalho=trabalho,
            )
        except UrlRecusada as rec:
            raise FalhaFonte(
                f"guarda-de-rede:{rec.causa}",
                url=url,
                resolvedor=resolvedor_nome,
                alvo=alvo,
            ) from rec
        try:
            return com_prazo(lambda: fetch(url, headers), relogio.resta(), onde=onde)
        except FalhaFonte as exc:
            extra = {"url": url, "resolvedor": resolvedor_nome, "alvo": alvo, **exc.extra}
            raise FalhaFonte(exc.causa, **extra) from exc

    try:
        return com_prazo(
            lambda: _fetch_guardado(
                url,
                headers,
                resolvedor_dns=guarda_resolvedor,
                registrar_conexao=registrar_conexao,
                trabalho=trabalho,
            ),
            relogio.resta(),
            onde=onde,
        )
    except FalhaFonte as exc:
        extra = {"url": url, "resolvedor": resolvedor_nome, "alvo": alvo, **exc.extra}
        raise FalhaFonte(exc.causa, **extra) from exc


def _json(corpo: bytes | None) -> Any:
    if not corpo:
        return None
    try:
        return json.loads(corpo.decode("utf-8", "replace"))
    except (ValueError, UnicodeError):
        return None


def resolver(
    tipo: str,
    ident: str,
    *,
    completo: bool = False,
    fetch: Fetch | None = None,
    guarda_resolvedor: Resolvedor | None = None,
    registrar_conexao: RegistradorConexao | None = None,
    trabalho: str | None = None,
) -> dict[str, Any]:
    """Devolve {status, url, resolvedor, resolvido, bruto_bytes, registro, resumo}."""
    alvo = f"{tipo}:{ident}"
    if tipo not in TIPOS:
        raise FalhaFonte(f"tipo-desconhecido:{tipo}", alvo=alvo)
    relogio = Relogio()
    url, headers = _url_de(tipo, ident, completo=completo)
    resolvedor_nome = RESOLVEDOR[tipo]
    status, corpo = _pede(
        fetch,
        url,
        headers,
        relogio,
        tipo,
        resolvedor_nome=resolvedor_nome,
        alvo=alvo,
        guarda_resolvedor=guarda_resolvedor,
        registrar_conexao=registrar_conexao,
        trabalho=trabalho,
    )
    resolvido = 200 <= status < 300
    registro = _json(corpo) if resolvido else None
    resumo: dict[str, Any] | None = None

    if resolvido and tipo == "doi" and not completo and isinstance(registro, dict):
        items = (registro.get("message") or {}).get("items") or []
        if items:
            resumo = _resumo_doi(items[0])
        else:
            resolvido = False

    if tipo == "doi" and not resolvido:
        url = DATACITE + quote(_limpa_doi(ident), safe="/")
        resolvedor_nome = "datacite"
        status, corpo = _pede(
            fetch,
            url,
            {"Accept": "application/vnd.api+json"},
            relogio,
            "datacite",
            resolvedor_nome=resolvedor_nome,
            alvo=alvo,
            guarda_resolvedor=guarda_resolvedor,
            registrar_conexao=registrar_conexao,
            trabalho=trabalho,
        )
        registro = _json(corpo) if 200 <= status < 300 else None
        resolvido = isinstance(registro, dict) and isinstance(registro.get("data"), dict)
        if not resolvido:
            registro = None
        elif not completo:
            resumo = _resumo_datacite(registro)

    if resolvido and not completo and isinstance(registro, dict):
        if tipo == "orcid":
            resumo = _resumo_orcid(registro)
        elif tipo == "cnpj":
            resumo = _resumo_cnpj(registro)

    return {
        "status": status,
        "url": url,
        "resolvedor": resolvedor_nome,
        "resolvido": resolvido,
        "bruto_bytes": corpo,
        "registro": registro,
        "resumo": resumo,
    }
