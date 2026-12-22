"""stack_declara — que stack declara cada serviço, lido da ligação `declara` da ficha de stack.

A ligação sai da stack. A ficha de serviço lida em lote não traz a chegada, e por isso quem parte do
serviço monta aqui o índice a partir das fichas de stack.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

LIGACAO = "declara"


def _alvos(valor: Any) -> list[str]:
    itens = valor if isinstance(valor, list | tuple) else [valor]
    alvos: list[str] = []
    for item in itens:
        bruto = item.get("alvo") or item.get("chave") if isinstance(item, Mapping) else item
        alvo = str(bruto or "").strip()
        if alvo:
            alvos.append(alvo)
    return alvos


def servicos_declarados(ficha_stack: Mapping[str, Any]) -> list[str]:
    """As chaves dos serviços que a stack declara, na ordem da ficha."""
    ligacoes = ficha_stack.get("ligacoes")
    if not isinstance(ligacoes, Mapping):
        return []
    saida = ligacoes.get("saida")
    bloco = saida if isinstance(saida, Mapping) else ligacoes
    return list(dict.fromkeys(_alvos(bloco.get(LIGACAO))))


def stack_por_servico(fichas_stack: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """{chave do serviço: chave da stack que o declara}."""
    indice: dict[str, str] = {}
    for ficha in fichas_stack:
        if not isinstance(ficha, Mapping):
            continue
        chave = str(ficha.get("chave") or "").strip()
        if not chave:
            continue
        for servico in servicos_declarados(ficha):
            indice.setdefault(servico, chave)
    return indice
