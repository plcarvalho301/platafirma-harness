# componente: componente:harness
"""test_dts_838_845_1331 — contratos dos DTs 838 (automacao) e 845 (agente/expediente)."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import stat
from pathlib import Path
from typing import Any

import pytest

HARNESS_ROOT = Path(__file__).resolve().parent.parent.parent


def _carregar_script(nome: str, caminho: Path) -> Any:
    loader = importlib.machinery.SourceFileLoader(nome, str(caminho))
    spec = importlib.util.spec_from_loader(nome, loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _preparar_varre_orfaos(
    mod: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    script_verbo: str,
) -> tuple[Path, Path, list[tuple[str, int | None, str | None]]]:
    merito_dir = tmp_path / "merito"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PF_AUTOMACAO_MERITO_DIR", str(merito_dir))
    monkeypatch.setattr(mod, "_bin", lambda: bin_dir)

    acesso_bin = bin_dir / "acesso"
    acesso_bin.write_text(script_verbo, encoding="utf-8")
    acesso_bin.chmod(acesso_bin.stat().st_mode | stat.S_IXUSR)

    eventos: list[tuple[str, int | None, str | None]] = []
    ficha = {
        "slug": "varre-orfaos",
        "roda_tipo": "verbo",
        "roda_ref": "acesso",
        "roda_args": ["orfaos"],
        "trigger_tipo": "timer",
        "dono": "ti",
    }
    monkeypatch.setattr(mod, "_chama", lambda *_a, **_kw: (200, ficha))
    monkeypatch.setattr(
        mod,
        "_evento",
        lambda _s, _f, tipo, exit_code=None, mensagem=None: eventos.append((tipo, exit_code, mensagem)),
    )
    return merito_dir, bin_dir, eventos


# --- DT 838: automacao com saídas de mérito e entrega na mesa da cadeira ----------------------------


def test_dt838_declarar_e_rodar_saida_de_merito_planta_na_mesa_e_sai_zero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _carregar_script("bin_automacao_dt838", HARNESS_ROOT / "bin" / "automacao")
    merito_dir, bin_dir, eventos = _preparar_varre_orfaos(
        mod, tmp_path, monkeypatch, "#!/bin/sh\necho '2 contas orfas encontradas'\nexit 1\n"
    )
    monkeypatch.setattr(mod, "_valida_calendario", lambda _cal: None)
    monkeypatch.setattr(mod, "_guarda_unit_alheia", lambda _slug: None)
    monkeypatch.setattr(mod, "_escreve_units", lambda _s, _c: None)
    ficha_get = {
        "slug": "varre-orfaos",
        "roda_tipo": "verbo",
        "roda_ref": "acesso",
        "roda_args": ["orfaos"],
        "trigger_tipo": "timer",
        "dono": "ti",
    }
    monkeypatch.setattr(
        mod,
        "_chama",
        lambda metodo, *_a, **_kw: (201, {}) if metodo == "PUT" else (200, ficha_get),
    )

    rc_decl = mod.ato_declarar(
        slug="varre-orfaos",
        roda="acesso orfaos",
        trigger="timer:daily",
        dono="ti",
        slo="1d",
        autor_arg="ti",
        saidas_merito="1,5",
        mesa_para="seguranca",
    )
    assert rc_decl == 0
    salvo = json.loads((merito_dir / "varre-orfaos.json").read_text(encoding="utf-8"))
    assert salvo == {"saidas_merito": [1, 5], "mesa_para": "seguranca"}

    mesa_log = tmp_path / "mesa-call.json"
    mesa_bin = bin_dir / "mesa"
    mesa_bin.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        f"open({str(mesa_log)!r}, 'w', encoding='utf-8').write("
        "json.dumps({'argv': sys.argv[1:], 'PF_CADEIRA': os.environ.get('PF_CADEIRA')}))\n",
        encoding="utf-8",
    )
    mesa_bin.chmod(mesa_bin.stat().st_mode | stat.S_IXUSR)

    rc_rodar = mod.ato_rodar("varre-orfaos")
    assert rc_rodar == 0
    assert eventos[0][0] == "inicio"
    assert eventos[1][0] == "fim"
    assert eventos[1][1] == 0
    assert "mérito" in (eventos[1][2] or "")

    chamada_mesa = json.loads(mesa_log.read_text(encoding="utf-8"))
    assert chamada_mesa["PF_CADEIRA"] == "seguranca"
    assert chamada_mesa["argv"][chamada_mesa["argv"].index("--cadeira") + 1] == "seguranca"
    corpo = chamada_mesa["argv"][chamada_mesa["argv"].index("--corpo") + 1]
    assert "2 contas orfas encontradas" in corpo


def test_dt838_saida_fora_do_merito_segue_falha_e_desligar_limpa_merito(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _carregar_script("bin_automacao_dt838_falha", HARNESS_ROOT / "bin" / "automacao")
    merito_dir, _bin_dir, eventos = _preparar_varre_orfaos(
        mod, tmp_path, monkeypatch, "#!/bin/sh\necho 'dependencia fora' >&2\nexit 3\n"
    )
    mod._gravar_merito("varre-orfaos", [1], "seguranca")

    rc = mod.ato_rodar("varre-orfaos")
    assert rc == 3
    assert eventos[-1][:2] == ("fim", 3)

    monkeypatch.setattr(mod, "_desfaz_units", lambda _slug: [])
    monkeypatch.setattr(mod, "_chama", lambda metodo, *_a, **_kw: (200, {}) if metodo == "GET" else (204, {}))
    assert mod._desliga("varre-orfaos", "ti") == 0
    assert not (merito_dir / "varre-orfaos.json").exists()


# --- DT 845: agente e expediente não injetam modo retirado e fixam escopo no stdin ------------------


def test_dt845_agente_descarta_modo_retirado_e_foca_modelo_local_na_tarefa_do_stdin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agente = _carregar_script("bin_agente_dt845", HARNESS_ROOT / "bin" / "agente")
    expediente = _carregar_script("bin_expediente_dt845", HARNESS_ROOT / "bin" / "expediente")

    stub_retirado = (
        "decisão · retirada em 2026-11-18 sem sucessora — modo varrer · Modo varrer\n"
        "varrer: retirada em 2026-11-18; sem sucessora declarada"
    )
    assert expediente._modo_retirado(stub_retirado) is True
    assert agente._peca_retirada(stub_retirado) is True
    assert agente._peca_retirada("# Modo varrer\n\nSepare as linhas relevantes.") is False

    class _Proc:
        returncode = 0
        stderr = ""
        stdout = json.dumps(
            {
                "pecas": [
                    {"peca": "persona", "conteudo": "# Gabriel Chimpanzé"},
                    {"peca": "modo", "conteudo": stub_retirado},
                ]
            }
        )

    monkeypatch.setattr(agente, "_roda", lambda *_a, **_kw: _Proc())
    decl = {
        "slug": "varredor",
        "descricao": "Lê um texto e separa os recortes que interessam, cada um com a âncora.",
        "modo": "varrer",
        "modelo": {"familia": "qwen", "versao": "qwen3.5:9b", "local": True},
        "ferramentas": [],
        "fecho": {
            "comeca_com": "a lista de achados",
            "termina_com": "a última âncora",
            "recebe": "a cadeira que chamou",
        },
    }
    lente = agente.monta_lente(decl, "engenharia", "back-end", {"sessao_id": "s1"}, "orig", "tarefa")
    assert "retirada em 2026-11-18" not in lente
    assert "Gabriel Chimpanzé" in lente

    sistema = agente._sistema(decl, lente)
    assert "retirada em 2026-11-18" not in sistema
    assert "stdin" in sistema
    assert "Lê um texto e separa os recortes" in sistema
    assert "a lista de achados" in sistema
    assert "Gabriel Chimpanzé" not in sistema
