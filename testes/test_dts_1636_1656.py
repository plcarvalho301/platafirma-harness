# componente: componente:busca-api
"""Provas de contrato dos DTs 1636 e 1656 no harness.

- DT 1636: `vista_alcance.gerar` projeta os moldes de documento em `platafirma-casa` declarados em
  `golden` e `referencia` das shapes para a seção `documentos` da vista compilada, preservando
  classes de catálogo (`shape`, `dicionario`) e reservadas (`segredo`, rastreador).
- DT 1656: `busca consultar <termo> --json` expõe a versão da ficha (`ficha.versao` e `fornada`),
  e a recusa `versao-invalida` em `casa trocar` / `casa ensaiar trocar` orienta o uso de
  `versao_ficha` (UUIDv7) em vez do sha git do documento.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

RAIZ = Path(__file__).resolve().parents[1]
LIB = RAIZ / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

from busca import catalogo_db, retorno  # noqa: E402
from busca.pedido import Pedido  # noqa: E402
from vista_alcance import gerar as vista_gerar  # noqa: E402

_BASE_VISTA: dict[str, Any] = {
    "versao": 1,
    "casa": {
        "verbo_dono": "casa",
        "variantes": ["ontologia"],
        "regime": "guardada",
        "morada": "banco",
        "formas_suportadas": ["criar", "trocar", "ensaiar"],
        "capacidades": {
            "ontologia": ["dicionario", "shape"],
            "dados": ["levantamento"],
        },
    },
    "outros_verbos": {
        "tarefas": {"morada": "rastreador", "classes": ["card"]},
    },
}


def _carregar_olaria_main() -> Any:
    bin_dir = str(RAIZ / "bin")
    if bin_dir not in sys.path:
        sys.path.insert(0, bin_dir)
    spec = importlib.util.spec_from_file_location(
        "_olaria_main_dt1656",
        RAIZ / "bin" / "_olaria" / "__main__.py",
        submodule_search_locations=[str(RAIZ / "bin" / "_olaria")],
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_dt1636_derivar_moldes_documento_projeta_shapes_e_preserva_catalogo_e_reservadas() -> None:
    shapes = (
        {"slug": "shape", "capacidade": "capacidade:ontologia"},
        {
            "slug": "dicionario",
            "capacidade": "capacidade:ontologia",
            "referencia": {"endereco": "referencias/instancias/dicionario/<slug>.md"},
        },
        {
            "slug": "levantamento",
            "capacidade": "capacidade:dados",
            "referencia": {"endereco": "referencias/instancias/levantamento/<AAAA-MM-DD>-<slug>.md"},
        },
        {
            "slug": "parecer",
            "instanciavel": True,
            "referencia": {
                "endereco": "referencias/instancias/parecer/<AAAA-MM-DD>-<slug>.md, ou um insumo no card"
            },
        },
        {
            "slug": "gabarito",
            "instanciavel": True,
            "golden": {"tipo": "casa", "endereco": "instancias/gabarito/<slug>.md"},
        },
        {
            "slug": "ajuste",
            "instanciavel": True,
            "golden": {"tipo": "casa", "endereco": "instancias/ajuste/<dono>/<slug>.md"},
        },
        {
            "slug": "segredo",
            "referencia": {"endereco": "referencias/instancias/configuracao/armario-de-chaves.md"},
        },
        {"slug": "card", "golden": {"tipo": "banco", "endereco": "rastreador.item"}},
    )
    catalogo = vista_gerar.DadosCatalogoShapes(fornada="01a2361e-a3ee-7f77-9a68-e76986e08405", shapes=shapes)
    derivado = vista_gerar.derivar_vista_alcance(_BASE_VISTA, catalogo, sha="abc1234", compilado_em="2026-12-02T00:00:00Z")

    assert derivado["documentos"] == {
        "ajuste": "instancias/ajuste/<dono>/<slug>.md",
        "gabarito": "instancias/gabarito/<slug>.md",
        "levantamento": "referencias/instancias/levantamento/<AAAA-MM-DD>-<slug>.md",
        "parecer": "referencias/instancias/parecer/<AAAA-MM-DD>-<slug>.md",
    }
    assert "dicionario" not in derivado["documentos"]
    assert "segredo" not in derivado["documentos"]
    assert "card" not in derivado["documentos"]


def test_dt1636_derivar_vista_omite_documentos_quando_nenhuma_shape_declara_molde() -> None:
    shapes = (
        {"slug": "shape", "capacidade": "capacidade:ontologia"},
        {"slug": "levantamento", "capacidade": "capacidade:dados"},
    )
    catalogo = vista_gerar.DadosCatalogoShapes(fornada="01a2361e-a3ee-7f77-9a68-e76986e08405", shapes=shapes)
    derivado = vista_gerar.derivar_vista_alcance(_BASE_VISTA, catalogo, sha="abc1234", compilado_em="2026-12-02T00:00:00Z")
    assert "documentos" not in derivado


def test_dt1656_busca_consultar_expoe_versao_da_ficha_e_fornada() -> None:
    assert "'versao'" in catalogo_db.SQL_FICHA_INTEIRA
    assert "'versao'" in catalogo_db.SQL_FICHA_SEM_LIGACOES

    vf = "01a2361e-a3ee-7f77-9a68-e76986e08405"
    ficha_ord = catalogo_db._ordenar_ficha(
        {
            "dados": {"z": [1], "a": [2]},
            "criada_em": "2026-11-29T00:00:00Z",
            "versao": vf,
            "classe": "gabarito",
            "chave": "gabarito:marcas-pt-br",
            "ligacoes": {"saida": {}, "chegada": {}},
        },
        com_ligacoes=True,
    )
    assert list(ficha_ord.keys())[:4] == ["chave", "classe", "versao", "criada_em"]

    ped = Pedido(modo="nome", termo="gabarito:marcas-pt-br", como_json=True)
    reg = retorno.montar_retorno_nome(
        ped,
        {
            "tipo_resultado": "casada",
            "termo": "gabarito:marcas-pt-br",
            "digest": "dig123",
            "fichas": [{"chave": "gabarito:marcas-pt-br", "classe": "gabarito", "rotulo": "marcas"}],
            "ficha": ficha_ord,
            "proximo": None,
        },
    )
    assert reg["fornada"] == vf
    assert reg["ficha"]["versao"] == vf
    # Garante serialização JSON limpa sem campos extras proibidos pelo contrato v1
    schema = json.loads((RAIZ / "lib" / "busca" / "retorno.schema.json").read_text(encoding="utf-8"))
    assert set(reg.keys()) <= set(schema["properties"].keys())


def test_dt1656_olaria_versao_invalida_com_sha_git_orienta_versao_ficha() -> None:
    olaria_mod = _carregar_olaria_main()
    sha_doc = "9bdb90d4843e9440a0327f9e4ad9e7de11f10845"
    with pytest.raises(olaria_mod.Uso) as exc_info:
        olaria_mod._preparar_trocar_escritor(
            ["gabarito", "marcas-pt-br", sha_doc, "-"],
            ["gabarito", "marcas-pt-br", sha_doc],
            ["-"],
            verbo="casa",
        )
    erro = exc_info.value
    assert erro.codigo == "versao-invalida"
    assert erro.proximo == "busca ler gabarito:marcas-pt-br"
    assert "versao_ficha" in str(erro)
    assert "ficha.versao" in str(erro)
