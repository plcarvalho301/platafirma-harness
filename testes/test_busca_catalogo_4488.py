# componente: componente:verbo-busca
"""Card 4488: busca ler shape:<classe> --fichas, cabeçalho do listar e recortes de catálogo na borda do cliente."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import sys
from pathlib import Path
from typing import Any

HARNESS_ROOT = Path(__file__).resolve().parents[1]
LIB_DIR = HARNESS_ROOT / "lib"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

from cliente_io import leitor as cliente_leitor  # noqa: E402

_VERSAO = "019a0000-0000-7000-8000-000000004488"


def _carregar_bin_busca() -> Any:
    caminho = HARNESS_ROOT / "bin" / "busca"
    loader = importlib.machinery.SourceFileLoader("bin_busca_4488", str(caminho))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class _LeitorFake:
    def __init__(self) -> None:
        self.pedidos: list[tuple[str, Any]] = []

    def ler_fichas_da_classe(self, _ctx: Any, classe: str) -> dict[str, Any]:
        self.pedidos.append(("ler_fichas_da_classe", classe))
        if classe == "nao-existe":
            return {
                "ok": False,
                "exit_code": 1,
                "recusa": {
                    "codigo": "classe-inexistente",
                    "onde": "catalogo",
                    "recebido": classe,
                    "regra": "existencia-da-classe-no-fichario",
                    "cura": "classe não existe",
                    "proximo": "busca listar shape",
                },
            }
        return {
            "ok": True,
            "exit_code": 0,
            "resultado": {"classe": classe, "yaml": f"classe: {classe}\nfichas:\n- chave: {classe}:a\n", "versao": _VERSAO},
        }

    def listar(self, _ctx: Any, classe: str, **kw: Any) -> dict[str, Any]:
        self.pedidos.append(("listar", (classe, kw)))
        return {
            "ok": True,
            "exit_code": 0,
            "resultado": {
                "cabecalho": f"{classe} · versão {_VERSAO} · 1-2 de 2",
                "classe": classe,
                "versao": _VERSAO,
                "total": 2,
                "itens": [{"chave": "epico"}, {"chave": "story"}],
                "parcial": False,
            },
        }


def _rodar(argv: list[str], leitor: _LeitorFake) -> tuple[int, str, str]:
    busca_mod = _carregar_bin_busca()
    out, err = io.StringIO(), io.StringIO()
    rc = busca_mod.main(argv, saida=out, erro=err, env={}, cliente_leitor=leitor)
    return rc, out.getvalue(), err.getvalue()


def test_ler_fichas_vai_pela_forma_do_leitor_e_sai_em_yaml_inteiro() -> None:
    leitor = _LeitorFake()
    rc, out, err = _rodar(["ler", "shape:chapeu", "--fichas"], leitor)
    assert rc == 0, err
    assert leitor.pedidos == [("ler_fichas_da_classe", "chapeu")]
    primeira, resto = out.split("\n", 1)
    # o cabeçalho é comentário YAML, para a saída inteira ir direto a casa ensaiar recompor
    assert primeira == f"# shape:chapeu · versão {_VERSAO} · fichas · inteiro"
    assert resto.startswith("classe: chapeu\nfichas:\n")


def test_ler_fichas_em_json_marca_sem_parcial() -> None:
    rc, out, _err = _rodar(["ler", "chapeu", "--fichas", "--json"], _LeitorFake())
    assert rc == 0
    dados = json.loads(out)
    assert dados["versao"] == _VERSAO
    assert dados["parcial"] is False
    assert dados["chave"] == "shape:chapeu"


def test_ler_fichas_recusa_recorte_e_ficha_de_instancia() -> None:
    for argv in (["ler", "shape:chapeu", "--fichas", "--linhas", "1-5"], ["ler", "capacidade:busca", "--fichas"]):
        leitor = _LeitorFake()
        rc, out, err = _rodar(argv, leitor)
        assert rc == 2, argv
        assert out == ""
        assert json.loads(err.strip())["codigo"] == "combinacao-invalida"
        assert leitor.pedidos == []


def test_ler_fichas_repassa_a_recusa_do_leitor() -> None:
    rc, out, err = _rodar(["ler", "shape:nao-existe", "--fichas"], _LeitorFake())
    assert rc == 1
    assert out == ""
    assert json.loads(err.strip())["proximo"] == "busca listar shape"


def test_listar_usa_o_cabecalho_do_leitor_e_repassa_o_recorte() -> None:
    leitor = _LeitorFake()
    rc, out, err = _rodar(["listar", "shape", "--aponta-para", "processo"], leitor)
    assert rc == 0, err
    assert out.splitlines()[0] == f"shape · versão {_VERSAO} · 1-2 de 2"
    _forma, (classe, kw) = leitor.pedidos[0]
    assert classe == "shape"
    assert [(f.tipo, f.nome) for f in kw["filtros"]] == [("aponta_para", "processo")]


def test_borda_do_cliente_le_capacidade_e_filhas_com_valor_opcional() -> None:
    _ctx, ped = cliente_leitor.parsear_chamada_ler(
        ["listar", "shape", "--capacidade", "capacidade:busca"], {}, verbo="busca"
    )
    assert [(f.tipo, f.nome) for f in ped.filtros] == [("capacidade", "capacidade:busca")]
    _ctx, ped_f = cliente_leitor.parsear_chamada_ler(["listar", "shape", "--filhas", "card"], {}, verbo="busca")
    assert [(f.tipo, f.nome) for f in ped_f.filtros] == [("filhas", "card")]
    _ctx, ped_s = cliente_leitor.parsear_chamada_ler(["listar", "processo", "--filhas", "--json"], {}, verbo="busca")
    assert [(f.tipo, f.nome) for f in ped_s.filtros] == [("filhas", "sim")]
    assert ped_s.como_json is True
