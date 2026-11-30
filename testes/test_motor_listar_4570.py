# componente: componente:verbo-motor
"""Story #4570 (t1): motor listar e guarda de instância sem campo estado."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

HARNESS_ROOT = Path(__file__).resolve().parents[1]


def _carregar_bin_motor() -> Any:
    caminho = HARNESS_ROOT / "bin" / "motor"
    loader = importlib.machinery.SourceFileLoader("bin_motor_4570", str(caminho))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _instancias_ficticias() -> dict[str, dict[str, Any]]:
    return {
        "harness:suite-de-testes": {"ajustes": []},
        "marcacao": {
            "estado": "ativa",
            "tipo": "marcacao-api",
            "container": "marcacao-api",
            "endpoint": "http://127.0.0.1:8788",
            "ajustes": [],
        },
        "motor:raciocinador": {"ajustes": []},
        "rag": {
            "estado": "ativa",
            "container": "rag-extractor-api",
            "enderecos": {"rag": "http://127.0.0.1:8000"},
            "ajustes": [],
        },
    }


def test_motor_listar_exibe_traco_para_instancias_sem_estado(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    motor_mod = _carregar_bin_motor()
    motor_mod._REG_CACHE.clear()
    monkeypatch.setattr(motor_mod.fichas_operacionais, "registro_instancias", _instancias_ficticias)
    monkeypatch.setattr(sys, "argv", ["motor", "listar"])

    motor_mod.main()

    captura = capsys.readouterr()
    assert captura.err == ""
    linhas = {ln.split()[0]: ln for ln in captura.out.splitlines() if ln and not ln.startswith(" ")}
    assert set(linhas) == {"harness:suite-de-testes", "marcacao", "motor:raciocinador", "rag"}
    assert linhas["harness:suite-de-testes"].split() == ["harness:suite-de-testes", "-", "-"]
    assert linhas["motor:raciocinador"].split() == ["motor:raciocinador", "-", "-"]
    assert linhas["rag"].split() == ["rag", "ativa", "rag-extractor-api"]
    assert linhas["marcacao"].split() == ["marcacao", "ativa", "marcacao-api"]


def test_motor_ato_em_instancia_sem_estado_sai_1_sem_traceback(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    motor_mod = _carregar_bin_motor()
    motor_mod._REG_CACHE.clear()
    monkeypatch.setattr(motor_mod.fichas_operacionais, "registro_instancias", _instancias_ficticias)
    monkeypatch.setattr(sys, "argv", ["motor", "harness:suite-de-testes", "estado"])

    with pytest.raises(SystemExit) as exc:
        motor_mod.main()

    assert exc.value.code == 1
    captura = capsys.readouterr()
    assert captura.out == ""
    assert "Traceback" not in captura.err
    assert "instancia 'harness:suite-de-testes' esta sem-estado — nenhum ato aceito" in captura.err
