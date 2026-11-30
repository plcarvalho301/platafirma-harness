# sobre: componente:verbo-lint
# verifica: gabarito:cadeia-de-fornecimento
"""test_lint_cadeia_de_fornecimento — teste de regra do gabarito da cadeia de fornecimento.

Executa a fachada real `bin._lint.servico.julgar` e os cinco predicados reais de
`bin._lint.esteira_cadeia` sobre cada árvore do corpus `testes/fixtures/cadeia-de-fornecimento/`.
Usa dublê apenas para o fichário (versões alvo de cpython e uv) e para o gravador de contexto,
com o dia do julgamento injetado a partir do índice do corpus.
"""
from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

import pytest

HARNESS_ROOT = Path(__file__).resolve().parents[1]
for _pasta in (HARNESS_ROOT / "bin", HARNESS_ROOT / "lib"):
    if str(_pasta) not in sys.path:
        sys.path.insert(0, str(_pasta))

from _lint.lista import parse_lista  # noqa: E402
from _lint.servico import AlvoLint, julgar  # noqa: E402

CORPUS_DIR = HARNESS_ROOT / "testes" / "fixtures" / "cadeia-de-fornecimento"
INDICE = json.loads((CORPUS_DIR / "indice.json").read_text(encoding="utf-8"))
HOJE_CORPUS = date.fromisoformat(INDICE["hoje"])
GABARITO_APOIO = parse_lista((CORPUS_DIR / "gabarito.md").read_text(encoding="utf-8"))
GABARITO_APOIO["id"] = "cadeia-de-fornecimento"


class _GravadorMemoria:
    def __init__(self) -> None:
        self.registros: list[tuple[str, Mapping[str, Any]]] = []

    def gravar(self, chave: str, valor: Mapping[str, Any], **_kwargs: Any) -> None:
        self.registros.append((chave, dict(valor)))


class _FicharioVersoesAlvo:
    def __init__(self) -> None:
        self._fichas: dict[str, Mapping[str, Any]] = {
            "dependencia-externa:host:cpython": {
                "chave": "dependencia-externa:host:cpython",
                "dados": {
                    "versao-alvo": ["3.12"],
                    "pino": ["3.12.3+sha256:e50d468e8b0adfb05733f5b87b3cff34829c4a8c1aea50c865aa8bdfe4bb150f"],
                },
            },
            "dependencia-externa:host:uv": {
                "chave": "dependencia-externa:host:uv",
                "dados": {
                    "versao-alvo": ["0.12.1"],
                    "pino": ["0.12.1+sha256:92face6b1f0462ad911857957bd168cd4ae45515e2a2cb3fcc3ecbda3d4d82b1"],
                },
            },
        }

    def ficha(self, chave: str) -> Mapping[str, Any] | None:
        return self._fichas.get(chave)

    def fichas_de_teste(self, _repositorio: str | None = None) -> Sequence[Mapping[str, Any]]:
        return ()

    def vereditos(self, _familia: str, _sha: str) -> Sequence[Mapping[str, Any]]:
        return ()

    def decisoes_do_dono(self, _familia: str, _sha: str) -> Sequence[Mapping[str, Any]]:
        return ()


@pytest.mark.parametrize(
    "caso",
    INDICE["casos"],
    ids=[c["arvore"] for c in INDICE["casos"]],
)
def test_corpus_cadeia_de_fornecimento(caso: Mapping[str, Any]) -> None:
    arvore = CORPUS_DIR / str(caso["arvore"])
    assert arvore.is_dir(), f"árvore do corpus ausente: {arvore}"

    grav = _GravadorMemoria()
    alvo = AlvoLint(
        chave="repositorio:platafirma-harness",
        raiz=arvore,
        versao=str(caso["arvore"]),
        familia="platafirma-harness",
        sha="0" * 40,
    )
    vereditos = julgar(
        ["gabarito:cadeia-de-fornecimento"],
        [alvo],
        listas_reguas={"gabarito:cadeia-de-fornecimento": GABARITO_APOIO},
        fichario=_FicharioVersoesAlvo(),
        gravador_contexto=grav,
        hoje=HOJE_CORPUS,
    )
    assert len(vereditos) == 1
    veredito = vereditos[0]

    assert veredito.resultado == caso["resultado"], (
        f"árvore {caso['arvore']}: esperado {caso['resultado']!r}, obtido {veredito.resultado!r}; "
        f"apontamentos={veredito.apontamentos}"
    )

    bloq_obtidos = sorted((a.item, a.lugar) for a in veredito.apontamentos if a.severidade == "bloqueante")
    bloq_esperados = sorted((e["item"], e["lugar"]) for e in caso.get("bloqueantes", []))
    assert bloq_obtidos == bloq_esperados, (
        f"árvore {caso['arvore']}: bloqueantes divergentes: obtido={bloq_obtidos}, esperado={bloq_esperados}"
    )

    if "avisos" in caso:
        av_obtidos = sorted((a.item, a.lugar) for a in veredito.apontamentos if a.severidade == "aviso")
        av_esperados = sorted((e["item"], e["lugar"]) for e in caso["avisos"])
        assert av_obtidos == av_esperados, (
            f"árvore {caso['arvore']}: avisos divergentes: obtido={av_obtidos}, esperado={av_esperados}"
        )

    if "reutilizavel" in caso:
        assert veredito.reutilizavel is caso["reutilizavel"], (
            f"árvore {caso['arvore']}: esperado reutilizavel={caso['reutilizavel']!r}, obtido={veredito.reutilizavel!r}"
        )

    if "trecho_exigencia" in caso:
        trecho = str(caso["trecho_exigencia"])
        assert any(trecho in a.exigencia for a in veredito.apontamentos), (
            f"árvore {caso['arvore']}: trecho {trecho!r} ausente em {[a.exigencia for a in veredito.apontamentos]}"
        )
