"""stack_declara — que stack declara cada serviço e cada componente, lido da ligação `declara` da ficha de stack.

A ligação sai da stack. A ficha de serviço ou de componente lida em lote não traz a chegada, e por isso
quem parte dela monta aqui o índice a partir das fichas de stack.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

LIGACAO = "declara"
PREFIXO_COMPONENTE = "componente:"


def _alvos(valor: Any) -> list[str]:
    itens = valor if isinstance(valor, list | tuple) else [valor]
    alvos: list[str] = []
    for item in itens:
        bruto = item.get("alvo") or item.get("chave") if isinstance(item, Mapping) else item
        alvo = str(bruto or "").strip()
        if alvo:
            alvos.append(alvo)
    return alvos


def _declarados(ficha_stack: Mapping[str, Any]) -> list[str]:
    ligacoes = ficha_stack.get("ligacoes")
    if not isinstance(ligacoes, Mapping):
        return []
    saida = ligacoes.get("saida")
    bloco = saida if isinstance(saida, Mapping) else ligacoes
    return list(dict.fromkeys(_alvos(bloco.get(LIGACAO))))


def servicos_declarados(ficha_stack: Mapping[str, Any]) -> list[str]:
    """As chaves dos serviços que a stack declara, na ordem da ficha.

    Motor, porta e outras classes filhas de serviço levam prefixo próprio; o componente é o único
    destino da ligação que não é serviço.
    """
    return [chave for chave in _declarados(ficha_stack) if not chave.startswith(PREFIXO_COMPONENTE)]


def componentes_declarados(ficha_stack: Mapping[str, Any]) -> list[str]:
    """As chaves dos componentes que a stack declara sem serviço no meio, na ordem da ficha."""
    return [chave for chave in _declarados(ficha_stack) if chave.startswith(PREFIXO_COMPONENTE)]


def _indice_de_stacks(
    fichas_stack: Iterable[Mapping[str, Any]],
    declarados: Callable[[Mapping[str, Any]], list[str]],
) -> dict[str, list[str]]:
    indice: dict[str, list[str]] = {}
    for ficha in fichas_stack:
        if not isinstance(ficha, Mapping):
            continue
        chave = str(ficha.get("chave") or "").strip()
        if not chave:
            continue
        for alvo in declarados(ficha):
            indice.setdefault(alvo, []).append(chave)
    return indice


def stacks_por_servico(fichas_stack: Iterable[Mapping[str, Any]]) -> dict[str, list[str]]:
    """{chave do serviço: chaves das stacks que o declaram, na ordem das fichas}."""
    return _indice_de_stacks(fichas_stack, servicos_declarados)


def stacks_por_componente(fichas_stack: Iterable[Mapping[str, Any]]) -> dict[str, list[str]]:
    """{chave do componente: chaves das stacks que o declaram direto, na ordem das fichas}."""
    return _indice_de_stacks(fichas_stack, componentes_declarados)


def stack_por_servico(fichas_stack: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """{chave do serviço: chave da primeira stack que o declara}."""
    return {servico: stacks[0] for servico, stacks in stacks_por_servico(fichas_stack).items()}
