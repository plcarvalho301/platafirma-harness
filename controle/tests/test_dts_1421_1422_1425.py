"""Regressões dos DTs 1421, 1422 e 1425 (forma-de-card, consumidores UI e lint prosa)."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import sys
from pathlib import Path

import pytest

HARNESS_ROOT = Path(__file__).resolve().parents[2]
if str(HARNESS_ROOT / "bin") not in sys.path:
    sys.path.insert(0, str(HARNESS_ROOT / "bin"))
if str(HARNESS_ROOT / "bin" / "_release" / "conferir") not in sys.path:
    sys.path.insert(0, str(HARNESS_ROOT / "bin" / "_release" / "conferir"))


def _carregar_modulo(nome: str, caminho: Path):
    loader = importlib.machinery.SourceFileLoader(nome, str(caminho))
    spec = importlib.util.spec_from_loader(nome, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


_TABELA_FORMA_DE_CARD = """\
força não declarada · vigente — gabarito forma-de-card · Gabarito: forma de card
# Gabarito: forma de card

Entidade: gabarito
Rev: 3

## Itens de forma

| # | Alvo | O que confere | Severidade | Cura |
|---|---|---|---|---|
| FC1 | Épico, feature e story | Presença das seções obrigatórias na ordem do molde | bloqueante | Inclua a seção faltante na ordem da shape do nível |
| FC2 | Feature e story | Cabeçalho e metadados obrigatórios | bloqueante | Preencha o campo com valor válido do vocabulário |
| FC3 | Feature com inventário | Itens sem duplicação literal no corpo | aviso | Mantenha o item no inventário e retire a repetição do corpo |
| FC4 | Comentário | Primeira linha até 90 caracteres com tipo declarado | bloqueante | Encurte a primeira linha e abra com o tipo declarado |
| FC5 | Comentário tipado | Linhas obrigatórias do tipo presentes no corpo | bloqueante | Acrescente a linha obrigatória exigida pelo tipo |
"""


def _criar_stub_acervo(tmp_path: Path, docs: dict[str, str]) -> Path:
    pasta = tmp_path / "acervo_docs"
    pasta.mkdir(parents=True, exist_ok=True)
    for chave, texto in docs.items():
        (pasta / chave).write_text(texto, encoding="utf-8")
    stub = tmp_path / "acervo-stub"
    stub.write_text(
        "#!/bin/sh\n"
        f'if [ -f "{pasta}/$4" ]; then exec cat "{pasta}/$4"; fi\n'
        'echo "nao encontrado: $4" >&2; exit 1\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return stub


# ------------------------------------------------------------------ DT 1421


def test_dt1421_forma_de_card_aplica_fc1_fc2_em_story_e_devolve_versao(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from _lint.servico import AlvoLint, julgar

    stub = _criar_stub_acervo(tmp_path, {"forma-de-card": _TABELA_FORMA_DE_CARD})
    monkeypatch.setenv("PF_LINT_ACERVO", str(stub))

    story_incompleta = (
        "# Story curta\n"
        "#4454 · story · Em execução · cadeira: desconhecida · originação: invalida\n\n"
        "Negócio: só negócio.\n"
    )
    vereditos = julgar(
        ["gabarito:forma-de-card"],
        [AlvoLint(chave="card:4454", texto=story_incompleta)],
    )
    assert len(vereditos) == 1
    v = vereditos[0]
    assert v.versao_regua == "forma-de-card@rev3"
    assert v.resultado == "nao"
    itens = {ap.item for ap in v.apontamentos}
    assert "FC1" in itens
    assert "FC2" in itens
    assert not any(i.startswith("CARD_") for i in itens)


def test_dt1421_forma_de_card_story_conforme_passa(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from _lint.servico import AlvoLint, julgar

    stub = _criar_stub_acervo(tmp_path, {"forma-de-card": _TABELA_FORMA_DE_CARD})
    monkeypatch.setenv("PF_LINT_ACERVO", str(stub))

    story_ok = (
        "# Story conforme\n"
        "#4454 · story · Em execução · cadeira: engenharia · originação: tecnico · executor: engenharia\n\n"
        "Negócio: motivo.\n"
        "Referencial: acervo.\n"
        "Raio de ataque: bin/_lint/card.py.\n"
        "Comportamento esperado: aplica FC1..FC5.\n"
        "Travas: nenhuma.\n"
        "Ambiente: bancada.\n"
        "Entrega: PR.\n"
        "Aceite: testes verdes.\n"
    )
    vereditos = julgar(
        ["gabarito:forma-de-card"],
        [AlvoLint(chave="card:4454", texto=story_ok)],
    )
    assert vereditos[0].resultado == "sim"
    assert vereditos[0].apontamentos == ()
    assert vereditos[0].versao_regua == "forma-de-card@rev3"


def test_dt1421_forma_de_card_fc1_ordem_fc3_fc4_fc5():
    from _lint.card import CHAVE_FORMA_DE_CARD, verificar_forma_de_card
    from _lint.lista import parse_lista

    lista = parse_lista(_TABELA_FORMA_DE_CARD)
    lista["id"] = CHAVE_FORMA_DE_CARD

    feature = (
        "# Feature com inventario\n"
        "#4400 · feature · Em lapidação · cadeira: produto · originação: negocio\n\n"
        "Inventário: 2 peças, 1 regra, 0 produtos documentais\n\n"
        "Serve a: quem usa.\n"
        "Problema: falta.\n"
        "Fora: nada.\n"
        "Sai quando: pronto.\n"
        "Apetite: 1 semana.\n"
        "Solução: fazer.\n"
        "Peças: duplicada no corpo.\n"
    )
    comentarios = (
        "--- #1 · engenharia · 2026-11-28 ---\n"
        "sem tipo declarado nesta linha\n"
        "--- #2 · engenharia · 2026-11-28 ---\n"
        "insumo (engenharia): achado curto\n"
        "Sem linha obrigatoria de traz.\n"
    )
    aps, chave, rev, _avisos = verificar_forma_de_card(
        alvo="#4400", texto=feature, comentarios=comentarios, lista=lista,
    )
    assert chave == "forma-de-card"
    assert rev == 3
    ids = {a.id for a in aps}
    assert {"FC1", "FC3", "FC4", "FC5"}.issubset(ids)


# ------------------------------------------------------------------ DT 1422


def _montar_release_ui(tmp_path: Path, *, versao_ui: str, versao_core: str, versao_harness: str) -> Path:
    ui = tmp_path / "platafirma-ui" / "current"
    (ui / "src" / "base").mkdir(parents=True)
    (ui / "src" / "pf").mkdir(parents=True)
    (ui / "exemplo").mkdir(parents=True)
    (ui / "app" / "rastreador").mkdir(parents=True)
    (ui / "src" / "base" / "package.json").write_text(
        json.dumps({"name": "platafirma-ui", "version": versao_ui}), encoding="utf-8",
    )
    (ui / "app" / "rastreador" / "Dockerfile").write_text(
        f"FROM nginx:alpine\nCOPY --from=platafirma/ui:{versao_ui} /a /b\n", encoding="utf-8",
    )

    core = tmp_path / "platafirma-core" / "current" / "landing"
    core.mkdir(parents=True)
    (core / "Dockerfile").write_text(
        f"FROM nginx:alpine\nCOPY --from=platafirma/ui:{versao_core} /a /b\n", encoding="utf-8",
    )

    harness = tmp_path / "platafirma-harness" / "current" / "controle"
    harness.mkdir(parents=True)
    (harness / "Dockerfile").write_text(
        f"FROM python:3.12\nCOPY --from=platafirma/ui:{versao_harness} /a /b\n", encoding="utf-8",
    )
    return ui


def test_dt1422_conferir_front_acusa_consumidor_externo_defasado(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    import conferir as mod_conferir

    ui = _montar_release_ui(tmp_path, versao_ui="0.24.0", versao_core="0.23.1", versao_harness="0.24.0")
    monkeypatch.setenv("PF_RELEASE_RAIZ", str(tmp_path))

    itens = dict(mod_conferir._conferencias_do_pacote(raiz=str(tmp_path), base=str(ui)))
    assert itens["versao app/rastreador"].estado == "conforme"
    assert itens["versao platafirma-harness/controle"].estado == "conforme"
    assert itens["versao platafirma-core/landing"].estado == "divergente"
    assert "0.23.1" in itens["versao platafirma-core/landing"].motivo
    assert "0.24.0" in itens["versao platafirma-core/landing"].motivo


def test_dt1422_imagens_protege_tag_de_consumidor_em_current(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    mod_imagens = _carregar_modulo("infra_imagens_dt1422", HARNESS_ROOT / "bin" / "_infra" / "imagens")
    _montar_release_ui(tmp_path, versao_ui="0.24.0", versao_core="0.23.1", versao_harness="0.24.0")
    monkeypatch.setenv("PF_RELEASE_RAIZ", str(tmp_path))

    protegidas = mod_imagens._imagens_biblioteca_protegidas()
    assert protegidas["platafirma/ui:0.24.0"] == "biblioteca:current"
    assert protegidas["platafirma/ui:0.23.1"] == "biblioteca:consumidor:platafirma-core"


def test_dt1422_biblioteca_avisa_consumidor_defasado(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    mod_bib = _carregar_modulo("release_biblioteca_dt1422", HARNESS_ROOT / "bin" / "_release" / "biblioteca")
    _montar_release_ui(tmp_path, versao_ui="0.24.0", versao_core="0.23.1", versao_harness="0.24.0")
    monkeypatch.setenv("PF_RELEASE_RAIZ", str(tmp_path))

    defasados = mod_bib.avisar_consumidores_defasados("0.24.0")
    assert defasados == [("platafirma-core/landing/Dockerfile", ["0.23.1"])]
    out = capsys.readouterr().out
    assert "platafirma-core/landing/Dockerfile" in out
    assert "release conferir front" in out


# ------------------------------------------------------------------ DT 1425


def test_dt1425_verificar_prosa_sai_5_indeterminavel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from _lint.prosa import verificar_prosa

    stub = _criar_stub_acervo(
        tmp_path,
        {"marcas-pt-br": "casa nova · platafirma-casa\n# Marcas de máquina\n\nEntidade: gabarito\nRev: 2\n"},
    )
    monkeypatch.setenv("PF_LINT_ACERVO", str(stub))

    with pytest.raises(ValueError) as exc_info:
        verificar_prosa(tmp_path)
    assert exc_info.value.args[0] == 5
    assert "nao tem detector mecanico" in exc_info.value.args[1]
    assert "marcas-pt-br@rev2" in exc_info.value.args[1]
