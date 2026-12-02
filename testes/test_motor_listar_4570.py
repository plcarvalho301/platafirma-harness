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


class _LeitorMotorComDocumento:
    """Stub hermético do leitor único: fichas com documento em git devolvem markdown no `ler`."""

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
        import yaml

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
    if str(HARNESS_ROOT / "lib") not in sys.path:
        sys.path.insert(0, str(HARNESS_ROOT / "lib"))
    import fichas_operacionais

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
                "token-em": str(tmp_path / "TOKEN"),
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
    if str(HARNESS_ROOT / "lib") not in sys.path:
        sys.path.insert(0, str(HARNESS_ROOT / "lib"))
    import fichas_operacionais

    motores = [
        {
            "chave": "motor:harness:suite-de-testes",
            "dados": {"metodo": "deterministico"},
            "ligacoes": {"faz-parte-de": "stack:verbos"},
        },
    ]
    ficha = fichas_operacionais.ler_ficha("motor:harness:suite-de-testes", _LeitorMotorComDocumento(motores))

    assert ficha is not None
    assert ficha["chave"] == "motor:harness:suite-de-testes"
    assert ficha["dados"]["metodo"] == "deterministico"
    assert ficha["ligacoes"]["saida"]["faz-parte-de"] == "stack:verbos"


def test_dt1664_json_corrompido_no_banco_continua_saindo_3() -> None:
    """Conteúdo não-JSON vindo da morada banco continua falhando fechado como `LeitorIndisponivel`."""
    if str(HARNESS_ROOT / "lib") not in sys.path:
        sys.path.insert(0, str(HARNESS_ROOT / "lib"))
    import fichas_operacionais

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
