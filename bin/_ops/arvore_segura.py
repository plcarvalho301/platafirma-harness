#!/usr/bin/env python3
"""Listagem e busca em árvore filtrando superfícies vedadas (`eh_segredo`) antes de abrir ou listar (DT #1389)."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

_LIB_DIR = Path(__file__).resolve().parents[2] / "lib"
if str(_LIB_DIR) not in sys.path:
    sys.path.insert(0, str(_LIB_DIR))

from cliente_io.vedacao import eh_reservado_seg, eh_segredo

_TAMANHO_LOTE = 250
_TIMEOUT_GIT_S = 60


@dataclass(frozen=True)
class OpcoesBusca:
    """Parâmetros da busca segura em árvore."""

    termos: tuple[str, ...]
    prefixos: tuple[str, ...] = ()
    git_bin: str = "git"
    ref: str = ""
    repo: str = ""
    literal: bool = False
    ignore_case: bool = False


def _eh_vedado(raiz: Path, rel: str, *, repo: str = "") -> bool:
    if eh_segredo(rel) or eh_reservado_seg(rel, raiz=raiz, repositorio=repo or None):
        return True
    vedado = False
    try:
        completo = raiz / rel
        if eh_segredo(completo) or eh_reservado_seg(completo, raiz=raiz, repositorio=repo or None):
            vedado = True
        elif completo.is_symlink():
            resolvido = completo.resolve(strict=False)
            vedado = eh_segredo(resolvido) or eh_reservado_seg(resolvido, raiz=raiz, repositorio=repo or None)
    except OSError:
        vedado = True
    return vedado


def _coincide_prefixo(rel: str, prefixos: tuple[str, ...]) -> bool:
    if not prefixos:
        return True
    for pref in prefixos:
        p = pref.rstrip("/")
        if rel == p or rel.startswith((p + "/", p)):
            return True
    return False


def _listar_via_git(raiz: Path, prefs: tuple[str, ...], *, git_bin: str, ref: str) -> list[str]:
    if ref:
        cmd = [git_bin, "-C", str(raiz), "ls-tree", "-r", "--name-only", ref]
        if prefs:
            cmd.extend(["--", *prefs])
    else:
        cmd = [git_bin, "-C", str(raiz), "ls-files"]
        if prefs:
            cmd.append("--")
            for p in prefs:
                cmd.append(p)
                if not p.endswith("*"):
                    cmd.append(f"{p}*")
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=_TIMEOUT_GIT_S, check=False)
    return [ln for ln in proc.stdout.splitlines() if ln]


def _listar_via_walk(raiz: Path, prefs: tuple[str, ...], *, repo: str) -> list[str]:
    def _coletar(filtros: tuple[str, ...]) -> list[str]:
        achados: list[str] = []
        for d, subdirs, arqs in os.walk(raiz):
            subdirs[:] = sorted(s for s in subdirs if s != ".git")
            for a in sorted(arqs):
                rel = os.path.relpath(os.path.join(d, a), raiz)
                if _coincide_prefixo(rel, filtros):
                    achados.append(rel)
        return achados

    brutos = _coletar(prefs)
    if not brutos and prefs and repo == "abertura":
        prefs_ab = tuple(f"abertura/{p.rstrip('/')}" for p in prefs)
        brutos = _coletar(prefs_ab)
    return brutos


def listar_arquivos_permitidos(
    raiz: Path,
    *,
    prefixos: list[str] | tuple[str, ...] | None = None,
    git_bin: str = "git",
    ref: str = "",
    repo: str = "",
) -> list[str]:
    """Lista arquivos relativos sob `raiz`, removendo qualquer caminho vedado por `eh_segredo`."""
    prefs = tuple(p for p in (prefixos or ()) if p)
    if ref or (raiz / ".git").exists():
        brutos = _listar_via_git(raiz, prefs, git_bin=git_bin, ref=ref)
    else:
        brutos = _listar_via_walk(raiz, prefs, repo=repo)
    return [rel for rel in sorted(set(brutos)) if not _eh_vedado(raiz, rel, repo=repo)]


def _filtrar_linhas_grep(raiz: Path, saida: str, prefixo_ref: str, *, repo: str = "") -> list[str]:
    linhas: list[str] = []
    for ln in saida.splitlines():
        if not ln:
            continue
        limpa = ln[len(prefixo_ref) :] if prefixo_ref and ln.startswith(prefixo_ref) else ln
        arq = limpa.split(":", 1)[0]
        if not _eh_vedado(raiz, arq, repo=repo):
            linhas.append(limpa)
    return linhas


def procurar_em_arvore(raiz: Path, opcoes: OpcoesBusca) -> list[str]:
    """Filtra arquivos vedados e reservados ao `seg` antes de invocar `git grep`."""
    permitidos = listar_arquivos_permitidos(
        raiz, prefixos=opcoes.prefixos, git_bin=opcoes.git_bin, ref=opcoes.ref, repo=opcoes.repo
    )
    if not permitidos:
        return []

    grep_flags = ["-n", "-F" if opcoes.literal else "-E"]
    if opcoes.ignore_case:
        grep_flags.append("-i")
    if not opcoes.ref and not (raiz / ".git").exists():
        grep_flags.append("--no-index")

    padroes = [tok for t in opcoes.termos for tok in ("-e", t)]
    prefixo_ref = f"{opcoes.ref}:" if opcoes.ref else ""
    linhas_saida: list[str] = []
    for i in range(0, len(permitidos), _TAMANHO_LOTE):
        lote = permitidos[i : i + _TAMANHO_LOTE]
        cmd = [opcoes.git_bin, "-C", str(raiz), "grep", *grep_flags, *padroes]
        if opcoes.ref:
            cmd.append(opcoes.ref)
        cmd.extend(["--", *lote])
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=_TIMEOUT_GIT_S, check=False)
        if proc.stdout:
            linhas_saida.extend(_filtrar_linhas_grep(raiz, proc.stdout, prefixo_ref, repo=opcoes.repo))
    return linhas_saida


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="arvore_segura")
    sub = parser.add_subparsers(dest="ato", required=True)

    p_lis = sub.add_parser("listar")
    p_lis.add_argument("--raiz", required=True)
    p_lis.add_argument("--git", default="git")
    p_lis.add_argument("--ref", default="")
    p_lis.add_argument("--repo", default="")
    p_lis.add_argument("--prefixo", action="append", default=[])

    p_pro = sub.add_parser("procurar")
    p_pro.add_argument("--raiz", required=True)
    p_pro.add_argument("--git", default="git")
    p_pro.add_argument("--ref", default="")
    p_pro.add_argument("--repo", default="")
    p_pro.add_argument("--literal", action="store_true")
    p_pro.add_argument("--ignore-case", action="store_true")
    p_pro.add_argument("--termo", action="append", required=True)
    p_pro.add_argument("--prefixo", action="append", default=[])

    ns = parser.parse_args(argv)
    raiz = Path(ns.raiz)
    if ns.ato == "listar":
        arqs = listar_arquivos_permitidos(
            raiz, prefixos=ns.prefixo, git_bin=ns.git, ref=ns.ref, repo=ns.repo
        )
        if arqs:
            sys.stdout.write("\n".join(arqs) + "\n")
        return 0

    linhas = procurar_em_arvore(
        raiz,
        OpcoesBusca(
            termos=tuple(ns.termo),
            prefixos=tuple(ns.prefixo),
            git_bin=ns.git,
            ref=ns.ref,
            repo=ns.repo,
            literal=ns.literal,
            ignore_case=ns.ignore_case,
        ),
    )
    if linhas:
        sys.stdout.write("\n".join(linhas) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
