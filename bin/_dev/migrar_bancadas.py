#!/usr/bin/env python3
"""Migração única das bancadas abertas para a partição sem cadeira (#4560 t1).

Move cada wt/<repo>/<cadeira>/<card>[-<slug>] para wt/<repo>/<card>[-<slug>] com
`git worktree move`. Em platafirma-casa, remove wt/platafirma-casa/<cadeira>/main
quando limpa e contida em origin/main (junto com o ramo <cadeira>/main), e lista
sem mexer a que tiver mudança não commitada ou commit fora de origin/main.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


def _git(repo_dir: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _raiz_bancada(arg: str | None) -> Path:
    if arg:
        return Path(arg)
    env = (os.environ.get("PLATAFIRMA_BANCADA") or "").strip()
    if env:
        return Path(env)
    arq = Path.home() / ".config" / "platafirma" / "bancada"
    if arq.is_file():
        for ln in arq.read_text(encoding="utf-8").splitlines():
            s = ln.strip()
            if s and not s.startswith("#"):
                return Path(s)
    return Path("/home/claudinho/AI")


def _migrar_casa(raiz: Path, *, ensaio: bool) -> int:
    wt_casa = raiz / "wt" / "platafirma-casa"
    base = raiz / "platafirma-casa"
    if not wt_casa.is_dir() or not (base / ".git").exists():
        return 0
    erros = 0
    for cad_dir in sorted(wt_casa.iterdir()):
        if not cad_dir.is_dir() or cad_dir.name.startswith("."):
            continue
        if (cad_dir / ".git").exists():
            continue  # já é worktree de sessão (wt/platafirma-casa/<sessao>)
        wt_main = cad_dir / "main"
        if not wt_main.is_dir() or not (wt_main / ".git").exists():
            continue
        sujo = bool(_git(wt_main, ["status", "--porcelain"]).stdout.strip())
        head = _git(wt_main, ["rev-parse", "HEAD"]).stdout.strip()
        em_main = (
            bool(head)
            and _git(base, ["merge-base", "--is-ancestor", head, "origin/main"]).returncode == 0
        )
        if sujo or not em_main:
            motivo = "suja" if sujo else "commits fora de origin/main"
            print(f"platafirma-casa/{cad_dir.name}/main: mantida ({motivo})")
            continue
        ramo = f"{cad_dir.name}/main"
        if ensaio:
            print(f"platafirma-casa/{cad_dir.name}/main: removeria worktree e ramo {ramo}")
            continue
        rm = _git(base, ["worktree", "remove", str(wt_main)])
        if rm.returncode != 0:
            print(f"platafirma-casa/{cad_dir.name}/main: erro ao remover ({rm.stderr.strip()})", file=sys.stderr)
            erros += 1
            continue
        _git(base, ["branch", "-D", ramo])
        try:
            cad_dir.rmdir()
        except OSError:
            pass
        print(f"platafirma-casa/{cad_dir.name}/main: removida (ramo {ramo} apagado)")
    return erros


def _migrar_codigo(raiz: Path, *, ensaio: bool) -> int:
    wt_root = raiz / "wt"
    if not wt_root.is_dir():
        return 0
    erros = 0
    for repo_dir in sorted(wt_root.iterdir()):
        if not repo_dir.is_dir() or repo_dir.name.startswith(".") or repo_dir.name == "platafirma-casa":
            continue
        base = raiz / repo_dir.name
        if not (base / ".git").exists():
            continue
        por_nome: dict[str, list[Path]] = {}
        for cad_dir in sorted(repo_dir.iterdir()):
            if not cad_dir.is_dir() or cad_dir.name.startswith(".") or (cad_dir / ".git").exists():
                continue
            for wt in sorted(cad_dir.iterdir()):
                if wt.is_dir() and (wt / ".git").exists():
                    por_nome.setdefault(wt.name, []).append(wt)
        for nome, origens in sorted(por_nome.items()):
            destino = repo_dir / nome
            if len(origens) > 1:
                lista = ", ".join(str(p) for p in origens)
                print(f"{repo_dir.name}/{nome}: conflito (duas cadeiras): {lista}", file=sys.stderr)
                erros += 1
                continue
            src = origens[0]
            if destino.exists():
                print(f"{repo_dir.name}/{nome}: destino já existe ({destino}); origem {src} mantida", file=sys.stderr)
                erros += 1
                continue
            if ensaio:
                print(f"{repo_dir.name}/{nome}: moveria {src} -> {destino}")
                continue
            mv = _git(base, ["worktree", "move", str(src), str(destino)])
            if mv.returncode != 0:
                print(f"{repo_dir.name}/{nome}: erro em worktree move ({mv.stderr.strip()})", file=sys.stderr)
                erros += 1
                continue
            try:
                src.parent.rmdir()
            except OSError:
                pass
            print(f"{repo_dir.name}/{nome}: movida -> {destino}")
    return erros


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Migra bancadas para wt/<repo>/<card>-<slug>.")
    ap.add_argument("--bancada", default=None, help="Raiz da bancada (padrão: PLATAFIRMA_BANCADA).")
    ap.add_argument("--ensaio", action="store_true", help="Apenas relata o que faria.")
    ns = ap.parse_args(argv)
    raiz = _raiz_bancada(ns.bancada)
    erros = _migrar_codigo(raiz, ensaio=ns.ensaio) + _migrar_casa(raiz, ensaio=ns.ensaio)
    return 1 if erros else 0


if __name__ == "__main__":
    raise SystemExit(main())
