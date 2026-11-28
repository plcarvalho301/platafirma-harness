# componente: componente:harness
"""test_automacao_pipeline_dt1485 — automação agendada sobre pipeline (DT 1485)."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest

HARNESS_ROOT = Path(__file__).resolve().parent.parent
BIN_AUTOMACAO = HARNESS_ROOT / "bin" / "automacao"


def _carregar_modulo_automacao() -> Any:
    loader = importlib.machinery.SourceFileLoader("bin_automacao_dt1485", str(BIN_AUTOMACAO))
    spec = importlib.util.spec_from_loader("bin_automacao_dt1485", loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_declarar_pipeline_resolve_entra_por_e_aceita_timer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _carregar_modulo_automacao()
    harness_dir = tmp_path / "harness"
    pipes = harness_dir / "registro" / "pipelines"
    pipes.mkdir(parents=True)
    (pipes / "conferir-ar.yaml").write_text(
        'pipeline: "conferir-ar"\nentra_por: "release"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("PF_HARNESS_DIR", str(harness_dir))

    gravados: list[tuple[str, str, dict[str, Any]]] = []
    units_escritas: list[tuple[str, str]] = []

    monkeypatch.setattr(mod, "_valida_calendario", lambda _cal: None)
    monkeypatch.setattr(mod, "_guarda_unit_alheia", lambda _slug: None)
    monkeypatch.setattr(mod, "_escreve_units", lambda s, c: units_escritas.append((s, c)))

    def _chama_stub(metodo: str, caminho: str, corpo: dict[str, Any] | None = None, **_kw: Any) -> tuple[int, dict[str, Any]]:
        gravados.append((metodo, caminho, dict(corpo or {})))
        return 201, {}

    monkeypatch.setattr(mod, "_chama", _chama_stub)

    rc = mod.ato_declarar(
        slug="vigia-ar",
        roda="pipeline:conferir-ar familia=platafirma-harness",
        trigger="timer:*-*-* 03:00:00",
        dono="ti",
        slo="1d",
        autor_arg="engenharia",
    )
    assert rc == 0
    assert len(gravados) == 1
    metodo, caminho, corpo = gravados[0]
    assert metodo == "PUT"
    assert caminho == "/acervo/automacoes/vigia-ar"
    assert corpo["roda_tipo"] == "verbo"
    assert corpo["roda_ref"] == "release"
    assert corpo["roda_args"] == ["despachar", "pipeline", "conferir-ar", "familia=platafirma-harness"]
    assert corpo["autor"] == "engenharia"
    assert units_escritas == [("vigia-ar", "*-*-* 03:00:00")]


def test_rodar_pipeline_dispara_pelo_verbo_de_entrada_com_contexto_do_ente(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _carregar_modulo_automacao()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    registro = tmp_path / "captura.json"
    verbo_stub = bin_dir / "release"
    verbo_stub.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        f"open({str(registro)!r}, 'w', encoding='utf-8').write(json.dumps({{\n"
        "  'argv': sys.argv[1:],\n"
        "  'PF_AUTOMACAO_SLUG': os.environ.get('PF_AUTOMACAO_SLUG'),\n"
        "  'PF_AUTOMACAO_ENTE': os.environ.get('PF_AUTOMACAO_ENTE'),\n"
        "  'PF_AUTOMACAO_DECLARANTE': os.environ.get('PF_AUTOMACAO_DECLARANTE'),\n"
        "  'PF_SESSAO': os.environ.get('PF_SESSAO'),\n"
        "}))\n",
        encoding="utf-8",
    )
    os.chmod(verbo_stub, stat.S_IRWXU)

    monkeypatch.setenv("PF_BIN", str(bin_dir))
    monkeypatch.delenv("PF_SESSAO", raising=False)
    monkeypatch.delenv("PF_CADEIRA", raising=False)
    monkeypatch.delenv("PF_SUJEITO", raising=False)

    ficha = {
        "slug": "vigia-ar",
        "roda_tipo": "verbo",
        "roda_ref": "release",
        "roda_args": ["despachar", "pipeline", "conferir-ar", "familia=platafirma-harness"],
        "trigger_tipo": "timer",
        "autor": "engenharia",
        "dono": "ti",
    }
    monkeypatch.setattr(mod, "_chama", lambda *_a, **_kw: (200, ficha))
    monkeypatch.setattr(mod, "_evento", lambda *_a, **_kw: None)

    rc = mod.ato_rodar("vigia-ar")
    assert rc == 0
    capturado = json.loads(registro.read_text(encoding="utf-8"))
    assert capturado["argv"] == ["despachar", "pipeline", "conferir-ar", "familia=platafirma-harness"]
    assert capturado["PF_AUTOMACAO_SLUG"] == "vigia-ar"
    assert capturado["PF_AUTOMACAO_ENTE"] == "automacao:vigia-ar"
    assert capturado["PF_AUTOMACAO_DECLARANTE"] == "engenharia"
    assert capturado["PF_SESSAO"] == ""
