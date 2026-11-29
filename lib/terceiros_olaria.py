"""Leitura de artefatos de terceiros pela projeção compilada ou leitor único (política 0012).

Lê primeiro `projecoes/current/terceiros.json` (validando `versao_formato`) e,
quando não há projeção ainda, consulta as fichas de `stack` pelo leitor único.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Mapping
from typing import Any

from projecoes import (
    ErroProjecao,
    compilar_terceiros,
    ler_projecao_json,
)
from projecoes.compilador import (
    _abrir_cliente_leitor,
    _contexto_compilador,
    _ler_classe_pelo_leitor,
)

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class OlariaIndisponivel(RuntimeError):
    """Projeção de terceiros e leitor único indisponíveis."""


def extrair_terceiros(mudanca: Mapping[str, Any]) -> list[dict[str, str]]:
    """Extrai a lista de artefatos de terceiros de um lote de fichas de `stack`."""
    fichas = mudanca.get("fichas") or []
    if not isinstance(fichas, list):
        return []
    return compilar_terceiros(fichas)


def ler_terceiros_da_olaria(
    env: Mapping[str, str] | None = None,
    prazo_s: float = 15.0,
) -> list[dict[str, str]]:
    """Lê terceiros da projeção `terceiros.json` ou, na ausência dela, pelo leitor único."""
    del prazo_s
    amb = os.environ if env is None else env
    if (amb.get("PF_TERCEIROS_LEITOR") or "").strip() != "1":
        try:
            proj = ler_projecao_json("terceiros.json", env=amb)
            brutos = proj.get("terceiros")
            if isinstance(brutos, list):
                return [dict(item) for item in brutos if isinstance(item, Mapping)]
        except ErroProjecao:
            pass

    try:
        leitor = _abrir_cliente_leitor()
        _fornada, fichas = _ler_classe_pelo_leitor(leitor, _contexto_compilador(), "stack")
        return compilar_terceiros(fichas)
    except Exception as erro:  # noqa: BLE001
        raise OlariaIndisponivel(f"leitor único indisponível ao ler terceiros: {erro}") from erro


def shas_declarados(env: Mapping[str, str] | None = None) -> set[str]:
    """Conjunto de hashes SHA-256 declarados nas ligações `depende-de` de `stack`."""
    return {
        item["sha256"]
        for item in ler_terceiros_da_olaria(env)
        if item.get("sha256")
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="terceiros_olaria")
    parser.add_argument("--familia", default="")
    parser.add_argument("--shas", action="store_true")
    ns = parser.parse_args(argv)
    try:
        itens = ler_terceiros_da_olaria()
    except OlariaIndisponivel as erro:
        print(f"terceiros: não leu terceiros da projeção nem do leitor ({erro})", file=sys.stderr)
        return 3
    if ns.shas:
        for sha in sorted({i["sha256"] for i in itens if _SHA256_RE.match(i["sha256"])}):
            print(sha)
        return 0
    for i in itens:
        if ns.familia and i["familia"] != ns.familia:
            continue
        print(f"{i['nome']}\t{i['destino']}\t{i['sha256']}\t{i['url']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
