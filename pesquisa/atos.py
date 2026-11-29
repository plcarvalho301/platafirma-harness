"""Os oito atos, cada um devolvendo o envelope do §4 — orquestra fina sobre os módulos.

Aqui mora a consequência que não depende de lembrança (§2.3): consultar e resolver
gravam a linha de resultado OU a de não-achado, sempre, sem flag. `ler`/`coletar`/
`historico` delegam a gravação aos seus módulos. Nenhum ato decide política de recorte —
isso é do dono (settings.yml).
"""

from __future__ import annotations

import contextlib
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import (
    citacoes as C,
    extrator,
    historico,
    manifesto as M,
    percorrer as P,
    resolvedores,
    searxng,
)
from .envelope import FalhaFonte, UsoInvalido, envelope


DICA_CODIGO = ("codigo consulta repositório, pacote e pergunta-e-resposta; documentação oficial de "
               "ferramenta sai por --cat geral, ou por `ler` direto no site dela")


# ---------------------------------------------------------------------- consultar
def consultar(consulta, *, k, categoria, desde, idioma, trab: "M.Trabalho") -> dict[str, Any]:
    r = searxng.consultar(consulta, k=k, categoria=categoria, desde=desde, idioma=idioma)
    resultados = r["resultados"]
    if resultados:
        linha = trab.grava_linha({
            "ato": "consultar", "consulta": consulta, "categoria": categoria,
            "status": 200, "resultado": len(resultados), "engines_ok": r["engines_ok"],
        })
    else:
        # Não-achado só é afirmável com quem RESPONDEU no manifesto. `engines_ok` aqui é
        # sempre vazio (ninguém produziu resultado), então sem `engines_vivos` a linha
        # gravada não distingue "5 fontes procuraram e nada tinham" de "ninguém procurou"
        # — e é essa linha que sustenta um "não há registro de X" em relatório.
        linha = trab.grava_linha({
            "ato": "consultar", "consulta": consulta, "categoria": categoria,
            "status": 200, "nao_achado": True, "resultados": 0, "engines_ok": r["engines_ok"],
            "engines_vivos": r.get("engines_vivos"), "engines_falha": r["engines_falha"],
        })
    # A categoria `codigo` é a `it` do SearXNG: repositório, pacote e pergunta-e-resposta. Nenhum
    # engine dela indexa o site da ferramenta, então consulta de documentação voltava página fora
    # do assunto sem aviso (#2856 linha 546). O recorte de engines é política do dono; o verbo diz
    # onde a documentação sai.
    extra = {"dica": DICA_CODIGO} if categoria == "codigo" else {}
    return envelope("consultar", trab.slug, consulta=consulta, categoria=categoria,
                    resultados=resultados, engines_ok=r["engines_ok"],
                    engines_vivos=r.get("engines_vivos"),
                    engines_falha=r["engines_falha"], manifesto=trab.ref_manifesto(linha), **extra)


# ------------------------------------------------------------------------ resolver
def resolver(tipo, ident, *, completo: bool = False, trab: "M.Trabalho") -> dict[str, Any]:
    r = resolvedores.resolver(tipo, ident, completo=completo)
    n = trab.proximo_n()
    if r["resolvido"]:
        trab.guarda_bruto(n, r["bruto_bytes"] or b"", "json")
        import json as _j
        trab.guarda_derivado(n, _j.dumps(r["registro"], ensure_ascii=False, indent=2), "json")
        sha = M.sha256_bytes(r["bruto_bytes"] or b"")
        linha = trab.grava_linha({
            "n": n, "ato": "resolver", "tipo": tipo, "identificador": ident,
            "url": r["url"], "status": r["status"], "sha256": sha,
            "bruto": str(trab.bruto / f"{n}.json"), "resolvedor": r["resolvedor"],
        })
        extra = (
            {"resumo": r["resumo"]}
            if not completo and r.get("resumo") is not None
            else {"registro": r["registro"]}
        )
        return envelope("resolver", trab.slug, tipo=tipo, identificador=ident,
                        resolvido=True, resolvedor=r["resolvedor"], status=r["status"],
                        sha256=sha, **extra, manifesto=trab.ref_manifesto(linha))
    linha = trab.grava_linha({
        "ato": "resolver", "tipo": tipo, "identificador": ident, "url": r["url"],
        "status": r["status"], "nao_achado": True, "resolvedor": r["resolvedor"],
    })
    return envelope("resolver", trab.slug, tipo=tipo, identificador=ident, resolvido=False,
                    resolvedor=r["resolvedor"], status=r["status"], manifesto=trab.ref_manifesto(linha))


_MIN_PARTES_CUSTODIA = 2
_EXIT_USO = 2


def eh_alvo_custodia(alvo: str) -> bool:
    """True quando `ler` recebe caminho em `var/pesquisa/` ou chave `pesquisa:<trabalho>/<arq>`."""
    s = (alvo or "").strip()
    return s.startswith(("pesquisa:", "/"))


def _resolver_caminho_custodia(alvo: str, raiz_pesquisa: Path | None = None) -> Path:
    import os
    from pathlib import PurePosixPath

    s = (alvo or "").strip()
    base = (raiz_pesquisa or M.RAIZ_VAR).resolve()
    if not s or ".." in PurePosixPath(s).parts:
        raise UsoInvalido("caminho-custodia-invalido")
    if s.startswith("pesquisa:"):
        rel_str = s.split(":", 1)[1].strip("/")
        partes = PurePosixPath(rel_str).parts
        if len(partes) < _MIN_PARTES_CUSTODIA:
            raise UsoInvalido("chave-custodia-incompleta")
        cand = base.joinpath(*partes)
    else:
        cand = Path(s)
        try:
            rel = cand.resolve(strict=False).relative_to(base)
        except ValueError as exc:
            raise UsoInvalido("fora-da-custodia-de-pesquisa") from exc
        if len(rel.parts) < _MIN_PARTES_CUSTODIA:
            raise UsoInvalido("caminho-custodia-incompleto")

    real = Path(os.path.realpath(cand))
    try:
        real.relative_to(base)
    except ValueError as exc:
        raise UsoInvalido("fora-da-custodia-de-pesquisa") from exc
    if not real.is_file():
        raise FalhaFonte("bruto-inexistente", caminho=str(cand))
    return real


def ler_custodia(
    alvo: str,
    *,
    opcoes: dict[str, Any] | None = None,
    raiz_pesquisa: Path | None = None,
) -> dict[str, Any]:
    """Abre um arquivo custodiado em `var/pesquisa/<trabalho>/` via `lib/cliente_io`."""
    import sys as _sys

    _lib_dir = str(Path(__file__).resolve().parents[1] / "lib")
    if _lib_dir not in _sys.path:
        _sys.path.insert(0, _lib_dir)
    from cliente_io.fatiar import le

    real = _resolver_caminho_custodia(alvo, raiz_pesquisa=raiz_pesquisa)
    opc = opcoes or {}
    kw: dict[str, Any] = {"modo": opc.get("modo") or "texto"}
    if opc.get("linhas") not in (None, ""):
        kw["linhas"] = str(opc["linhas"])
    if opc.get("paginas") not in (None, ""):
        kw["paginas"] = str(opc["paginas"])
    if opc.get("offset"):
        kw["offset"] = int(opc["offset"])
    if opc.get("max_bytes") is not None:
        kw["max_bytes"] = int(opc["max_bytes"])
    if opc.get("inteiro"):
        kw["inteiro"] = True
    if opc.get("dpi") is not None:
        kw["dpi"] = int(opc["dpi"])
    if opc.get("encoding"):
        kw["encoding"] = str(opc["encoding"])
    res = le(real, **kw)
    if "erro" in res or res.get("recusado"):
        msg = str(res.get("erro") or res.get("falta") or "leitura-recusada")
        if int(res.get("exit_code") or _EXIT_USO) == _EXIT_USO:
            raise UsoInvalido(msg)
        raise FalhaFonte(msg, caminho=str(real))
    return {"caminho_real": str(real), "resultado": res}


# ----------------------------------------------------------------------------- ler
def ler(url, *, foco, render, max_chars, offset, imagens=False, integral=False, esperar=None,
        rede=False, trab: M.Trabalho) -> dict[str, Any]:
    # --esperar e --rede só fazem sentido no navegador: pedir um deles já pede o render (#4457)
    r = extrator.ler(url, trab, foco=foco, render=render or bool(esperar) or rede,
                     max_chars=max_chars, offset=offset, imagens=imagens, integral=integral,
                     esperar=esperar, rede=rede)
    return envelope("ler", trab.slug, **r)


# ----------------------------------------------------------------------- percorrer
def percorrer(
    semente: str,
    *,
    trab: M.Trabalho,
    opcoes: dict[str, Any] | None = None,
    opcoes_rede: P.OpcoesRede | None = None,
) -> dict[str, Any]:
    opc = opcoes or {}
    cfg = P.ConfigPercurso(
        semente=semente,
        dominios=tuple(opc.get("dominios") or ()),
        profundidade_max=int(opc.get("profundidade", P.PROFUNDIDADE_PADRAO)),
        teto=int(opc.get("teto", P.TETO_PADRAO)),
        intervalo_s=float(opc.get("intervalo", P.INTERVALO_PADRAO_S)),
    )
    r = P.percorrer(cfg, trab, opcoes_rede=opcoes_rede)
    return envelope("percorrer", trab.slug, **r)


# ------------------------------------------------------------------------- coletar
def coletar(urls, *, imagens=False, trab: "M.Trabalho") -> dict[str, Any]:
    """`ler` sem devolver conteúdo: só grava e manifesta. Paralelo com teto de 4 (§4.3)."""
    def _um(u):
        try:
            r = extrator.ler(u, trab, foco=None, render=False, max_chars=0, offset=0, imagens=imagens)
            item = {"url": u, "n": r["n"], "sha256": r["sha256"], "status": r["status"], "tipo_real": r.get("tipo_real"), "binario": r.get("binario", False), "ok": True}
            if r.get("imagens"):
                item["imagens"] = r["imagens"]
            return item
        except FalhaFonte as f:
            item = {"url": u, "ok": False, "causa": f.causa}
            sugestao = f.extra.get("sugestao")
            if sugestao:
                # o coletar não renderiza: a saída da página que depende de script é o `ler`
                item["sugestao"] = "ler <url> --render" if sugestao == "--render" else sugestao
            return item

    # O derivador troca sys.stdout por sys.stderr enquanto a Crawl4AI fala, e essa troca não é
    # segura entre threads: com duas URLs ou mais, uma thread guardava como «original» o stderr
    # que a outra tinha posto, e o envelope do ato saía no stderr com o stdout vazio (#2856 linha
    # 662). A troca feita uma vez aqui, por fora do pool, faz toda thread guardar e devolver o
    # mesmo destino, e o stdout de verdade volta quando o pool termina.
    with contextlib.redirect_stdout(sys.stderr), ThreadPoolExecutor(max_workers=4) as ex:
        colhidos = list(ex.map(_um, urls))
    return envelope("coletar", trab.slug, coletados=colhidos, total=len(colhidos),
                    manifesto={"arquivo": str(trab.manifesto)})


# ----------------------------------------------------------------------- historico
def hist(url, *, em, salvar, leitura: dict[str, Any] | None = None,
         trab: "M.Trabalho") -> dict[str, Any]:
    """`leitura` é a janela do `--em`: foco, max_chars, offset e integral, como no `ler`."""
    if salvar:
        r = historico.salvar(url)
        linha = trab.grava_linha({"ato": "historico", "url": url, "status": r["status"],
                                  "arquivo_terceiro": r["arquivo_terceiro"]})
        return envelope("historico", trab.slug, url=url, **r, manifesto=trab.ref_manifesto(linha))
    if em:
        alvo = historico.url_captura(url, em)
        janela = {"foco": None, "max_chars": 6000, "offset": 0, **(leitura or {})}
        r = extrator.ler(alvo, trab, render=False, **janela)
        r["origem"] = "arquivo"
        # `r` traz a URL que o `ler` pediu, que é a do arquivo. No envelope, `url` é a página
        # pedida ao ato e `url_arquivo` a do arquivo; antes as duas iam como `url` e o ato caía
        # com TypeError (#2856 linha 661). A captura que o Wayback serviu está em `url_final`.
        r["url_arquivo"] = r.pop("url", alvo)
        return envelope("historico", trab.slug, url=url, em=em, **r)
    r = historico.capturas(url)
    linha = trab.grava_linha({"ato": "historico", "url": url, "status": 200,
                              "resultado": r["total"], **({"nao_achado": True} if not r["total"] else {})})
    return envelope("historico", trab.slug, url=url, **r, manifesto=trab.ref_manifesto(linha))


# ------------------------------------------------------------------------ manifesto
def manifesto(trab: "M.Trabalho", *, md: bool = False) -> dict[str, Any]:
    linhas = trab.linhas()
    env = envelope("manifesto", trab.slug, linhas=linhas, total=len(linhas),
                   arquivo=str(trab.manifesto))
    if md:
        env["_md"] = render_md(trab.slug, linhas)
    return env


def render_md(slug: str, linhas: list[dict[str, Any]]) -> str:
    """Vista humana. Uma fonte, duas vistas."""
    out = [f"# Manifesto de pesquisa — trabalho `{slug}`", "", f"{len(linhas)} atos.", ""]
    for i, ln in enumerate(linhas, 1):
        alvo = ln.get("url") or ln.get("consulta") or ln.get("identificador") or "—"
        marca = "∅ não-achado" if ln.get("nao_achado") else ln.get("status", "")
        n = f"[m:{ln['n']}] " if isinstance(ln.get("n"), int) else ""
        out.append(f"{i}. {n}`{ln.get('ato')}` {alvo} — {marca}  ({ln.get('ts','')})")
        if ln.get("sha256"):
            out.append(f"   sha256 `{ln['sha256'][:16]}…`  bruto `{ln.get('bruto','')}`")
    return "\n".join(out)


# -------------------------------------------------------------------------- exportar
def exportar(*, rotulo, excluir, trab: "M.Trabalho", juntar: str | None = None) -> dict[str, Any]:
    from . import exportar as X
    try:
        r = X.juntar(trab, juntar, rotulo, excluir) if juntar else X.exportar(trab, rotulo, excluir)
    except ValueError as e:
        from .envelope import UsoInvalido
        raise UsoInvalido(str(e)) from e
    ok = r.pop("ok_destino")
    return envelope("exportar", trab.slug, ok=ok, **r)


# -------------------------------------------------------------------------- citacoes
def citacoes(relatorio, *, trab: "M.Trabalho") -> dict[str, Any]:
    r = C.citacoes(relatorio, trab)
    origem = "<stdin>" if str(relatorio) == "-" else str(Path(relatorio))
    return envelope("citacoes", trab.slug, ok=not r["reprovou"], **r,
                    relatorio=origem)


# ---------------------------------------------------------------------------- saude
def saude(*, trab: "M.Trabalho | None" = None) -> dict[str, Any]:
    """engines_ok/total, latência da sonda, versões, Chromium presente (§4.7)."""
    import concurrent.futures as cf
    import time

    engines_ok: list[str] = []
    engines_total = 0
    latencia_ms = None
    causa = None
    # A saude do servico e o que ele ENTREGA no conjunto curado, nao numa categoria so:
    # `geral` sozinha vive castigada por anti-bot (google responde, brave/ddg/startpage
    # nao), entao sondar so ela cravava saudavel=false com o searxng no ar e util. Sonda
    # todas as categorias e agrega os engines distintos — reflete a capacidade real.
    ok: set[str] = set()
    falha: set[str] = set()
    causas: list[str] = []

    def _sonda(cat: str):
        return cat, searxng.consultar("platafirma sonda saude", k=1, categoria=cat)

    # Sondas em paralelo: em serie o probe somava a latencia das 4 categorias (~10s),
    # cada uma esperando engine externo lento. Um healthcheck nao pode custar isso.
    t0 = time.time()
    with cf.ThreadPoolExecutor(max_workers=len(searxng.CATEGORIAS)) as ex:
        futs = {ex.submit(_sonda, c): c for c in searxng.CATEGORIAS}
        for fut in cf.as_completed(futs):
            try:
                _, r = fut.result()
                ok.update(r["engines_ok"])
                falha.update(r["engines_falha"])
            except FalhaFonte as f:
                causas.append(f"{futs[fut]}:{f.causa}")
    latencia_ms = int((time.time() - t0) * 1000)
    engines_ok = sorted(ok)
    engines_total = len(ok | falha)
    # `causa` so quando o servico nao entregou NADA em categoria alguma (searxng fora) —
    # uma categoria isolada capengando por anti-bot nao derruba o juizo de saude.
    if not ok and causas:
        causa = "; ".join(causas)

    try:
        import crawl4ai
        ver_crawl = getattr(getattr(crawl4ai, "__version__", None), "__version__", None) or "instalado"
    except Exception:  # noqa: BLE001
        ver_crawl = None
    chromium = _tem_chromium_playwright()

    # relatorio: o comando teve sucesso mesmo com o SearXNG fora — a saude esta no corpo
    # (engines_ok/causa), lida por `sinal`. `saudavel` e o juizo; `ok` e "o probe rodou".
    # O farol `saudavel` e liveness+utilidade minima ESTAVEL, nao cobertura: o servico
    # responde (causa None) e ha fontes distintas respondendo acima de um piso baixo. A
    # contagem de engines oscila com o anti-bot dos buscadores web (`geral`); amarrar o
    # farol num numero alto o fazia piscar e cravava false com o servico no ar. Piso 3
    # fica sob o patamar estavel dos engines-ancora (APIs cientificas, cse, mastodon:
    # ~6), tolera oscilacao/manutencao de fonte isolada e so cai em degradacao real. A
    # cobertura fina para diagnostico vive em engines_ok/engines_total, nao no farol.
    return envelope("saude", trab.slug if trab else "-",
                    saudavel=causa is None and len(engines_ok) >= 3,
                    engines_ok=engines_ok, engines_total=engines_total,
                    latencia_ms=latencia_ms, searxng_url=searxng.BASE,
                    crawl4ai=ver_crawl, chromium=chromium, causa=causa)


def _tem_chromium_playwright() -> bool:
    """O navegador que o `--render` abre de fato, não um chromium qualquer no cache (#2856 linha 556).

    Antes bastava existir `chromium-*` em ~/.cache/ms-playwright; o Playwright do lock pedia o
    headless shell de outra revisão, e a saúde dizia true com o render quebrado. Agora se abre
    o headless e se fecha: é a mesma chamada que o crawl4ai faz.
    """
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            p.chromium.launch(headless=True).close()
        return True
    except Exception:  # noqa: BLE001
        return False
