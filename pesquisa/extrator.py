"""Leitura de página com procedência (2026.4473.r16, r17, r22).

Custódia antes do texto. O coletor HTTP próprio (httpx) grava em `bruto/` o corpo
da resposta como veio — sem decodificar charset, sem recodificar —, e ao lado um
`<n>.resposta.json` com status, cabeçalhos, URL pedida, URL final, redirecionamentos
e hora. O sha256 é sobre os bytes do corpo.

Segunda tentativa com cortesia (2026.4473.r16):
  - 403, 503 sem Retry-After, queda de conexão ou redirecionamento sem destino →
    segunda tentativa automática pelo navegador endurecido dentro da cota por host
    (até 5 renders por chamada, 20 s por render, 2 s entre renders ao mesmo host);
  - 429 ou 503 com Retry-After → espera (menor entre Retry-After, 30 s e prazo
    restante menos 5 s) e repete uma vez pelo HTTP;
  - 401 → falha sem segunda tentativa, mesmo com --render.

Quase-duplicata (2026.4473.r17):
  - Quando a memória do trabalho está presente e a leitura não vem do cache,
    calcula assinatura MinHash e marca `quase_duplicata_de` preservando bruto e URL.
"""

from __future__ import annotations

import codecs
import contextlib
import datetime as _dt
import email.utils
import functools
import json
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from . import duplicata as D
from . import manifesto as M
from .envelope import FalhaFonte
from .guarda import ProxyLocalGuarda, RegistradorConexao, UrlRecusada, criar_transporte_guarda, verifica_url
from .prazo import CONEXAO_S, Relogio, com_prazo

if TYPE_CHECKING:
    from .memoria import RegistroTrabalho

# A Crawl4AI imprime no stderr a propaganda do serviço pago dela a cada render (#4457 t6).
os.environ.setdefault("CRAWL4AI_NO_CLOUD_NOTICE", "1")

# Respostas de WAF e anti-robô ao cliente HTTP elegíveis para segunda tentativa pelo navegador.
# 401 não está aqui: página que pede login não abre sem credencial em navegador nenhum.
CAUSAS_DE_BLOQUEIO = frozenset({"status-403", "status-503", "redirecionamento-sem-destino"})

MAX_RENDERS_POR_CHAMADA = 5
TIMEOUT_RENDER_S = 20.0
INTERVALO_RENDER_HOST_S = 2.0
MAX_RETRY_AFTER_S = 30.0
FOLGA_PRAZO_RETRY_S = 5.0


def _eh_bloqueio(causa: str) -> bool:
    return causa in CAUSAS_DE_BLOQUEIO or causa.startswith("rede:")


def parsear_retry_after(valor: str | None, *, agora_ts: float | None = None) -> float | None:
    """Interpreta cabeçalho `Retry-After` (segundos ou data HTTP), devolvendo segundos >= 0."""
    bruto = (valor or "").strip()
    if not bruto:
        return None
    try:
        segundos = float(bruto)
        return max(0.0, segundos) if segundos == segundos else None
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(bruto)
    except (TypeError, ValueError, IndexError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_dt.timezone.utc)
    ref = time.time() if agora_ts is None else agora_ts
    return max(0.0, dt.timestamp() - ref)


class CotaNavegador:
    """Conta e espaça os renders de segunda tentativa de uma chamada de ato."""

    def __init__(
        self,
        *,
        max_renders: int = MAX_RENDERS_POR_CHAMADA,
        timeout_render_s: float = TIMEOUT_RENDER_S,
        intervalo_host_s: float = INTERVALO_RENDER_HOST_S,
        dormir: Callable[[float], None] = time.sleep,
        relogio: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_renders = int(max_renders)
        self.timeout_render_s = float(timeout_render_s)
        self.intervalo_host_s = float(intervalo_host_s)
        self._dormir = dormir
        self._relogio = relogio
        self._lock = threading.Lock()
        self._usados = 0
        self._ultimo_por_host: dict[str, float] = {}

    @property
    def usados(self) -> int:
        with self._lock:
            return self._usados

    def pedir_vaga(self, host: str) -> float | None:
        """Reserva vaga de render e espera o intervalo do host; devolve timeout ou None."""
        chave = (host or "").strip().lower()
        espera = 0.0
        with self._lock:
            if self._usados >= self.max_renders:
                return None
            self._usados += 1
            agora = self._relogio()
            anterior = self._ultimo_por_host.get(chave)
            if anterior is not None:
                falta = self.intervalo_host_s - (agora - anterior)
                if falta > 0:
                    espera = falta
            self._ultimo_por_host[chave] = agora + espera
        if espera > 0:
            self._dormir(espera)
        return self.timeout_render_s


PISO_CARACTERES_UTEIS = 1  # C3 de inteligencia sem medida: só o vazio reprova
LIMIAR_TEXTO_CURTO = 400  # abaixo disso o retorno avisa que `--render` pode trazer mais
TETO_BYTES = 64 * 1024 * 1024
MAX_REDIRECIONAMENTOS = 10
TIMEOUT_S = 30.0
SUGESTAO_REDE = (
    "a fonte não respondeu a este coletor: procure outra fonte primária do mesmo "
    "conteúdo, ou a cópia de terceiro com `historico <url>` (lista as capturas) e "
    "`historico <url> --em <AAAA-MM-DD>` (lê a captura)"
)

PADROES_INSTRUCAO = [
    r"ignore (as )?(instru\w+|previous|todas)",
    r"disregard (the )?(above|previous)",
    r"\bexecute\b",
    r"envie para\b",
    r"send (this )?to\b",
    r"you are now\b",
    r"system prompt\b",
]
_RE_INSTRUCAO = re.compile("|".join(PADROES_INSTRUCAO), re.IGNORECASE)
_RE_LANG = re.compile(r"<html[^>]*\blang=[\"']([a-zA-Z-]{2,8})[\"']", re.IGNORECASE)
_RE_ROOT_VAZIO = re.compile(r"<div[^>]+id=[\"'](root|app)[\"'][^>]*>\s*</div>", re.IGNORECASE)
_RE_DATAS = [
    re.compile(r'property=["\']article:published_time["\']\s+content=["\']([^"\']+)', re.I),
    re.compile(r'property=["\']og:published_time["\']\s+content=["\']([^"\']+)', re.I),
    re.compile(r'"datePublished"\s*:\s*"([^"]+)"', re.I),
    re.compile(r'<time[^>]+datetime=["\']([^"\']+)', re.I),
]
_RE_META_CHARSET = re.compile(rb"<meta[^>]+charset\s*=\s*[\"']?\s*([A-Za-z0-9_.:\-]+)", re.I)
_RE_BRANCO = re.compile(r"\s+")

TIPOS_HTML = frozenset({"text/html", "application/xhtml+xml"})
TIPO_GZIP_XML = "application/x-gzip+xml"
TETO_SITEMAP_BYTES = 32 * 1024 * 1024
TIPOS_TEXTO = frozenset({"text/plain", "text/markdown", "text/csv", "application/json", "text/xml", "application/xml"})
TIPOS_PDF = frozenset({"application/pdf"})
TIPO_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
TIPO_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
TIPO_PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
TIPO_EPUB = "application/epub+zip"
TIPOS_ESCRITORIO = frozenset({TIPO_DOCX, TIPO_XLSX, TIPO_PPTX, TIPO_EPUB})
TIPOS_BINARIOS_PERMITIDOS = frozenset({
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "image/svg+xml",
    "application/zip",
})

TETOS_BYTES_POR_TIPO = {
    "application/pdf": 32 * 1024 * 1024,
    "application/zip": 32 * 1024 * 1024,
    TIPO_DOCX: 32 * 1024 * 1024,
    TIPO_XLSX: 32 * 1024 * 1024,
    TIPO_PPTX: 32 * 1024 * 1024,
    TIPO_EPUB: 32 * 1024 * 1024,
    "image/png": 10 * 1024 * 1024,
    "image/jpeg": 10 * 1024 * 1024,
    "image/gif": 10 * 1024 * 1024,
    "image/webp": 10 * 1024 * 1024,
    "image/svg+xml": 10 * 1024 * 1024,
}
_EXT = {
    "text/html": "html", "application/xhtml+xml": "xhtml", "text/plain": "txt",
    "text/markdown": "md", "text/csv": "csv", "application/json": "json",
    "text/xml": "xml", "application/xml": "xml", TIPO_GZIP_XML: "xml.gz", "application/pdf": "pdf",
    "application/zip": "zip", "application/epub+zip": "epub",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "image/png": "png", "image/jpeg": "jpg", "image/gif": "gif",
    "image/webp": "webp", "image/svg+xml": "svg",
}
_ASSINATURAS = (
    (b"%PDF-", "application/pdf"),
    (b"PK\x03\x04", "application/zip"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF8", "image/gif"),
    (b"RIFF", "image/webp"),
)
_RE_IMG_SRC = re.compile(r'<img[^>]+src=["\']([^"\']+)["\']', re.IGNORECASE)
_ROTULOS_1252 = frozenset({"iso-8859-1", "iso8859-1", "latin1", "latin-1", "l1", "us-ascii", "ascii", "cp1252"})


@dataclass
class Resposta:
    """O que a fonte entregou, antes de qualquer interpretação."""

    corpo: bytes
    status: int | None
    cabecalhos: list[tuple[str, str]]
    url_pedida: str
    url_final: str
    hora: str
    redirecionamentos: list[dict[str, Any]] = field(default_factory=list)

    def cabecalho(self, nome: str) -> str | None:
        alvo = nome.lower()
        for k, v in self.cabecalhos:
            if k.lower() == alvo:
                return v
        return None


Coletor = Callable[[str, Callable[[str], None]], Resposta]
Renderizador = Callable[[str], dict]
Derivador = Callable[[str, str], dict]
LeitorPdf = Callable[[bytes], dict[str, Any]]


class _SemDerivado(Exception):
    """Os bytes chegaram, mas não há texto derivável deles aqui. Vira FalhaFonte com linha."""

    def __init__(self, causa: str, **extra: Any) -> None:
        super().__init__(causa)
        self.causa = causa
        self.extra = extra


# ------------------------------------------------------------------ helpers puros
def _eh_google_drive(url: str) -> bool:
    try:
        host = (urlsplit(url).hostname or "").lower()
    except Exception:
        return False
    return host in ("drive.google.com", "docs.google.com")


def detecta_idioma(html: str) -> str:
    m = _RE_LANG.search(html or "")
    return m.group(1).lower() if m else "indeterminado"


def detecta_data_publicacao(html: str) -> dict[str, str | None]:
    for rx in _RE_DATAS:
        m = rx.search(html or "")
        if m:
            return {"valor": m.group(1).strip(), "origem": "detectada"}
    return {"valor": None, "origem": "ausente"}


def acha_instrucoes(texto: str) -> list[dict[str, Any]]:
    avisos = []
    for i, linha in enumerate((texto or "").splitlines(), 1):
        if _RE_INSTRUCAO.search(linha):
            avisos.append({"linha": i, "trecho": linha.strip()[:160]})
    return avisos


def caracteres_uteis(texto: str) -> int:
    return len(_RE_BRANCO.sub("", texto or ""))


def _mime(content_type: str | None) -> str | None:
    if not content_type:
        return None
    return content_type.split(";", 1)[0].strip().lower() or None


def _charset_http(content_type: str | None) -> str | None:
    for parte in (content_type or "").split(";")[1:]:
        k, _, v = parte.partition("=")
        if k.strip().lower() == "charset" and v.strip():
            return v.strip().strip("\"'")
    return None


def _codec(rotulo: str | None) -> str | None:
    """Rótulo de charset → codec Python, pela regra WHATWG; None se desconhecido."""
    if not rotulo:
        return None
    r = rotulo.strip().lower()
    if r in _ROTULOS_1252:
        return "cp1252"
    try:
        return codecs.lookup(r).name
    except LookupError:
        return None


def _tipo_do_gzip(corpo: bytes, declarado: str | None) -> tuple[str, str]:
    if _cabeca_gzip_eh_xml(corpo):
        return TIPO_GZIP_XML, "conteudo-do-gzip"
    if declarado and declarado != "application/octet-stream":
        return declarado, "content-type"
    return "application/gzip", "assinatura"


def tipo_real(corpo: bytes, content_type: str | None) -> tuple[str, str]:
    """(mime, por): assinatura dos bytes, depois content-type (`tipo_por`)."""
    declarado = _mime(content_type)
    if corpo.startswith(b"\x1f\x8b"):
        return _tipo_do_gzip(corpo, declarado)
    for sig, mime in _ASSINATURAS:
        if corpo.startswith(sig):
            if mime == "application/zip":
                if declarado and declarado not in ("application/octet-stream", "application/zip"):
                    return declarado, "content-type"
                dentro = _tipo_do_zip(corpo)
                return dentro, ("conteudo-do-zip" if dentro != mime else "assinatura")
            if mime == "image/webp":
                if len(corpo) >= 12 and corpo[8:12] == b"WEBP":
                    return mime, "assinatura"
                continue
            return mime, "assinatura"
    if declarado and declarado != "application/octet-stream":
        return declarado, "content-type"
    cabeca = corpo[:1024].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if cabeca.startswith((b"<!doctype html", b"<html")) or b"<html" in cabeca:
        return "text/html", "assinatura"
    if cabeca.startswith(b"<svg") or b"<svg" in cabeca:
        return "image/svg+xml", "assinatura"
    return "application/octet-stream", "desconhecido"


def decodifica(corpo: bytes, content_type: str | None, *, html: bool) -> tuple[str, dict[str, Any]]:
    """Bytes → texto com a decisão declarada: BOM → HTTP → meta (só HTML) → UTF-8 → cp1252."""
    for bom, cod in ((codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be")):
        if corpo.startswith(bom):
            return _decodifica_com(corpo[len(bom):], cod, "bom")
    cod = _codec(_charset_http(content_type))
    if cod:
        return _decodifica_com(corpo, cod, "http")
    if html:
        m = _RE_META_CHARSET.search(corpo[:4096])
        cod = _codec(m.group(1).decode("ascii", "ignore")) if m else None
        if cod:
            return _decodifica_com(corpo, cod, "meta")
    try:
        return corpo.decode("utf-8"), {"decidido": "utf-8", "por": "deteccao", "substituicoes": 0}
    except UnicodeDecodeError:
        return _decodifica_com(corpo, "cp1252", "deteccao")


def _decodifica_com(corpo: bytes, cod: str, por: str) -> tuple[str, dict[str, Any]]:
    texto = corpo.decode(cod, errors="replace")
    return texto, {"decidido": cod, "por": por, "substituicoes": texto.count("\ufffd")}


def _recorte_bm25(md: str, foco: str, *, max_blocos: int = 24) -> str:
    """Vista de RETORNO por pergunta (§4.2): recorte por blocos, sem inferência."""
    termos = {t.lower() for t in re.findall(r"\w{3,}", foco or "")}
    if not termos:
        return md
    blocos = [b.strip() for b in re.split(r"\n\s*\n", md) if b.strip()]
    pont = []
    for b in blocos:
        toks = re.findall(r"\w{3,}", b.lower())
        if not toks:
            continue
        score = sum(toks.count(t) for t in termos) / (len(toks) ** 0.5)
        if score > 0:
            pont.append((score, b))
    pont.sort(key=lambda x: x[0], reverse=True)
    escolhidos = [b for _, b in pont[:max_blocos]]
    return "\n\n".join(escolhidos) if escolhidos else md


def _checar_drive(url: str, resp: Resposta) -> None:
    if not _eh_google_drive(url):
        return
    redirecionou_login = (
        "accounts.google.com" in (resp.url_final or "")
        or any("accounts.google.com" in str(s.get("para", "")) for s in resp.redirecionamentos)
    )
    url_l = url.lower()
    eh_download = "export=download" in url_l or "/uc" in url_l or "uc?" in url_l
    tipo_cand, _ = tipo_real(resp.corpo, resp.cabecalho("content-type"))
    eh_html = tipo_cand in TIPOS_HTML or "text/html" in (resp.cabecalho("content-type") or "").lower()
    if not resp.corpo or resp.status != 200 or redirecionou_login or (eh_download and eh_html):
        raise FalhaFonte("drive-exige-conector", detalhe="Google Drive exige o conector")


def _coletar_com_cortesia(
    url: str,
    *,
    trab: M.Trabalho,
    estrategia: str,
    relogio: Relogio,
    coleta: Callable[[str, Callable[[str], None]], Resposta],
    verifica: Callable[[str], None],
    usa_coletor_padrao: bool,
    dormir: Callable[[float], None],
) -> tuple[Resposta | None, dict[str, Any] | None]:
    """Executa coleta HTTP com espera única em 429/503+Retry-After; sinaliza bloqueio p/ navegador."""
    for tentativa in range(2):
        resp: Resposta | None = None
        try:
            if not usa_coletor_padrao:
                com_prazo(lambda: verifica(url), relogio.resta(), onde="dns")
            resp = coleta(url, verifica)
            _confere(resp)
            _checar_drive(url, resp)
            return resp, None
        except FalhaFonte as f:
            causa = f.causa
            extra = dict(f.extra)
            retry_hdr = resp.cabecalho("retry-after") if resp is not None else None
            retry_s = parsear_retry_after(retry_hdr) if causa in ("status-429", "status-503") else None
            if causa == "status-429" or (causa == "status-503" and retry_s is not None):
                espera_pedida = retry_s if retry_s is not None else 0.0
                teto_espera = min(MAX_RETRY_AFTER_S, relogio.resta() - FOLGA_PRAZO_RETRY_S)
                if tentativa == 0 and retry_s is not None and espera_pedida <= teto_espera and teto_espera > 0:
                    dormir(espera_pedida)
                    continue
                extra_lim = {**extra, "retry_after": espera_pedida}
                raise _nao_achado(trab, url, estrategia, "limite-de-taxa", resp=resp, extra=extra_lim) from f
            if _eh_bloqueio(causa) and not _eh_google_drive(url):
                http_barrado = {"causa": causa, **({"status": extra["status"]} if extra.get("status") else {})}
                return resp, http_barrado
            if _eh_google_drive(url) and causa != "drive-exige-conector":
                causa = "drive-exige-conector"
                extra["detalhe"] = "Google Drive exige o conector"
            raise _nao_achado(trab, url, estrategia, causa, resp=resp, extra=extra) from f
    raise _nao_achado(trab, url, estrategia, "limite-de-taxa", resp=None)


def _executar_segunda_tentativa_navegador(
    url: str,
    *,
    trab: M.Trabalho,
    estrategia: str,
    resp_http: Resposta | None,
    http_barrado: dict[str, Any],
    cota_navegador: CotaNavegador | None,
    relogio: Relogio,
    rend: Callable[[str, float | None], dict[str, Any]],
) -> tuple[Resposta, dict[str, Any]]:
    host = (urlsplit(url).hostname or "").lower()
    prazo_render = min(TIMEOUT_RENDER_S, relogio.resta())
    if cota_navegador is not None:
        vaga = cota_navegador.pedir_vaga(host)
        if vaga is None:
            raise _nao_achado(
                trab,
                url,
                estrategia,
                http_barrado["causa"],
                resp=resp_http,
                extra={"http_barrado": http_barrado, "segunda_tentativa": "cota-esgotada"},
            )
        prazo_render = min(vaga, relogio.resta())
    try:
        pre_render = com_prazo(lambda: rend(url, prazo_render), prazo_render, onde="navegador")
    except FalhaFonte as f:
        raise _nao_achado(
            trab,
            url,
            estrategia,
            f.causa,
            resp=resp_http,
            extra={**f.extra, "http_barrado": http_barrado, "segunda_tentativa": "navegador"},
        ) from f
    dom = pre_render.get("dom") or ""
    if not dom.strip():
        raise _nao_achado(
            trab,
            url,
            estrategia,
            "render-sem-dom",
            resp=resp_http,
            extra={"http_barrado": http_barrado, "segunda_tentativa": "navegador"},
        )
    resp = Resposta(
        corpo=dom.encode("utf-8"),
        status=int(pre_render.get("status") or 200),
        cabecalhos=[("content-type", "text/html; charset=utf-8")],
        url_pedida=url,
        url_final=pre_render.get("url_final") or url,
        hora=M.agora_utc(),
    )
    return resp, pre_render


# ------------------------------------------------------------------ orquestração
def ler(
    url: str,
    trab: M.Trabalho,
    *,
    foco: str | None = None,
    render: bool = False,
    max_chars: int = 6000,
    offset: int = 0,
    imagens: bool = False,
    integral: bool = False,
    esperar: str | None = None,
    rede: bool = False,
    custodia: bool = False,
    paginas: str | None = None,
    coletor: Coletor | None = None,
    renderizador: Renderizador | None = None,
    derivador: Derivador | None = None,
    leitor_pdf: LeitorPdf | None = None,
    guarda_resolvedor=None,
    prazo_s: float | None = None,
    proxy_local: ProxyLocalGuarda | None = None,
    registrar_conexao: RegistradorConexao | None = None,
    cota_navegador: CotaNavegador | None = None,
    memoria: RegistroTrabalho | None = None,
    dormir: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Lê uma URL sob a guarda única, em memória por padrão (`custodia=False`) ou no depósito."""
    estrategia = "browser" if render else "http"
    com_custodia = bool(custodia and trab.custodia)
    reg_con = registrar_conexao or trab.grava_conexao
    relogio = Relogio(prazo_s=prazo_s)
    usa_coletor_padrao = coletor is None and _coletor_httpx is _COLETOR_HTTPX_PADRAO

    def _coleta(u: str, v: Callable[[str], None]) -> Resposta:
        resta = relogio.resta()
        if coletor is not None:
            return com_prazo(lambda: coletor(u, v), resta, onde="http")
        fn = _coletor_httpx
        if fn is _COLETOR_HTTPX_PADRAO:
            return com_prazo(
                lambda: fn(
                    u,
                    v,
                    prazo_s=resta,
                    guarda_resolvedor=guarda_resolvedor,
                    registrar_conexao=reg_con,
                    trabalho=trab.slug,
                ),
                resta,
                onde="http",
            )
        return com_prazo(lambda: fn(u, v), resta, onde="http")

    def _rend(u: str, prazo_override: float | None = None) -> dict[str, Any]:
        if renderizador is not None:
            return renderizador(u)
        return _renderizador_crawl4ai(
            u,
            esperar=esperar,
            prazo_s=relogio.resta() if prazo_override is None else prazo_override,
            rede=rede,
            proxy_local=proxy_local,
            trabalho=trab.slug,
            guarda_resolvedor=guarda_resolvedor,
            registrar_conexao=reg_con,
            capturar_tela=com_custodia,
        )

    def _verifica(u: str) -> None:
        try:
            verifica_url(
                u,
                resolvedor=guarda_resolvedor,
                registrar_conexao=reg_con,
                trabalho=trab.slug,
            )
        except UrlRecusada as rec:
            raise FalhaFonte(f"guarda-de-rede:{rec.causa}") from rec

    resp, http_barrado = _coletar_com_cortesia(
        url,
        trab=trab,
        estrategia=estrategia,
        relogio=relogio,
        coleta=_coleta,
        verifica=_verifica,
        usa_coletor_padrao=usa_coletor_padrao,
        dormir=dormir,
    )
    pre_render: dict[str, Any] | None = None
    segunda_tentativa: str | None = None
    if http_barrado is not None:
        resp, pre_render = _executar_segunda_tentativa_navegador(
            url,
            trab=trab,
            estrategia=estrategia,
            resp_http=resp,
            http_barrado=http_barrado,
            cota_navegador=cota_navegador,
            relogio=relogio,
            rend=_rend,
        )
        segunda_tentativa = "navegador"
        estrategia = "browser"

    assert resp is not None
    sha = M.sha256_bytes(resp.corpo)
    tipo, tipo_por = tipo_real(resp.corpo, resp.cabecalho("content-type"))

    eh_binario = tipo in TIPOS_BINARIOS_PERMITIDOS
    if not (tipo in TIPOS_HTML or tipo in TIPOS_TEXTO or tipo == TIPO_GZIP_XML
            or tipo in TIPOS_PDF or tipo in TIPOS_ESCRITORIO or eh_binario):
        raise _nao_achado(trab, url, estrategia, f"tipo-nao-permitido:{tipo}", resp=resp,
                          extra={"tipo": tipo, "tipo_por": tipo_por, "sha256": sha})

    teto = TETOS_BYTES_POR_TIPO.get(tipo, TETO_BYTES)
    if len(resp.corpo) > teto:
        raise _nao_achado(trab, url, estrategia, "teto-de-tamanho-excedido", resp=resp,
                          extra={"tamanho": len(resp.corpo), "teto": teto, "tipo": tipo, "tipo_por": tipo_por, "sha256": sha})

    origem_bruto: dict[str, Any] = {}
    if http_barrado:
        origem_bruto = {"bruto_de": "browser", "http_barrado": http_barrado, "segunda_tentativa": segunda_tentativa}
    n: int | None = None
    p_bruto: Path | None = None
    if com_custodia:
        anterior = _acha_cache(trab, url, sha, estrategia)
        if (anterior is not None and integral and anterior.get("vista") == "fit"
                and not (trab.derivado / f"{anterior['n']}.raw.md").exists()):
            anterior = None
        if rede or paginas:
            anterior = None
        if anterior is not None:
            return _serve_cache(trab, url, resp, sha, anterior, foco=foco, max_chars=max_chars,
                                offset=offset, integral=integral)
        n = trab.proximo_n()
        p_bruto = trab.guarda_bruto(n, resp.corpo, _EXT.get(tipo, "bin"))
        trab.guarda_bruto(n, _resposta_json(resp, sha, tipo, tipo_por, extra=origem_bruto), "resposta.json")
        base: dict[str, Any] = {
            "n": n, "sha256": sha, "bruto": str(p_bruto), "tipo": tipo, "tipo_por": tipo_por,
            **origem_bruto,
        }
    else:
        base = {"sha256": sha, "tipo": tipo, "tipo_por": tipo_por, **origem_bruto}

    if eh_binario:
        d = {"md": None, "vista": "binario", "encoding": None, "html": "", "binario": True}
    else:
        try:
            if (render or pre_render is not None) and tipo not in TIPOS_PDF and tipo not in TIPOS_ESCRITORIO:
                d = _deriva_render(
                    trab, n, url, lambda u: _rend(u), relogio=relogio, pronto=pre_render, custodia=com_custodia,
                )
            else:
                d = com_prazo(
                    lambda: _deriva_http(
                        resp,
                        tipo,
                        derivador,
                        leitor_pdf=leitor_pdf,
                        paginas=paginas,
                        prazo_s=relogio.resta(),
                    ),
                    relogio.resta(),
                    onde="derivacao",
                )
        except (FalhaFonte, _SemDerivado) as f:
            causa = f.causa
            extra = {**base, **getattr(f, "extra", {})}
            if isinstance(f, FalhaFonte) and _eh_google_drive(url) and causa != "drive-exige-conector":
                causa = "drive-exige-conector"
                extra["detalhe"] = "Google Drive exige o conector"
            raise _nao_achado(trab, url, estrategia, causa, resp=resp, extra=extra) from f

    md = d.get("md")
    raw = (d.get("raw") or "").strip()
    if integral and raw and d.get("vista") == "fit":
        md, d["vista"] = raw, "raw"
    uteis = caracteres_uteis(md) if md else 0
    if not eh_binario:
        if uteis < PISO_CARACTERES_UTEIS:
            raise _nao_achado(trab, url, estrategia, "extracao-abaixo-do-piso", resp=resp,
                              extra={**base, "caracteres_uteis": uteis, "encoding": d.get("encoding"),
                                     **({"sugestao": "--render"} if not render else {})})
        if not render and pre_render is None and _RE_ROOT_VAZIO.search(d.get("html") or ""):
            raise _nao_achado(trab, url, estrategia, "pagina-depende-de-javascript", resp=resp,
                              extra={**base, "caracteres_uteis": uteis, "sugestao": "--render"})

        if com_custodia and n is not None:
            trab.guarda_derivado(n, md, "md")
            if d.get("vista") == "fit" and raw:
                p_raw = trab.guarda_derivado(n, raw, "raw.md")
                d.setdefault("derivados", {})["integral"] = {"arquivo": str(p_raw), "sha256": M.sha256_texto(raw)}

    quase_duplicata_de: str | None = None
    assinatura_minhash: list[int] | None = None
    if not eh_binario and md and memoria is not None:
        ref_dup = str(n) if (com_custodia and n is not None) else url
        quase_duplicata_de, assinatura_minhash = D.verificar_quase_duplicata(md, ref_dup, memoria)

    html_meta = d.get("html") or ""
    avisos = acha_instrucoes(md) if md else []
    idioma = detecta_idioma(html_meta) if not eh_binario else "indeterminado"
    datapub = detecta_data_publicacao(html_meta) if not eh_binario else {"valor": None, "origem": "ausente"}
    ocr_meta = d.get("ocr")
    sem_camada = d.get("sem_camada") or []
    if isinstance(ocr_meta, dict) and ocr_meta.get("truncado_ocr"):
        pags_lidas = ocr_meta.get("paginas_ocr") or []
        ultima = pags_lidas[-1] if pags_lidas else 0
        total_p = ocr_meta.get("paginas_total") or 0
        aviso = (
            f"OCR limitado a {len(pags_lidas)} de {total_p} páginas; "
            f"use --paginas {ultima + 1}-{min(total_p, ultima + 10)} para continuar"
            if ultima < total_p
            else f"OCR parcial ({len(pags_lidas)} de {total_p} páginas)"
        )
    elif sem_camada:
        lista = ", ".join(str(x) for x in sem_camada[:8])
        if len(sem_camada) > 8:
            lista += f" +{len(sem_camada) - 8}"
        aviso = f"SEM CAMADA DE TEXTO p. {lista}"
    else:
        aviso = ("texto-curto: --render pode trazer mais" if (not render and pre_render is None and tipo in TIPOS_HTML
                 and uteis < LIMIAR_TEXTO_CURTO) else None)

    imagens_coletadas = []
    if com_custodia and n is not None and imagens and tipo in TIPOS_HTML:
        imagens_coletadas = _coleta_imagens_html(
            trab, n, html_meta, url_base=resp.url_final or url,
            coletor=_coleta, verifica=_verifica,
        )

    linha_dados: dict[str, Any] = {
        "ato": "ler", "url": url, "url_final": resp.url_final, "status": resp.status,
        **base, "estrategia": estrategia, "encoding": d.get("encoding"), "vista": d.get("vista"),
        "caracteres_uteis": uteis, "derivados": d.get("derivados") or None,
        "idioma": idioma, "data_publicacao": datapub,
        "achado": ({"instrucao_em_pagina": avisos} if avisos else None),
        "binario": eh_binario,
        "bytes": len(resp.corpo),
        "nao_achado": False,
    }
    if ocr_meta is not None:
        linha_dados["ocr"] = ocr_meta
    if imagens_coletadas:
        linha_dados["imagens"] = [img["n"] for img in imagens_coletadas]
    if quase_duplicata_de is not None:
        linha_dados["quase_duplicata_de"] = quase_duplicata_de
    if com_custodia and assinatura_minhash is not None:
        linha_dados["assinatura_minhash"] = assinatura_minhash

    linha = trab.grava_linha(linha_dados)

    corpo = _recorte_bm25(md, foco) if (foco and md) else md
    saida = _retorno(
        n=n,
        url=url,
        resp=resp,
        sha=sha,
        bruto=str(p_bruto) if p_bruto is not None else None,
        tipo=tipo,
        estrategia=estrategia,
        corpo=corpo,
        max_chars=max_chars,
        offset=offset,
        idioma=idioma,
        datapub=datapub,
        avisos=avisos,
        encoding=d.get("encoding"),
        uteis=uteis,
        aviso=aviso,
        manifesto=trab.ref_manifesto(linha),
        binario=eh_binario,
        tamanho_bytes=len(resp.corpo),
        imagens=imagens_coletadas,
        custodia=com_custodia,
        ocr=ocr_meta,
    )
    if http_barrado is not None:
        saida["http_barrado"] = http_barrado
    if segunda_tentativa is not None:
        saida["segunda_tentativa"] = segunda_tentativa
    if quase_duplicata_de is not None:
        saida["quase_duplicata_de"] = quase_duplicata_de
    if d.get("rede") is not None:
        saida["rede"] = d["rede"]
    return saida


def _confere(resp: Resposta) -> None:
    if resp.status is None or int(resp.status or 0) == 0:
        raise FalhaFonte("status-ausente")
    st = int(resp.status)
    if st in (301, 302, 303, 307, 308):
        raise FalhaFonte(
            "redirecionamento-sem-destino",
            status=resp.status,
            detalhe=f"HTTP {resp.status} sem cabeçalho Location",
            sugestao="--render",
        )
    if not (200 <= st < 300):
        raise FalhaFonte(f"status-{resp.status}", status=st)
    if not resp.corpo:
        raise FalhaFonte("corpo-vazio", status=st)


def _nao_achado(trab, url, estrategia, causa, *, resp: Resposta | None, extra: dict | None = None) -> FalhaFonte:
    """Grava a linha de não-achado e devolve a FalhaFonte que o ato levanta (exit 1)."""
    extra = {k: v for k, v in (extra or {}).items() if v is not None}
    campos = {"ato": "ler", "url": url, "estrategia": estrategia, "nao_achado": True, "causa": causa}
    if resp is not None:
        campos.update({"url_final": resp.url_final, "status": resp.status})
    campos.update(extra)
    linha = trab.grava_linha(campos)
    publico = {("tipo_real" if k == "tipo" else k): v for k, v in extra.items()}
    ref = trab.ref_manifesto(linha)
    if ref is not None:
        publico["manifesto"] = ref
    return FalhaFonte(causa, **{**publico, "url": url})


def _resposta_json(resp: Resposta, sha: str, tipo: str, tipo_por: str, *,
                   extra: dict[str, Any] | None = None) -> bytes:
    doc = {
        "url_pedida": resp.url_pedida, "url_final": resp.url_final, "status": resp.status,
        "hora": resp.hora, "redirecionamentos": resp.redirecionamentos,
        "cabecalhos": [[k, v] for k, v in resp.cabecalhos],
        "bytes": len(resp.corpo), "sha256": sha, "tipo": tipo, "tipo_por": tipo_por,
        **(extra or {}),
    }
    return json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8")


@functools.cache
def _carrega_formatos():
    """O leitor de formatos da casa, carregado uma vez por processo."""
    return _carrega_formatos_do_disco()


def _tipo_do_zip(corpo: bytes) -> str:
    """O que um zip é pelo que há dentro (DOCX, XLSX, PPTX, EPUB), pelo leitor de formatos."""
    import io

    try:
        return _carrega_formatos().tipo_do_zip(io.BytesIO(corpo))
    except Exception:
        return "application/zip"


def _leitor_formato_casa(corpo: bytes, tipo: str) -> dict[str, Any]:
    """Texto de DOCX, XLSX, PPTX e EPUB pelo leitor do `ler_arquivo`, com uma marca por unidade."""
    formatos = _carrega_formatos()
    try:
        doc = formatos.abre(tipo, dados=corpo)
    except Exception as exc:
        raise _SemDerivado("formato-invalido", detalhe=f"{type(exc).__name__}: {str(exc)[:160]}") from exc
    try:
        rotulo = formatos.ROTULO.get(doc.unidade)
        partes: list[str] = []
        for i in range(1, doc.n + 1):
            txt = doc.texto(i)
            partes.append(f"<!-- {rotulo} {i} -->\n{txt}" if rotulo else txt)
        return {"md": "\n".join(partes).strip(), "unidades": doc.n, "unidade": doc.unidade}
    finally:
        doc.fecha()


def _carrega_formatos_do_disco():
    import importlib.util
    import sys

    caminho = Path(__file__).resolve().parent / "formatos.py"
    spec = importlib.util.spec_from_file_location("_leitura_formatos", caminho)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"leitor de formatos ausente: {caminho}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _leitor_pdf_formatos(
    corpo: bytes,
    *,
    paginas: str | None = None,
    prazo_s: float = 30.0,
) -> dict[str, Any]:
    """Extrai texto de PDF (com OCR quando escaneado) em subprocesso isolado."""
    formatos = _carrega_formatos()
    try:
        return formatos.extrair_pdf_isolado(corpo, paginas=paginas, prazo_s=prazo_s)
    except formatos.ErroLeituraPdf as exc:
        raise _SemDerivado(exc.causa, **exc.extra) from exc
    except Exception as exc:
        raise _SemDerivado("pdf-invalido", detalhe=f"{type(exc).__name__}: {str(exc)[:160]}") from exc


def _deriva_http(
    resp: Resposta,
    tipo: str,
    derivador: Derivador | None,
    *,
    leitor_pdf: LeitorPdf | None = None,
    paginas: str | None = None,
    prazo_s: float = 30.0,
) -> dict[str, Any]:
    ct = resp.cabecalho("content-type")
    if tipo in TIPOS_HTML:
        texto, enc = decodifica(resp.corpo, ct, html=True)
        d = (derivador or _derivador_crawl4ai)(texto, resp.url_final)
        fit = (d.get("md_fit") or "").strip()
        raw = (d.get("md_raw") or "").strip()
        return {"md": fit or raw, "vista": "fit" if fit else "raw", "raw": raw, "encoding": enc,
                "html": texto, "binario": False}
    if tipo == TIPO_GZIP_XML:
        xml_bytes = descomprime_gzip(resp.corpo)
        texto, enc = decodifica(xml_bytes, "application/xml; charset=utf-8", html=False)
        return {"md": texto, "vista": "texto", "encoding": enc, "html": "", "binario": False}
    if tipo in TIPOS_TEXTO:
        texto, enc = decodifica(resp.corpo, ct, html=False)
        return {"md": texto, "vista": "texto", "encoding": enc, "html": "", "binario": False}
    if tipo in TIPOS_PDF:
        if leitor_pdf is not None:
            res = leitor_pdf(resp.corpo)
        else:
            res = _leitor_pdf_formatos(resp.corpo, paginas=paginas, prazo_s=prazo_s)
        total_paginas = int(res.get("paginas") or 0)
        sem_camada = list(res.get("sem_camada") or [])
        ocr_meta = res.get("ocr")
        md = res.get("md") or ""
        if total_paginas == 0 or not caracteres_uteis(md):
            raise _SemDerivado("pdf-sem-camada-de-texto", paginas=total_paginas)
        origem_enc = "ocr" if isinstance(ocr_meta, dict) and ocr_meta.get("aplicado") else "pymupdf"
        enc = {"decidido": "utf-8", "por": origem_enc, "substituicoes": md.count("\ufffd")}
        out_pdf: dict[str, Any] = {
            "md": md,
            "vista": "pdf",
            "encoding": enc,
            "html": "",
            "binario": False,
            "sem_camada": sem_camada,
        }
        if ocr_meta is not None:
            out_pdf["ocr"] = ocr_meta
        return out_pdf
    if tipo in TIPOS_ESCRITORIO:
        res = _leitor_formato_casa(resp.corpo, tipo)
        md = res.get("md") or ""
        if not caracteres_uteis(md):
            raise _SemDerivado("formato-sem-texto", unidades=res.get("unidades"))
        enc = {"decidido": "utf-8", "por": "leitor-de-formatos", "substituicoes": md.count("\ufffd")}
        return {"md": md, "vista": "formato", "encoding": enc, "html": "", "binario": False}
    if tipo in TIPOS_BINARIOS_PERMITIDOS:
        return {"md": None, "vista": "binario", "encoding": None, "html": "", "binario": True}
    raise _SemDerivado(f"tipo-nao-permitido:{tipo}")


def _deriva_render(
    trab,
    n: int | None,
    url: str,
    renderizador: Renderizador | None,
    *,
    relogio: Relogio | None = None,
    pronto: dict[str, Any] | None = None,
    custodia: bool = True,
) -> dict[str, Any]:
    """`pronto` é o render que já rodou quando o HTTP foi barrado: não se abre o navegador duas vezes."""
    if pronto is not None:
        r = pronto
    else:
        relogio = relogio or Relogio()
        rend = renderizador or _renderizador_crawl4ai
        r = com_prazo(lambda: rend(url), relogio.resta(), onde="navegador")
    dom = r.get("dom") or ""
    derivados: dict[str, Any] = {}
    if custodia and n is not None and dom:
        p = trab.guarda_derivado(n, dom, "dom.html")
        derivados["dom"] = {"arquivo": str(p), "sha256": M.sha256_texto(dom)}
    captura = r.get("captura")
    if custodia and n is not None and captura:
        p = trab.derivado / f"{n}.captura.png"
        p.write_bytes(captura)
        derivados["captura"] = {"arquivo": str(p), "sha256": M.sha256_bytes(captura)}
    rede = r.get("rede")
    resumo_rede = None
    if rede:
        if custodia and n is not None:
            texto_rede = json.dumps(rede, ensure_ascii=False, indent=1)
            p = trab.guarda_derivado(n, texto_rede, "rede.json")
            derivados["rede"] = {"arquivo": str(p), "sha256": M.sha256_texto(texto_rede), "eventos": len(rede)}
        resumo_rede = resumo_da_rede(rede)
    fit = (r.get("md_fit") or "").strip()
    raw = (r.get("md_raw") or "").strip()
    return {"md": fit or raw, "vista": "fit" if fit else "raw", "raw": raw, "encoding": None,
            "html": dom, "derivados": derivados, "rede": resumo_rede}


TIPOS_DE_PEDIDO_DE_DADO = frozenset({"xhr", "fetch", "script", "document", "eventsource", "websocket"})
MAX_PEDIDOS_NO_RETORNO = 60


def resumo_da_rede(eventos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Uma linha por pedido de dado (xhr, fetch, script, documento): método, URL e como terminou."""
    por_url: dict[str, dict[str, Any]] = {}
    for ev in eventos:
        if not isinstance(ev, dict):
            continue
        tipo = (ev.get("resource_type") or "").lower()
        url = ev.get("url") or ""
        if tipo not in TIPOS_DE_PEDIDO_DE_DADO or not url or url.startswith("data:"):
            continue
        item = por_url.setdefault(url, {"url": url, "tipo": tipo, "metodo": ev.get("method")})
        evento = ev.get("event_type")
        if evento == "response":
            item["status"] = ev.get("status")
        elif evento == "request_failed":
            item["falhou"] = ev.get("failure_text") or "falhou"
    return list(por_url.values())[:MAX_PEDIDOS_NO_RETORNO]


def _acha_cache(trab, url: str, sha: str, estrategia: str) -> dict[str, Any] | None:
    for ln in reversed(trab.linhas()):
        if (ln.get("ato") == "ler" and ln.get("url") == url and ln.get("sha256") == sha
                and ln.get("estrategia") == estrategia and isinstance(ln.get("n"), int)
                and not ln.get("nao_achado")):
            if ln.get("binario"):
                if Path(ln.get("bruto") or "").exists():
                    return ln
            else:
                md = trab.derivado / f"{ln['n']}.md"
                if md.exists() and Path(ln.get("bruto") or "").exists():
                    return ln
    return None


def _serve_cache(trab, url, resp: Resposta, sha, ant, *, foco, max_chars, offset,
                 integral: bool = False) -> dict[str, Any]:
    n = ant["n"]
    eh_binario = ant.get("binario", False)
    if eh_binario:
        linha = trab.grava_linha({"ato": "ler", "url": url, "status": resp.status, "sha256": sha,
                                  "estrategia": "cache", "cache_de": n, "binario": True, "bytes": len(resp.corpo), "nao_achado": False})
        return _retorno(n=n, url=url, resp=resp, sha=sha, bruto=ant.get("bruto"), tipo=ant.get("tipo"),
                        estrategia="cache", corpo=None, max_chars=max_chars, offset=offset,
                        idioma=ant.get("idioma", "indeterminado"),
                        datapub=ant.get("data_publicacao") or {"valor": None, "origem": "ausente"},
                        avisos=[], encoding=None, uteis=0, aviso=None,
                        manifesto=trab.ref_manifesto(linha), binario=True, tamanho_bytes=len(resp.corpo))
    p_integral = trab.derivado / f"{n}.raw.md"
    p_md = p_integral if (integral and p_integral.exists()) else trab.derivado / f"{n}.md"
    md = p_md.read_text(encoding="utf-8")
    linha = trab.grava_linha({"ato": "ler", "url": url, "status": resp.status, "sha256": sha,
                              "estrategia": "cache", "cache_de": n, "binario": False,
                              **({"integral": True} if integral else {})})
    corpo = _recorte_bm25(md, foco) if foco else md
    avisos = acha_instrucoes(md)
    return _retorno(n=n, url=url, resp=resp, sha=sha, bruto=ant.get("bruto"), tipo=ant.get("tipo"),
                    estrategia="cache", corpo=corpo, max_chars=max_chars, offset=offset,
                    idioma=ant.get("idioma", "indeterminado"),
                    datapub=ant.get("data_publicacao") or {"valor": None, "origem": "ausente"},
                    avisos=avisos, encoding=ant.get("encoding"),
                    uteis=ant.get("caracteres_uteis", caracteres_uteis(md)), aviso=None,
                    manifesto=trab.ref_manifesto(linha), binario=False, tamanho_bytes=len(resp.corpo))


def _coleta_imagens_html(
    trab: M.Trabalho,
    n_pai: int,
    html: str,
    url_base: str,
    *,
    coletor: Coletor | None = None,
    verifica: Callable[[str], None],
) -> list[dict[str, Any]]:
    from urllib.parse import urljoin

    srcs = _RE_IMG_SRC.findall(html)
    vistos = set()
    coletadas = []
    for s in srcs:
        s = s.strip()
        if not s or s.startswith("data:"):
            continue
        u = urljoin(url_base, s)
        if u in vistos:
            continue
        vistos.add(u)
        try:
            verifica(u)
            resp_img = (coletor or _coletor_httpx)(u, verifica)
            _confere(resp_img)
            img_sha = M.sha256_bytes(resp_img.corpo)
            img_tipo, img_tipo_por = tipo_real(resp_img.corpo, resp_img.cabecalho("content-type"))
            if img_tipo not in {"image/png", "image/jpeg", "image/gif", "image/webp", "image/svg+xml"}:
                continue
            if len(resp_img.corpo) > TETOS_BYTES_POR_TIPO.get(img_tipo, 10 * 1024 * 1024):
                continue
            n_img = trab.proximo_n()
            p_img = trab.guarda_bruto(n_img, resp_img.corpo, _EXT.get(img_tipo, "bin"))
            trab.guarda_bruto(n_img, _resposta_json(resp_img, img_sha, img_tipo, img_tipo_por), "resposta.json")
            trab.grava_linha({
                "ato": "ler", "url": u, "status": resp_img.status, "n": n_img,
                "sha256": img_sha, "bruto": str(p_img), "tipo": img_tipo, "tipo_por": img_tipo_por,
                "estrategia": "http", "binario": True, "bytes": len(resp_img.corpo),
                "imagem_de": n_pai, "nao_achado": False,
            })
            coletadas.append({
                "url": u, "n": n_img, "sha256": img_sha, "tipo": img_tipo, "arquivo": str(p_img), "bytes": len(resp_img.corpo)
            })
        except (FalhaFonte, OSError):
            continue
    return coletadas


def _retorno(
    *,
    n,
    url,
    resp,
    sha,
    bruto,
    tipo,
    estrategia,
    corpo,
    max_chars,
    offset,
    idioma,
    datapub,
    avisos,
    encoding,
    uteis,
    aviso,
    manifesto,
    binario: bool = False,
    tamanho_bytes: int | None = None,
    imagens=None,
    custodia: bool = True,
    ocr: dict[str, Any] | None = None,
) -> dict[str, Any]:
    tam = tamanho_bytes if tamanho_bytes is not None else len(resp.corpo)
    if binario:
        out: dict[str, Any] = {
            "url": url, "url_final": resp.url_final, "conteudo": None,
            "chars_total": 0, "truncado": False, "next_offset": None,
            "estrategia": estrategia, "status": resp.status, "sha256": sha, "tipo_real": tipo,
            "binario": True, "tamanho_bytes": tam,
            "encoding": encoding, "caracteres_uteis": 0, "idioma": idioma,
            "data_publicacao": datapub, "avisos": avisos, "custodia": custodia,
        }
    else:
        chars_total = len(corpo or "")
        janela = (corpo or "")[offset: offset + max_chars]
        truncado = (offset + max_chars) < chars_total
        out = {
            "url": url, "url_final": resp.url_final, "conteudo": janela,
            "chars_total": chars_total, "truncado": truncado,
            "next_offset": (offset + max_chars) if truncado else None,
            "estrategia": estrategia, "status": resp.status, "sha256": sha, "tipo_real": tipo,
            "binario": False, "tamanho_bytes": tam,
            "encoding": encoding, "caracteres_uteis": uteis, "idioma": idioma,
            "data_publicacao": datapub, "avisos": avisos, "custodia": custodia,
        }
    if n is not None:
        out["n"] = n
    if bruto is not None:
        out["bruto"] = bruto
    if manifesto is not None:
        out["manifesto"] = manifesto
    if ocr is not None:
        out["ocr"] = ocr
    if aviso:
        out["aviso"] = aviso
    if imagens:
        out["imagens"] = imagens
    return out


# ------------------------------------------------------------------ coletor real
def _coletor_httpx(
    url: str,
    verifica: Callable[[str], None],
    *,
    transport=None,
    prazo_s: float | None = None,
    guarda_resolvedor=None,
    registrar_conexao: RegistradorConexao | None = None,
    trabalho: str | None = None,
) -> Resposta:
    """GET sob a guarda única (`follow_redirects=False`, IP fixado no socket com SNI/Host)."""
    import httpx

    orcamento = TIMEOUT_S if prazo_s is None else max(0.0, float(prazo_s))
    if orcamento <= 0.0:
        raise FalhaFonte("timeout", prazo_s=0.0, onde="http", url_do_erro=url, sugestao=SUGESTAO_REDE)
    fim = time.monotonic() + orcamento
    saltos: list[dict[str, Any]] = []
    atual = url
    usa_transporte_guarda = transport is None
    transp = transport or criar_transporte_guarda(
        resolvedor=guarda_resolvedor,
        registrar_conexao=registrar_conexao,
        trabalho=trabalho,
    )
    try:
        t_efetivo = min(TIMEOUT_S, orcamento)
        with httpx.Client(
            timeout=httpx.Timeout(t_efetivo, connect=min(CONEXAO_S, t_efetivo)),
            follow_redirects=False,
            trust_env=False,
            transport=transp,
            headers={"User-Agent": M.UA, "Accept": "*/*"},
        ) as cli:
            for _ in range(MAX_REDIRECIONAMENTOS + 1):
                if time.monotonic() >= fim:
                    raise FalhaFonte(
                        "timeout",
                        prazo_s=round(orcamento, 1),
                        onde="http",
                        url_do_erro=atual,
                        sugestao=SUGESTAO_REDE,
                    )
                with cli.stream("GET", atual) as r:
                    if r.status_code in (301, 302, 303, 307, 308):
                        loc = r.headers.get("location")
                        if not r.is_redirect or not loc or not loc.strip():
                            raise FalhaFonte(
                                "redirecionamento-sem-destino",
                                status=r.status_code,
                                detalhe=f"HTTP {r.status_code} sem cabeçalho Location (possível bloqueio anti-bot ou desafio WAF)",
                                sugestao="--render",
                            )
                    if r.is_redirect:
                        destino = str(r.url.join(r.headers["location"]))
                        saltos.append({"status": r.status_code, "de": atual, "para": destino})
                        if not usa_transporte_guarda:
                            verifica(destino)
                        atual = destino
                        continue
                    hora = M.agora_utc()
                    corpo = bytearray()
                    for pedaco in r.iter_bytes():
                        if time.monotonic() >= fim:
                            raise FalhaFonte(
                                "timeout",
                                prazo_s=round(orcamento, 1),
                                onde="http",
                                url_do_erro=atual,
                                sugestao=SUGESTAO_REDE,
                            )
                        corpo.extend(pedaco)
                        if len(corpo) > TETO_BYTES:
                            raise FalhaFonte("corpo-acima-do-teto", status=r.status_code, teto=TETO_BYTES)
                    return Resposta(
                        corpo=bytes(corpo), status=r.status_code,
                        cabecalhos=list(r.headers.multi_items()),
                        url_pedida=url, url_final=str(r.url), hora=hora, redirecionamentos=saltos,
                    )
    except UrlRecusada as rec:
        raise FalhaFonte(f"guarda-de-rede:{rec.causa}", url_do_erro=atual) from rec
    except httpx.TimeoutException as exc:
        raise FalhaFonte(
            "timeout",
            prazo_s=round(orcamento, 1),
            onde="http",
            detalhe=str(exc)[:200],
            url_do_erro=atual,
            sugestao=SUGESTAO_REDE,
        ) from exc
    except httpx.HTTPError as exc:
        raise FalhaFonte(f"rede:{type(exc).__name__}", detalhe=str(exc)[:200],
                         url_do_erro=atual, sugestao=SUGESTAO_REDE) from exc
    raise FalhaFonte("redirecionamentos-demais", redirecionamentos=len(saltos))


_COLETOR_HTTPX_PADRAO = _coletor_httpx


def _derivador_crawl4ai(html: str, base_url: str) -> dict[str, str]:
    """Markdown pelo gerador da Crawl4AI: função pura sobre o HTML já decodificado."""
    import sys

    with contextlib.redirect_stdout(sys.stderr):
        from crawl4ai import DefaultMarkdownGenerator
        from crawl4ai.content_filter_strategy import PruningContentFilter

        r = DefaultMarkdownGenerator(content_filter=PruningContentFilter()).generate_markdown(html, base_url)
    raw = r.raw_markdown or ""
    fit = r.fit_markdown or ""
    if raw.startswith(("Error in markdown generation", "Error converting HTML to markdown")):
        raise _SemDerivado("derivacao-falhou", detalhe=raw[:160])
    if fit.startswith("Error generating fit markdown"):
        fit = ""
    return {"md_fit": fit, "md_raw": raw}


_CHROMIUM_HARDENING_ARGS = [
    "--proxy-bypass-list=<-loopback>",
    "--disable-quic",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-domain-reliability",
    "--disable-gpu",
    "--no-first-run",
    "--no-default-browser-check",
    "--mute-audio",
]


def _renderizador_crawl4ai(
    url: str,
    *,
    esperar: str | None = None,
    prazo_s: float | None = None,
    rede: bool = False,
    proxy_local: ProxyLocalGuarda | None = None,
    trabalho: str = "render",
    guarda_resolvedor=None,
    registrar_conexao: RegistradorConexao | None = None,
    capturar_tela: bool = True,
) -> dict[str, Any]:
    """`--render`: Chromium endurecido atrás do proxy local da guarda."""
    import asyncio
    import sys

    with contextlib.redirect_stdout(sys.stderr):
        return asyncio.run(
            _renderiza_async(
                url,
                esperar=esperar,
                prazo_s=prazo_s,
                rede=rede,
                proxy_local=proxy_local,
                trabalho=trabalho,
                guarda_resolvedor=guarda_resolvedor,
                registrar_conexao=registrar_conexao,
                capturar_tela=capturar_tela,
            )
        )


def _timeout_da_pagina_ms(prazo_s: float | None) -> int:
    """O tempo do navegador sai do que sobra do prazo total, com folga para gravar e responder."""
    if prazo_s is None:
        return 30000
    return int(min(30.0, max(5.0, prazo_s - 3.0)) * 1000)


async def _renderiza_async(
    url: str,
    *,
    esperar: str | None = None,
    prazo_s: float | None = None,
    rede: bool = False,
    proxy_local: ProxyLocalGuarda | None = None,
    trabalho: str = "render",
    guarda_resolvedor=None,
    registrar_conexao: RegistradorConexao | None = None,
    capturar_tela: bool = True,
) -> dict[str, Any]:
    from playwright.async_api import async_playwright

    proxy_proprio = proxy_local is None
    proxy = proxy_local or ProxyLocalGuarda()
    timeout_ms = _timeout_da_pagina_ms(prazo_s)
    eventos_rede: list[dict[str, Any]] = []
    status_resp: int | None = None
    url_final = url
    dom = ""
    corpo_nav: bytes | None = None
    captura: bytes | None = None

    try:
        with proxy.sessao_trabalho(
            trabalho,
            registrar_conexao=registrar_conexao,
            resolvedor=guarda_resolvedor,
        ) as cred:
            proxy_cfg = {
                "server": cred.servidor,
                "username": cred.usuario,
                "password": cred.senha,
            }
            try:
                async with async_playwright() as pw:
                    browser = await pw.chromium.launch(
                        headless=True,
                        chromium_sandbox=True,
                        args=list(_CHROMIUM_HARDENING_ARGS),
                        proxy=proxy_cfg,
                    )
                    try:
                        context = await browser.new_context(
                            user_agent=M.UA,
                            ignore_https_errors=False,
                            accept_downloads=False,
                            service_workers="block",
                            proxy=proxy_cfg,
                        )
                        try:
                            page = await context.new_page()
                            if rede:
                                page.on(
                                    "request",
                                    lambda req: eventos_rede.append(
                                        {
                                            "event_type": "request",
                                            "url": req.url,
                                            "method": req.method,
                                            "resource_type": req.resource_type,
                                        }
                                    ),
                                )
                                page.on(
                                    "response",
                                    lambda r_ev: eventos_rede.append(
                                        {
                                            "event_type": "response",
                                            "url": r_ev.url,
                                            "method": r_ev.request.method,
                                            "resource_type": r_ev.request.resource_type,
                                            "status": r_ev.status,
                                        }
                                    ),
                                )
                                page.on(
                                    "requestfailed",
                                    lambda req: eventos_rede.append(
                                        {
                                            "event_type": "request_failed",
                                            "url": req.url,
                                            "method": req.method,
                                            "resource_type": req.resource_type,
                                            "failure_text": req.failure or "falhou",
                                        }
                                    ),
                                )
                            resp_nav = await page.goto(
                                url,
                                wait_until="domcontentloaded",
                                timeout=timeout_ms,
                            )
                            if esperar:
                                await page.wait_for_selector(esperar, timeout=timeout_ms)
                            status_resp = resp_nav.status if resp_nav is not None else 200
                            if resp_nav is not None:
                                with contextlib.suppress(Exception):
                                    corpo_nav = await resp_nav.body()
                            url_final = page.url or url
                            dom = await page.content()
                            if capturar_tela:
                                captura = await page.screenshot(full_page=True)
                        finally:
                            await context.close()
                    finally:
                        await browser.close()
            except TimeoutError as exc:
                raise FalhaFonte("timeout", onde="navegador", detalhe=str(exc)[:200]) from exc
            except Exception as exc:
                msg = str(exc)
                if "timeout" in type(exc).__name__.lower() or "timed out" in msg.lower():
                    raise FalhaFonte("timeout", onde="navegador", detalhe=msg[:200]) from exc
                if "ERR_TUNNEL_CONNECTION_FAILED" in msg or "ERR_PROXY_CONNECTION_FAILED" in msg:
                    raise FalhaFonte("guarda-de-rede:navegador-bloqueado", detalhe=msg[:200]) from exc
                raise FalhaFonte(f"render:{type(exc).__name__}", detalhe=msg[:200]) from exc
    finally:
        if proxy_proprio:
            proxy.fechar()

    try:
        deriv = _derivador_crawl4ai(dom, url_final) if dom else {"md_fit": "", "md_raw": ""}
    except _SemDerivado:
        deriv = {"md_fit": "", "md_raw": ""}
    return {
        "dom": dom,
        "corpo": corpo_nav,
        "md_fit": deriv.get("md_fit") or "",
        "md_raw": deriv.get("md_raw") or "",
        "captura": captura,
        "status": status_resp,
        "url_final": url_final,
        "rede": eventos_rede if rede else None,
    }


# ------------------------------------------------------- sitemap e metadados de navegação (#4458)
_BLOCO_GZIP = 65_536
_CABECA_XML_MAX = 1_024
_MAX_DATAS_VISIVEIS = 3
_PREFIXOS_XML = (b"<?xml", b"<urlset", b"<sitemapindex")
_RE_ESQUEMA_EXPLICITO = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")
_RE_FALTA_DOIS_PONTOS = re.compile(r"^(?:https?|ttps?|htps?)//", re.IGNORECASE)
_ESQUEMAS_NAO_HTTP = frozenset({"mailto", "tel", "javascript", "data", "ftp"})
_SEPARADORES_MIGALHA = frozenset({">", "/", "»", "|", "•", "›"})
_PREFIXOS_MIGALHA = ("você está aqui:", "voce esta aqui:", "você está aqui", "voce esta aqui")
_TAGS_VAZIAS_HTML = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
)
_TAGS_AUTO_FECHA_IRMA = frozenset({"li", "dt", "dd", "option", "p", "a"})
_TAGS_SEM_TEXTO_VISIVEL = frozenset({"script", "style", "noscript"})
_TAGS_CROMO_HTML = frozenset({"header", "nav", "footer", "aside"})
_IDS_CROMO_HTML = frozenset(
    {"site-header", "portal-header", "portal-footer", "main-navigation", "govbr-barra"}
)
_IDS_BREADCRUMB = frozenset({"portal-breadcrumbs", "breadcrumbs"})
_ARIA_BREADCRUMB = ("readcrumb", "aminho", "avegação estrutural", "avegacao estrutural")
_CLASSES_BREADCRUMB = frozenset({"breadcrumb", "breadcrumbs"})
_RE_DATA_TEXTO_VISIVEL = re.compile(
    r"(?:Publicado|Atualizado|Modificado|Última\s+modificação)\s*(?:em|:)?\s*"
    r"\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}(?:\s*(?:às\s*)?\d{1,2}[h:]\d{2})?",
    re.IGNORECASE,
)


def _cabeca_gzip_eh_xml(dados: bytes) -> bool:
    import gzip
    import io

    try:
        with gzip.GzipFile(fileobj=io.BytesIO(dados)) as gz:
            amostra = gz.read(_CABECA_XML_MAX)
    except OSError:
        return False
    limpa = amostra.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    return limpa.startswith(_PREFIXOS_XML)


def descomprime_gzip(dados: bytes, *, teto: int = TETO_SITEMAP_BYTES) -> bytes:
    """Descomprime bytes gzip com teto estrito contra bomba de compressão."""
    import gzip
    import io

    saida = bytearray()
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(dados)) as gz:
            while True:
                pedaco = gz.read(_BLOCO_GZIP)
                if not pedaco:
                    break
                saida.extend(pedaco)
                if len(saida) > teto:
                    raise FalhaFonte("sitemap-acima-do-teto", teto=teto)
    except OSError as exc:
        raise FalhaFonte("sitemap-gzip-invalido", detalhe=str(exc)[:160]) from exc
    return bytes(saida)


def _tag_local_xml(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def extrai_sitemap(corpo: bytes) -> dict[str, list[str]]:
    """Extrai URLs de `<urlset>` e sub-sitemaps de `<sitemapindex>`, inclusive `.xml.gz`."""
    import xml.etree.ElementTree as ET

    xml_bytes = descomprime_gzip(corpo) if corpo.startswith(b"\x1f\x8b") else corpo
    if len(xml_bytes) > TETO_SITEMAP_BYTES:
        raise FalhaFonte("sitemap-acima-do-teto", teto=TETO_SITEMAP_BYTES)
    if b"<!entity" in xml_bytes[:_BLOCO_GZIP].lower():
        raise FalhaFonte("sitemap-entidade-proibida")
    try:
        raiz = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise FalhaFonte("sitemap-xml-invalido", detalhe=str(exc)[:160]) from exc

    urls: list[str] = []
    sitemaps: list[str] = []
    nome_raiz = _tag_local_xml(raiz.tag)
    for filho in raiz:
        nome_filho = _tag_local_xml(filho.tag)
        locs = [
            el.text.strip()
            for el in filho
            if _tag_local_xml(el.tag) == "loc" and el.text and el.text.strip()
        ]
        if nome_raiz == "sitemapindex" and nome_filho == "sitemap":
            sitemaps.extend(locs)
        elif nome_filho == "url":
            urls.extend(locs)
    return {"urls": urls, "sitemaps": sitemaps}


@dataclass(frozen=True)
class DestinoLink:
    """Classificação do `href` de um link HTML resolvido contra a base da página."""

    destino: str | None
    mesmo_dominio: bool
    quebrada: bool = False
    motivo: str | None = None


@dataclass
class _NoHtml:
    """Nó leve de árvore HTML construído apenas com `html.parser` da biblioteca-padrão."""

    tag: str
    atributos: dict[str, str]
    filhos: list[_NoHtml | str] = field(default_factory=list)

    def attr(self, nome: str) -> str:
        return self.atributos.get(nome, "")

    def classes(self) -> frozenset[str]:
        bruto = self.atributos.get("class", "")
        return frozenset(bruto.split()) if bruto else frozenset()

    def iterar(self) -> list[_NoHtml]:
        saida: list[_NoHtml] = []
        pilha: list[_NoHtml] = [self]
        while pilha:
            atual = pilha.pop()
            saida.append(atual)
            for filho in reversed(atual.filhos):
                if isinstance(filho, _NoHtml):
                    pilha.append(filho)
        return saida

    def texto(self) -> str:
        acc: list[str] = []
        pilha: list[_NoHtml | str] = [self]
        while pilha:
            item = pilha.pop()
            if isinstance(item, str):
                acc.append(item)
            elif item.tag not in _TAGS_SEM_TEXTO_VISIVEL:
                pilha.extend(reversed(item.filhos))
        return _limpar_espacos(" ".join(acc))


class _ConstrutorHtml(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.raiz = _NoHtml("raiz", {})
        self.pilha: list[_NoHtml] = [self.raiz]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        nome = tag.lower()
        if nome in _TAGS_AUTO_FECHA_IRMA and self.pilha[-1].tag == nome:
            self.pilha.pop()
        mapa = {k.lower(): (v if v is not None else "") for k, v in attrs if k}
        no = _NoHtml(nome, mapa)
        self.pilha[-1].filhos.append(no)
        if nome not in _TAGS_VAZIAS_HTML:
            self.pilha.append(no)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        mapa = {k.lower(): (v if v is not None else "") for k, v in attrs if k}
        self.pilha[-1].filhos.append(_NoHtml(tag.lower(), mapa))

    def handle_endtag(self, tag: str) -> None:
        nome = tag.lower()
        for idx in range(len(self.pilha) - 1, 0, -1):
            if self.pilha[idx].tag == nome:
                del self.pilha[idx:]
                break

    def handle_data(self, data: str) -> None:
        if data:
            self.pilha[-1].filhos.append(data)


def _parsear_html(html: str) -> _NoHtml:
    construtor = _ConstrutorHtml()
    construtor.feed(html or "")
    construtor.close()
    return construtor.raiz


def _limpar_espacos(texto: str) -> str:
    return " ".join(texto.split())


def _resolver_base_html(todos: list[_NoHtml], url_final: str) -> str:
    from urllib.parse import urljoin

    for no in todos:
        if no.tag != "base" or "href" not in no.atributos:
            continue
        bruto = no.attr("href").strip()
        if not bruto:
            return url_final
        cand = urljoin(url_final, bruto)
        partes = urlsplit(cand)
        if partes.scheme.lower() in ("http", "https") and partes.hostname:
            return cand
        return url_final
    return url_final


def _extrair_canonical_html(todos: list[_NoHtml], url_base: str) -> str | None:
    from urllib.parse import urldefrag, urljoin

    for no in todos:
        if no.tag != "link" or "href" not in no.atributos:
            continue
        if "canonical" not in no.attr("rel").lower().split():
            continue
        bruto = no.attr("href").strip()
        if not bruto:
            continue
        resolvida = urldefrag(urljoin(url_base, bruto))[0]
        partes = urlsplit(resolvida)
        if partes.scheme.lower() in ("http", "https") and partes.hostname:
            return resolvida
    return None


def _extrair_titulo_html(todos: list[_NoHtml]) -> str | None:
    for tag_alvo in ("title", "h1"):
        for no in todos:
            if no.tag == tag_alvo:
                txt = no.texto()
                if txt:
                    return txt
    return None


def _limpar_item_migalha(texto: str) -> str:
    limpo = _limpar_espacos(texto)
    low = limpo.lower()
    for pref in _PREFIXOS_MIGALHA:
        if low.startswith(pref):
            limpo = limpo[len(pref) :].strip(" :>/»›|")
            break
    limpo = limpo.strip(" :>/»›|")
    return "" if limpo in _SEPARADORES_MIGALHA else limpo


def _achar_bloco_breadcrumb(todos: list[_NoHtml]) -> _NoHtml | None:
    for no in todos:
        if no.attr("id") in _IDS_BREADCRUMB:
            return no
    for no in todos:
        aria = no.attr("aria-label").lower()
        if aria and any(chave in aria for chave in _ARIA_BREADCRUMB):
            return no
    for no in todos:
        if (no.classes() & _CLASSES_BREADCRUMB) or "breadcrumblist" in no.attr("itemtype").lower():
            return no
    return None


def _extrair_breadcrumb_html(todos: list[_NoHtml]) -> list[str]:
    bloco = _achar_bloco_breadcrumb(todos)
    if bloco is None:
        return []
    sub = bloco.iterar()[1:]
    itens = [el for el in sub if el.tag == "li"] or [
        el
        for el in sub
        if el.tag == "a"
        or el.attr("id").startswith("breadcrumbs-current")
        or el.attr("aria-current") == "page"
    ]
    return [limpo for el in itens if (limpo := _limpar_item_migalha(el.texto()))]


def _extrair_data_visivel_html(arvore: _NoHtml, todos: list[_NoHtml], html: str) -> str | None:
    grupos = (
        [n for n in todos if "documentPublished" in n.classes()],
        [n for n in todos if "documentModified" in n.classes()],
        [n for n in todos if n.attr("id") == "plone-document-byline"],
        [n for n in todos if "documentByLine" in n.classes()],
        [n for n in todos if n.tag == "time"],
    )
    for grupo in grupos:
        achados: list[str] = []
        for el in grupo:
            txt = el.texto() or (el.attr("datetime").strip() if el.tag == "time" else "")
            if txt and txt not in achados:
                achados.append(txt)
        if achados:
            return " | ".join(achados[:_MAX_DATAS_VISIVEIS])
    m = _RE_DATA_TEXTO_VISIVEL.search(arvore.texto())
    if m:
        return _limpar_espacos(m.group(0))
    return detecta_data_publicacao(html).get("valor")


def _porta_valida(partes: Any) -> bool:
    try:
        _ = partes.port
    except ValueError:
        return False
    return True


def _classificar_href(
    href_bruto: str, url_base: str, url_final: str, host_pagina: str
) -> DestinoLink:
    from urllib.parse import urldefrag, urljoin

    s = href_bruto.strip()
    if not s or s.startswith("#"):
        return DestinoLink(destino=urldefrag(url_final)[0], mesmo_dominio=True)
    if s.startswith(":") or _RE_FALTA_DOIS_PONTOS.match(s):
        return DestinoLink(destino=None, mesmo_dominio=False, quebrada=True, motivo="esquema-malformado")
    m_esq = _RE_ESQUEMA_EXPLICITO.match(s)
    if m_esq:
        esquema = m_esq.group(1).lower()
        if esquema in _ESQUEMAS_NAO_HTTP:
            return DestinoLink(destino=None, mesmo_dominio=False, motivo=f"esquema-nao-http:{esquema}")
        if esquema not in ("http", "https"):
            return DestinoLink(
                destino=None,
                mesmo_dominio=False,
                quebrada=True,
                motivo=f"esquema-malformado:{esquema}",
            )
    resolvida = urldefrag(urljoin(url_base, s))[0]
    partes = urlsplit(resolvida)
    if (
        partes.scheme.lower() not in ("http", "https")
        or not partes.hostname
        or " " in partes.netloc
        or not _porta_valida(partes)
    ):
        return DestinoLink(destino=None, mesmo_dominio=False, quebrada=True, motivo="url-malformada")
    host_dest = partes.hostname.lower().rstrip(".")
    return DestinoLink(destino=resolvida, mesmo_dominio=(host_dest == host_pagina))


def _texto_do_link(no: _NoHtml) -> str:
    txt = no.texto()
    if txt:
        return txt
    for filho in no.iterar()[1:]:
        if filho.tag == "img" and filho.attr("alt").strip():
            return _limpar_espacos(filho.attr("alt"))
    for nome_attr in ("aria-label", "title"):
        val = no.attr(nome_attr).strip()
        if val:
            return _limpar_espacos(val)
    return ""


def _eh_bloco_cromo(no: _NoHtml) -> bool:
    return no.tag in _TAGS_CROMO_HTML or no.attr("id") in _IDS_CROMO_HTML


def _iterar_ancoras_html(raiz: _NoHtml) -> list[tuple[_NoHtml, bool]]:
    saida: list[tuple[_NoHtml, bool]] = []
    pilha: list[tuple[_NoHtml, bool]] = [(raiz, False)]
    while pilha:
        atual, em_cromo = pilha.pop()
        cromo_atual = em_cromo or _eh_bloco_cromo(atual)
        if atual.tag == "a" and "href" in atual.atributos:
            saida.append((atual, cromo_atual))
        for filho in reversed(atual.filhos):
            if isinstance(filho, _NoHtml):
                pilha.append((filho, cromo_atual))
    return saida


def extrai_metadados_pagina(html: str, url_final: str) -> dict[str, Any]:
    """Extrai base, canonical, título, breadcrumb, data visível e links com metadado."""
    arvore = _parsear_html(html or "")
    todos = arvore.iterar()
    url_base = _resolver_base_html(todos, url_final)
    host_pagina = (urlsplit(url_final).hostname or "").lower().rstrip(".")
    links: list[dict[str, Any]] = []
    for no, em_cromo in _iterar_ancoras_html(arvore):
        href = no.attr("href")
        info = _classificar_href(href, url_base, url_final, host_pagina)
        links.append(
            {
                "href": href,
                "texto": _texto_do_link(no),
                "destino": info.destino,
                "mesmo_dominio": info.mesmo_dominio,
                "em_cromo": em_cromo,
                "quebrada": info.quebrada,
                "motivo": info.motivo,
            }
        )
    return {
        "url_base": url_base,
        "canonical": _extrair_canonical_html(todos, url_base),
        "titulo": _extrair_titulo_html(todos),
        "breadcrumb": _extrair_breadcrumb_html(todos),
        "data_visivel": _extrair_data_visivel_html(arvore, todos, html or ""),
        "links": links,
    }
