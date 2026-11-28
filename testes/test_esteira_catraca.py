# sobre: componente:verbo-lint
"""test_esteira_catraca — núcleo da esteira no lint e cláusula da catraca (card #4503)."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest

HARNESS_ROOT = Path(__file__).resolve().parents[1]
if str(HARNESS_ROOT / "bin") not in sys.path:
    sys.path.insert(0, str(HARNESS_ROOT / "bin"))

from _lint.esteira import (
    AchadoEsteira,
    Catraca,
    ContextoGuarda,
    ErroCatraca,
    FonteIndisponivel,
    Indeterminado,
    julgar_esteira,
    ler_catraca,
)
from _lint.lista import parse_lista

_GABARITO_COM_CATRACA = """\
# Gabarito de fixture

Entidade: gabarito
Rev: 1

## Critérios

| # | alvo | o que confere | fonte | detector | severidade | cura |
|---|---|---|---|---|---|---|
| XX1 | alvo | item na catraca | teste | `predicado ITEM_CATRACA` | bloqueante | corrigir XX1 |
| XX2 | alvo | item fora da catraca | teste | `predicado ITEM_FORA` | bloqueante | corrigir XX2 |

## Cláusula da catraca

- **Escopo:** vale apenas no item `XX1` para alvo legado. Os itens `XX2` nunca entram na catraca.
- **Marca no veredito e data de fim:** antes de `2026-12-31`, devolve `nao-sei` com marca da catraca.
"""

_GABARITO_SEM_CATRACA = """\
# Gabarito sem catraca

Entidade: gabarito
Rev: 1

## Critérios

| # | alvo | o que confere | fonte | detector | severidade | cura |
|---|---|---|---|---|---|---|
| XX1 | alvo | item comum | teste | `predicado ITEM_COMUM` | bloqueante | corrigir |
"""

_GABARITO_CATRACA_SEM_DATA = """\
# Gabarito mal formado

Entidade: gabarito
Rev: 1

## Critérios

| # | alvo | o que confere | fonte | detector | severidade | cura |
|---|---|---|---|---|---|---|
| XX1 | alvo | item | teste | `predicado ITEM_CATRACA` | bloqueante | corrigir |

## Cláusula da catraca

- **Escopo:** vale apenas no item `XX1`.
- **Marca no veredito e data de fim:** sem data declarada.
"""

_GABARITO_CATRACA_SEM_ID = """\
# Gabarito sem id

Entidade: gabarito
Rev: 1

## Cláusula da catraca

- **Escopo:** nenhum item listado.
- **Marca no veredito e data de fim:** antes de `2026-12-31`.
"""


def _ctx(hoje: date) -> ContextoGuarda:
    return ContextoGuarda(familia="platafirma-harness", hoje=hoje, sha="abc1234", sha_main="0001111")


def test_ler_catraca_extrai_escopo_sem_exclusao_e_data_iso() -> None:
    cat = ler_catraca(_GABARITO_COM_CATRACA)
    assert cat == Catraca(itens=frozenset({"XX1"}), data_fim=date(2026, 12, 31))


def test_ler_catraca_sem_secao_devolve_catraca_vazia() -> None:
    cat = ler_catraca(_GABARITO_SEM_CATRACA)
    assert cat == Catraca(itens=frozenset(), data_fim=None)
    assert not cat.ativa


def test_ler_catraca_sem_data_levanta_erro_catraca() -> None:
    with pytest.raises(ErroCatraca):
        ler_catraca(_GABARITO_CATRACA_SEM_DATA)


def test_ler_catraca_sem_id_levanta_erro_catraca() -> None:
    with pytest.raises(ErroCatraca):
        ler_catraca(_GABARITO_CATRACA_SEM_ID)


def test_item_na_catraca_antes_da_data_sai_inconclusivo_com_marca_e_data() -> None:
    lista = parse_lista(_GABARITO_COM_CATRACA)
    preds = {
        "ITEM_CATRACA": lambda _c, _i: [AchadoEsteira("arq.py", 1, "legado", na_catraca=True)],
        "ITEM_FORA": lambda _c, _i: [],
    }
    res = julgar_esteira(lista, _ctx(date(2026, 12, 30)), preds)
    assert res.inconclusivo is True
    assert res.marca_catraca is True
    assert res.data_fim == "2026-12-31"
    assert not any(a.severidade == "bloqueante" for a in res.apontamentos)


def test_item_na_catraca_depois_da_data_sai_inconclusivo_sem_marca() -> None:
    lista = parse_lista(_GABARITO_COM_CATRACA)
    preds = {
        "ITEM_CATRACA": lambda _c, _i: [AchadoEsteira("arq.py", 1, "legado", na_catraca=True)],
        "ITEM_FORA": lambda _c, _i: [],
    }
    res = julgar_esteira(lista, _ctx(date(2027, 1, 1)), preds)
    assert res.inconclusivo is True
    assert res.marca_catraca is False
    assert res.data_fim == ""


def test_item_fora_da_catraca_vira_apontamento_bloqueante() -> None:
    lista = parse_lista(_GABARITO_COM_CATRACA)
    preds = {
        "ITEM_CATRACA": lambda _c, _i: [],
        "ITEM_FORA": lambda _c, _i: [AchadoEsteira("arq.py", 7, "falhou", na_catraca=True)],
    }
    res = julgar_esteira(lista, _ctx(date(2026, 12, 30)), preds)
    assert res.marca_catraca is False
    assert any(a.id == "XX2" and a.severidade == "bloqueante" for a in res.apontamentos)


def test_item_sem_predicado_vai_a_nao_julgados_e_inconclusivo() -> None:
    lista = parse_lista(_GABARITO_COM_CATRACA)
    preds = {"ITEM_CATRACA": lambda _c, _i: []}
    res = julgar_esteira(lista, _ctx(date(2026, 12, 30)), preds)
    assert res.nao_julgados == ("XX2",)
    assert res.inconclusivo is True
    assert res.marca_catraca is False


@pytest.mark.parametrize(
    "predicado",
    [
        lambda _c, _i: Indeterminado("ambíguo"),
        lambda _c, _i: (_ for _ in ()).throw(FonteIndisponivel("banco fora")),
        lambda _c, _i: (_ for _ in ()).throw(RuntimeError("falha inesperada")),
    ],
)
def test_predicado_indeterminado_ou_com_falha_nunca_aprova(predicado: Any) -> None:
    lista = parse_lista(_GABARITO_SEM_CATRACA)
    res = julgar_esteira(lista, _ctx(date(2026, 12, 30)), {"ITEM_COMUM": predicado})
    assert res.nao_julgados == ("XX1",)
    assert res.inconclusivo is True
    assert res.marca_catraca is False
