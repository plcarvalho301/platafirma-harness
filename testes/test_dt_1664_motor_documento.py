# componente: componente:verbo-motor
"""Regressões do DT 1664: leitura de fichas operacionais em classes com documento publicado."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

HARNESS = Path(__file__).resolve().parents[1]
LIB = HARNESS / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

import fichas_operacionais  # noqa: E402


class _LeitorMotorComDocumento:
    """Stub hermético do leitor único: `motor:harness:suite-de-testes` devolve markdown no `ler`."""

    def __init__(self, motores: list[dict[str, Any]], servicos: list[dict[str, Any]] | None = None) -> None:
        self._motores = motores
        self._servicos = servicos or []

    def listar(self, _ctx: Any, classe: str, **_kw: Any) -> dict[str, Any]:
        if classe == "motor":
            return {
                "ok": True,
                "resultado": {"itens": [{"chave": m["chave"]} for m in self._motores], "parcial": False},
            }
        return {"ok": True, "resultado": {"itens": [], "parcial": False}}

    def ler(self, _ctx: Any, chaves: list[str], **_kw: Any) -> dict[str, Any]:
        chave = chaves[0]
        if chave == "motor:harness:suite-de-testes":
            return {
                "ok": True,
                "resultado": {
                    "chave": chave,
                    "morada": "git",
                    "referencia": "referencias/instancias/motor/harness/suite-de-testes.md",
                    "conteudo": "# Suíte de testes\n\nEntidade: motor\n",
                    "parcial": False,
                    "versao": "6dc9dd17752e97c570895936656bb83cc5b2de5d",
                },
            }
        if chave == "servico:marcacao:marcacao-api":
            return {
                "ok": True,
                "resultado": {
                    "chave": chave,
                    "morada": "git",
                    "referencia": "referencias/instancias/servico/marcacao/marcacao-api.md",
                    "conteudo": "# Marcação API\n\nEntidade: servico\n",
                    "parcial": False,
                    "versao": "abc123",
                },
            }
        return {"ok": False, "recusa": {"codigo": "chave-inexistente", "saida": 1}}

    def ler_fichas_da_classe(self, _ctx: Any, classe: str) -> dict[str, Any]:
        if classe == "motor":
            corpo = {"classe": "motor", "fichas": self._motores}
        elif classe == "servico":
            corpo = {"classe": "servico", "fichas": self._servicos}
        elif classe == "ajuste":
            corpo = {"classe": "ajuste", "fichas": []}
        else:
            return {"ok": False, "recusa": {"codigo": "classe-inexistente"}}
        return {
            "ok": True,
            "resultado": {
                "classe": classe,
                "versao": "01a231a6-92dd-7174-b32e-264723dc22e1",
                "yaml": yaml.safe_dump(corpo, allow_unicode=True, sort_keys=False),
            },
        }


def test_dt1664_registro_instancias_le_motor_com_referencia_markdown(tmp_path: Path) -> None:
    """`registro_instancias` lê `motor` via lote sem falhar quando uma ficha tem referência markdown."""
    motores = [
        {
            "chave": "motor:harness:suite-de-testes",
            "dados": {"metodo": "deterministico"},
            "ligacoes": {"faz-parte-de": "stack:verbos"},
        },
        {
            "chave": "motor:motor:raciocinador",
            "dados": {"metodo": "deterministico"},
        },
        {
            "chave": "motor:rag",
            "dados": {
                "enderecos": {"estado": "ativa", "endpoint": "http://127.0.0.1:8101/search", "stack": "busca"},
                "metodo": "probabilistico",
            },
            "ligacoes": {"faz-parte-de": "stack:busca"},
        },
    ]
    servicos = [
        {
            "chave": "servico:marcacao:marcacao-api",
            "dados": {
                "conteiner": "marcacao-api",
                "endereco-http": "http://127.0.0.1:8788",
                "token-em": "/srv/platafirma/casa/segredos/marcacao/TOKEN",
            },
            "ligacoes": {"faz-parte-de": "stack:marcacao"},
        },
    ]

    reg = fichas_operacionais.registro_instancias(
        _LeitorMotorComDocumento(motores, servicos), release=tmp_path
    )

    assert set(reg) == {"harness:suite-de-testes", "marcacao", "motor:raciocinador", "rag"}
    assert reg["rag"]["estado"] == "ativa"
    assert reg["rag"]["endpoint"] == "http://127.0.0.1:8101/search"
    assert reg["harness:suite-de-testes"] == {"ajustes": []}
    assert reg["marcacao"]["endpoint"] == "http://127.0.0.1:8788"


def test_dt1664_ler_ficha_com_documento_git_resolve_pelo_lote() -> None:
    """`ler_ficha` resolve os dados estruturados pelo lote quando `ler` devolve documento em git."""
    motores = [
        {
            "chave": "motor:harness:suite-de-testes",
            "dados": {"metodo": "deterministico"},
            "ligacoes": {"faz-parte-de": "stack:verbos"},
        },
    ]
    leitor = _LeitorMotorComDocumento(motores)

    ficha = fichas_operacionais.ler_ficha("motor:harness:suite-de-testes", leitor)

    assert ficha is not None
    assert ficha["chave"] == "motor:harness:suite-de-testes"
    assert ficha["dados"]["metodo"] == "deterministico"
    assert ficha["ligacoes"]["saida"]["faz-parte-de"] == "stack:verbos"


def test_dt1664_json_corrompido_no_banco_continua_saindo_3() -> None:
    """Conteúdo não-JSON vindo da morada banco continua falhando fechado como `LeitorIndisponivel`."""

    class _LeitorCorrompido:
        def ler(self, _ctx: Any, chaves: list[str], **_kw: Any) -> dict[str, Any]:
            return {
                "ok": True,
                "resultado": {
                    "chave": chaves[0],
                    "morada": "banco",
                    "conteudo": "{json-invalido",
                    "parcial": False,
                },
            }

    with pytest.raises(fichas_operacionais.LeitorIndisponivel, match="ficha motor:rag ilegível"):
        fichas_operacionais.ler_ficha("motor:rag", _LeitorCorrompido())
