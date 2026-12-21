#!/usr/bin/env python3
"""Resolve bibliotecas importadas na montagem e na troca da promoção (regra 5231.r6)."""
from __future__ import annotations

import argparse
import http.client
import json
import os
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

OLARIA_URL_PADRAO = "http://127.0.0.1:8103"
TIMEOUT_OLARIA_S = 5.0
_HTTP_OK = 200


@dataclass(frozen=True)
class InfoBiblioteca:
    """Metadados de uma biblioteca e do componente que a implementa."""

    slug: str
    repo_provedor: str
    caminhos: tuple[str, ...]
    stacks_importadoras: tuple[str, ...]


def _ler_chave_olaria(env: Mapping[str, str], instancia_dir: Path) -> str:
    direta = (env.get("OLARIA_CHAVE") or "").strip()
    if direta:
        return direta
    for cand in (
        instancia_dir / "segredos" / "olaria" / "OLARIA_CHAVE",
        Path("/srv/platafirma/casa/segredos/olaria/OLARIA_CHAVE"),
    ):
        try:
            texto = cand.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if texto:
            return texto
    return ""


def _post_olaria(
    url: str,
    chave: str,
    sujeito: str,
    rota: str,
    corpo: Mapping[str, Any],
) -> list[dict[str, Any]]:
    if not chave:
        return []
    req = urllib.request.Request(
        url.rstrip("/") + rota,
        data=json.dumps(corpo, ensure_ascii=False).encode("utf-8"),
        method="POST",
    )
    req.add_header("X-Olaria-Chave", chave)
    req.add_header("X-Olaria-Sujeito", sujeito or "ti")
    req.add_header("X-Olaria-Origem", "ops promover")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_OLARIA_S) as resp:
            if resp.status != _HTTP_OK:
                return []
            bruto = resp.read()
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, socket.timeout, http.client.HTTPException, OSError):
        return []
    try:
        dados = json.loads(bruto or b"{}")
        doc = yaml.safe_load(str(dados.get("yaml") or ""))
    except (ValueError, yaml.YAMLError):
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
    limpo = caminho.strip().strip("/")
    return limpo


def _carregar_stacks_projecao(prod_raiz: Path, env: Mapping[str, str], caminho_explicit: Path | None = None) -> list[dict[str, Any]]:
    if caminho_explicit is not None:
        caminho = caminho_explicit
    else:
        proj_dir = Path((env.get("PF_PROJECOES_DIR") or "").strip() or str(prod_raiz / "projecoes"))
        caminho = proj_dir / "current" / "stacks.json"
    try:
        bruto = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    lista = bruto.get("stacks") if isinstance(bruto, Mapping) else bruto
    if not isinstance(lista, list):
        return []
    return [dict(item) for item in lista if isinstance(item, Mapping) and item.get("slug")]


def _carregar_ofertas_fallback(raizes_busca: Sequence[Path]) -> dict[str, tuple[str, tuple[str, ...]]]:
    """Lê `ofertas/biblioteca/*.yaml` como fallback quando a Olaria estiver fora do ar."""
    mapa: dict[str, tuple[str, tuple[str, ...]]] = {}
    for raiz in raizes_busca:
        pasta = raiz / "ofertas" / "biblioteca"
        if not pasta.is_dir():
            continue
        for arq in sorted(pasta.glob("*.yaml")):
            try:
                doc = yaml.safe_load(arq.read_text(encoding="utf-8"))
            except (OSError, yaml.YAMLError):
                continue
            if not isinstance(doc, Mapping):
                continue
            slug = str(doc.get("nome") or arq.stem).strip()
            ponto = str(doc.get("ponto_de_entrada") or "").strip()
            if not slug or "@" not in ponto:
                continue
            repo_p, _, rel = ponto.partition("@")
            rel_path = Path(rel)
            pasta_rel = str(rel_path.parent) if rel_path.name == "__init__.py" else str(rel_path)
            caminho = _normalizar_caminho_rel(pasta_rel)
            if repo_p.strip() and caminho and slug not in mapa:
                mapa[slug] = (repo_p.strip(), (caminho,))
    return mapa


def resolver_catalogo_bibliotecas(
    *,
    stacks: Sequence[Mapping[str, Any]],
    prod_raiz: Path,
    instancia_dir: Path,
    arvore_candidata: Path | None = None,
    env: Mapping[str, str] | None = None,
    fichas_biblioteca: Sequence[Mapping[str, Any]] | None = None,
    fichas_componente: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, InfoBiblioteca]:
    """Combina Olaria, `stacks.json` e ofertas locais no mapa de bibliotecas da casa."""
    ambiente = dict(os.environ if env is None else env)
    importadoras_por_bib: dict[str, set[str]] = {}
    for st in stacks:
        slug_st = str(st.get("slug") or "").strip()
        if not slug_st:
            continue
        for bib in _lista_texto(st.get("bibliotecas")):
            bib_slug = bib.removeprefix("biblioteca:").strip()
            if bib_slug:
                importadoras_por_bib.setdefault(bib_slug, set()).add(slug_st)

    if fichas_biblioteca is None or fichas_componente is None:
        url = (ambiente.get("OLARIA_URL") or OLARIA_URL_PADRAO).strip()
        chave = _ler_chave_olaria(ambiente, instancia_dir)
        sujeito = (ambiente.get("PF_CADEIRA") or ambiente.get("PF_SUJEITO") or "ti").strip()
        bibs_olaria = (
            list(fichas_biblioteca)
            if fichas_biblioteca is not None
            else _post_olaria(url, chave, sujeito, "/ler", {"classe": "biblioteca", "fichas": True})
        )
        comps_olaria = (
            list(fichas_componente)
            if fichas_componente is not None
            else _post_olaria(url, chave, sujeito, "/ler", {"classe": "componente", "fichas": True})
        )
    else:
        bibs_olaria = list(fichas_biblioteca)
        comps_olaria = list(fichas_componente)

    comp_por_chave: dict[str, Mapping[str, Any]] = {}
    for comp in comps_olaria:
        ch = str(comp.get("chave") or "").strip()
        if ch:
            comp_por_chave[ch] = comp

    resultado: dict[str, InfoBiblioteca] = {}
    for bib in bibs_olaria:
        ch_bib = str(bib.get("chave") or "").strip()
        if not ch_bib:
            continue
        slug = ch_bib.removeprefix("biblioteca:").strip()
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
        if repo_prov and caminhos:
            resultado[slug] = InfoBiblioteca(
                slug=slug,
                repo_provedor=repo_prov,
                caminhos=tuple(caminhos),
                stacks_importadoras=tuple(sorted(importadoras_por_bib.get(slug, set()))),
            )

    raizes_fallback = [p for p in (arvore_candidata, prod_raiz / "platafirma-harness" / "current", Path(__file__).resolve().parents[2]) if p is not None]
    for slug, (repo_prov, caminhos_t) in _carregar_ofertas_fallback(raizes_fallback).items():
        if slug not in resultado:
            resultado[slug] = InfoBiblioteca(
                slug=slug,
                repo_provedor=repo_prov,
                caminhos=caminhos_t,
                stacks_importadoras=tuple(sorted(importadoras_por_bib.get(slug, set()))),
            )
    return resultado


def verificar_montagem(
    *,
    repo: str,
    sha: str,
    arvore: Path,
    stack_alvo: str = "",
    prod_raiz: Path,
    instancia_dir: Path,
    stacks: Sequence[Mapping[str, Any]] | None = None,
    catalogo: Mapping[str, InfoBiblioteca] | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Confere na montagem que cada biblioteca declarada em `importa` existe no ambiente alvo."""
    ambiente = dict(os.environ if env is None else env)
    lista_stacks = list(stacks) if stacks is not None else _carregar_stacks_projecao(prod_raiz, ambiente)
    alvos = [
        st
        for st in lista_stacks
        if (str(st.get("slug") or "").strip() == stack_alvo if stack_alvo else str(st.get("repo") or "").strip() == repo)
    ]
    cat = (
        dict(catalogo)
        if catalogo is not None
        else resolver_catalogo_bibliotecas(
            stacks=lista_stacks,
            prod_raiz=prod_raiz,
            instancia_dir=instancia_dir,
            arvore_candidata=arvore,
            env=ambiente,
        )
    )
    verificadas: list[dict[str, str]] = []
    ausentes: list[dict[str, str]] = []
    atalhos = Path((ambiente.get("PLATAFIRMA_RELEASE") or "").strip() or str(prod_raiz / "current"))

    for st in alvos:
        slug_st = str(st.get("slug") or "").strip()
        bibs = [b.removeprefix("biblioteca:").strip() for b in _lista_texto(st.get("bibliotecas"))]
        for bib_slug in bibs:
            if not bib_slug:
                continue
            info = cat.get(bib_slug)
            if info is None:
                ausentes.append({"stack": slug_st, "biblioteca": bib_slug, "motivo": "biblioteca sem provedor conhecido"})
                continue
            base = arvore if info.repo_provedor == repo else (prod_raiz / info.repo_provedor / "current")
            base_alt = atalhos / info.repo_provedor.removeprefix("platafirma-")
            encontrada = ""
            for rel in info.caminhos:
                for raiz_base in (base, base_alt):
                    cand = raiz_base / rel
                    if cand.exists():
                        encontrada = str(cand)
                        break
                if encontrada:
                    break
            if encontrada:
                verificadas.append({"stack": slug_st, "biblioteca": bib_slug, "caminho": encontrada})
            else:
                esperado = str(base / info.caminhos[0]) if info.caminhos else str(base)
                ausentes.append(
                    {
                        "stack": slug_st,
                        "biblioteca": bib_slug,
                        "motivo": f"caminho ausente no ambiente alvo: {esperado}",
                    }
                )
    return {
        "ok": len(ausentes) == 0,
        "repo": repo,
        "sha": sha,
        "verificadas": verificadas,
        "ausentes": ausentes,
    }


def _caminho_tocado(arquivo: str, caminhos_comp: Sequence[str]) -> bool:
    arq = _normalizar_caminho_rel(arquivo)
    for c in caminhos_comp:
        base = _normalizar_caminho_rel(c)
        if not base:
            continue
        if arq == base or arq.startswith(base + "/"):
            return True
    return False


def _ler_diff_git(espelho: Path, anterior: str, sha: str) -> tuple[list[str], bool]:
    if not anterior or not espelho.is_dir():
        return [], True
    if anterior == sha:
        return [], False
    proc = subprocess.run(
        ["git", f"--git-dir={espelho}", "diff", "--name-only", anterior, sha],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return [], True
    return [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()], False


def detectar_consumidoras_afetadas(
    *,
    repo: str,
    sha: str,
    anterior: str = "",
    espelho: Path | None = None,
    prod_raiz: Path,
    instancia_dir: Path,
    stacks: Sequence[Mapping[str, Any]] | None = None,
    catalogo: Mapping[str, InfoBiblioteca] | None = None,
    arquivos_mudados: Sequence[str] | None = None,
    diff_indisponivel_forcado: bool | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Calcula bibliotecas alteradas no diff e stacks consumidoras a reiniciar na troca."""
    ambiente = dict(os.environ if env is None else env)
    lista_stacks = list(stacks) if stacks is not None else _carregar_stacks_projecao(prod_raiz, ambiente)
    arvore_cand = prod_raiz / repo / sha
    cat = (
        dict(catalogo)
        if catalogo is not None
        else resolver_catalogo_bibliotecas(
            stacks=lista_stacks,
            prod_raiz=prod_raiz,
            instancia_dir=instancia_dir,
            arvore_candidata=arvore_cand if arvore_cand.is_dir() else None,
            env=ambiente,
        )
    )
    bibs_do_repo = [info for info in cat.values() if info.repo_provedor == repo]
    if not bibs_do_repo:
        return {
            "bibliotecas_alteradas": [],
            "stacks_consumidoras": [],
            "diff_indisponivel": False,
            "detalhes": [],
        }

    if arquivos_mudados is not None:
        mudados = list(arquivos_mudados)
        diff_indisp = bool(diff_indisponivel_forcado)
    else:
        esp = espelho or (prod_raiz / repo / ".repo.git")
        mudados, diff_indisp = _ler_diff_git(esp, anterior, sha)

    stacks_do_proprio_repo = {
        str(st.get("slug") or "").strip()
        for st in lista_stacks
        if str(st.get("repo") or "").strip() == repo
    }

    bibs_alteradas: list[str] = []
    consumidoras: set[str] = set()
    detalhes: list[dict[str, Any]] = []

    for info in sorted(bibs_do_repo, key=lambda b: b.slug):
        mudou = diff_indisp or any(_caminho_tocado(arq, info.caminhos) for arq in mudados)
        if not mudou:
            continue
        bibs_alteradas.append(info.slug)
        alvos_st = sorted(s for s in info.stacks_importadoras if s not in stacks_do_proprio_repo)
        consumidoras.update(alvos_st)
        detalhes.append(
            {
                "biblioteca": info.slug,
                "caminhos": list(info.caminhos),
                "stacks": alvos_st,
            }
        )

    return {
        "bibliotecas_alteradas": bibs_alteradas,
        "stacks_consumidoras": sorted(consumidoras),
        "diff_indisponivel": diff_indisp,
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
    args = _parsear_args(sys.argv[1:] if argv is None else argv)
    prod_raiz = Path((os.environ.get("PF_RELEASE_RAIZ") or "/opt/platafirma").strip())
    instancia = Path((os.environ.get("PLATAFIRMA_INSTANCIA") or "/srv/platafirma/casa").strip())
    stacks_arq = Path(args.stacks_arquivo) if args.stacks_arquivo else None
    stacks = _carregar_stacks_projecao(prod_raiz, os.environ, caminho_explicit=stacks_arq)

    if args.acao == "verificar-montagem":
        arvore = Path(args.arvore) if args.arvore else (prod_raiz / args.repo / args.sha)
        res = verificar_montagem(
            repo=args.repo.strip(),
            sha=args.sha.strip(),
            arvore=arvore,
            stack_alvo=args.stack.strip(),
            prod_raiz=prod_raiz,
            instancia_dir=instancia,
            stacks=stacks,
        )
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res["ok"] else 3

    espelho = Path(args.espelho) if args.espelho else (prod_raiz / args.repo / ".repo.git")
    res = detectar_consumidoras_afetadas(
        repo=args.repo.strip(),
        sha=args.sha.strip(),
        anterior=args.anterior.strip(),
        espelho=espelho,
        prod_raiz=prod_raiz,
        instancia_dir=instancia,
        stacks=stacks,
    )
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
