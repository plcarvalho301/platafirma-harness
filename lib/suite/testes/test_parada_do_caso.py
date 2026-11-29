# componente: componente:suite
"""Parada observada, tempo por caso, padrões da esteira e repetição que nunca aprova (#4502.t1)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

LIB_DIR = Path(__file__).resolve().parents[2]
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

from suite.coletor import CasoSelecionado, ResultadoBrutoCaso  # noqa: E402
from suite.esteira import (  # noqa: E402
    _SCRIPT_PYTEST_WORKER,
    DubleExecutorIsolado,
    _executar_com_repeticao_erratico,
)
from suite.padroes import (  # noqa: E402
    PRAZO_QUARENTENA_DIAS,
    resolver_paciencia,
    resolver_prazo_caso,
    resolver_prazo_quarentena_dias,
)


def _rodar_worker(
    tmp_path: Path,
    casos: list[str],
    *,
    prazo_caso_s: float | None = None,
) -> dict[str, dict]:
    worker = tmp_path / "_pytest_worker.py"
    worker.write_text(_SCRIPT_PYTEST_WORKER, encoding="utf-8")
    arq_lote = tmp_path / "casos_py.json"
    rel_lote = tmp_path / "res_py.json"
    arq_lote.write_text(json.dumps(casos, ensure_ascii=False), encoding="utf-8")

    env = dict(os.environ)
    env["ESTEIRA_LOTE_REL"] = str(rel_lote)
    env["ESTEIRA_BASETEMP"] = str(tmp_path / "basetemp")
    if prazo_caso_s is not None:
        env["ESTEIRA_PRAZO_CASO_S"] = str(prazo_caso_s)
    else:
        env.pop("ESTEIRA_PRAZO_CASO_S", None)

    subprocess.run(
        [sys.executable, str(worker), str(arq_lote)],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert rel_lote.is_file(), "worker não gravou o relatório JSON do lote"
    return json.loads(rel_lote.read_text(encoding="utf-8"))


def test_padroes_da_esteira_e_sobrescrita_do_compromisso() -> None:
    assert resolver_paciencia("sincronizacao") == 300.0
    assert resolver_paciencia("subida") == 900.0
    assert resolver_paciencia("admissao") is None
    assert resolver_prazo_caso("sincronizacao") == 1.0
    assert resolver_prazo_caso("subida") is None
    assert PRAZO_QUARENTENA_DIAS == 30
    assert resolver_prazo_quarentena_dias() == 30

    compromisso = {
        "paciencia": {"sincronizacao": 1800},
        "prazo_caso": 2.5,
        "prazo_quarentena_dias": 14,
    }
    assert resolver_paciencia("sincronizacao", compromisso) == 1800.0
    assert resolver_prazo_caso("sincronizacao", compromisso) == 2.5
    assert resolver_prazo_quarentena_dias(compromisso) == 14

    with pytest.raises(ValueError, match="inexistente"):
        resolver_paciencia("inexistente")
    with pytest.raises(ValueError, match="inexistente"):
        resolver_prazo_caso("inexistente")


def test_worker_mede_paradas_concluiu_falhou_pulou_e_recusa_esperada(tmp_path: Path) -> None:
    arq = tmp_path / "test_amostra.py"
    arq.write_text(
        "import pytest\n"
        "def test_ok():\n"
        "    assert 1 + 1 == 2\n"
        "def test_recusa_esperada():\n"
        "    with pytest.raises(ValueError, match='regra-x'):\n"
        "        raise ValueError('regra-x')\n"
        "def test_falha():\n"
        "    assert False, 'falhou de proposito'\n"
        "@pytest.mark.skip(reason='pulo sem declaracao')\n"
        "def test_pulado():\n"
        "    assert True\n",
        encoding="utf-8",
    )
    casos = [
        "test_amostra.py::test_ok",
        "test_amostra.py::test_recusa_esperada",
        "test_amostra.py::test_falha",
        "test_amostra.py::test_pulado",
    ]
    res = _rodar_worker(tmp_path, casos)

    assert res["test_amostra.py::test_ok"]["parada"] == "concluiu"
    assert res["test_amostra.py::test_ok"]["aprovado"] is True
    assert res["test_amostra.py::test_ok"]["duracao_s"] >= 0.0

    assert res["test_amostra.py::test_recusa_esperada"]["parada"] == "concluiu"
    assert res["test_amostra.py::test_recusa_esperada"]["aprovado"] is True

    assert res["test_amostra.py::test_falha"]["parada"] == "falhou"
    assert res["test_amostra.py::test_falha"]["aprovado"] is False

    assert res["test_amostra.py::test_pulado"]["parada"] == "pulou"
    assert res["test_amostra.py::test_pulado"]["aprovado"] is False


def test_worker_alarme_prazo_por_caso_corta_lento_e_nao_vaza_para_proximo(tmp_path: Path) -> None:
    arq = tmp_path / "test_prazo.py"
    arq.write_text(
        "import time\n"
        "def test_lento():\n"
        "    time.sleep(2.0)\n"
        "def test_rapido_depois():\n"
        "    assert True\n",
        encoding="utf-8",
    )
    casos = [
        "test_prazo.py::test_lento",
        "test_prazo.py::test_rapido_depois",
    ]
    res = _rodar_worker(tmp_path, casos, prazo_caso_s=0.15)

    assert res["test_prazo.py::test_lento"]["parada"] == "estourou-prazo"
    assert res["test_prazo.py::test_lento"]["aprovado"] is False
    assert res["test_prazo.py::test_lento"]["duracao_s"] >= 0.1

    assert res["test_prazo.py::test_rapido_depois"]["parada"] == "concluiu"
    assert res["test_prazo.py::test_rapido_depois"]["aprovado"] is True


def test_worker_marca_nao_coletado_quando_caso_falta_ou_erro_de_coleta(tmp_path: Path) -> None:
    arq = tmp_path / "test_quebrado.py"
    arq.write_text("def test_quebrado(:\n    pass\n", encoding="utf-8")
    res = _rodar_worker(tmp_path, ["test_quebrado.py::test_quebrado"])
    assert res["test_quebrado.py::test_quebrado"]["parada"] == "nao-coletado"
    assert res["test_quebrado.py::test_quebrado"]["aprovado"] is False


def test_repeticao_erratico_mede_e_nunca_aprova(tmp_path: Path) -> None:
    caso = CasoSelecionado(
        id_caso="test_a.py::test_instavel",
        arquivo="test_a.py",
        nome_caso="test_instavel",
        componente="componente:suite",
        classe="comportamento",
    )
    duble = DubleExecutorIsolado({"test_a.py::test_instavel": [False, True]})
    res = _executar_com_repeticao_erratico(tmp_path, [caso], duble, [], max_repeticoes=2)

    item = res["test_a.py::test_instavel"]
    assert item.passou_em_repeticao is True
    assert item.medido_erratico is True
    assert item.aprovado is False
    assert item.parada == "falhou"
    assert item.tentativas == 2


def test_resultado_bruto_caso_retrocompatibilidade_e_pulou_nao_aprova() -> None:
    antigo_ok = ResultadoBrutoCaso(id_caso="a::ok", aprovado=True)
    assert antigo_ok.parada == "concluiu"
    assert antigo_ok.duracao_s == 0.0

    antigo_err = ResultadoBrutoCaso(id_caso="a::err", aprovado=False)
    assert antigo_err.parada == "falhou"

    pulado = ResultadoBrutoCaso(id_caso="a::skip", aprovado=True, parada="pulou", duracao_s=0.01)
    assert pulado.aprovado is False
    assert pulado.parada == "pulou"
