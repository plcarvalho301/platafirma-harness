# componente: componente:release
"""test_gerar_vista_alcance — compilação da vista de alcance a partir da Olaria (incidente #4498)."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

RAIZ = Path(__file__).resolve().parents[1]
if str(RAIZ / "lib") not in sys.path:
    sys.path.insert(0, str(RAIZ / "lib"))

from escrita.portao import carregar_vista_alcance as carregar_vista_escrita
from leitura.resolvedor import carregar_vista_alcance as carregar_vista_leitura
from verificador.portoes import carregar_vista_verificar
from vista_alcance import gerar


def _montar_arvore(tmp_path: Path) -> Path:
    arvore = tmp_path / "harness"
    (arvore / "registro").mkdir(parents=True)
    shutil.copy2(RAIZ / "registro" / "vista-alcance.yaml", arvore / "registro" / "vista-alcance.yaml")
    shutil.copy2(RAIZ / "registro" / "porta.yaml", arvore / "registro" / "porta.yaml")
    return arvore


def _catalogo_exemplo() -> gerar.DadosCatalogoShapes:
    shapes: list[dict[str, Any]] = [
        # Capacidades declaradas de casa
        {"slug": "shape", "capacidade": "capacidade:ontologia", "instanciavel": True, "calculada_de_eventos": False},
        {"slug": "tipo-de-ligacao", "capacidade": "capacidade:ontologia", "instanciavel": True, "calculada_de_eventos": False},
        {"slug": "missao", "capacidade": "capacidade:processos", "instanciavel": True, "calculada_de_eventos": False},
        {"slug": "capacidade", "capacidade": "capacidade:arquitetura", "instanciavel": True, "calculada_de_eventos": False},
        {"slug": "politica", "capacidade": "capacidade:norma", "instanciavel": True, "calculada_de_eventos": False},
        {"slug": "diretriz", "capacidade": "capacidade:norma", "instanciavel": False, "calculada_de_eventos": False},
        {"slug": "verificacao", "capacidade": "capacidade:norma", "instanciavel": False, "calculada_de_eventos": False},
        {"slug": "conceito", "capacidade": "capacidade:tesauros", "instanciavel": True, "calculada_de_eventos": False},
        {"slug": "fenomeno", "capacidade": "capacidade:inteligencia", "instanciavel": True, "calculada_de_eventos": False},
        {"slug": "substrato", "capacidade": "capacidade:dados", "instanciavel": True, "calculada_de_eventos": False},
        {"slug": "distribuicao", "capacidade": "capacidade:distribuicoes", "instanciavel": True, "calculada_de_eventos": False},
        {"slug": "lousa", "capacidade": "capacidade:memoria", "instanciavel": True, "calculada_de_eventos": False},
        # Classes sem verbo escritor ativo -> devem entrar em classes_legadas_escrita
        {"slug": "modelo", "capacidade": "capacidade:motores", "instanciavel": True, "calculada_de_eventos": False},
        {"slug": "embedder", "capacidade": "capacidade:motores", "instanciavel": True, "calculada_de_eventos": False},
        {"slug": "indice", "capacidade": "capacidade:motores", "instanciavel": True, "calculada_de_eventos": False},
        {"slug": "host", "capacidade": "capacidade:operacao", "instanciavel": True, "calculada_de_eventos": False},
        {"slug": "ato", "capacidade": "capacidade:dev", "instanciavel": True, "calculada_de_eventos": False},
        {"slug": "componente", "capacidade": "capacidade:dev", "instanciavel": True, "calculada_de_eventos": False},
        {"slug": "nova-classe-futura", "capacidade": "capacidade:motores", "instanciavel": True, "calculada_de_eventos": False},
        # Classes que NÃO podem entrar em casa
        {"slug": "segredo", "capacidade": "capacidade:controles", "instanciavel": True, "calculada_de_eventos": False},
        {"slug": "card", "capacidade": "capacidade:tarefas", "instanciavel": False, "calculada_de_eventos": False},
        {"slug": "story", "capacidade": "capacidade:tarefas", "instanciavel": True, "calculada_de_eventos": False},
        {"slug": "trabalho", "capacidade": "capacidade:tarefas", "instanciavel": False, "calculada_de_eventos": False},
        {"slug": "deriva", "capacidade": "capacidade:julgamentos", "instanciavel": True, "calculada_de_eventos": True},
    ]
    return gerar.DadosCatalogoShapes(
        fornada="01a22420-55bd-7c9f-9eba-f93ea0e8f6ad",
        shapes=tuple(shapes),
    )


def test_compila_vista_alcance_e_mantem_compatibilidade_com_portoes(tmp_path: Path) -> None:
    arvore = _montar_arvore(tmp_path)
    res = gerar.compilar_vista_alcance(
        arvore=arvore,
        sha="deadbeef0123456789abcdef0123456789abcdef",
        opcoes=gerar.OpcoesCompilacaoVista(
            consultar_shapes=_catalogo_exemplo,
            compilado_em="2026-11-28T22:10:00Z",
        ),
    )

    assert res.fornada == "01a22420-55bd-7c9f-9eba-f93ea0e8f6ad"
    assert res.total_capacidades == 12
    assert res.total_legadas == 7
    assert res.total_classes_casa == 19

    arq = arvore / "registro" / "vista-alcance.yaml"
    bruto = yaml.safe_load(arq.read_text(encoding="utf-8"))
    assert bruto["procedencia"]["fonte"] == "olaria:shape"
    assert bruto["procedencia"]["fornada"] == res.fornada
    assert bruto["procedencia"]["digest"] == res.digest
    assert "nova-classe-futura" in bruto["casa"]["classes_legadas_escrita"]

    vista_e = carregar_vista_escrita(
        caminho_porta_yaml=arvore / "registro" / "porta.yaml",
        caminho_vista_yaml=arq,
    )
    vista_l = carregar_vista_leitura(
        registro_porta=arvore / "registro" / "porta.yaml",
        caminho_vista_yaml=arq,
    )
    vista_v = carregar_vista_verificar(arq)

    # Classes alvo do incidente #4498 e classe futura alcançadas em casa e ontologia
    for cls in ("modelo", "embedder", "indice", "host", "componente", "nova-classe-futura"):
        assert cls in vista_e.verbos["casa"].classes
        assert cls in vista_e.verbos["ontologia"].classes

    # componente preserva morada banco em casa e git em repo
    assert vista_e.spec_para("casa", "componente").morada == "banco"
    assert vista_e.spec_para("repo", "componente").morada == "git"

    # Classes reservadas, não-instanciáveis fora das capacidades de casa e calculadas de eventos ficam fora
    for excluida in ("segredo", "card", "story", "trabalho", "deriva"):
        assert excluida not in vista_e.verbos["casa"].classes
    assert vista_e.verbo_dono("story") == "tarefas"
    assert vista_e.verbo_dono("segredo") == "seg"

    # Leitura de ontologia não amplia além de casa.capacidades (`ato` segue fora de ontologia ler)
    assert "ato" not in vista_l.alcance_verbo["ontologia"]
    assert "tipo-de-ligacao" in vista_l.alcance_verbo["ontologia"]

    # Bloco verificar preservado
    assert "casa" in vista_v.verbos_aceitam
    assert "politica" in vista_v.alcance_por_verbo["casa"]


def test_ensaio_nao_grava_e_falha_olaria_sai_3_sem_corromper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    arvore = _montar_arvore(tmp_path)
    arq = arvore / "registro" / "vista-alcance.yaml"
    antes = arq.read_text(encoding="utf-8")

    monkeypatch.setattr(gerar, "consultar_shapes_olaria", _catalogo_exemplo)
    rc_ensaio = gerar.main(["--arvore", str(arvore), "--sha", "abc1234", "--ensaio"])
    assert rc_ensaio == gerar.SAIDA_OK
    assert arq.read_text(encoding="utf-8") == antes

    def _falhar() -> gerar.DadosCatalogoShapes:
        raise gerar.ErroOlariaIndisponivel("olaria fora")

    monkeypatch.setattr(gerar, "consultar_shapes_olaria", _falhar)
    rc_dep = gerar.main(["--arvore", str(arvore), "--sha", "abc1234"])
    assert rc_dep == gerar.SAIDA_DEPENDENCIA
    assert arq.read_text(encoding="utf-8") == antes


def test_base_corrompida_sai_4_e_nao_grava(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    arvore = tmp_path / "harness"
    (arvore / "registro").mkdir(parents=True)
    arq = arvore / "registro" / "vista-alcance.yaml"
    arq.write_text("versao: [invalido\n", encoding="utf-8")

    monkeypatch.setattr(gerar, "consultar_shapes_olaria", _catalogo_exemplo)
    rc = gerar.main(["--arvore", str(arvore), "--sha", "abc1234"])
    assert rc == gerar.SAIDA_COMPILACAO
    assert arq.read_text(encoding="utf-8") == "versao: [invalido\n"


def test_bin_release_chama_compilar_vista_alcance() -> None:
    texto = (RAIZ / "bin" / "_ops" / "_release_lib.sh").read_text(encoding="utf-8")
    assert "compilar_vista_alcance_release()" in texto
    assert 'compilar_vista_alcance_release "$repo" "$sha" 0' in texto
    assert "-m vista_alcance.gerar" in texto
