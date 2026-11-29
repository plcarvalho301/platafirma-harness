"""Projeções locais herméticas para testes de release e teste (card #4417, política 0012).

A produção lê terceiros, stacks e bancos pela projeção `projecoes/current` (ou pelo leitor
único), nunca pela Olaria por HTTP. Teste não fala com o leitor real do host: grava a projeção
num diretório temporário e aponta `PF_PROJECOES_DIR` para ele. `PF_PROJECOES_DESLIGADO=1`
dispensa a compilação das projeções na promoção (que precisaria do leitor).
"""
from __future__ import annotations

import json
from pathlib import Path

_PROCEDENCIA = {
    "versao_formato": 1,
    "ficha": ["classe:stack"],
    "fornada": "fornada-teste",
    "revisao": "abc1234",
    "digest": "0" * 64,
}


def _terceiros_da_fixture(terceiros: dict | None) -> list[dict[str, str]]:
    itens: list[dict[str, str]] = []
    for nome, item in (terceiros or {}).items():
        if str(nome).startswith("_") or not isinstance(item, dict):
            continue
        itens.append(
            {
                "nome": str(nome),
                "familia": item.get("familia", "platafirma-harness"),
                "destino": item.get("destino", f"terceiros/{nome}"),
                "sha256": item.get("sha256", ""),
                "url": item.get("url", ""),
            }
        )
    return itens


def projecao_local(raiz: Path, terceiros: dict | None = None) -> dict[str, str]:
    """Grava `<raiz>/current/{terceiros,stacks,bancos}.json` e devolve o ambiente que os usa."""
    atual = Path(raiz) / "current"
    atual.mkdir(parents=True, exist_ok=True)
    corpos = {
        "terceiros.json": {"terceiros": _terceiros_da_fixture(terceiros)},
        "stacks.json": {"stacks": []},
        "bancos.json": {"bancos": {}},
    }
    for nome, corpo in corpos.items():
        (atual / nome).write_text(json.dumps({"procedencia": _PROCEDENCIA, **corpo}), encoding="utf-8")
    return {"PF_PROJECOES_DIR": str(raiz), "PF_PROJECOES_DESLIGADO": "1"}
