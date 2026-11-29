"""Seção `permitido` da vista de alcance, lida das fichas de verbo e de substrato (incidente #4557)."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from vista_alcance import gerar

BASE = {
    "versao": 1,
    "casa": {
        "verbo_dono": "casa",
        "variantes": ["ontologia"],
        "regime": "guardada",
        "morada": "banco",
        "formas_suportadas": ["criar", "trocar", "ensaiar"],
        "capacidades": {"ontologia": ["shape"]},
        "classes_legadas_escrita": [],
    },
    "outros_verbos": {
        "dev": {"aceita_escrever": True, "regime": "comum", "morada": "git",
                "formas_suportadas": ["gravar"], "classes": ["componente"]},
    },
}
CATALOGO = gerar.DadosCatalogoShapes(
    fornada="f1",
    shapes=({"slug": "shape", "capacidade": "ontologia"}, {"slug": "componente"}),
)


def test_permitido_sai_das_fichas_de_verbo_e_substrato():
    dados = gerar.DadosPermitido(
        verbos=(
            {"chave": "verbo:dev", "dados": {"permitido": "todos"}},
            {"chave": "verbo:casa", "dados": {"permitido": ["todos"]}},
            {"chave": "verbo:lint", "dados": {}},
        ),
        substratos=({"chave": "substrato:fichario", "dados": {"permitido": "permitido:granular"}},),
    )
    vista = gerar.derivar_vista_alcance(BASE, CATALOGO, sha="abc", compilado_em="t", permitido=dados)
    assert vista["permitido"] == {
        "verbos": {"casa": "todos", "dev": "todos", "lint": "granular"},
        "substratos": {"substrato:fichario": "granular"},
    }


def test_permitido_entra_no_digest():
    sem = gerar.derivar_vista_alcance(BASE, CATALOGO, sha="abc", compilado_em="t")
    com = gerar.derivar_vista_alcance(
        BASE, CATALOGO, sha="abc", compilado_em="t",
        permitido=gerar.DadosPermitido(verbos=({"chave": "verbo:dev", "dados": {"permitido": "todos"}},)),
    )
    assert "permitido" not in sem
    assert sem["procedencia"]["digest"] != com["procedencia"]["digest"]


def test_valor_fora_do_dicionario_recusa():
    dados = gerar.DadosPermitido(verbos=({"chave": "verbo:dev", "dados": {"permitido": "quase"}},))
    with pytest.raises(gerar.ErroCompilacaoVista, match="verbo:dev"):
        gerar.derivar_vista_alcance(BASE, CATALOGO, sha="abc", permitido=dados)


def test_compilar_grava_permitido(tmp_path: Path):
    (tmp_path / "registro").mkdir()
    (tmp_path / "registro" / "vista-alcance.yaml").write_text(yaml.safe_dump(BASE), encoding="utf-8")
    saida = tmp_path / "saida.yaml"
    gerar.compilar_vista_alcance(
        arvore=tmp_path,
        sha="abc",
        opcoes=gerar.OpcoesCompilacaoVista(
            saida=saida,
            consultar_shapes=lambda: CATALOGO,
            consultar_permitido=lambda: gerar.DadosPermitido(
                verbos=({"chave": "verbo:dev", "dados": {"permitido": "todos"}},)
            ),
            compilado_em="t",
        ),
    )
    assert yaml.safe_load(saida.read_text(encoding="utf-8"))["permitido"]["verbos"] == {"dev": "todos"}
