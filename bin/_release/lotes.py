"""Antes de recriar conhecimento, declarar os lotes em voo (#2856 linha 140, DT #1620)."""
from __future__ import annotations

import json
import os
import subprocess
import sys

ROLE_LEITURA = "analise_leitura"
PGOPTIONS_RO = "-c default_transaction_read_only=on"
SQL = """SELECT coalesce(json_agg(id::text ORDER BY criado_em), '[]'::json)
           FROM acervo.lote_reextracao WHERE estado = 'aplicando'"""


def _caminho_projecao_bancos() -> str:
    proj = (os.environ.get("PF_PROJECOES_DIR") or "").strip()
    if proj:
        return os.path.join(proj, "current", "bancos.json")
    raiz = (
        os.environ.get("PROD_RAIZ")
        or os.environ.get("PF_RELEASE_RAIZ")
        or os.environ.get("PLATAFIRMA_RELEASE_RAIZ")
        or "/opt/platafirma"
    ).strip()
    return os.path.join(raiz, "projecoes", "current", "bancos.json")


def _banco_rag() -> tuple[str, str, str]:
    """Resolve `(conteiner, role, base)` do banco rag via projeção `bancos.json` (Política 0012)."""
    arq = (os.environ.get("PF_REGISTRO_BANCOS") or "").strip() or _caminho_projecao_bancos()
    padrao = ("rag-extractor-pg", ROLE_LEITURA, "rag_extractor")
    try:
        with open(arq, encoding="utf-8") as fh:
            bruto = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return padrao
    dados = bruto.get("bancos") if isinstance(bruto, dict) and isinstance(bruto.get("bancos"), dict) else bruto
    if isinstance(dados, dict):
        for chave in ("rag", "acervo"):
            info = dados.get(chave)
            if isinstance(info, dict):
                ctr = str(info.get("conteiner") or "").strip()
                base = str(info.get("base") or "").strip()
                if ctr and base:
                    return (ctr, ROLE_LEITURA, base)
    return padrao


def conferir(*, confirmar: bool = False) -> int:
    ctr, usr, base = _banco_rag()
    env = dict(os.environ)
    env.setdefault("DOCKER_HOST", f"unix:///run/user/{os.getuid()}/docker.sock")
    try:
        proc = subprocess.run(
            [
                "docker", "exec", "-e", f"PGOPTIONS={PGOPTIONS_RO}", "-i", ctr,
                "psql", "-X", "-U", usr, "-d", base, "-tA",
                "-v", "ON_ERROR_STOP=1", "-c", SQL,
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
            check=False,
        )
        if proc.returncode:
            print("release: não consegui conferir lotes de transcrição: " + proc.stderr[-300:],
                  file=sys.stderr)
            return 3
        linhas = [linha.strip() for linha in proc.stdout.splitlines() if linha.strip().startswith("[")]
        lotes = json.loads(linhas[0] if len(linhas) == 1 else proc.stdout.strip())
        if not isinstance(lotes, list):
            raise TypeError("lista de lotes inválida")
    except (OSError, subprocess.SubprocessError, ValueError, TypeError) as exc:
        print(f"release: não consegui conferir lotes de transcrição: {exc}", file=sys.stderr)
        return 3
    if not lotes:
        return 0
    print("release: lote(s) de transcrição em voo: " + ", ".join(lotes) +
          ". A recriação interrompe o processo; a fila durável retoma na subida.", file=sys.stderr)
    if not confirmar:
        print("release: current preservado; repita com --confirmar-lotes para autorizar a interrupção.",
              file=sys.stderr)
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(conferir(confirmar="--confirmar" in sys.argv[1:]))
