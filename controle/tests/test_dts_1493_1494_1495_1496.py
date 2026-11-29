# componente: componente:leitura
"""Regressões dos DTs 1494 e 1495 que moram nos verbos (lint organizacao e skill de diagrama).

A borda e a morada rascunho do DT 1495 e os filtros do DT 1496 são do leitor único e moram em
platafirma-leitor-escritor@testes/test_dts_1495_1496.py desde a extração do leitor (#4515).
"""
from __future__ import annotations

import sys
from pathlib import Path

HARNESS = Path(__file__).resolve().parents[2]
LIB = HARNESS / "lib"
BIN = HARNESS / "bin"
for p in (str(LIB), str(BIN)):
    if p not in sys.path:
        sys.path.insert(0, p)

from _lint import organizacao as lint_org

# ------------------------------------------------------------------ DT 1494


def test_dt1494_organizacao_usa_gabarito_vivo_e_detecta_entidade(tmp_path: Path) -> None:
    assert lint_org.CHAVE_LISTA == "antipadroes-de-organizacao-documental"
    doc = tmp_path / "docs" / "ficha.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("# Ficha\n\nEntidade: gabarito\n", encoding="utf-8")
    achados = lint_org.ap4(tmp_path, ["docs/ficha.md"], ["docs/ficha.md"])
    assert len(achados) == 1
    assert "Entidade:" in achados[0][2]


# ------------------------------------------------------------------ DT 1495


def test_dt1495_skill_diagrama_aponta_chave_rascunho() -> None:
    texto = (HARNESS / "skills" / "diagrama" / "SKILL.md").read_text(encoding="utf-8")
    assert "rascunho:<ordem_id>/" in texto
