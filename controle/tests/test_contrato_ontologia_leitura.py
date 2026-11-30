# componente: componente:verbo-ontologia
"""Contrato da leitura trancada em `ontologia` (#4488).

Prova: `ontologia` e a variante `olaria` não leem nem listam; `ler`, `listar` e `preparar` saem 2 com
`ato-recusado` sem abrir o cliente da Olaria e trazem em `proximo` o comando equivalente de `busca`, com o
recorte de `listar shape` e o `--fichas` de quem recompõe; `casa` ganha o mesmo recorte no `proximo`; a peça
`ontologia-servida`, caminho do vault do dono, segue fora do tranque; o registro de peças deixa de declarar
`olaria` e `ontologia`; a ajuda de `ontologia` deixa de anunciar ler e listar.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

HARNESS = Path(__file__).resolve().parents[2]
if str(HARNESS / "bin") not in sys.path:
    sys.path.insert(0, str(HARNESS / "bin"))

from _olaria import __main__ as onto  # noqa: E402


def _proximo(saida) -> str:
    return saida.stdout.strip().splitlines()[0].rsplit("proximo: ", 1)[1]


@pytest.mark.parametrize(("prog", "argv", "proximo"), [
    ("ontologia", ["ler", "shape", "chapeu"], "busca ler shape:chapeu"),
    ("ontologia", ["ler", "chapeu", "interfaces"], "busca ler chapeu:interfaces"),
    ("ontologia", ["ler", "chapeu", "--fichas"], "busca ler shape:chapeu --fichas"),
    ("ontologia", ["listar", "shape"], "busca listar shape"),
    ("ontologia", ["listar", "shape", "--filhas", "card"], "busca listar shape --filhas card"),
    ("ontologia", ["listar", "shape", "--aponta-para", "processo"], "busca listar shape --aponta-para processo"),
    ("ontologia", ["preparar", "dicionario", "estrato"], "busca ler dicionario:estrato"),
    ("olaria", ["ler", "shape", "chapeu"], "busca ler shape:chapeu"),
    ("casa", ["listar", "shape", "--capacidade", "capacidade:busca"],
     "busca listar shape --capacidade capacidade:busca"),
])
def test_leitura_recusada_aponta_busca(monkeypatch, prog, argv, proximo):
    def _proibido(*_a, **_k):
        raise AssertionError("o tranque não pode abrir o cliente da Olaria")

    monkeypatch.setattr(onto.Cliente, "do_ambiente", staticmethod(_proibido))
    saida = onto.executar(argv, env={}, prog=prog)
    assert saida.codigo == 2, saida.stdout + saida.stderr
    assert saida.stdout.startswith("ato-recusado"), saida.stdout
    assert _proximo(saida) == proximo


def test_ontologia_servida_segue_fora_do_tranque():
    # sem OLARIA_URL a leitura chega ao cliente e sai 3 (dependência), e não 2 (ato-recusado)
    saida = onto.executar(["ler", "shape", "chapeu"], env={}, prog="ontologia-servida")
    assert saida.codigo == 3, saida.stdout + saida.stderr
    assert "ato-recusado" not in saida.stdout


def test_pecas_sem_olaria_nem_ontologia():
    pecas = json.loads((HARNESS / "registro" / "pecas.json").read_text(encoding="utf-8"))
    assert "olaria" not in pecas and "ontologia" not in pecas
    assert "ontologia-servida" in pecas and "conferir" in pecas


def test_ajuda_de_ontologia_nao_anuncia_leitura():
    texto = onto.ajuda_.texto_do_verbo(prog="ontologia")
    formas = texto.split("\n\n", 1)[0]
    assert "ontologia ler" not in formas and "ontologia listar" not in formas
    assert "busca ler shape:<classe> --fichas" in texto
