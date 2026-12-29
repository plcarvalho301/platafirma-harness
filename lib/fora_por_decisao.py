"""fora_por_decisao — a lista declarada das peças que o dono mantém fora do ar, e o que o sinal faz com ela.

A lista mora em registro/fora-por-decisao.yaml: cada peça com `peca`, `motivo` e `desde`. A peça listada continua
no arquivo do sinal como `fora`, com `fora_por_decisao`, e não abre incidente. Quando volta, sai da lista sozinha:
depois de N leituras `no-ar` seguidas, a decisão entra em `decisoes_encerradas` do arquivo do sinal, com a data dela,
e a queda seguinte abre incidente. Uma decisão nova sobre a mesma peça leva outra data e volta a valer.

`borda:<hostname>` é o endereço público, sondado à parte dos outros do ingress enquanto a decisão vale.
"""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

LISTA = Path(__file__).resolve().parents[1] / "registro" / "fora-por-decisao.yaml"
PREFIXO_BORDA = "borda:"
_CAMPOS = ("peca", "motivo", "desde")


class ListaInvalida(ValueError):
    """A lista não abriu ou tem entrada sem peça, motivo ou data."""


def ler(caminho: Path = LISTA) -> dict[str, dict[str, str]]:
    """{peça: {motivo, desde}} da lista declarada."""
    try:
        dados = yaml.safe_load(caminho.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as e:
        raise ListaInvalida(f"{caminho}: {e}") from e
    entradas = dados.get("pecas") if isinstance(dados, Mapping) else None
    if not isinstance(entradas, list):
        raise ListaInvalida(f"{caminho}: falta a lista `pecas`")
    decisoes: dict[str, dict[str, str]] = {}
    for n, entrada in enumerate(entradas, 1):
        campos = {c: str(entrada.get(c) or "").strip() for c in _CAMPOS} if isinstance(entrada, Mapping) else {}
        faltam = [c for c in _CAMPOS if not campos.get(c)]
        if faltam:
            raise ListaInvalida(f"{caminho}: entrada {n} sem {', '.join(faltam)}")
        if campos["peca"] in decisoes:
            raise ListaInvalida(f"{caminho}: {campos['peca']} repetida")
        decisoes[campos["peca"]] = {"motivo": campos["motivo"], "desde": campos["desde"]}
    return decisoes


def encerradas(decisoes: Mapping[str, Mapping[str, str]], anterior: Mapping[str, Any] | None) -> dict[str, str]:
    """{peça: desde} das decisões que a volta da peça já encerrou, lidas do arquivo anterior do sinal."""
    gravadas = (anterior or {}).get("decisoes_encerradas")
    if not isinstance(gravadas, Mapping):
        return {}
    return {p: d["desde"] for p, d in decisoes.items() if gravadas.get(p) == d["desde"]}


def hostnames_separados(
    decisoes: Mapping[str, Mapping[str, str]], anterior: Mapping[str, Any] | None
) -> frozenset[str]:
    """Os hostnames da borda cuja decisão ainda vale."""
    fim = encerradas(decisoes, anterior)
    return frozenset(p.removeprefix(PREFIXO_BORDA) for p in decisoes if p.startswith(PREFIXO_BORDA) and p not in fim)


def aplicar(
    dados: dict[str, Any],
    anterior: Mapping[str, Any] | None,
    decisoes: Mapping[str, Mapping[str, str]],
    *,
    seguidas_para_voltar: int,
) -> list[str]:
    """Marca em `dados` as peças fora por decisão, encerra a decisão das que voltaram e devolve os avisos."""
    fim = encerradas(decisoes, anterior)
    antes = (anterior or {}).get("servicos") or {}
    avisos: list[str] = []
    for peca, decisao in decisoes.items():
        if peca in fim:
            continue
        item = dados["servicos"].get(peca)
        if item is None:
            avisos.append(f"aviso: {peca} esta na lista de fora por decisao e o sinal nao a vigia")
        elif item["estado"] == "fora":
            item["fora_por_decisao"] = dict(decisao)
        elif item["estado"] == "no-ar":
            seguidas = int((antes.get(peca) or {}).get("leituras_no_ar") or 0) + 1
            if seguidas < seguidas_para_voltar:
                item["leituras_no_ar"] = seguidas
                continue
            fim[peca] = decisao["desde"]
            avisos.append(f"aviso: {peca} voltou e saiu da lista de fora por decisao; tire-a de registro/{LISTA.name}")
    dados["decisoes_encerradas"] = fim
    return avisos
