"""Leitura de página com procedência.

Custódia antes do texto. O coletor HTTP
próprio (httpx) grava em `bruto/` o corpo da resposta como veio — sem decodificar charset,
sem recodificar —, e ao lado um `<n>.resposta.json` com status, cabeçalhos, URL pedida, URL
final, redirecionamentos e hora. O sha256 é sobre os bytes do corpo. A codificação de
transporte que o próprio cliente negociou (gzip, br) é desfeita; a de caractere, não.

Crawl4AI só em `--render`. O HTTP não escala sozinho para browser: página que depende de
JavaScript sai como falha com a sugestão `--render`. Em `--render` o bruto continua sendo
o corpo HTTP; o DOM renderizado e a captura de tela são derivados, cada um com hash próprio
na linha do manifesto.

Falha sai como falha (B3 de inteligencia). Guarda de rede (inclusive em cada
redirecionamento), rede, status ausente ou fora de 2xx, corpo vazio, tipo sem conversor e
extração abaixo do piso levantam `FalhaFonte` com `causa` DEPOIS de gravar a linha de
não-achado (§2.3: todo ato grava a linha). Corpo vazio e status ruim não deixam `bruto/`;
tipo sem conversor e extração abaixo do piso guardam o bruto, que é real e se reprocessa.
Falha de rede leva `detalhe`, a mensagem da biblioteca, que antes se perdia.
O cache casa por (URL, sha256 do bruto, estratégia), nunca pelo hash do extraído.

O tipo real sai no retorno como `tipo_real`: no envelope, `tipo` é a invariante `dado`
(§2.4) e nenhum campo do ato pode sobrescrevê-la. No manifesto e no `resposta.json` a
chave é `tipo`.

Derivação, transitória até o serviço de conversão (#3183 passo 4): HTML e texto são
decodificados pela ordem BOM → charset HTTP → meta → UTF-8 estrito → windows-1252, com a
origem da decisão e a contagem de U+FFFD na linha; o markdown sai do gerador da Crawl4AI
(função pura, sem browser), fit do Pruning e, se o fit vier vazio, o raw. PDF, DOCX, XLSX,
PPTX e EPUB saem pelo leitor de formatos da casa (`pesquisa/formatos.py`), o mesmo do
`ler_arquivo`; os demais tipos saem `tipo-nao-permitido:<tipo>`.

Piso de extração: um caractere útil. Os pisos por tipo são a C3 de inteligencia, ainda sem
medida (até medir, valem null); até lá só o vazio reprova.

Tudo que toca rede ou browser é injetável, para a suíte de contrato rodar sem os dois:
  coletor(url, verifica) -> Resposta                        default: httpx
  renderizador(url) -> {dom, md_fit, md_raw, captura}       default: Crawl4AI/Playwright
  derivador(html, base_url) -> {md_fit, md_raw}             default: gerador da Crawl4AI
"""

from __future__ import annotations

import codecs
import functools
import json
import os
import re
import time
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from . import manifesto as M
from .envelope import FalhaFonte
from .guarda import UrlRecusada, verifica_url
from .prazo import CONEXAO_S, Relogio, com_prazo

# A Crawl4AI imprime no stderr a propaganda do serviço pago dela a cada render (#4457 t6).
os.environ.setdefault("CRAWL4AI_NO_CLOUD_NOTICE", "1")

# Respostas de WAF e anti-robô ao cliente HTTP: com --render, o navegador entra mesmo assim
# (#4457 t6). Guarda de rede, tipo e teto não estão aqui: neles o navegador não ajuda.
CAUSAS_DE_BLOQUEIO = frozenset({"status-401", "status-403", "status-429", "status-503",
                                "redirecionamento-sem-destino"})


def _eh_bloqueio(causa: str) -> bool:
    return causa in CAUSAS_DE_BLOQUEIO or causa.startswith("rede:")

PISO_CARACTERES_UTEIS = 1  # C3 de inteligencia sem medida: só o vazio reprova
LIMIAR_TEXTO_CURTO = 400  # abaixo disso o retorno avisa que `--render` pode trazer mais
TETO_BYTES = 64 * 1024 * 1024
MAX_REDIRECIONAMENTOS = 10
TIMEOUT_S = 30.0
# Falha de rede não diz por que a fonte não respondeu, só que não respondeu a este coletor, que se
# identifica (spec §2.5: bloqueio é resultado medido). A recusa leva o caminho que sobra (#2856
# linha 93: o Planalto derruba a conexão e a norma ficava sem rota).
SUGESTAO_REDE = ("a fonte não respondeu a este coletor: procure outra fonte primária do mesmo "
                 "conteúdo, ou a cópia de terceiro com `historico <url>` (lista as capturas) e "
                 "`historico <url> --em <AAAA-MM-DD>` (lê a captura)")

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
    re.compile(r'property=[\"\']article:published_time[\"\']\s+content=[\"\']([^\"\']+)', re.I),
    re.compile(r'property=[\"\']og:published_time[\"\']\s+content=[\"\']([^\"\']+)', re.I),
    re.compile(r'\"datePublished\"\s*:\s*\"([^\"]+)\"', re.I),
    re.compile(r'<time[^>]+datetime=[\"\']([^\"\']+)', re.I),
]
_RE_META_CHARSET = re.compile(rb"<meta[^>]+charset\s*=\s*[\"']?\s*([A-Za-z0-9_.:\-]+)", re.I)
_RE_BRANCO = re.compile(r"\s+")

TIPOS_HTML = frozenset({"text/html", "application/xhtml+xml"})
TIPO_GZIP_XML = "application/x-gzip+xml"
TETO_SITEMAP_BYTES = 32 * 1024 * 1024
TIPOS_TEXTO = frozenset({"text/plain", "text/markdown", "text/csv", "application/json", "text/xml", "application/xml"})
TIPOS_PDF = frozenset({"application/pdf"})
# Formatos de escritório que o leitor de formatos da casa abre por bytes (#4457 t4): o governo
# publica modelo e guia em Word e planilha, e antes o verbo os recusava como tipo não permitido.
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
# WHATWG Encoding: estes rótulos significam windows-1252 na web.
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
            # zip é o envelope de docx/xlsx/pptx/epub: o content-type diz qual; quando ele só diz
            # zip ou octet-stream, o que há dentro do pacote diz (#4457 t4)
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
    """Bytes → texto com a decisão declarada: BOM → HTTP → meta (só HTML) → UTF-8 → cp1252.

    Nunca `errors="replace"` calado: o que não decodifica vira U+FFFD e é contado.
    """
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
    return texto, {"decidido": cod, "por": por, "substituicoes": texto.count("�")}


def _recorte_bm25(md: str, foco: str, *, max_blocos: int = 24) -> str:
    """Vista de RETORNO por pergunta (§4.2): recorte por blocos, sem inferência.

    Não é o que se grava — o disco fica com o md inteiro. ⚪ aproxima o ranking da BM25 da
    lib; refinar quando o uso pedir (o #3183 passo 6 a leva para papel sobre blocos).
    """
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


# ------------------------------------------------------------------ orquestração
def ler(
    url: str,
    trab: "M.Trabalho",
    *,
    foco: str | None = None,
    render: bool = False,
    max_chars: int = 6000,
    offset: int = 0,
    imagens: bool = False,
    integral: bool = False,
    esperar: str | None = None,
    rede: bool = False,
    coletor: Coletor | None = None,
    renderizador: Renderizador | None = None,
    derivador: Derivador | None = None,
    leitor_pdf: LeitorPdf | None = None,
    guarda_resolvedor=None,
    prazo_s: float | None = None,
) -> dict[str, Any]:
    """Lê uma URL com procedência. Devolve os campos de retorno do §4.2 + `n`/`linha`.

    Fluxo: guarda → coleta HTTP (guarda em cada salto) → confere resposta → cache por
    (URL, sha256 do bruto, estratégia) → grava bruto → deriva (HTTP ou `--render`) → piso →
    grava derivado → manifesto. Toda saída por falha grava antes a linha de não-achado.
    """
    estrategia = "browser" if render else "http"
    # Um prazo total para o ato inteiro (#4457 t3, DT #1379): DNS, HTTP, derivação, imagens e
    # navegador gastam do mesmo relógio, e o ato responde JSON estruturado antes de a porta cortar.
    relogio = Relogio(prazo_s=prazo_s)

    def _coleta(u: str, v: Callable[[str], None]) -> Resposta:
        resta = relogio.resta()
        if coletor is not None:
            return com_prazo(lambda: coletor(u, v), resta, onde="http")
        fn = _coletor_httpx
        if fn is _COLETOR_HTTPX_PADRAO:
            return com_prazo(lambda: fn(u, v, prazo_s=resta), resta, onde="http")
        return com_prazo(lambda: fn(u, v), resta, onde="http")

    def _rend(u: str) -> dict:
        if renderizador is not None:
            return renderizador(u)
        return _renderizador_crawl4ai(u, esperar=esperar, prazo_s=relogio.resta(), rede=rede)

    def _verifica(u: str) -> None:
        try:
            verifica_url(u, resolvedor=guarda_resolvedor)
        except UrlRecusada as rec:
            raise FalhaFonte(f"guarda-de-rede:{rec.causa}") from rec

    resp: Resposta | None = None
    http_barrado: dict[str, Any] | None = None
    pre_render: dict[str, Any] | None = None
    try:
        com_prazo(lambda: _verifica(url), relogio.resta(), onde="dns")
        resp = _coleta(url, _verifica)
        _confere(resp)
        if _eh_google_drive(url):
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
    except FalhaFonte as f:
        causa = f.causa
        extra = dict(f.extra)
        if render and _eh_bloqueio(causa) and not _eh_google_drive(url):
            # O site barrou o cliente HTTP, que é o caso para o qual o --render existe (#4457 t6):
            # o navegador entra, e a causa do HTTP fica dita na linha.
            http_barrado = {"causa": causa, **({"status": extra["status"]} if extra.get("status") else {})}
        else:
            if _eh_google_drive(url) and causa != "drive-exige-conector":
                causa = "drive-exige-conector"
                extra["detalhe"] = "Google Drive exige o conector"
            raise _nao_achado(trab, url, estrategia, causa, resp=resp, extra=extra) from f

    if http_barrado is not None:
        try:
            pre_render = com_prazo(lambda: _rend(url), relogio.resta(), onde="navegador")
        except FalhaFonte as f:
            raise _nao_achado(trab, url, estrategia, f.causa, resp=resp,
                              extra={**f.extra, "http_barrado": http_barrado}) from f
        dom = pre_render.get("dom") or ""
        if not dom.strip():
            raise _nao_achado(trab, url, estrategia, "render-sem-dom", resp=resp,
                              extra={"http_barrado": http_barrado})
        # Sem corpo HTTP para guardar, o bruto é o DOM que o navegador montou, e a linha diz isso.
        resp = Resposta(corpo=dom.encode("utf-8"), status=int(pre_render.get("status") or 200),
                        cabecalhos=[("content-type", "text/html; charset=utf-8")], url_pedida=url,
                        url_final=pre_render.get("url_final") or url, hora=M.agora_utc())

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

    anterior = _acha_cache(trab, url, sha, estrategia)
    if (anterior is not None and integral and anterior.get("vista") == "fit"
            and not (trab.derivado / f"{anterior['n']}.raw.md").exists()):
        anterior = None  # o cache só tem a vista podada: deriva de novo para servir o integral
    if rede:
        anterior = None  # a rede só se mede abrindo a página de novo
    if anterior is not None:
        return _serve_cache(trab, url, resp, sha, anterior, foco=foco, max_chars=max_chars,
                            offset=offset, integral=integral)

    n = trab.proximo_n()
    p_bruto = trab.guarda_bruto(n, resp.corpo, _EXT.get(tipo, "bin"))
    origem_bruto = {"bruto_de": "browser", "http_barrado": http_barrado} if http_barrado else {}
    trab.guarda_bruto(n, _resposta_json(resp, sha, tipo, tipo_por, extra=origem_bruto), "resposta.json")
    base = {"n": n, "sha256": sha, "bruto": str(p_bruto), "tipo": tipo, "tipo_por": tipo_por,
            **origem_bruto}

    if eh_binario:
        d = {"md": None, "vista": "binario", "encoding": None, "html": "", "binario": True}
    else:
        try:
            if render and tipo not in TIPOS_PDF and tipo not in TIPOS_ESCRITORIO:
                d = _deriva_render(trab, n, url, _rend, relogio=relogio, pronto=pre_render)
            else:
                d = com_prazo(
                    lambda: _deriva_http(resp, tipo, derivador, leitor_pdf=leitor_pdf),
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
    # A poda corta trecho legítimo sem avisar (#4457 t5): com --integral o retorno é o Markdown
    # inteiro, e sem a flag o inteiro fica gravado ao lado, para o verificar achar o trecho.
    raw = (d.get("raw") or "").strip()
    if integral and raw and d.get("vista") == "fit":
        md, d["vista"] = raw, "raw"
    uteis = caracteres_uteis(md) if md else 0
    if not eh_binario:
        if uteis < PISO_CARACTERES_UTEIS:
            raise _nao_achado(trab, url, estrategia, "extracao-abaixo-do-piso", resp=resp,
                              extra={**base, "caracteres_uteis": uteis, "encoding": d.get("encoding"),
                                     **({"sugestao": "--render"} if not render else {})})
        if not render and _RE_ROOT_VAZIO.search(d.get("html") or ""):
            raise _nao_achado(trab, url, estrategia, "pagina-depende-de-javascript", resp=resp,
                              extra={**base, "caracteres_uteis": uteis, "sugestao": "--render"})

        trab.guarda_derivado(n, md, "md")
        if d.get("vista") == "fit" and raw:
            p_raw = trab.guarda_derivado(n, raw, "raw.md")
            d.setdefault("derivados", {})["integral"] = {"arquivo": str(p_raw), "sha256": M.sha256_texto(raw)}

    html_meta = d.get("html") or ""
    avisos = acha_instrucoes(md) if md else []
    idioma = detecta_idioma(html_meta) if not eh_binario else "indeterminado"
    datapub = detecta_data_publicacao(html_meta) if not eh_binario else {"valor": None, "origem": "ausente"}
    sem_camada = d.get("sem_camada") or []
    if sem_camada:
        lista = ", ".join(str(x) for x in sem_camada[:8])
        if len(sem_camada) > 8:
            lista += f" +{len(sem_camada) - 8}"
        aviso = f"SEM CAMADA DE TEXTO p. {lista}"
    else:
        aviso = ("texto-curto: --render pode trazer mais" if (not render and tipo in TIPOS_HTML
                 and uteis < LIMIAR_TEXTO_CURTO) else None)

    imagens_coletadas = []
    if imagens and tipo in TIPOS_HTML:
        imagens_coletadas = _coleta_imagens_html(
            trab, n, html_meta, url_base=resp.url_final or url,
            coletor=_coleta, verifica=_verifica,
        )

    linha_dados = {
        "ato": "ler", "url": url, "url_final": resp.url_final, "status": resp.status,
        **base, "estrategia": estrategia, "encoding": d.get("encoding"), "vista": d.get("vista"),
        "caracteres_uteis": uteis, "derivados": d.get("derivados") or None,
        "idioma": idioma, "data_publicacao": datapub,
        "achado": ({"instrucao_em_pagina": avisos} if avisos else None),
        "binario": eh_binario,
        "bytes": len(resp.corpo),
        "nao_achado": False,
    }
    if imagens_coletadas:
        linha_dados["imagens"] = [img["n"] for img in imagens_coletadas]

    linha = trab.grava_linha(linha_dados)

    corpo = _recorte_bm25(md, foco) if (foco and md) else md
    saida = _retorno(n=n, url=url, resp=resp, sha=sha, bruto=str(p_bruto), tipo=tipo,
                     estrategia=estrategia, corpo=corpo, max_chars=max_chars, offset=offset,
                     idioma=idioma, datapub=datapub, avisos=avisos, encoding=d.get("encoding"),
                     uteis=uteis, aviso=aviso, manifesto=trab.ref_manifesto(linha),
                     binario=eh_binario, tamanho_bytes=len(resp.corpo), imagens=imagens_coletadas)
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
    """Grava a linha de não-achado e devolve a FalhaFonte que o ato levanta (exit 1).

    A linha leva `tipo` (vocabulário do manifesto); o envelope leva `tipo_real`, porque ali
    `tipo` é a invariante `dado` e `bin/pesquisar` espalha o `extra` por cima dele.
    """
    extra = {k: v for k, v in (extra or {}).items() if v is not None}
    campos = {"ato": "ler", "url": url, "estrategia": estrategia, "nao_achado": True, "causa": causa}
    if resp is not None:
        campos.update({"url_final": resp.url_final, "status": resp.status})
    campos.update(extra)
    linha = trab.grava_linha(campos)
    publico = {("tipo_real" if k == "tipo" else k): v for k, v in extra.items()}
    return FalhaFonte(causa, **{**publico, "url": url, "manifesto": trab.ref_manifesto(linha)})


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
    except Exception:  # noqa: BLE001 — pacote que não se abre segue sendo zip
        return "application/zip"


def _leitor_formato_casa(corpo: bytes, tipo: str) -> dict[str, Any]:
    """Texto de DOCX, XLSX, PPTX e EPUB pelo leitor do `ler_arquivo`, com uma marca por unidade."""
    formatos = _carrega_formatos()
    try:
        doc = formatos.abre(tipo, dados=corpo)
    except Exception as exc:  # pacote inválido ou bomba de compressão: vira falha com a causa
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

    # Veio de pesquisa/formatos.py com a extração do leitor para platafirma-leitor-escritor (#4515).
    caminho = Path(__file__).resolve().parent / "formatos.py"
    spec = importlib.util.spec_from_file_location("_leitura_formatos", caminho)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"leitor de formatos ausente: {caminho}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _leitor_pdf_formatos(corpo: bytes) -> dict[str, Any]:
    """Extrai texto de PDF pelo mesmo leitor do `ler_arquivo` (`pesquisa/formatos.py`)."""
    formatos = _carrega_formatos()
    try:
        doc = formatos.abre(formatos.PDF, dados=corpo)
    except ValueError as exc:
        raise _SemDerivado("pdf-cifrado", detalhe=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise _SemDerivado("pdf-invalido", detalhe=f"{type(exc).__name__}: {str(exc)[:160]}") from exc
    try:
        partes: list[str] = []
        sem_camada: list[int] = []
        for i in range(1, doc.n + 1):
            txt = doc.texto(i)
            if not txt.strip():
                sem_camada.append(i)
            partes.append(f"<!-- p. {i} -->\n{txt}" if txt else f"<!-- p. {i} -->\n")
        return {"md": "\n".join(partes).strip(), "paginas": doc.n, "sem_camada": sem_camada}
    finally:
        doc.fecha()


def _deriva_http(
    resp: Resposta,
    tipo: str,
    derivador: Derivador | None,
    *,
    leitor_pdf: LeitorPdf | None = None,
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
        res = (leitor_pdf or _leitor_pdf_formatos)(resp.corpo)
        paginas = int(res.get("paginas") or 0)
        sem_camada = list(res.get("sem_camada") or [])
        md = res.get("md") or ""
        if paginas == 0 or len(sem_camada) == paginas or not caracteres_uteis(md):
            raise _SemDerivado("pdf-sem-camada-de-texto", paginas=paginas)
        enc = {"decidido": "utf-8", "por": "pymupdf", "substituicoes": md.count("\ufffd")}
        return {"md": md, "vista": "pdf", "encoding": enc, "html": "", "binario": False, "sem_camada": sem_camada}
    if tipo in TIPOS_ESCRITORIO:
        res = _leitor_formato_casa(resp.corpo, tipo)
        md = res.get("md") or ""
        if not caracteres_uteis(md):
            raise _SemDerivado("formato-sem-texto", unidades=res.get("unidades"))
        enc = {"decidido": "utf-8", "por": "leitor-de-formatos", "substituicoes": md.count("�")}
        return {"md": md, "vista": "formato", "encoding": enc, "html": "", "binario": False}
    if tipo in TIPOS_BINARIOS_PERMITIDOS:
        return {"md": None, "vista": "binario", "encoding": None, "html": "", "binario": True}
    raise _SemDerivado(f"tipo-nao-permitido:{tipo}")


def _deriva_render(trab, n: int, url: str, renderizador: Renderizador | None, *,
                   relogio: Relogio | None = None, pronto: dict[str, Any] | None = None) -> dict[str, Any]:
    """`pronto` é o render que já rodou quando o HTTP foi barrado: não se abre o navegador duas vezes."""
    if pronto is not None:
        r = pronto
    else:
        relogio = relogio or Relogio()
        rend = renderizador or _renderizador_crawl4ai
        r = com_prazo(lambda: rend(url), relogio.resta(), onde="navegador")
    dom = r.get("dom") or ""
    derivados: dict[str, Any] = {}
    if dom:
        p = trab.guarda_derivado(n, dom, "dom.html")
        derivados["dom"] = {"arquivo": str(p), "sha256": M.sha256_texto(dom)}
    captura = r.get("captura")
    if captura:
        p = trab.derivado / f"{n}.captura.png"
        p.write_bytes(captura)
        derivados["captura"] = {"arquivo": str(p), "sha256": M.sha256_bytes(captura)}
    rede = r.get("rede")
    resumo_rede = None
    if rede:
        # O que a página pediu depois de carregar (#4457 t9): é onde mora a API que o site usa e
        # não expõe. O registro inteiro vai ao disco; o retorno leva só os pedidos de dado.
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
    """Uma linha por pedido de dado (xhr, fetch, script, documento): método, URL e como terminou.

    Imagem, fonte e folha de estilo ficam só no arquivo: não dizem de onde vem o conteúdo.
    """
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
    trab: "M.Trabalho",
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


def _retorno(*, n, url, resp, sha, bruto, tipo, estrategia, corpo, max_chars, offset, idioma,
             datapub, avisos, encoding, uteis, aviso, manifesto, binario=False, tamanho_bytes=None, imagens=None) -> dict[str, Any]:
    if binario:
        out = {
            "n": n, "url": url, "url_final": resp.url_final, "conteudo": None,
            "chars_total": 0, "truncado": False, "next_offset": None,
            "estrategia": estrategia, "status": resp.status, "sha256": sha, "tipo_real": tipo,
            "binario": True, "tamanho_bytes": tamanho_bytes if tamanho_bytes is not None else len(resp.corpo),
            "encoding": encoding, "caracteres_uteis": 0, "idioma": idioma,
            "data_publicacao": datapub, "avisos": avisos, "bruto": bruto, "manifesto": manifesto,
        }
    else:
        chars_total = len(corpo or "")
        janela = (corpo or "")[offset: offset + max_chars]
        truncado = (offset + max_chars) < chars_total
        out = {
            "n": n, "url": url, "url_final": resp.url_final, "conteudo": janela,
            "chars_total": chars_total, "truncado": truncado,
            "next_offset": (offset + max_chars) if truncado else None,
            "estrategia": estrategia, "status": resp.status, "sha256": sha, "tipo_real": tipo,
            "binario": False, "tamanho_bytes": tamanho_bytes if tamanho_bytes is not None else len(resp.corpo),
            "encoding": encoding, "caracteres_uteis": uteis, "idioma": idioma,
            "data_publicacao": datapub, "avisos": avisos, "bruto": bruto, "manifesto": manifesto,
        }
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
) -> Resposta:
    """GET com o corpo como veio. Redirecionamento à mão: cada salto passa pela guarda.

    `transport` é injetável (httpx.MockTransport) para a suíte testar este coletor sem rede.
    `prazo_s` limita o tempo total (conexão + redirecionamentos + leitura em stream) para que
    respostas lentas devolvam `FalhaFonte("timeout")` antes do corte TCP da porta MCP (DT #1379).
    """
    import httpx

    orcamento = TIMEOUT_S if prazo_s is None else max(0.0, float(prazo_s))
    if orcamento <= 0.0:
        raise FalhaFonte("timeout", prazo_s=0.0, onde="http", url_do_erro=url, sugestao=SUGESTAO_REDE)
    fim = time.monotonic() + orcamento
    saltos: list[dict[str, Any]] = []
    atual = url
    try:
        t_efetivo = min(TIMEOUT_S, orcamento)
        with httpx.Client(
            timeout=httpx.Timeout(t_efetivo, connect=min(CONEXAO_S, t_efetivo)),
            follow_redirects=False,
            transport=transport,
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
    """Markdown pelo gerador da Crawl4AI: função pura sobre o HTML já decodificado.

    O gerador devolve o erro como se fosse texto («Error in markdown generation: …»); aqui
    isso vira falha, nunca conteúdo.
    """
    import contextlib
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


def _renderizador_crawl4ai(url: str, *, esperar: str | None = None,
                           prazo_s: float | None = None, rede: bool = False) -> dict[str, Any]:
    """`--render`: browser da Crawl4AI. Crawl4AI é falador; stdout vai ao stderr (§2.2).

    `esperar` é um seletor CSS que o navegador espera aparecer antes de ler a página (#4457 t6):
    a busca interna do gov.br, por exemplo, monta os resultados depois do carregamento.
    """
    import asyncio
    import contextlib
    import sys

    with contextlib.redirect_stdout(sys.stderr):
        return asyncio.run(_renderiza_async(url, esperar=esperar, prazo_s=prazo_s, rede=rede))


def _timeout_da_pagina_ms(prazo_s: float | None) -> int:
    """O tempo do navegador sai do que sobra do prazo total, com folga para gravar e responder."""
    if prazo_s is None:
        return 30000
    return int(min(30.0, max(5.0, prazo_s - 3.0)) * 1000)


async def _renderiza_async(url: str, *, esperar: str | None = None,
                           prazo_s: float | None = None, rede: bool = False) -> dict[str, Any]:
    import base64

    from crawl4ai import AsyncWebCrawler, CrawlerRunConfig, DefaultMarkdownGenerator
    from crawl4ai.async_crawler_strategy import AsyncPlaywrightCrawlerStrategy
    from crawl4ai.content_filter_strategy import PruningContentFilter

    opcoes: dict[str, Any] = {"wait_for": f"css:{esperar}"} if esperar else {}
    if rede:
        opcoes["capture_network_requests"] = True
    cfg = CrawlerRunConfig(
        markdown_generator=DefaultMarkdownGenerator(content_filter=PruningContentFilter()),
        user_agent=M.UA, page_timeout=_timeout_da_pagina_ms(prazo_s), verbose=False,
        screenshot=True, **opcoes,
    )
    try:
        async with AsyncWebCrawler(crawler_strategy=AsyncPlaywrightCrawlerStrategy()) as crawler:
            r = await crawler.arun(url=url, config=cfg)
    except TimeoutError as exc:
        raise FalhaFonte("timeout", onde="navegador", detalhe=str(exc)[:200]) from exc
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        if "timeout" in type(exc).__name__.lower() or "timed out" in msg.lower():
            raise FalhaFonte("timeout", onde="navegador", detalhe=msg[:200]) from exc
        raise FalhaFonte(f"render:{type(exc).__name__}", detalhe=msg[:200]) from exc
    if not getattr(r, "success", True):
        erro_msg = (getattr(r, "error_message", "") or "")[:160]
        if "timeout" in erro_msg.lower() or "timed out" in erro_msg.lower():
            raise FalhaFonte("timeout", onde="navegador", detalhe=erro_msg)
        raise FalhaFonte("render-falhou", detalhe=erro_msg)
    md = r.markdown
    captura = getattr(r, "screenshot", None)
    return {
        "dom": r.html or "",
        "md_fit": getattr(md, "fit_markdown", None) or "",
        "md_raw": getattr(md, "raw_markdown", None) or str(md or ""),
        "captura": base64.b64decode(captura) if captura else None,
        "status": getattr(r, "status_code", None),
        "url_final": getattr(r, "redirected_url", None) or getattr(r, "url", None),
        "rede": getattr(r, "network_requests", None) if rede else None,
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
