"""Cliente do SearXNG — metabusca em fonte aberta (spec §4.1, 2026.4473.r15; #4849 t2).

Na Doutrina de Inteligência (ABIN), isto é ação de COLETA, não "busca" — daí o ato se
chamar `consultar`, não `buscar` (spec §9.5, carta inteligencia). Chama o SearXNG local
(`format=json`), suporta paginação (1 a 5) e recorte por domínios públicos incluídos ou
excluídos, separa motores web gerais de motores auxiliares na categoria geral e marca
repetições de URL canônica sem esconder o resultado.

O SearXNG é decisão do dono por mandato FOSS (§1). Categorias e engines ligados são
política do dono, publicada no `settings.yml` versionado (TI/dono) — este cliente serve
o que estiver declarado ali; não decide recorte.

`fetch` é injetável (testes passam um SearXNG falso; o default usa httpx). A base vem de
`PF_SEARXNG_URL` (default http://127.0.0.1:8888) — loopback, sem conta, sem chave.
"""

from __future__ import annotations

import ipaddress
import os
import re
import threading
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

from .envelope import FalhaFonte, UsoInvalido

if TYPE_CHECKING:
    from .memoria import RegistroTrabalho

BASE = os.environ.get("PF_SEARXNG_URL", "http://127.0.0.1:8888").rstrip("/")
CATEGORIAS = ("geral", "ciencia", "codigo", "social")
# nome interno -> categoria do SearXNG (settings.yml mapeia; aqui o default do §3.1)
CAT_SEARX = {
    "geral": "general",
    "ciencia": "science",
    "codigo": "it",
    "social": "social media",
}
# Motores auxiliares (enciclopédias, tradutores, dicionários, conversores) na categoria geral:
# responder sozinhos sem nenhum motor web geral não sustenta afirmação de não-achado (#4849 t2).
MOTORES_AUXILIARES_GERAL = frozenset(
    {
        "currency",
        "dictzone",
        "lingva",
        "mymemory translated",
        "wikipedia",
        "wikidata",
        "wiktionary",
        "wolframalpha",
        "units",
        "ddg definitions",
        "etymonline",
        "wordnik",
    }
)
PAGINA_MIN = 1
PAGINA_MAX = 5
MAX_DOMINIOS = 10
_MAX_DOMINIO_CHARS = 253
_CAMPOS_MOTOR_FORA = 2  # o SearXNG devolve [motor, motivo]
_DOMINIOS_NEGADOS = frozenset({"localhost"})
_SUFIXOS_NEGADOS = (".local", ".internal", ".localdomain", ".localhost")
_RE_ROTULO = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_RE_TLD = re.compile(r"^[a-z]{2,63}$")
_RE_CARACTERE_PROIBIDO_DOMINIO = re.compile(r"[\s:\"'/\\]")

Fetch = Callable[[str, dict], dict]

# /config do SearXNG, uma vez por processo: 271 engines com `enabled`, `categories` e `paging`,
# 18ms em loopback (medido). É o único jeito de saber QUEM DEVIA responder e quais motores têm
# paginação web geral, distinguindo "todos caíram" ou "só auxiliares responderam" de não-achado.
_HABILITADOS: dict[str, frozenset[str] | None] = {}
_SEM_PAGING: dict[str, frozenset[str]] = {}

# Quanto o SearXNG deixa fora o motor que o site recusou, em segundos, pelo motivo que ele devolve.
# Espelha `search.suspended_times` de platafirma-core@deploy/coleta/searxng/settings.yml: mude os dois juntos.
SUSPENSAO_S = {"access denied": 86400, "captcha": 86400, "too many requests": 3600}
_PREFIXO_SUSPENSO = "suspended: "
# motor -> (motivo, volta). O SearXNG não publica a hora da volta; ela conta da primeira recusa que este
# processo viu, e por isso é a hora mais tarde em que o motor volta a ser consultado.
_SUSPENSOS: dict[str, tuple[str, datetime]] = {}
_TRAVA_SUSPENSOS = threading.Lock()


def validar_dominio_publico(valor: str) -> str:
    """Valida e normaliza (IDNA + minúsculas) um nome de host público para recorte.

    Recusa IP, nome sem ponto, localhost, sufixos internos, espaços, dois-pontos,
    aspas ou operadores embutidos antes de montar a consulta ao agregador.
    """
    bruto = str(valor) if valor is not None else ""
    limpo = bruto.strip()
    if not limpo or _RE_CARACTERE_PROIBIDO_DOMINIO.search(limpo):
        raise UsoInvalido(f"dominio-recusado:{bruto}")
    if limpo.startswith(".") or limpo.endswith(".") or ".." in limpo:
        raise UsoInvalido(f"dominio-recusado:{bruto}")
    try:
        ipaddress.ip_address(limpo.strip("[]"))
    except ValueError:
        pass
    else:
        raise UsoInvalido(f"dominio-recusado:{bruto}")
    try:
        ascii_host = limpo.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise UsoInvalido(f"dominio-recusado:{bruto}") from exc
    if len(ascii_host) > _MAX_DOMINIO_CHARS or "." not in ascii_host:
        raise UsoInvalido(f"dominio-recusado:{bruto}")
    if ascii_host in _DOMINIOS_NEGADOS or ascii_host.endswith(_SUFIXOS_NEGADOS):
        raise UsoInvalido(f"dominio-recusado:{bruto}")
    rotulos = ascii_host.split(".")
    if any(not _RE_ROTULO.match(r) for r in rotulos):
        raise UsoInvalido(f"dominio-recusado:{bruto}")
    if not _RE_TLD.match(rotulos[-1]):
        raise UsoInvalido(f"dominio-recusado:{bruto}")
    return ascii_host


def _validar_pagina_e_dominios(
    pagina: int,
    incluir_dominios: Sequence[str] | None,
    excluir_dominios: Sequence[str] | None,
) -> tuple[int, list[str], list[str]]:
    if isinstance(pagina, bool) or not isinstance(pagina, int) or not (PAGINA_MIN <= pagina <= PAGINA_MAX):
        raise UsoInvalido("pagina-fora-da-faixa")
    inc_brutos = list(incluir_dominios or [])
    exc_brutos = list(excluir_dominios or [])
    if len(inc_brutos) > MAX_DOMINIOS or len(exc_brutos) > MAX_DOMINIOS:
        raise UsoInvalido("dominios-acima-do-teto")
    incluir: list[str] = []
    for d in inc_brutos:
        norm = validar_dominio_publico(d)
        if norm not in incluir:
            incluir.append(norm)
    excluir: list[str] = []
    for d in exc_brutos:
        norm = validar_dominio_publico(d)
        if norm not in excluir:
            excluir.append(norm)
    conflitos = [d for d in incluir if d in excluir]
    if conflitos:
        raise UsoInvalido(f"dominio-em-conflito:{conflitos[0]}")
    return pagina, incluir, excluir


def _montar_query(consulta: str, incluir: list[str], excluir: list[str]) -> str:
    partes = [consulta.strip()]
    if len(incluir) == 1:
        partes.append(f"site:{incluir[0]}")
    elif len(incluir) > 1:
        partes.append("(" + " OR ".join(f"site:{d}" for d in incluir) + ")")
    for d in excluir:
        partes.append(f"-site:{d}")
    return " ".join(p for p in partes if p)


def _casa_dominio(host: str, dominio: str) -> bool:
    h = (host or "").lower().rstrip(".")
    return h == dominio or h.endswith("." + dominio)


def _ler_config_categoria(
    categoria_searx: str,
    fetch_config: Fetch | None = None,
) -> tuple[frozenset[str] | None, frozenset[str]]:
    """Lê motores habilitados e motores sem `paging` da categoria no `/config`."""
    if fetch_config is None and categoria_searx in _HABILITADOS:
        return _HABILITADOS[categoria_searx], _SEM_PAGING.get(categoria_searx, frozenset())
    try:
        if fetch_config is not None:
            dados = fetch_config(BASE, {})
        else:
            import httpx

            r = httpx.get(BASE + "/config", timeout=5.0)
            r.raise_for_status()
            dados = r.json()
        nomes: set[str] = set()
        sem_paging: set[str] = set()
        for e in dados.get("engines", []):
            if not isinstance(e, dict):
                continue
            nome = e.get("name")
            if not nome or not e.get("enabled"):
                continue
            if categoria_searx not in (e.get("categories") or []):
                continue
            nomes.add(nome)
            if "paging" in e and not bool(e.get("paging")):
                sem_paging.add(str(nome).strip().lower())
        hab = frozenset(nomes) or None
        sp = frozenset(sem_paging)
        if fetch_config is None:
            _HABILITADOS[categoria_searx] = hab
            _SEM_PAGING[categoria_searx] = sp
        return hab, sp
    except Exception:
        if fetch_config is None:
            _HABILITADOS[categoria_searx] = None
            _SEM_PAGING[categoria_searx] = frozenset()
        return None, frozenset()


def habilitados(categoria_searx: str, fetch_config: Fetch | None = None) -> frozenset[str] | None:
    """Engines HABILITADOS na categoria, pelo /config. None quando o /config nao responde."""
    hab, _ = _ler_config_categoria(categoria_searx, fetch_config)
    return hab


def eh_motor_auxiliar_geral(nome: str, *, sem_paging: frozenset[str] | None = None) -> bool:
    """Indica se um motor da categoria geral é auxiliar (enciclopédia/utilitário ou sem paging)."""
    norm = (nome or "").strip().lower()
    if norm in MOTORES_AUXILIARES_GERAL:
        return True
    return bool(sem_paging and norm in sem_paging)


def classificar_cobertura_web(
    vivos: frozenset[str] | None,
    *,
    categoria: str,
    sem_paging: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Separa motores web gerais de auxiliares e julga se zero resultados sustenta ausência."""
    if categoria != "geral":
        return {
            "engines_web_vivos": None,
            "engines_auxiliares_vivos": None,
            "cobertura_web": "nao-aplicavel",
            "sustenta_ausencia": bool(vivos),
        }
    if vivos is None:
        return {
            "engines_web_vivos": None,
            "engines_auxiliares_vivos": None,
            "cobertura_web": "indeterminada",
            "sustenta_ausencia": False,
        }
    web: list[str] = []
    aux: list[str] = []
    for motor in sorted(vivos):
        if eh_motor_auxiliar_geral(motor, sem_paging=sem_paging):
            aux.append(motor)
        else:
            web.append(motor)
    suficiente = len(web) > 0
    return {
        "engines_web_vivos": web,
        "engines_auxiliares_vivos": aux,
        "cobertura_web": "suficiente" if suficiente else "insuficiente",
        "sustenta_ausencia": suficiente,
    }


def _vivos(
    dados: dict[str, Any],
    engines_ok: list[str],
    engines_falha: list[str],
    categoria_searx: str,
    fetch_config: Fetch | None = None,
) -> tuple[frozenset[str] | None, frozenset[str]]:
    """Quem RESPONDEU — nao quem achou — mais o conjunto sem `paging` da categoria."""
    todos, sem_paging = _ler_config_categoria(categoria_searx, fetch_config)
    if "engines" in dados:
        return frozenset(engines_ok), sem_paging
    if todos is None:
        return None, sem_paging
    return todos - frozenset(engines_falha), sem_paging


def _extrair_engines(dados: dict[str, Any]) -> tuple[list[str], list[str]]:
    if "engines" in dados:
        engines_ok = sorted({e.get("name") for e in dados["engines"] if not e.get("error")} - {None})
        engines_falha = sorted({e.get("name") for e in dados["engines"] if e.get("error")} - {None})
        return engines_ok, engines_falha
    engines_ok = sorted({r.get("engine") for r in dados.get("results", [])} - {None})
    engines_falha = sorted(
        {(e[0] if isinstance(e, (list, tuple)) else e) for e in dados.get("unresponsive_engines", [])} - {None}
    )
    return engines_ok, engines_falha


def _volta_do_motor(motor: str, motivo: str, *, ja_suspenso: bool, agora: datetime) -> datetime | None:
    duracao = SUSPENSAO_S.get(motivo)
    if duracao is None:
        return None
    anotado = _SUSPENSOS.get(motor)
    if ja_suspenso and anotado is not None and anotado[0] == motivo and anotado[1] > agora:
        return anotado[1]
    volta = agora + timedelta(seconds=duracao)
    _SUSPENSOS[motor] = (motivo, volta)
    return volta


def _motores_fora(dados: dict[str, Any], engines_ok: list[str]) -> list[dict[str, Any]]:
    """Motores que não responderam, com o motivo e a hora em que o suspenso volta a ser consultado.

    `volta_em` é nulo na falha de momento (prazo, rede, leitura), que o SearXNG tenta de novo em segundos.
    """
    agora = datetime.now(timezone.utc)
    fora: dict[str, dict[str, Any]] = {}
    with _TRAVA_SUSPENSOS:
        for motor in engines_ok:
            _SUSPENSOS.pop(motor, None)
        for item in dados.get("unresponsive_engines") or []:
            if not isinstance(item, (list, tuple)) or len(item) < _CAMPOS_MOTOR_FORA:
                continue
            motor, texto = str(item[0]), str(item[1]).strip().lower()
            motivo = texto.removeprefix(_PREFIXO_SUSPENSO)
            volta = _volta_do_motor(motor, motivo, ja_suspenso=motivo != texto, agora=agora)
            fora[motor] = {
                "motor": motor,
                "motivo": motivo,
                "volta_em": volta.strftime("%Y-%m-%dT%H:%M:%SZ") if volta is not None else None,
            }
    return [fora[m] for m in sorted(fora)]


def primeira_volta_web(motores_fora: Iterable[dict[str, Any]], *, sem_paging: frozenset[str] | None = None) -> str | None:
    """Hora em que o primeiro motor web geral suspenso volta a ser consultado."""
    voltas = [
        m["volta_em"]
        for m in motores_fora
        if m.get("volta_em") and not eh_motor_auxiliar_geral(m["motor"], sem_paging=sem_paging)
    ]
    return min(voltas, default=None)


def _canoniza(url: str) -> str:
    """Chave de dedup: esquema+host+path sem fragmento nem barra final redundante."""
    p = urlsplit(url)
    host = (p.hostname or "").lower()
    porta = f":{p.port}" if p.port and p.port not in (80, 443) else ""
    caminho = p.path.rstrip("/") or "/"
    return urlunsplit((p.scheme.lower(), host + porta, caminho, p.query, ""))


def _fetch_httpx(base_url: str, params: dict) -> dict:
    import httpx

    try:
        r = httpx.get(base_url + "/search", params=params, timeout=20.0)
        r.raise_for_status()
        return r.json()
    except Exception as exc:
        raise FalhaFonte(f"searxng-fora:{type(exc).__name__}") from exc


def _aceita_resultado(
    r: dict[str, Any],
    *,
    incluir: list[str],
    excluir: list[str],
    desde: int | None,
) -> tuple[str, str, Any] | None:
    url = r.get("url") or ""
    if not url:
        return None
    dominio = (urlsplit(url).hostname or "").lower()
    if incluir and not any(_casa_dominio(dominio, d) for d in incluir):
        return None
    if excluir and any(_casa_dominio(dominio, d) for d in excluir):
        return None
    data = r.get("publishedDate") or r.get("pubdate")
    if desde and data:
        ano = str(data)[:4]
        if ano.isdigit() and int(ano) < desde:
            return None
    return url, dominio, data


def _processar_resultados(
    brutos: list[dict[str, Any]],
    *,
    k: int,
    pag: int,
    incluir: list[str],
    excluir: list[str],
    desde: int | None,
    memoria: RegistroTrabalho | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    vistos_pagina: dict[str, dict[str, int]] = {}
    resultados: list[dict[str, Any]] = []
    urls_canonicas: list[dict[str, Any]] = []
    novos = 0
    repetidos = 0
    for r in brutos:
        if novos >= k:
            break
        aceito = _aceita_resultado(r, incluir=incluir, excluir=excluir, desde=desde)
        if aceito is None:
            continue
        url, dominio, data = aceito
        chave = _canoniza(url)
        pos = len(resultados) + 1
        anterior = memoria.anotar_url(chave, pagina=pag, n=pos) if memoria is not None else vistos_pagina.get(chave)
        if anterior is None and memoria is None:
            vistos_pagina[chave] = {"pagina": pag, "n": pos}
        item: dict[str, Any] = {
            "n": pos,
            "titulo": (r.get("title") or "").strip(),
            "url": url,
            "trecho": (r.get("content") or "").strip(),
            "engines": r.get("engines") or ([r["engine"]] if r.get("engine") else []),
            "data": data,
            "dominio": dominio,
        }
        if anterior is not None:
            item["repete"] = anterior
            repetidos += 1
        else:
            novos += 1
            urls_canonicas.append({"url": chave, "pagina": pag, "n": pos})
        resultados.append(item)
    return resultados, urls_canonicas, repetidos


def consultar(
    consulta: str,
    *,
    k: int = 8,
    categoria: str = "geral",
    desde: int | None = None,
    idioma: str = "auto",
    pagina: int = 1,
    incluir_dominios: Sequence[str] | None = None,
    excluir_dominios: Sequence[str] | None = None,
    memoria: RegistroTrabalho | None = None,
    fetch: Fetch | None = None,
    fetch_config: Fetch | None = None,
) -> dict[str, Any]:
    """Metabusca paginada com recorte de domínio, cobertura web e marcação de repetição."""
    if categoria not in CATEGORIAS:
        raise FalhaFonte(f"categoria-desconhecida:{categoria}")
    pag, incluir, excluir = _validar_pagina_e_dominios(pagina, incluir_dominios, excluir_dominios)
    params: dict[str, Any] = {
        "q": _montar_query(consulta, incluir, excluir),
        "format": "json",
        "categories": CAT_SEARX[categoria],
        "language": "auto" if idioma == "auto" else idioma,
        "pageno": pag,
    }
    if desde:
        params["time_range"] = "year"
    dados = (fetch or _fetch_httpx)(BASE, params)

    engines_ok, engines_falha = _extrair_engines(dados)
    vivos, sem_paging = _vivos(dados, engines_ok, engines_falha, CAT_SEARX[categoria], fetch_config)
    cobertura = classificar_cobertura_web(vivos, categoria=categoria, sem_paging=sem_paging)
    vivos_lista = sorted(vivos) if vivos is not None else None
    motores_fora = _motores_fora(dados, engines_ok)
    volta_web = primeira_volta_web(motores_fora, sem_paging=sem_paging) if categoria == "geral" else None

    if not dados.get("results") and vivos is not None and not vivos:
        raise FalhaFonte(
            "nenhum-engine-respondeu",
            engines_falha=engines_falha,
            motores_fora=motores_fora,
            cobertura_web_volta_em=volta_web,
        )

    resultados, urls_canonicas, repetidos = _processar_resultados(
        dados.get("results", []),
        k=k,
        pag=pag,
        incluir=incluir,
        excluir=excluir,
        desde=desde,
        memoria=memoria,
    )
    if not resultados and categoria == "geral" and cobertura["cobertura_web"] == "insuficiente":
        raise FalhaFonte(
            "cobertura-web-insuficiente",
            engines_vivos=vivos_lista or [],
            engines_web_vivos=[],
            engines_auxiliares_vivos=cobertura["engines_auxiliares_vivos"] or [],
            engines_falha=engines_falha,
            motores_fora=motores_fora,
            cobertura_web="insuficiente",
            cobertura_web_volta_em=volta_web,
            sustenta_ausencia=False,
        )

    return {
        "resultados": resultados,
        "pagina": pag,
        "incluir_dominios": incluir,
        "excluir_dominios": excluir,
        "repetidos": repetidos,
        "urls_canonicas": urls_canonicas,
        "engines_ok": engines_ok,
        "engines_falha": engines_falha,
        "motores_fora": motores_fora,
        "cobertura_web_volta_em": volta_web if cobertura["cobertura_web"] == "insuficiente" else None,
        "engines_vivos": vivos_lista,
        "engines_web_vivos": cobertura["engines_web_vivos"],
        "engines_auxiliares_vivos": cobertura["engines_auxiliares_vivos"],
        "cobertura_web": cobertura["cobertura_web"],
        "sustenta_ausencia": cobertura["sustenta_ausencia"],
    }
