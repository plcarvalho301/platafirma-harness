"""Formas de alvo das operações de escrita, do registro de verbos ao manifesto da porta.

O contrato é de `declaracao:registro-de-verbos`. A portinha só confere o que esta compilação leva;
por isso a forma que não deixa ler o alvo é recusada aqui, e não descoberta numa gravação.
"""
from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from typing import Any

MARCADORES: frozenset[str] = frozenset({"<classe>", "<chave>", "<livre>"})
_RE_VALOR_DE_OPCAO = re.compile(r"<[^>]*>|\S+")


class ErroFormaDeAlvo(ValueError):
    """A forma declarada não deixa saber em que classe ou chave a chamada grava."""


def _nomes(op: Mapping[str, Any]) -> list[str]:
    return [str(n).strip() for n in (op.get("nome"), *(op.get("aliases") or ())) if str(n or "").strip()]


def _valores_por_opcao(onde: str, op: Mapping[str, Any]) -> dict[str, int]:
    """Quantos valores cada opção consome depois do nome, no ato e nos subcomandos dele."""
    aridade: dict[str, int] = {}
    for bloco in (op, *(op.get("subcomandos_detalhe") or ())):
        for decl in bloco.get("flags") or ():
            nome, _, resto = str(decl["flag"]).strip().partition(" ")
            valores = len(_RE_VALOR_DE_OPCAO.findall(resto))
            for opcao in (nome, *(str(a).split(" ", 1)[0] for a in decl.get("aliases") or ())):
                if aridade.setdefault(opcao, valores) != valores:
                    raise ErroFormaDeAlvo(f"{onde}: {opcao} aparece com números diferentes de valores")
    return aridade


def _conferir_marcadores(onde: str, valores: list[Any], *, aceita_literal: bool) -> None:
    for valor in valores:
        texto = str(valor)
        if texto not in MARCADORES and (not aceita_literal or "<" in texto or ">" in texto):
            raise ErroFormaDeAlvo(f"{onde}: marcador desconhecido {texto!r}; aceitos: {', '.join(sorted(MARCADORES))}")


def _conferir_forma(onde: str, forma: Mapping[str, Any], aridade: Mapping[str, int]) -> None:
    argumentos = forma.get("argumentos")
    if not isinstance(argumentos, list):
        raise ErroFormaDeAlvo(f"{onde}: forma de alvo sem a lista `argumentos`")
    _conferir_marcadores(onde, argumentos, aceita_literal=True)
    opcoes = forma.get("opcoes") or ()
    for item in opcoes:
        opcao, valores = str(item["opcao"]), item["valores"]
        if opcao not in aridade:
            raise ErroFormaDeAlvo(f"{onde}: a opção {opcao} nomeia alvo e não está em `flags`")
        _conferir_marcadores(f"{onde} {opcao}", valores, aceita_literal=False)
        if len(valores) != aridade[opcao]:
            raise ErroFormaDeAlvo(f"{onde}: {opcao} tem {aridade[opcao]} valor(es) em `flags` e {len(valores)} no alvo")
    marcados = {*map(str, argumentos), *(str(v) for item in opcoes for v in item["valores"])}
    if not (marcados & {"<classe>", "<chave>"} or forma.get("classe") or forma.get("entrada")):
        raise ErroFormaDeAlvo(f"{onde}: a forma {argumentos} não diz classe nenhuma")


def _operacoes(doc: Any) -> Iterator[Mapping[str, Any]]:
    operacoes = doc.get("operacoes") if isinstance(doc, Mapping) else None
    for op in operacoes if isinstance(operacoes, list) else ():
        if isinstance(op, Mapping):
            yield op


def formas_por_ato(verbo: str, doc: Any) -> dict[str, dict[str, Any]]:
    """Formas de alvo e valores por opção de cada ato do verbo que declara `alvo`."""
    saida: dict[str, dict[str, Any]] = {}
    for op in _operacoes(doc):
        if "alvo" not in op:
            continue
        nomes = _nomes(op)
        onde = f"registro/verbos/{verbo}.yaml, operação {nomes[0] if nomes else '(sem nome)'}"
        formas = op["alvo"]
        if not isinstance(formas, list) or not formas:
            raise ErroFormaDeAlvo(f"{onde}: `alvo` não é uma lista de formas")
        aridade = _valores_por_opcao(onde, op)
        for forma in formas:
            _conferir_forma(onde, forma, aridade)
        for nome in nomes:
            saida[nome] = {"formas": formas, "opcoes": aridade}
    return saida


__all__ = ["ErroFormaDeAlvo", "formas_por_ato"]
