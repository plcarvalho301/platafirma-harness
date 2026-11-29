# componente: componente:suite
"""DT 1331: um veredito só por commit — repositório sem suíte executável não sai como nao-medido."""
from __future__ import annotations

import json
import sys
from pathlib import Path

LIB_RAIZ = Path(__file__).resolve().parents[2]
if str(LIB_RAIZ) not in sys.path:
    sys.path.insert(0, str(LIB_RAIZ))

from suite.esteira import rodar
from suite.portao import avaliar_portao, repositorio_sem_suite


def test_dt1331_portao_e_esteira_aprovam_repositorio_sem_suite_no_registro(tmp_path: Path) -> None:
    venvs = tmp_path / "venvs.json"
    venvs.write_text(
        json.dumps(
            {
                "repositorios": {
                    "platafirma-casa": {"esteira": "documento"},
                    "platafirma-harness": {"esteira": "codigo"},
                },
                "harness": {
                    "familia": "platafirma-harness",
                    "lock": "venvs/harness/uv.lock",
                    "teste": "controle",
                },
            }
        ),
        encoding="utf-8",
    )
    pasta_vereditos = tmp_path / "vereditos"
    pasta_vereditos.mkdir()

    # Repositório sem chave de teste declarada (ex.: espelho/documentação)
    eh_sem, motivo = repositorio_sem_suite("platafirma-casa-espelho", caminho_venvs=venvs)
    assert eh_sem is True
    assert "sem-suite" in motivo

    # Portão aprova sem exigir veredito de código nem acusar nao-medido
    dec = avaliar_portao(
        "platafirma-casa-espelho",
        mudanca="arvore-espelho-1",
        base="arvore-main-1",
        pasta_vereditos=pasta_vereditos,
        caminho_venvs=venvs,
    )
    assert dec.aprovado is True
    assert dec.categoria == "verde"
    assert dec.codigo_saida == 0

    # Rodada da esteira sobre árvore sem testes também grava veredito verde (nunca nao-medido)
    arvore_doc = tmp_path / "platafirma-casa-espelho"
    arvore_doc.mkdir()
    (arvore_doc / "README.md").write_text("# Casa\n", encoding="utf-8")

    veredito = rodar(
        "platafirma-casa-espelho",
        arvore=arvore_doc,
        mudanca="arvore-espelho-1",
        base="arvore-main-1",
        arquivos_mudados=["README.md"],
        pasta_vereditos=pasta_vereditos,
        caminho_venvs=venvs,
    )
    assert veredito.estado == "verde"
    assert veredito.codigo_saida == 0

    # Repositório de código com suíte declarada segue exigindo rodada verde
    eh_cod, _ = repositorio_sem_suite("platafirma-harness", caminho_venvs=venvs)
    assert eh_cod is False
    dec_cod = avaliar_portao(
        "platafirma-harness",
        mudanca="arvore-cod-1",
        base="arvore-main-1",
        pasta_vereditos=pasta_vereditos,
        caminho_venvs=venvs,
    )
    assert dec_cod.aprovado is False
    assert dec_cod.categoria == "falta-de-rodada"
