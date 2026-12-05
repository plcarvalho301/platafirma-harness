"""Serviço HTTP isolado de pesquisa na conta pf-coleta (2026.4473.p2, r3, r4, r7, r12-r17, r22).

Único ponto de entrada entre a conta da casa (`claudinho`) e a conta isolada
(`pf-coleta`), ouvindo em `PF_PESQUISA_BIND` (padrão `10.250.0.2:8890`) dentro
do namespace `/run/netns/pf-coleta`.

Endpoints:
  GET  /saude
  POST /ato/<nome>
  GET|POST /custodia/<trabalho>/<arquivo>
  POST /citacoes
"""

from __future__ import annotations

import contextlib
import http.server
import json
import os
import re
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from . import (
    api_publica,
    bancada,
    citacoes as C,
    exportar as X,
    extrator,
    formatos,
    guarda,
    historico,
    lote,
    manifesto as M,
    memoria as MEM,
    percorrer as P,
    resolvedores,
    searxng,
)
from .envelope import FalhaFonte, UsoInvalido, envelope
from .prazo import Relogio

BIND_PADRAO = "10.250.0.2:8890"
DEPOSITO_PADRAO = "/srv/platafirma/coleta/deposito"
LOG_CONEXOES_PADRAO = "/run/pf-coleta-pesquisa/conexoes.jsonl"
_MAX_CORPO_HTTP = 8 * 1024 * 1024
_RE_TRABALHO_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_RE_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_VERSAO_CURTA_LEN = 7
_VERSAO_DESCONHECIDA = "desconhecida"
_ATOS_SERVICO = frozenset(
    {
        "consultar",
        "resolver",
        "ler",
        "percorrer",
        "coletar",
        "historico",
        "manifesto",
        "exportar",
        "citacoes",
        "api",
        "saude",
        "bancada",
        "publicar-lote",
    }
)


def _resolver_versao_servida() -> str:
    """Resolve a versão servida uma única vez na partida do processo (2026.4473.r26)."""
    env_versao = (os.environ.get("PF_PESQUISA_VERSAO") or "").strip()
    if env_versao:
        return env_versao
    raiz = Path(__file__).resolve().parent.parent
    if _RE_SHA40.fullmatch(raiz.name):
        return raiz.name
    try:
        cp = subprocess.run(
            ["git", "-C", str(raiz), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        cand = cp.stdout.strip()
        if cp.returncode == 0 and _RE_SHA40.fullmatch(cand):
            return cand
    except (OSError, subprocess.SubprocessError):
        pass
    return _VERSAO_DESCONHECIDA


def _validar_slug_trabalho(bruto: str | None) -> str:
    slug = M.slug_trabalho(bruto)
    if not _RE_TRABALHO_OK.fullmatch(slug) or ".." in slug:
        raise UsoInvalido("trabalho-invalido")
    return slug


def _parsear_bind(bind: str) -> tuple[str, int]:
    bruto = (bind or BIND_PADRAO).strip()
    host, sep, porta_s = bruto.rpartition(":")
    if not sep or not host or not porta_s.isdigit():
        raise ValueError(f"PF_PESQUISA_BIND inválido: {bind!r}")
    return host, int(porta_s)


def _ler_linhas_manifesto_existente(raiz: Path, slug: str) -> list[dict[str, Any]]:
    arq = raiz / slug / "MANIFESTO.jsonl"
    if not arq.is_file():
        return []
    out: list[dict[str, Any]] = []
    for ln in arq.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if ln:
            out.append(json.loads(ln))
    return out


def _fetch_searxng_guardado(
    base_url: str,
    caminho: str,
    params: dict[str, Any] | None,
    *,
    trab: M.Trabalho | None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    url = base_url.rstrip("/") + caminho
    if params:
        url = f"{url}?{urlencode(params)}"
    try:
        status, corpo, _, _ = guarda.buscar_url_guardada(
            url,
            headers={"Accept": "application/json", "User-Agent": M.UA},
            timeout=timeout,
            excecoes=guarda.excecoes_metabusca(base_url),
            registrar_conexao=trab.grava_conexao if trab is not None else None,
            trabalho=trab.slug if trab is not None else "-",
        )
    except guarda.UrlRecusada as rec:
        raise FalhaFonte(f"guarda-de-rede:{rec.causa}") from rec
    except Exception as exc:
        raise FalhaFonte(f"searxng-fora:{type(exc).__name__}") from exc
    if not (200 <= status < 300):
        raise FalhaFonte(f"searxng-status-{status}")
    try:
        return json.loads(corpo.decode("utf-8", "replace"))
    except ValueError as exc:
        raise FalhaFonte("searxng-json-invalido") from exc


def _checar_chromium_disponivel() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, chromium_sandbox=True)
            browser.close()
        return True
    except Exception:
        return False


def _executar_saude(srv: ServidorPesquisa, trab: M.Trabalho | None = None) -> dict[str, Any]:
    base_url = srv.searxng_url
    t0 = time.monotonic()
    config_ok = False
    try:
        cfg_data = _fetch_searxng_guardado(base_url, "/config", None, trab=trab, timeout=5.0)
        config_ok = isinstance(cfg_data, dict) and bool(cfg_data.get("engines"))
    except FalhaFonte:
        config_ok = False

    ok: set[str] = set()
    falha: set[str] = set()
    causas: list[str] = []

    def _sonda(cat: str) -> tuple[str, dict[str, Any]]:
        res = searxng.consultar(
            "platafirma sonda saude",
            k=1,
            categoria=cat,
            fetch=lambda b, p: _fetch_searxng_guardado(b, "/search", p, trab=trab, timeout=8.0),
            fetch_config=lambda b, _p: _fetch_searxng_guardado(b, "/config", None, trab=trab, timeout=5.0),
        )
        return cat, res

    with ThreadPoolExecutor(max_workers=len(searxng.CATEGORIAS)) as ex:
        futs = {ex.submit(_sonda, c): c for c in searxng.CATEGORIAS}
        for fut in as_completed(futs):
            try:
                _, res = fut.result()
                ok.update(res.get("engines_ok") or [])
                falha.update(res.get("engines_falha") or [])
            except FalhaFonte as exc:
                causas.append(f"{futs[fut]}:{exc.causa}")

    latencia_ms = int((time.monotonic() - t0) * 1000)
    engines_ok = sorted(ok)
    engines_total = len(ok | falha)
    causa = "; ".join(causas) if (not ok and not config_ok and causas) else None
    ocr_info = formatos.verificar_ocr_disponivel()
    chromium_ok = _checar_chromium_disponivel()
    searxng_ativo = config_ok or bool(engines_ok)
    saudavel = bool(causa is None and searxng_ativo and ocr_info.get("disponivel") and chromium_ok)
    versao = getattr(srv, "versao_servida", _VERSAO_DESCONHECIDA) or _VERSAO_DESCONHECIDA
    versao_curta = versao[:_VERSAO_CURTA_LEN] if versao != _VERSAO_DESCONHECIDA else _VERSAO_DESCONHECIDA
    iniciado_em = getattr(srv, "iniciado_em", None)
    return envelope(
        "saude",
        trab.slug if trab else "-",
        saudavel=saudavel,
        versao=versao,
        versao_curta=versao_curta,
        iniciado_em=iniciado_em,
        searxng_ativo=searxng_ativo,
        engines_ok=engines_ok,
        engines_total=engines_total,
        latencia_ms=latencia_ms,
        searxng_url=base_url,
        chromium=chromium_ok,
        ocr=ocr_info,
        causa=causa,
    )


def _confinar_caminho_custodia(raiz: Path, trabalho: str, arquivo_rel: str) -> Path:
    slug = _validar_slug_trabalho(trabalho)
    rel_limpo = (arquivo_rel or "").strip().lstrip("/")
    if not rel_limpo or "\x00" in rel_limpo:
        raise UsoInvalido("caminho-custodia-invalido")
    partes = PurePosixPath(rel_limpo).parts
    if not partes or any(p in ("", ".", "..") for p in partes):
        raise UsoInvalido("caminho-custodia-invalido")

    base = raiz.resolve()
    cand = (base / slug).joinpath(*partes)
    real = Path(os.path.realpath(cand))
    try:
        real.relative_to(base / slug)
    except ValueError as exc:
        raise UsoInvalido("fora-da-custodia-de-pesquisa") from exc
    if not real.is_file():
        raise FalhaFonte("bruto-inexistente", caminho=f"pesquisa:{slug}/{rel_limpo}")
    return real


def _ler_custodia_remota(
    raiz: Path,
    trabalho: str,
    arquivo_rel: str,
    opcoes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    real = _confinar_caminho_custodia(raiz, trabalho, arquivo_rel)
    opc = opcoes or {}
    chave = f"pesquisa:{trabalho}/{arquivo_rel.lstrip('/')}"

    cabeca = real.read_bytes()[:8]
    eh_pdf = cabeca.startswith(b"%PDF-") or real.suffix.lower() == ".pdf"
    modo = opc.get("modo") or "texto"
    if eh_pdf and modo == "texto":
        try:
            pdf_res = formatos.extrair_pdf_isolado(
                real.read_bytes(),
                paginas=opc.get("paginas"),
            )
        except formatos.ErroLeituraPdf as exc:
            raise FalhaFonte(exc.causa, caminho=chave, **exc.extra) from exc
        res_pdf: dict[str, Any] = {
            "conteudo": pdf_res.get("md") or "",
            "paginas": pdf_res.get("paginas"),
            "sem_camada": pdf_res.get("sem_camada") or [],
            "ocr": pdf_res.get("ocr"),
        }
        return envelope("ler", trabalho, custodia=True, chave=chave, resultado=res_pdf)

    lib_dir = str(Path(__file__).resolve().parents[1] / "lib")
    if lib_dir not in sys.path:
        sys.path.insert(0, lib_dir)
    from cliente_io.fatiar import le

    kw: dict[str, Any] = {"modo": modo}
    for campo_str in ("linhas", "paginas", "encoding"):
        if opc.get(campo_str) not in (None, ""):
            kw[campo_str] = str(opc[campo_str])
    if opc.get("offset") not in (None, "", 0, "0"):
        kw["offset"] = int(opc["offset"])
    if opc.get("max_bytes") not in (None, ""):
        kw["max_bytes"] = int(opc["max_bytes"])
    if opc.get("inteiro"):
        kw["inteiro"] = True
    if opc.get("dpi") not in (None, ""):
        kw["dpi"] = int(opc["dpi"])

    res = le(real, **kw)
    if "erro" in res or res.get("recusado"):
        msg = str(res.get("erro") or res.get("falta") or "leitura-recusada")
        if int(res.get("exit_code") or 2) == 2:
            raise UsoInvalido(msg)
        raise FalhaFonte(msg, caminho=chave)
    return envelope("ler", trabalho, custodia=True, chave=chave, resultado=res)


def _obter_memoria(srv: ServidorPesquisa, trab: M.Trabalho) -> MEM.RegistroTrabalho:
    linhas = trab.linhas() if trab.custodia else None
    return srv.memoria.obter(trab.slug, linhas_manifesto=linhas)


def _executar_consultar(
    srv: ServidorPesquisa,
    dados: dict[str, Any],
    trab: M.Trabalho,
    reg_mem: MEM.RegistroTrabalho,
) -> dict[str, Any]:
    consulta = str(dados.get("consulta") or "").strip()
    if not consulta:
        raise UsoInvalido("consulta-vazia")
    k = int(dados.get("k", 8))
    categoria = str(dados.get("categoria") or "geral")
    desde = int(dados["desde"]) if dados.get("desde") not in (None, "") else None
    idioma = str(dados.get("idioma") or "auto")
    pagina_bruta = dados.get("pagina", 1)
    pagina = int(pagina_bruta) if isinstance(pagina_bruta, int) and not isinstance(pagina_bruta, bool) else pagina_bruta
    incluir = dados.get("incluir_dominios") or []
    excluir = dados.get("excluir_dominios") or []
    try:
        r = searxng.consultar(
            consulta,
            k=k,
            categoria=categoria,
            desde=desde,
            idioma=idioma,
            pagina=pagina,
            incluir_dominios=incluir,
            excluir_dominios=excluir,
            memoria=reg_mem,
            fetch=lambda _b, p: _fetch_searxng_guardado(srv.searxng_url, "/search", p, trab=trab),
            fetch_config=lambda _b, _p: _fetch_searxng_guardado(
                srv.searxng_url, "/config", None, trab=trab, timeout=5.0
            ),
        )
    except FalhaFonte as exc:
        linha = trab.grava_linha(
            {
                "ato": "consultar",
                "consulta": consulta,
                "alvo": consulta,
                "categoria": categoria,
                "pagina": pagina,
                "incluir_dominios": list(incluir),
                "excluir_dominios": list(excluir),
                "urls_canonicas": [],
                "repetidos": 0,
                "nao_achado": True,
                "falha": True,
                "causa": exc.causa,
                "engines_ok": [],
                "engines_vivos": exc.extra.get("engines_vivos"),
                "engines_falha": exc.extra.get("engines_falha", []),
            }
        )
        extra = dict(exc.extra)
        extra["alvo"] = consulta
        extra["conexoes"] = trab.conexoes()
        ref = trab.ref_manifesto(linha)
        if ref is not None:
            extra["manifesto"] = ref
        raise FalhaFonte(exc.causa, **extra) from exc

    resultados = r["resultados"]
    linha = trab.grava_linha(
        {
            "ato": "consultar",
            "consulta": consulta,
            "alvo": consulta,
            "categoria": categoria,
            "pagina": r["pagina"],
            "incluir_dominios": r["incluir_dominios"],
            "excluir_dominios": r["excluir_dominios"],
            "urls_canonicas": r["urls_canonicas"],
            "repetidos": r["repetidos"],
            "status": 200,
            "nao_achado": not bool(resultados),
            "resultados": len(resultados),
            "engines_ok": r["engines_ok"],
            "engines_vivos": r.get("engines_vivos"),
            "engines_falha": r["engines_falha"],
        }
    )
    extra_ok: dict[str, Any] = {
        "custodia": trab.custodia,
        "conexoes": trab.conexoes(),
    }
    if categoria == "codigo":
        extra_ok["dica"] = (
            "codigo consulta repositório, pacote e pergunta-e-resposta; documentação oficial de "
            "ferramenta sai por --cat geral, ou por `ler` direto no site dela"
        )
    ref = trab.ref_manifesto(linha)
    if ref is not None:
        extra_ok["manifesto"] = ref
    return envelope(
        "consultar",
        trab.slug,
        consulta=consulta,
        categoria=categoria,
        pagina=r["pagina"],
        incluir_dominios=r["incluir_dominios"],
        excluir_dominios=r["excluir_dominios"],
        repetidos=r["repetidos"],
        resultados=resultados,
        engines_ok=r["engines_ok"],
        engines_vivos=r.get("engines_vivos"),
        engines_falha=r["engines_falha"],
        **extra_ok,
    )


def _executar_api(
    dados: dict[str, Any],
    trab: M.Trabalho,
    reg_mem: MEM.RegistroTrabalho,
) -> dict[str, Any]:
    acao = str(dados.get("acao") or "").strip().lower()
    if acao == "listar":
        res_list = api_publica.listar_endpoints()
        return envelope("api", trab.slug, acao="listar", **res_list)
    if acao == "consultar":
        ep_id = str(dados.get("id") or dados.get("endpoint") or "").strip()
        try:
            res = api_publica.consultar_endpoint(
                ep_id,
                trab,
                consulta=dados.get("consulta"),
                filtro=dados.get("filtro"),
                variaveis=dados.get("variaveis"),
                url_livre=dados.get("url"),
                max_chars=int(dados.get("max_chars", api_publica.MAX_CHARS_PADRAO)),
                offset=int(dados.get("offset", 0)),
                custodia=trab.custodia,
                opcoes=api_publica.OpcoesExecucaoApi(memoria=reg_mem, relogio=Relogio()),
            )
        except FalhaFonte as exc:
            extra = {**exc.extra, "conexoes": trab.conexoes(), "custodia": trab.custodia}
            raise FalhaFonte(exc.causa, **extra) from exc
        return envelope("api", trab.slug, acao="consultar", conexoes=trab.conexoes(), **res)
    raise UsoInvalido(f"acao-api-desconhecida:{acao or 'vazia'}")


def _executar_resolver(dados: dict[str, Any], trab: M.Trabalho) -> dict[str, Any]:
    tipo = str(dados.get("tipo") or "").strip()
    ident = str(dados.get("identificador") or "").strip()
    if not tipo or not ident:
        raise UsoInvalido("tipo-ou-identificador-ausente")
    completo = bool(dados.get("completo", False))
    alvo = f"{tipo}:{ident}"
    try:
        r = resolvedores.resolver(
            tipo,
            ident,
            completo=completo,
            registrar_conexao=trab.grava_conexao,
            trabalho=trab.slug,
        )
    except FalhaFonte as exc:
        linha = trab.grava_linha(
            {
                "ato": "resolver",
                "tipo": tipo,
                "identificador": ident,
                "alvo": alvo,
                "url": exc.extra.get("url"),
                "resolvedor": exc.extra.get("resolvedor"),
                "nao_achado": True,
                "falha": True,
                "causa": exc.causa,
            }
        )
        extra = dict(exc.extra)
        extra.setdefault("alvo", alvo)
        extra["conexoes"] = trab.conexoes()
        ref = trab.ref_manifesto(linha)
        if ref is not None:
            extra["manifesto"] = ref
        raise FalhaFonte(exc.causa, **extra) from exc

    if r["resolvido"]:
        sha = M.sha256_bytes(r["bruto_bytes"] or b"")
        linha_reg: dict[str, Any] = {
            "ato": "resolver",
            "tipo": tipo,
            "identificador": ident,
            "alvo": alvo,
            "url": r["url"],
            "status": r["status"],
            "sha256": sha,
            "resolvedor": r["resolvedor"],
            "nao_achado": False,
        }
        if trab.custodia:
            n = trab.proximo_n()
            trab.guarda_bruto(n, r["bruto_bytes"] or b"", "json")
            trab.guarda_derivado(n, json.dumps(r["registro"], ensure_ascii=False, indent=2), "json")
            linha_reg["n"] = n
            linha_reg["bruto"] = str(trab.bruto / f"{n}.json")
        linha = trab.grava_linha(linha_reg)
        payload_reg = (
            {"resumo": r["resumo"]}
            if not completo and r.get("resumo") is not None
            else {"registro": r["registro"]}
        )
        out_extra: dict[str, Any] = {"custodia": trab.custodia, "conexoes": trab.conexoes()}
        ref = trab.ref_manifesto(linha)
        if ref is not None:
            out_extra["manifesto"] = ref
        if "n" in linha_reg:
            out_extra["n"] = linha_reg["n"]
        return envelope(
            "resolver",
            trab.slug,
            tipo=tipo,
            identificador=ident,
            resolvido=True,
            resolvedor=r["resolvedor"],
            status=r["status"],
            sha256=sha,
            **payload_reg,
            **out_extra,
        )

    linha = trab.grava_linha(
        {
            "ato": "resolver",
            "tipo": tipo,
            "identificador": ident,
            "alvo": alvo,
            "url": r["url"],
            "status": r["status"],
            "nao_achado": True,
            "resolvedor": r["resolvedor"],
        }
    )
    out_na: dict[str, Any] = {"custodia": trab.custodia, "conexoes": trab.conexoes()}
    ref = trab.ref_manifesto(linha)
    if ref is not None:
        out_na["manifesto"] = ref
    return envelope(
        "resolver",
        trab.slug,
        tipo=tipo,
        identificador=ident,
        resolvido=False,
        resolvedor=r["resolvedor"],
        status=r["status"],
        **out_na,
    )


def _executar_ler(
    srv: ServidorPesquisa,
    dados: dict[str, Any],
    trab: M.Trabalho,
    cota: extrator.CotaNavegador,
    reg_mem: MEM.RegistroTrabalho,
) -> dict[str, Any]:
    alvo = str(dados.get("url") or dados.get("alvo") or "").strip()
    if not alvo:
        raise UsoInvalido("url-ausente")
    if alvo.startswith("pesquisa:"):
        resto = alvo.split(":", 1)[1].strip("/")
        slug_c, sep, arq_c = resto.partition("/")
        if not sep or not slug_c or not arq_c:
            raise UsoInvalido("chave-custodia-incompleta")
        return _ler_custodia_remota(srv.raiz_deposito, slug_c, arq_c, dados)

    render = bool(dados.get("render")) or bool(dados.get("esperar")) or bool(dados.get("rede"))
    try:
        r = extrator.ler(
            alvo,
            trab,
            foco=dados.get("foco"),
            render=render,
            max_chars=int(dados.get("max_chars", 6000)),
            offset=int(dados.get("offset", 0)),
            imagens=bool(dados.get("imagens", False)),
            integral=bool(dados.get("integral", False)),
            esperar=dados.get("esperar"),
            rede=bool(dados.get("rede", False)),
            custodia=trab.custodia,
            paginas=dados.get("paginas"),
            proxy_local=srv.proxy,
            registrar_conexao=trab.grava_conexao,
            cota_navegador=cota,
            memoria=reg_mem,
        )
    except FalhaFonte as exc:
        extra = {**exc.extra, "conexoes": trab.conexoes(), "custodia": trab.custodia}
        raise FalhaFonte(exc.causa, **extra) from exc
    return envelope("ler", trab.slug, conexoes=trab.conexoes(), **r)


def _executar_coletar(
    srv: ServidorPesquisa,
    dados: dict[str, Any],
    trab: M.Trabalho,
    cota: extrator.CotaNavegador,
    reg_mem: MEM.RegistroTrabalho,
) -> dict[str, Any]:
    urls = dados.get("urls")
    if not isinstance(urls, list) or not urls:
        raise UsoInvalido("urls-ausentes")
    imagens = bool(dados.get("imagens", False))

    def _um(u: str) -> dict[str, Any]:
        try:
            r = extrator.ler(
                str(u),
                trab,
                foco=None,
                render=False,
                max_chars=0,
                offset=0,
                imagens=imagens,
                custodia=True,
                proxy_local=srv.proxy,
                registrar_conexao=trab.grava_conexao,
                cota_navegador=cota,
                memoria=reg_mem,
            )
            item: dict[str, Any] = {
                "url": str(u),
                "n": r.get("n"),
                "sha256": r["sha256"],
                "status": r["status"],
                "tipo_real": r.get("tipo_real"),
                "binario": r.get("binario", False),
                "ok": True,
            }
            if r.get("imagens"):
                item["imagens"] = r["imagens"]
            if r.get("segunda_tentativa"):
                item["segunda_tentativa"] = r["segunda_tentativa"]
            if r.get("quase_duplicata_de") is not None:
                item["quase_duplicata_de"] = r["quase_duplicata_de"]
            return item
        except FalhaFonte as exc:
            item_err: dict[str, Any] = {"url": str(u), "ok": False, "causa": exc.causa}
            sug = exc.extra.get("sugestao")
            if sug:
                item_err["sugestao"] = "ler <url> --render" if sug == "--render" else sug
            if exc.extra.get("segunda_tentativa"):
                item_err["segunda_tentativa"] = exc.extra["segunda_tentativa"]
            return item_err

    with contextlib.redirect_stdout(sys.stderr), ThreadPoolExecutor(max_workers=4) as ex:
        colhidos = list(ex.map(_um, urls))
    return envelope(
        "coletar",
        trab.slug,
        custodia=True,
        coletados=colhidos,
        total=len(colhidos),
        manifesto={"arquivo": str(trab.manifesto)},
        conexoes=trab.conexoes(),
    )


def _executar_percorrer(
    srv: ServidorPesquisa,
    dados: dict[str, Any],
    trab: M.Trabalho,
    cota: extrator.CotaNavegador,
    reg_mem: MEM.RegistroTrabalho,
) -> dict[str, Any]:
    semente = str(dados.get("semente") or "").strip()
    if not semente:
        raise UsoInvalido("semente-ausente")
    cfg = P.ConfigPercurso(
        semente=semente,
        dominios=tuple(dados.get("dominios") or ()),
        profundidade_max=int(dados.get("profundidade", P.PROFUNDIDADE_PADRAO)),
        teto=int(dados.get("teto", P.TETO_PADRAO)),
        intervalo_s=float(dados.get("intervalo", P.INTERVALO_PADRAO_S)),
    )
    opcoes_rede = P.OpcoesRede(proxy_local=srv.proxy, cota_navegador=cota, memoria=reg_mem)
    r = P.percorrer(cfg, trab, opcoes_rede=opcoes_rede)
    return envelope("percorrer", trab.slug, custodia=True, conexoes=trab.conexoes(), **r)


def _executar_historico(
    srv: ServidorPesquisa,
    dados: dict[str, Any],
    trab: M.Trabalho,
    cota: extrator.CotaNavegador,
    reg_mem: MEM.RegistroTrabalho,
) -> dict[str, Any]:
    url = str(dados.get("url") or "").strip()
    if not url:
        raise UsoInvalido("url-ausente")
    if dados.get("salvar"):
        try:
            historico.salvar(url)
        except FalhaFonte as exc:
            linha = trab.grava_linha(
                {
                    "ato": "historico",
                    "url": url,
                    "alvo": url,
                    "nao_achado": True,
                    "falha": True,
                    "causa": exc.causa,
                }
            )
            extra = {**exc.extra, "conexoes": trab.conexoes(), "custodia": trab.custodia}
            ref = trab.ref_manifesto(linha)
            if ref is not None:
                extra["manifesto"] = ref
            raise FalhaFonte(exc.causa, **extra) from exc

    em = dados.get("em")
    if em:
        alvo_wayback = historico.url_captura(url, str(em))
        try:
            r = extrator.ler(
                alvo_wayback,
                trab,
                foco=dados.get("foco"),
                render=False,
                max_chars=int(dados.get("max_chars", 6000)),
                offset=int(dados.get("offset", 0)),
                integral=bool(dados.get("integral", False)),
                custodia=trab.custodia,
                paginas=dados.get("paginas"),
                proxy_local=srv.proxy,
                registrar_conexao=trab.grava_conexao,
                cota_navegador=cota,
                memoria=reg_mem,
            )
        except FalhaFonte as exc:
            extra = {**exc.extra, "conexoes": trab.conexoes(), "custodia": trab.custodia}
            raise FalhaFonte(exc.causa, **extra) from exc
        r["origem"] = "arquivo"
        r["url_arquivo"] = r.pop("url", alvo_wayback)
        return envelope("historico", trab.slug, url=url, em=str(em), conexoes=trab.conexoes(), **r)

    try:
        r_caps = historico.capturas(
            url,
            registrar_conexao=trab.grava_conexao,
            trabalho=trab.slug,
        )
    except FalhaFonte as exc:
        linha = trab.grava_linha(
            {
                "ato": "historico",
                "url": url,
                "alvo": url,
                "nao_achado": True,
                "falha": True,
                "causa": exc.causa,
            }
        )
        extra = {**exc.extra, "alvo": url, "conexoes": trab.conexoes(), "custodia": trab.custodia}
        ref = trab.ref_manifesto(linha)
        if ref is not None:
            extra["manifesto"] = ref
        raise FalhaFonte(exc.causa, **extra) from exc

    linha = trab.grava_linha(
        {
            "ato": "historico",
            "url": url,
            "alvo": url,
            "status": 200,
            "resultado": r_caps["total"],
            **({"nao_achado": True} if not r_caps["total"] else {}),
        }
    )
    out_h: dict[str, Any] = {"custodia": trab.custodia, "conexoes": trab.conexoes()}
    ref = trab.ref_manifesto(linha)
    if ref is not None:
        out_h["manifesto"] = ref
    return envelope("historico", trab.slug, url=url, **r_caps, **out_h)


def _executar_manifesto(srv: ServidorPesquisa, dados: dict[str, Any], slug: str) -> dict[str, Any]:
    linhas = _ler_linhas_manifesto_existente(srv.raiz_deposito, slug)
    arq = srv.raiz_deposito / slug / "MANIFESTO.jsonl"
    env = envelope("manifesto", slug, linhas=linhas, total=len(linhas), arquivo=str(arq))
    if dados.get("md"):
        env["_md"] = M.render_md(slug, linhas)
    return env


def _executar_citacoes(srv: ServidorPesquisa, dados: dict[str, Any], slug: str) -> dict[str, Any]:
    texto = dados.get("texto_relatorio")
    if not isinstance(texto, str):
        raise UsoInvalido("texto-relatorio-ausente")
    pasta = srv.raiz_deposito / slug
    trab = M.Trabalho(slug, raiz=srv.raiz_deposito, custodia=pasta.is_dir())
    res = C.citacoes_texto(texto, trab)
    origem = str(dados.get("relatorio") or "<corpo>")
    return envelope("citacoes", slug, ok=not res["reprovou"], relatorio=origem, **res)


def _executar_bancada(dados: dict[str, Any], slug: str) -> dict[str, Any]:
    res = bancada.executar_comando(
        dados.get("comando"),  # type: ignore[arg-type]
        trabalho=slug,
        timeout_s=dados.get("timeout_s", bancada.TIMEOUT_PADRAO_S),
        max_bytes=dados.get("max_bytes", bancada.MAX_BYTES_PADRAO),
    )
    return envelope("bancada", slug, **res)


def _executar_publicar_lote(srv: ServidorPesquisa, slug: str) -> dict[str, Any]:
    res = lote.publicar_lote(
        srv.raiz_deposito,
        slug,
        dir_troca=srv.dir_troca,
        chave_privada=srv.chave_privada,
        estado_lote=srv.estado_lote,
    )
    return envelope("publicar-lote", slug, **res)


def despachar_ato(srv: ServidorPesquisa, nome: str, dados: dict[str, Any]) -> dict[str, Any]:
    """Despacha um ato de pesquisa no serviço isolado."""
    if nome not in _ATOS_SERVICO:
        raise UsoInvalido(f"ato-desconhecido:{nome}")
    if nome == "saude":
        return _executar_saude(srv)

    slug = _validar_slug_trabalho(dados.get("trabalho"))
    if nome == "manifesto":
        return _executar_manifesto(srv, dados, slug)
    if nome == "citacoes":
        return _executar_citacoes(srv, dados, slug)
    if nome == "bancada":
        return _executar_bancada(dados, slug)
    if nome == "publicar-lote":
        return _executar_publicar_lote(srv, slug)
    if nome == "exportar":
        trab_exp = M.Trabalho(slug, raiz=srv.raiz_deposito, custodia=False, log_conexoes=srv.log_conexoes)
        if dados.get("juntar"):
            X.juntar(trab_exp, str(dados["juntar"]), dados.get("rotulo"), dados.get("excluir"))
        X.exportar(trab_exp, dados.get("rotulo"), dados.get("excluir"))
        raise FalhaFonte("mediawiki-nao-implantada")

    custodia = True if nome in ("coletar", "percorrer") else bool(dados.get("custodia", False))
    trab = M.Trabalho(
        slug,
        raiz=srv.raiz_deposito,
        custodia=custodia,
        log_conexoes=srv.log_conexoes,
    )
    reg_mem = _obter_memoria(srv, trab)
    cota = extrator.CotaNavegador()
    if nome == "consultar":
        return _executar_consultar(srv, dados, trab, reg_mem)
    if nome == "api":
        return _executar_api(dados, trab, reg_mem)
    if nome == "resolver":
        return _executar_resolver(dados, trab)
    if nome == "ler":
        return _executar_ler(srv, dados, trab, cota, reg_mem)
    if nome == "coletar":
        return _executar_coletar(srv, dados, trab, cota, reg_mem)
    if nome == "percorrer":
        return _executar_percorrer(srv, dados, trab, cota, reg_mem)
    if nome == "historico":
        return _executar_historico(srv, dados, trab, cota, reg_mem)
    raise UsoInvalido(f"ato-desconhecido:{nome}")


class _HandlerPesquisa(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        msg = format % args
        sys.stderr.write(f"[pf-coleta-pesquisa] {self.address_string()} {msg}\n")

    def _enviar_json(self, status: int, corpo: dict[str, Any]) -> None:
        raw = (json.dumps(corpo, ensure_ascii=False) + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)

    def _ler_json_body(self) -> dict[str, Any]:
        tam_s = self.headers.get("Content-Length") or "0"
        if not tam_s.isdigit():
            raise UsoInvalido("content-length-invalido")
        tam = int(tam_s)
        if tam > _MAX_CORPO_HTTP:
            raise UsoInvalido("corpo-requisicao-acima-do-teto")
        if tam == 0:
            return {}
        bruto = self.rfile.read(tam)
        try:
            dados = json.loads(bruto.decode("utf-8"))
        except (ValueError, UnicodeError) as exc:
            raise UsoInvalido("json-invalido") from exc
        if not isinstance(dados, dict):
            raise UsoInvalido("corpo-deve-ser-objeto-json")
        return dados

    def _tratar_erro(self, ato: str, trabalho: str, exc: Exception) -> None:
        if isinstance(exc, UsoInvalido):
            self._enviar_json(400, envelope(ato, trabalho, ok=False, causa=exc.causa))
            return
        if isinstance(exc, FalhaFonte):
            if exc.causa == "bruto-inexistente":
                status = 404
            elif exc.causa == "bancada-indisponivel":
                status = 503
            else:
                status = 422
            self._enviar_json(status, envelope(ato, trabalho, ok=False, causa=exc.causa, **exc.extra))
            return
        self._enviar_json(
            500,
            envelope(ato, trabalho, ok=False, causa=f"erro-interno:{type(exc).__name__}", detalhe=str(exc)[:200]),
        )

    def _tratar_custodia(self, caminho: str, query: str, corpo: dict[str, Any] | None = None) -> None:
        resto = unquote(caminho[len("/custodia/") :]).lstrip("/")
        slug, sep, arq_rel = resto.partition("/")
        if not sep or not slug or not arq_rel:
            self._enviar_json(400, envelope("ler", "-", ok=False, causa="chave-custodia-incompleta"))
            return
        opcoes: dict[str, Any] = {}
        for k, vals in parse_qs(query).items():
            if vals:
                opcoes[k] = vals[-1]
        if opcoes.get("inteiro") in ("1", "true", "True"):
            opcoes["inteiro"] = True
        elif "inteiro" in opcoes:
            opcoes["inteiro"] = False
        if corpo:
            opcoes.update(corpo)
        srv: ServidorPesquisa = self.server  # type: ignore[assignment]
        try:
            env = _ler_custodia_remota(srv.raiz_deposito, slug, arq_rel, opcoes)
            self._enviar_json(200, env)
        except Exception as exc:
            self._tratar_erro("ler", slug, exc)

    def do_GET(self) -> None:  # noqa: N802
        partes = urlsplit(self.path)
        srv: ServidorPesquisa = self.server  # type: ignore[assignment]
        if partes.path == "/saude":
            try:
                self._enviar_json(200, _executar_saude(srv))
            except Exception as exc:
                self._tratar_erro("saude", "-", exc)
            return
        if partes.path.startswith("/custodia/"):
            self._tratar_custodia(partes.path, partes.query)
            return
        self._enviar_json(404, envelope("servico", "-", ok=False, causa="rota-inexistente"))

    def do_POST(self) -> None:  # noqa: N802
        partes = urlsplit(self.path)
        srv: ServidorPesquisa = self.server  # type: ignore[assignment]
        if partes.path == "/citacoes":
            trabalho = "-"
            try:
                dados = self._ler_json_body()
                trabalho = str(dados.get("trabalho") or "-")
                env = despachar_ato(srv, "citacoes", dados)
                self._enviar_json(200, env)
            except Exception as exc:
                self._tratar_erro("citacoes", trabalho, exc)
            return
        if partes.path.startswith("/custodia/"):
            try:
                corpo = self._ler_json_body()
            except Exception as exc:
                self._tratar_erro("ler", "-", exc)
                return
            self._tratar_custodia(partes.path, partes.query, corpo)
            return
        if partes.path.startswith("/ato/"):
            nome = unquote(partes.path[len("/ato/") :]).strip("/")
            trabalho = "-"
            try:
                dados = self._ler_json_body()
                trabalho = str(dados.get("trabalho") or "-")
                env = despachar_ato(srv, nome, dados)
                self._enviar_json(200, env)
            except Exception as exc:
                self._tratar_erro(nome or "servico", trabalho, exc)
            return
        self._enviar_json(404, envelope("servico", "-", ok=False, causa="rota-inexistente"))


class ServidorPesquisa(http.server.ThreadingHTTPServer):
    """Servidor HTTP com pool de threads, memória por trabalho e proxy local da guarda."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        endereco: tuple[str, int],
        *,
        raiz_deposito: Path | None = None,
        log_conexoes: Path | None = None,
        searxng_url: str | None = None,
        dir_troca: Path | None = None,
        chave_privada: Path | None = None,
        estado_lote: Path | None = None,
    ) -> None:
        self.versao_servida = _resolver_versao_servida()
        self.iniciado_em = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.raiz_deposito = Path(raiz_deposito or os.environ.get("PF_PESQUISA_DIR", DEPOSITO_PADRAO))
        self.log_conexoes = Path(log_conexoes or os.environ.get("PF_PESQUISA_LOG_CONEXOES", LOG_CONEXOES_PADRAO))
        self.searxng_url = (searxng_url or os.environ.get("PF_SEARXNG_URL", searxng.BASE)).rstrip("/")
        self.dir_troca = Path(dir_troca or os.environ.get("PF_COLETA_TROCA_DIR", lote.TROCA_DIR_PADRAO))
        self.chave_privada = Path(chave_privada or os.environ.get("PF_COLETA_CHAVE_PRIVADA", lote.CHAVE_PRIVADA_PADRAO))
        self.estado_lote = Path(estado_lote or os.environ.get("PF_COLETA_ESTADO_LOTE", lote.ESTADO_LOTE_PADRAO))
        self.memoria = MEM.MemoriaTrabalhos()
        self.proxy = guarda.ProxyLocalGuarda(
            registrar_global=lambda ev: M.anexar_jsonl_travado(self.log_conexoes, ev)
        )
        super().__init__(endereco, _HandlerPesquisa)

    def fechar(self) -> None:
        self.shutdown()
        self.server_close()
        self.proxy.fechar()


def main(argv: list[str] | None = None) -> int:
    del argv
    host, porta = _parsear_bind(os.environ.get("PF_PESQUISA_BIND", BIND_PADRAO))
    srv = ServidorPesquisa((host, porta))

    def _parar(_signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _parar)
    signal.signal(signal.SIGINT, _parar)
    sys.stderr.write(
        f"[pf-coleta-pesquisa] ouvindo em http://{host}:{porta} "
        f"(deposito={srv.raiz_deposito}, proxy=127.0.0.1:{srv.proxy.porta})\n"
    )
    sys.stderr.flush()
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        srv.proxy.fechar()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
