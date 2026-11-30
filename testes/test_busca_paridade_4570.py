# componente: componente:verbo-busca
"""Story #4570 (t2): paridade entre registro/porta.yaml e bin/busca e fim do ramo morto motor listar."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import re
from pathlib import Path
from typing import Any

import yaml

HARNESS_ROOT = Path(__file__).resolve().parents[1]
_VERSAO_LACO = "01a22420-55bd-7c9f-9eba-f93ea0e8f6ad"
_RE_CLAUSULA_ATOS = re.compile(r"\batos:\s*(.+)$", re.DOTALL)


def _carregar_bin_busca() -> Any:
    caminho = HARNESS_ROOT / "bin" / "busca"
    loader = importlib.machinery.SourceFileLoader("bin_busca_paridade_4570", str(caminho))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _atos_anunciados_na_porta() -> set[str]:
    porta = yaml.safe_load((HARNESS_ROOT / "registro" / "porta.yaml").read_text(encoding="utf-8"))
    descricao = str(porta["verbos"]["busca"]["descricao"])
    casou = _RE_CLAUSULA_ATOS.search(descricao)
    assert casou is not None, "cláusula atos: ausente na descrição de busca em registro/porta.yaml"
    sem_parenteses = re.sub(r"\([^)]*\)", "", casou.group(1))
    return {parte.strip() for parte in sem_parenteses.split(",") if parte.strip()}


class _LeitorLacoFake:
    def listar(self, _ctx: Any, classe: str, **_kw: Any) -> dict[str, Any]:
        chaves = ["laco:afericao", "laco:busca", "laco:incidente", "laco:processo"]
        return {
            "ok": True,
            "exit_code": 0,
            "resultado": {
                "cabecalho": f"{classe} · versão {_VERSAO_LACO} · 1-4 de 4",
                "classe": classe,
                "versao": _VERSAO_LACO,
                "total": len(chaves),
                "itens": [{"chave": c, "rotulo": c} for c in chaves],
                "parcial": False,
            },
        }


def test_paridade_atos_porta_yaml_e_bin_busca() -> None:
    busca_mod = _carregar_bin_busca()
    atos_porta = _atos_anunciados_na_porta()
    assert atos_porta, "nenhum ato extraído de registro/porta.yaml"
    assert atos_porta <= set(busca_mod.ATOS)

    busca_yaml = yaml.safe_load((HARNESS_ROOT / "registro" / "verbos" / "busca.yaml").read_text(encoding="utf-8"))
    atos_registro = {op["nome"] for op in busca_yaml["operacoes"]}
    assert atos_porta == atos_registro

    for ato in sorted(atos_porta):
        out, err = io.StringIO(), io.StringIO()
        rc = busca_mod.main([ato, "--help"], saida=out, erro=err, env={})
        assert rc == 0, f"ato {ato} falhou em --help: {err.getvalue()}"
        assert "ato-desconhecido" not in err.getvalue()


def test_busca_listar_laco_lista_chaves_com_saida_zero() -> None:
    busca_mod = _carregar_bin_busca()
    out, err = io.StringIO(), io.StringIO()
    rc = busca_mod.main(["listar", "laco"], saida=out, erro=err, env={}, cliente_leitor=_LeitorLacoFake())
    assert rc == 0, err.getvalue()
    assert err.getvalue() == ""
    texto = out.getvalue()
    for chave in ("laco:afericao", "laco:busca", "laco:incidente", "laco:processo"):
        assert chave in texto


def test_recusa_ato_desconhecido_nunca_sugere_motor_listar_e_preserva_motor_rag() -> None:
    busca_mod = _carregar_bin_busca()

    rec_listar = busca_mod._recusa_ato_desconhecido("listar", ["laco"])
    assert rec_listar.saida == 2
    assert rec_listar.codigo == "ato-desconhecido"
    assert "motor listar" not in rec_listar.proximo
    assert not rec_listar.proximo.startswith("motor ")

    out_desc, err_desc = io.StringIO(), io.StringIO()
    rc_desc = busca_mod.main(["inexistente"], saida=out_desc, erro=err_desc, env={})
    assert rc_desc == 2
    assert out_desc.getvalue() == ""
    dados_desc = json.loads(err_desc.getvalue().strip())
    erro_desc = dados_desc["erro"]
    assert erro_desc["codigo"] == "ato-desconhecido"
    assert "motor listar" not in erro_desc["proximo"]

    out_aj, err_aj = io.StringIO(), io.StringIO()
    rc_aj = busca_mod.main(["ajuste"], saida=out_aj, erro=err_aj, env={})
    assert rc_aj == 2
    assert out_aj.getvalue() == ""
    dados_aj = json.loads(err_aj.getvalue().strip())
    erro_aj = dados_aj["erro"]
    assert erro_aj["codigo"] == "ato-desconhecido"
    assert erro_aj["proximo"] == "motor rag ajuste"
