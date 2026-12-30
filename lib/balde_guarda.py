"""Guarda que proíbe coletar ou atualizar no balde de débito técnico itens que mencionem testes.

Ordem expressa do dono (2026-12-15): o balde de débito técnico não admite nem remede item que
mencione a possibilidade de testes (criar, alterar, subir ou cogitar teste). Os padrões espelham
a guarda aplicada na rota de escrita da `servico:eventos:eventos-api`.

A proibição vale só para ele: «Não pode lançar teste em BALDE DE DÉBITO» (dono, 2026-12-30).
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

BALDES_COM_GUARDA_DE_TESTE = frozenset({"debito-tecnico"})
MENSAGEM_PROIBICAO_TESTE_BALDE = (
    "É proibido registrar ou atualizar no balde de débito técnico item que mencione "
    "a possibilidade de testes: criar, alterar, subir ou cogitar teste."
)
CURA_PROIBICAO_TESTE_BALDE = (
    f"{MENSAGEM_PROIBICAO_TESTE_BALDE} Remova qualquer menção a teste, suíte ou arquivo de teste."
)

_RE_BALDE_TESTE_MAIUSCULO = re.compile(r"(?<![A-Za-z0-9])(?:VERDES|AUTOTESTES)(?![A-Za-z0-9])")
_RE_BALDE_TESTE_PALAVRA = re.compile(
    r"(?<![a-z0-9])(?:auto|re|sub|pre|pos|unit|integracao|contrato|carga|fumaca|smoke)?"
    r"test(?:e|es|ar|ado|ada|ados|adas|ando|ador|adora|adores|adoras|avel|aveis|abilidade|s|ing|ed|er|ers)?"
    r"(?![a-z0-9])"
)
_RE_BALDE_TESTE_FERRAMENTA = re.compile(
    r"(?<![a-z0-9])(?:suites?|pytest|vitest|jest|playwright|unittest|doctest|conftest|"
    r"cypress|mocha|jasmine|hypothesis|mutmut|coverage|bats|e2e|tdd|bdd|"
    r"mocks?|mockar|mockado|mockada|stubs?|dubles?|fixtures?|fixturas?)(?![a-z0-9])"
)
_RE_BALDE_TESTE_EXPRESSAO = re.compile(
    r"(?<![a-z0-9])(?:provas?\s+deterministic[ao]s?|listas?\s+de\s+portao|"
    r"oraculo\s+cego|casos?\s+erraticos?|quarentena\s+de\s+test\w*)(?![a-z0-9])"
)
_RE_BALDE_TESTE_CAMINHO = re.compile(
    r"(?:(?:^|[\s@/\\('\"`«])(?:testes|tests|__tests__|test|spec|specs|e2e|provas|suites)/|"
    r"(?:^|[\s@/\\('\"`«])(?:test_|tests_|prova_|spec_)[a-z0-9_.-]+|"
    r"[a-z0-9_.-]+(?:_test|_tests|_spec|\.test|\.spec)\.[a-z0-9]+|"
    r"(?:^|[\s@/\\('\"`«])(?:pytest\.ini|\.pytest\.ini|tox\.ini|conftest\.py|"
    r"(?:jest|vitest|playwright)\.config\.[a-z0-9]+))"
)


def _normalizar_para_guarda_teste(texto: str) -> str:
    sem_acento = "".join(
        ch for ch in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(ch)
    )
    return sem_acento.lower()


def detectar_mencao_teste_texto(texto: str) -> str | None:
    """Devolve o trecho que menciona a possibilidade de testes, ou None."""
    if not texto:
        return None
    achado = _RE_BALDE_TESTE_MAIUSCULO.search(texto)
    if achado is not None:
        return achado.group(0)
    norm = _normalizar_para_guarda_teste(texto)
    for rx in (
        _RE_BALDE_TESTE_PALAVRA,
        _RE_BALDE_TESTE_FERRAMENTA,
        _RE_BALDE_TESTE_EXPRESSAO,
        _RE_BALDE_TESTE_CAMINHO,
    ):
        m = rx.search(norm)
        if m is not None:
            return m.group(0).strip()
    return None


def detectar_mencao_teste_valor(valor: Any, caminho: str = "") -> tuple[str, str] | None:
    """Percorre textos, listas e dicionários procurando menção à possibilidade de testes."""
    if isinstance(valor, str):
        termo = detectar_mencao_teste_texto(valor)
        return (caminho, termo) if termo is not None else None
    if isinstance(valor, dict):
        for chave, item in valor.items():
            sub = f"{caminho}.{chave}" if caminho else str(chave)
            if isinstance(chave, str):
                termo_k = detectar_mencao_teste_texto(chave)
                if termo_k is not None:
                    return (sub, termo_k)
            achado = detectar_mencao_teste_valor(item, sub)
            if achado is not None:
                return achado
        return None
    if isinstance(valor, (list, tuple)):
        for i, item in enumerate(valor):
            achado = detectar_mencao_teste_valor(item, f"{caminho}[{i}]")
            if achado is not None:
                return achado
    return None
