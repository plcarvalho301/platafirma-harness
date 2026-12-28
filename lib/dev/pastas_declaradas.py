# componente: componente:verbo-repo
"""Declaração das pastas soltas: nome curto e caminho, num arquivo da conta que roda o `dev`."""
from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

from .portas import DetalheErro, ErroDev

PREFIXO = "pasta:"


def eh_pasta(alvo: str) -> bool:
    """Diz se o alvo da chamada é uma pasta solta (`pasta:<nome>`), e não um repositório."""
    return alvo.startswith(PREFIXO)


def arquivo_de_pastas(env: Mapping[str, str]) -> Path:
    """Arquivo das declarações, vizinho do que declara a raiz da bancada."""
    da_bancada = env.get("PLATAFIRMA_ARQUIVO_BANCADA", "").strip()
    vizinho = Path(da_bancada) if da_bancada else Path.home() / ".config" / "platafirma" / "bancada"
    return vizinho.with_name("pastas-da-bancada.json")


def ler_declaradas(env: Mapping[str, str]) -> dict[str, dict[str, str]]:
    """Declarações por nome. Arquivo ilegível é falha, e não lista vazia: o `sanear` depende dela."""
    arquivo = arquivo_de_pastas(env)
    try:
        return dict(json.loads(arquivo.read_text(encoding="utf-8"))["pastas"])
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ErroDev(
            3,
            "dependencia-indisponivel",
            DetalheErro(
                onde="pastas declaradas",
                recebido=str(exc),
                regra="O arquivo das pastas declaradas precisa estar legível.",
                cura=f"Confira o arquivo {arquivo}.",
                fatos={"dependencia": str(arquivo)},
            ),
        ) from exc


def pasta_que_toca(env: Mapping[str, str], caminho: Path) -> str | None:
    """Nome da pasta declarada que é `caminho`, está dentro dele ou o contém."""
    alvo = caminho.resolve()
    for nome, declarada in ler_declaradas(env).items():
        pasta = Path(declarada["caminho"])
        if alvo.is_relative_to(pasta) or pasta.is_relative_to(alvo):
            return nome
    return None
