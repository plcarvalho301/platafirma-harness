#!/usr/bin/env python3
"""Resolve bibliotecas importadas na montagem e na troca da promoção (regra 5231.r6)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

_PASTA_ATUAL = str(Path(__file__).resolve().parent)
if _PASTA_ATUAL not in sys.path:
    sys.path.insert(0, _PASTA_ATUAL)

from gravar_release import (  # noqa: E402 -- módulo irmão no diretório bin/_release
    OLARIA_URL_PADRAO,
    ClienteOlaria,
    ErroOlaria,
    carregar_stacks_projecao,
    ler_chave_olaria,
)

TIMEOUT_OLARIA_S = 5.0
TIMEOUT_GIT_S = 15.0
_HTTP_OK = 200


@dataclass(frozen=True)
class InfoBiblioteca:
    """Metadados de uma biblioteca e do componente que a implementa."""

    slug: str
    repo_provedor: str
    caminhos: tuple[str, ...]
    stacks_importadoras: tuple[str, ...]


@dataclass(frozen=True)
class ContextoBibliotecas:
    """Dependências da resolução e verificação de bibliotecas importadas."""

    prod_raiz: Path
    instancia_dir: Path
    stacks: Sequence[Mapping[str, Any]] | None = None
    catalogo: Mapping[str, InfoBiblioteca] | None = None
    arvore_candidata: Path | None = None
    fichas_biblioteca: Sequence[Mapping[str, Any]] | None = None
    fichas_componente: Sequence[Mapping[str, Any]] | None = None
    env: Mapping[str, str] | None = None


def _ler_classe_olaria(cli: ClienteOlaria, classe: str) -> list[dict[str, Any]]:
    try:
        status, dados = cli.post("/ler", {"classe": classe, "fichas": True})
    except ErroOlaria:
        return []
    if status != _HTTP_OK:
        return []
    try:
        doc = yaml.safe_load(str(dados.get("yaml") or ""))
    except yaml.YAMLError:
        return []
    fichas = doc.get("fichas") if isinstance(doc, Mapping) else None
    if not isinstance(fichas, list):
        return []
    return [dict(item) for item in fichas if isinstance(item, Mapping)]


def _alvos_ligacao(ficha: Mapping[str, Any], prop: str) -> list[str]:
    ligs = ficha.get("ligacoes")
    if not isinstance(ligs, Mapping):
        return []
    bruto = ligs.get(prop)
    if bruto is None:
        return []
    itens = bruto if isinstance(bruto, list) else [bruto]
    out: list[str] = []
    for item in itens:
        if isinstance(item, str) and item.strip():
            out.append(item.strip())
        elif isinstance(item, Mapping) and str(item.get("alvo") or "").strip():
            out.append(str(item["alvo"]).strip())
    return out


def _lista_texto(valor: Any) -> list[str]:
    if valor is None:
        return []
    itens = valor if isinstance(valor, list | tuple) else [valor]
    return [str(v).strip() for v in itens if str(v).strip()]


def _normalizar_caminho_rel(caminho: str) -> str:
    return caminho.strip().strip("/")


def _indexar_importadoras(stacks: Sequence[Mapping[str, Any]]) -> dict[str, set[str]]:
    por_bib: dict[str, set[str]] = {}
    for st in stacks:
        slug_st = str(st.get("slug") or "").strip()
        if not slug_st:
            continue
        for bib in _lista_texto(st.get("bibliotecas")):
            bib_slug = bib.removeprefix("biblioteca:").strip()
            if bib_slug:
                por_bib.setdefault(bib_slug, set()).add(slug_st)
    return por_bib


def _carregar_ofertas_fallback(raizes_busca: Sequence[Path]) -> dict[str, tuple[str, tuple[str, ...]]]:
    """Lê `ofertas/biblioteca/*.yaml` como fallback quando a Olaria estiver fora do ar."""
    mapa: dict[str, tuple[str, tuple[str, ...]]] = {}
    for raiz in raizes_busca:
        pasta = raiz / "ofertas" / "biblioteca"
        if not pasta.is_dir():
            continue
        for arq in sorted(pasta.glob("*.yaml")):
            par = _ler_uma_oferta_biblioteca(arq)
            if par is not None and par[0] not in mapa:
                mapa[par[0]] = (par[1], par[2])
    return mapa


def _ler_uma_oferta_biblioteca(arq: Path) -> tuple[str, str, tuple[str, ...]] | None:
    try:
        doc = yaml.safe_load(arq.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    if not isinstance(doc, Mapping):
        return None
    slug = str(doc.get("nome") or arq.stem).strip()
    ponto = str(doc.get("ponto_de_entrada") or "").strip()
    if not slug or "@" not in ponto:
        return None
    repo_p, _, rel = ponto.partition("@")
    rel_path = Path(rel)
    pasta_rel = str(rel_path.parent) if rel_path.name == "__init__.py" else str(rel_path)
    caminho = _normalizar_caminho_rel(pasta_rel)
    if not repo_p.strip() or not caminho:
        return None
    return slug, repo_p.strip(), (caminho,)


def _obter_fichas_olaria(
    ctx: ContextoBibliotecas,
    ambiente: Mapping[str, str],
) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]]:
    if ctx.fichas_biblioteca is not None and ctx.fichas_componente is not None:
        return list(ctx.fichas_biblioteca), list(ctx.fichas_componente)
    cli = ClienteOlaria(
        url=(ambiente.get("OLARIA_URL") or OLARIA_URL_PADRAO).strip(),
        chave=ler_chave_olaria(ambiente, ctx.instancia_dir),
        sujeito=(ambiente.get("PF_CADEIRA") or ambiente.get("PF_SUJEITO") or "ti").strip(),
        timeout_s=TIMEOUT_OLARIA_S,
    )
    bibs = list(ctx.fichas_biblioteca) if ctx.fichas_biblioteca is not None else _ler_classe_olaria(cli, "biblioteca")
    comps = list(ctx.fichas_componente) if ctx.fichas_componente is not None else _ler_classe_olaria(cli, "componente")
    return bibs, comps


def _extrair_provedor_biblioteca(
    bib: Mapping[str, Any],
    comp_por_chave: Mapping[str, Mapping[str, Any]],
) -> tuple[str, list[str]]:
    repo_prov = ""
    caminhos: list[str] = []
    for comp_ch in _alvos_ligacao(bib, "implementado-por"):
        comp = comp_por_chave.get(comp_ch)
        if not comp:
            continue
        repos = [r.removeprefix("repositorio:").strip() for r in _alvos_ligacao(comp, "versiona-se-em")]
        if repos and not repo_prov:
            repo_prov = repos[0]
        dados_c = comp.get("dados") if isinstance(comp.get("dados"), Mapping) else {}
        for c in _lista_texto(dados_c.get("caminho")):
            norm = _normalizar_caminho_rel(c)
            if norm and norm not in caminhos:
                caminhos.append(norm)
    return repo_prov, caminhos


def resolver_catalogo_bibliotecas(
    stacks: Sequence[Mapping[str, Any]],
    ctx: ContextoBibliotecas,
) -> dict[str, InfoBiblioteca]:
    """Combina Olaria, `stacks.json` e ofertas locais no mapa de bibliotecas da casa."""
    ambiente = dict(os.environ if ctx.env is None else ctx.env)
    importadoras = _indexar_importadoras(stacks)
    bibs_olaria, comps_olaria = _obter_fichas_olaria(ctx, ambiente)
    comp_por_chave = {
        str(c["chave"]).strip(): c for c in comps_olaria if isinstance(c, Mapping) and str(c.get("chave") or "").strip()
    }

    resultado: dict[str, InfoBiblioteca] = {}
    for bib in bibs_olaria:
        ch_bib = str(bib.get("chave") or "").strip()
        if not ch_bib:
            continue
        slug = ch_bib.removeprefix("biblioteca:").strip()
        repo_prov, caminhos = _extrair_provedor_biblioteca(bib, comp_por_chave)
        if repo_prov and caminhos:
            resultado[slug] = InfoBiblioteca(
                slug=slug,
                repo_provedor=repo_prov,
                caminhos=tuple(caminhos),
                stacks_importadoras=tuple(sorted(importadoras.get(slug, set()))),
            )

    raizes_fb = [
        p
        for p in (
            ctx.arvore_candidata,
            ctx.prod_raiz / "platafirma-harness" / "current",
            Path(__file__).resolve().parents[2],
        )
        if p is not None
    ]
    for slug, (repo_prov, caminhos_t) in _carregar_ofertas_fallback(raizes_fb).items():
        if slug not in resultado:
            resultado[slug] = InfoBiblioteca(
                slug=slug,
                repo_provedor=repo_prov,
                caminhos=caminhos_t,
                stacks_importadoras=tuple(sorted(importadoras.get(slug, set()))),
            )
    return resultado


def _localizar_biblioteca_no_ambiente(
    info: InfoBiblioteca,
    repo: str,
    arvore: Path,
    prod_raiz: Path,
    atalhos: Path,
) -> str:
    base = arvore if info.repo_provedor == repo else (prod_raiz / info.repo_provedor / "current")
    base_alt = atalhos / info.repo_provedor.removeprefix("platafirma-")
    for rel in info.caminhos:
        for raiz_base in (base, base_alt):
            cand = raiz_base / rel
            if cand.exists():
                return str(cand)
    return ""


def verificar_montagem(
    *,
    repo: str,
    sha: str,
    arvore: Path,
    ctx: ContextoBibliotecas,
    stack_alvo: str = "",
) -> dict[str, Any]:
    """Confere na montagem que cada biblioteca declarada em `importa` existe no ambiente alvo."""
    ambiente = dict(os.environ if ctx.env is None else ctx.env)
    lista_stacks = list(ctx.stacks) if ctx.stacks is not None else carregar_stacks_projecao(ctx.prod_raiz, ambiente)
    alvos = [
        st
        for st in lista_stacks
        if (str(st.get("slug") or "").strip() == stack_alvo if stack_alvo else str(st.get("repo") or "").strip() == repo)
    ]
    cat_ctx = ContextoBibliotecas(
        prod_raiz=ctx.prod_raiz,
        instancia_dir=ctx.instancia_dir,
        arvore_candidata=arvore,
        fichas_biblioteca=ctx.fichas_biblioteca,
        fichas_componente=ctx.fichas_componente,
        env=ambiente,
    )
    cat = dict(ctx.catalogo) if ctx.catalogo is not None else resolver_catalogo_bibliotecas(lista_stacks, cat_ctx)
    atalhos = Path((ambiente.get("PLATAFIRMA_RELEASE") or "").strip() or str(ctx.prod_raiz / "current"))

    verificadas: list[dict[str, str]] = []
    ausentes: list[dict[str, str]] = []
    for st in alvos:
        slug_st = str(st.get("slug") or "").strip()
        for bib in _lista_texto(st.get("bibliotecas")):
            bib_slug = bib.removeprefix("biblioteca:").strip()
            if not bib_slug:
                continue
            info = cat.get(bib_slug)
            if info is None:
                ausentes.append({"stack": slug_st, "biblioteca": bib_slug, "motivo": "biblioteca sem provedor conhecido"})
                continue
            encontrada = _localizar_biblioteca_no_ambiente(info, repo, arvore, ctx.prod_raiz, atalhos)
            if encontrada:
                verificadas.append({"stack": slug_st, "biblioteca": bib_slug, "caminho": encontrada})
            else:
                base = arvore if info.repo_provedor == repo else (ctx.prod_raiz / info.repo_provedor / "current")
                esperado = str(base / info.caminhos[0]) if info.caminhos else str(base)
                ausentes.append(
                    {"stack": slug_st, "biblioteca": bib_slug, "motivo": f"caminho ausente no ambiente alvo: {esperado}"}
                )
    return {"ok": len(ausentes) == 0, "repo": repo, "sha": sha, "verificadas": verificadas, "ausentes": ausentes}


def _caminho_tocado(arquivo: str, caminhos_comp: Sequence[str]) -> bool:
    arq = _normalizar_caminho_rel(arquivo)
    for c in caminhos_comp:
        base = _normalizar_caminho_rel(c)
        if base and (arq == base or arq.startswith(base + "/")):
            return True
    return False


def _ler_diff_git(espelho: Path, anterior: str, sha: str) -> tuple[list[str], bool]:
    if not anterior or not espelho.is_dir():
        return [], True
    if anterior == sha:
        return [], False
    try:
        proc = subprocess.run(
            ["git", f"--git-dir={espelho}", "diff", "--name-only", "-z", anterior, sha],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_GIT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return [], True
    if proc.returncode != 0:
        return [], True
    return [item for item in proc.stdout.split("\0") if item], False


def detectar_consumidoras_afetadas(
    *,
    repo: str,
    sha: str,
    ctx: ContextoBibliotecas,
    anterior: str = "",
    espelho: Path | None = None,
) -> dict[str, Any]:
    """Calcula bibliotecas alteradas no diff e stacks consumidoras a reiniciar na troca."""
    ambiente = dict(os.environ if ctx.env is None else ctx.env)
    lista_stacks = list(ctx.stacks) if ctx.stacks is not None else carregar_stacks_projecao(ctx.prod_raiz, ambiente)
    arvore_cand = ctx.prod_raiz / repo / sha
    cat_ctx = ContextoBibliotecas(
        prod_raiz=ctx.prod_raiz,
        instancia_dir=ctx.instancia_dir,
        arvore_candidata=arvore_cand if arvore_cand.is_dir() else ctx.arvore_candidata,
        fichas_biblioteca=ctx.fichas_biblioteca,
        fichas_componente=ctx.fichas_componente,
        env=ambiente,
    )
    cat = dict(ctx.catalogo) if ctx.catalogo is not None else resolver_catalogo_bibliotecas(lista_stacks, cat_ctx)
    bibs_do_repo = [info for info in cat.values() if info.repo_provedor == repo]
    if not bibs_do_repo:
        return {"bibliotecas_alteradas": [], "stacks_consumidoras": [], "diff_indisponivel": False, "detalhes": []}

    esp = espelho or (ctx.prod_raiz / repo / ".repo.git")
    mudados, diff_indisp = _ler_diff_git(esp, anterior, sha)
    return avaliar_consumidoras_sobre_diff(
        repo=repo,
        bibs_do_repo=bibs_do_repo,
        lista_stacks=lista_stacks,
        arquivos_mudados=mudados,
        diff_indisponivel=diff_indisp,
    )


def avaliar_consumidoras_sobre_diff(
    *,
    repo: str,
    bibs_do_repo: Sequence[InfoBiblioteca],
    lista_stacks: Sequence[Mapping[str, Any]],
    arquivos_mudados: Sequence[str],
    diff_indisponivel: bool = False,
) -> dict[str, Any]:
    """Resolve bibliotecas alteradas e stacks consumidoras a partir da lista de arquivos mudados."""
    stacks_proprio_repo = {
        str(st.get("slug") or "").strip()
        for st in lista_stacks
        if str(st.get("repo") or "").strip() == repo
    }
    bibs_alteradas: list[str] = []
    consumidoras: set[str] = set()
    detalhes: list[dict[str, Any]] = []
    for info in sorted(bibs_do_repo, key=lambda b: b.slug):
        mudou = diff_indisponivel or any(_caminho_tocado(arq, info.caminhos) for arq in arquivos_mudados)
        if not mudou:
            continue
        bibs_alteradas.append(info.slug)
        alvos_st = sorted(s for s in info.stacks_importadoras if s not in stacks_proprio_repo)
        consumidoras.update(alvos_st)
        detalhes.append({"biblioteca": info.slug, "caminhos": list(info.caminhos), "stacks": alvos_st})
    return {
        "bibliotecas_alteradas": bibs_alteradas,
        "stacks_consumidoras": sorted(consumidoras),
        "diff_indisponivel": diff_indisponivel,
        "detalhes": detalhes,
    }


def _parsear_args(argv: Sequence[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Verifica e resolve bibliotecas importadas na promoção.")
    sub = p.add_subparsers(dest="acao", required=True)

    p_m = sub.add_parser("verificar-montagem")
    p_m.add_argument("--repo", required=True)
    p_m.add_argument("--sha", required=True)
    p_m.add_argument("--arvore", default="")
    p_m.add_argument("--stack", default="")
    p_m.add_argument("--stacks-arquivo", default="")

    p_c = sub.add_parser("consumidoras-afetadas")
    p_c.add_argument("--repo", required=True)
    p_c.add_argument("--sha", required=True)
    p_c.add_argument("--anterior", default="")
    p_c.add_argument("--espelho", default="")
    p_c.add_argument("--stacks-arquivo", default="")

    return p.parse_args(list(argv))


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada CLI do verificador e detector de bibliotecas importadas."""
    args = _parsear_args(sys.argv[1:] if argv is None else argv)
    prod_raiz = Path((os.environ.get("PF_RELEASE_RAIZ") or "/opt/platafirma").strip())
    instancia = Path((os.environ.get("PLATAFIRMA_INSTANCIA") or "/srv/platafirma/casa").strip())
    stacks_arq = Path(args.stacks_arquivo) if args.stacks_arquivo else None
    stacks = carregar_stacks_projecao(prod_raiz, os.environ, caminho_explicito=stacks_arq)
    ctx = ContextoBibliotecas(prod_raiz=prod_raiz, instancia_dir=instancia, stacks=stacks)

    if args.acao == "verificar-montagem":
        arvore = Path(args.arvore) if args.arvore else (prod_raiz / args.repo / args.sha)
        res = verificar_montagem(
            repo=args.repo.strip(),
            sha=args.sha.strip(),
            arvore=arvore,
            ctx=ctx,
            stack_alvo=args.stack.strip(),
        )
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res["ok"] else 3

    if not stacks:
        print("projeção stacks.json ausente, ilegível ou sem stack", file=sys.stderr)
        return 3
    espelho = Path(args.espelho) if args.espelho else (prod_raiz / args.repo / ".repo.git")
    res = detectar_consumidoras_afetadas(
        repo=args.repo.strip(),
        sha=args.sha.strip(),
        ctx=ctx,
        anterior=args.anterior.strip(),
        espelho=espelho,
    )
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
