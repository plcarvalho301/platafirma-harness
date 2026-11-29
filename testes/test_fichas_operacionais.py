"""Motor, cadência, stacks e abertura de sessão lidos das fichas pelo leitor único (política 0012, t5).

O leitor é sempre falso: um objeto com `ler` e `listar` na forma do `ClienteLeitor`, ou um soquete falso. Nenhum teste fala
com o leitor real.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "lib"))
sys.path.insert(0, str(RAIZ / "bin" / "_metrica"))

import cadencia
import fichas_operacionais as fo
import motor_enderecos
from cliente_io.leitor import ErroClienteLeitor
from cliente_io.recusa import Recusa
from postura import casa as postura_casa


def _ficha(chave: str, dados: dict | None = None, saida: dict | None = None, chegada: dict | None = None) -> dict:
    return {
        "chave": chave,
        "classe": chave.split(":", 1)[0],
        "dados": dados or {},
        "ligacoes": {"saida": saida or {}, "chegada": chegada or {}},
    }


class LeitorFalso:
    """`ler` por chave e `listar` por classe sobre um dicionário de fichas; `propriedades` simula o filtro `--prop`."""

    def __init__(self, fichas: list[dict], rotinas: tuple[str, ...] = ()) -> None:
        self.fichas = {f["chave"]: f for f in fichas}
        self.rotinas = rotinas
        self.chamadas: list[tuple[str, Any]] = []

    def ler(self, _ctx: Any, chaves: Any, **_kw: Any) -> dict:
        self.chamadas.append(("ler", tuple(chaves)))
        itens = []
        for chave in chaves:
            ficha = self.fichas.get(chave)
            if ficha is None:
                itens.append({"ok": False, "recusa": {"codigo": "termo-nao-casou", "saida": 1}})
                continue
            texto = json.dumps(ficha, ensure_ascii=False)
            itens.append({"ok": True, "resultado": {"chave": chave, "conteudo": texto, "parcial": False,
                                                    "bytes": [0, len(texto.encode())], "versao": "v1"}})
        return {"ok": True, "exit_code": 0, "resultados": itens}

    def listar(self, _ctx: Any, classe: str, *, filtros: Any = (), **_kw: Any) -> dict:
        self.chamadas.append(("listar", classe))
        if classe == "shape":
            chaves = ["shape:motor", "shape:missao"]
        elif filtros:
            chaves = [c for c in self.rotinas if c.startswith(f"{classe}:")]
        else:
            chaves = [c for c in self.fichas if c.startswith(f"{classe}:")]
        return {"ok": True, "resultado": {"classe": classe, "versao": "v1", "total": len(chaves),
                                          "itens": [{"chave": c} for c in chaves], "parcial": False}}


class LeitorFora:
    def ler(self, *_a: Any, **_kw: Any) -> dict:
        raise _fora()

    listar = ler


def _fora() -> ErroClienteLeitor:
    return ErroClienteLeitor(Recusa(saida=3, codigo="morada-sem-resposta", onde="leitor", recebido="x",
                                    regra="r", cura="soquete ausente", proximo=""))


def _motor_rag() -> dict:
    return _ficha(
        "motor:rag",
        {
            "enderecos": [{"container": "motor-busca", "enderecos": {"busca": "http://127.0.0.1:8101/",
                                                                      "api_acervo": "http://127.0.0.1:8102"},
                           "stack": "busca", "env_da_ingestao": "/srv/platafirma/casa/deploy/rag/ingestao.env"}],
            "bancos": [{"banco": {"stack": "rag", "db": "rag_extractor"}, "bancos": {"motor": {"db": "motor"}}}],
            "ajustes": [{"slug": "teto-do-trecho", "var": "CHUNK_TOKEN_CEILING", "onde": "env", "codigo": "512"}],
            "nao-e-ajuste": [{"EMBED_MODEL": "instancia"}],
        },
    )


def _marcacao() -> dict:
    return _ficha(
        "servico:marcacao:marcacao-api",
        {"conteiner": ["marcacao-api"], "endereco-http": ["http://127.0.0.1:8130"], "token-em": ["/t/MARCACAO_TOKEN"]},
        saida={"faz-parte-de": ["stack:marcacao"]},
    )


def test_registro_das_instancias_sai_das_fichas_de_motor_e_servico() -> None:
    leitor = LeitorFalso([_motor_rag(), _marcacao()])
    reg = fo.registro_instancias(leitor)
    assert sorted(reg) == ["marcacao", "rag"]
    rag = reg["rag"]
    assert rag["enderecos"]["busca"] == "http://127.0.0.1:8101/"
    assert rag["banco"]["stack"] == "rag"
    assert rag["bancos"]["motor"]["db"] == "motor"
    assert rag["ajustes"][0]["var"] == "CHUNK_TOKEN_CEILING"
    assert rag["nao_e_ajuste"] == {"EMBED_MODEL": "instancia"}
    # a marcação-api é serviço, e não motor: entra sem ajustes
    assert reg["marcacao"]["tipo"] == "marcacao-api"
    assert reg["marcacao"]["endpoint"] == "http://127.0.0.1:8130"
    assert reg["marcacao"]["ajustes"] == []


def test_enderecos_do_motor_vem_da_ficha(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fo, "abrir_leitor", lambda: LeitorFalso([_motor_rag()]))
    assert motor_enderecos.busca() == "http://127.0.0.1:8101"
    assert motor_enderecos.api_acervo() == "http://127.0.0.1:8102"


def test_leitor_fora_nomeia_o_leitor_e_nao_cai_para_arquivo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fo, "abrir_leitor", lambda: LeitorFora())
    with pytest.raises(fo.LeitorIndisponivel) as exc:
        fo.registro_instancias()
    assert "leitor" in str(exc.value)
    assert fo.LeitorIndisponivel.saida == 3
    with pytest.raises(motor_enderecos.EnderecoNaoDeclarado, match="leitor"):
        motor_enderecos.busca()
    with pytest.raises(fo.LeitorIndisponivel):
        cadencia.carregar(LeitorFora())


def test_cadencia_das_fichas_de_instrumento() -> None:
    fichas = [
        _ficha("instrumento:sonda:rede", {"padrao-s": [60]}),
        _ficha("instrumento:sonda:ram", {"padrao-s": [120]}),
        _ficha("instrumento:busca:ram", {"padrao-s": [300]}, saida={"faz-parte-de": ["servico:busca:motor-busca"]}),
        _ficha("instrumento:busca:cpu", {"padrao-s": [180]}, saida={"faz-parte-de": ["stack:busca"]}),
    ]
    reg = cadencia.carregar(LeitorFalso(fichas))
    assert reg["padrao_s"] == 60
    assert reg["eixos"] == {"rede": 60, "ram": 120}
    assert reg["servicos"] == {"busca/motor-busca": {"ram": 300}}
    assert reg["stacks"] == {"busca": {"cpu": 180}}
    assert cadencia.intervalo(reg, "ram", "busca/motor-busca") == 300
    assert cadencia.intervalo(reg, "vram") == 60


def test_cadencia_recusa_intervalo_que_nao_e_multiplo_de_um_minuto() -> None:
    with pytest.raises(cadencia.RegistroInvalido):
        cadencia.carregar(LeitorFalso([_ficha("instrumento:sonda:ram", {"padrao-s": [90]})]))


def test_slugs_das_stacks_vem_das_fichas_de_stack() -> None:
    leitor = LeitorFalso([_ficha("stack:leitor-escritor"), _ficha("stack:busca")])
    assert fo.slugs_das_stacks(leitor) == ["busca", "leitor-escritor"]


def test_ligacoes_da_abertura_leem_pelo_leitor() -> None:
    fichas = [
        _ficha("persona:ti", saida={"postura-preferencial": ["postura:vigilante"]}),
        _ficha("cenario:novo", saida={"ativa": ["circunstancia:inicio"]}),
        _ficha("roteiro:porta", saida={"construido-de": ["persona:ti", "capacidade:operacao"]}),
        _ficha("missao:ronda", chegada={"dispara": ["gatilho:manha", "persona:ti"]}, saida={"produz": ["capacidade:operacao"]}),
    ]
    lig = postura_casa.Ligacoes(LeitorFalso(fichas, rotinas=("missao:ronda",)))
    assert lig.perfil("ti") == "vigilante"
    assert lig.perfil("desconhecida") is None
    assert lig.ativadas(["novo", "outro"]) == {"novo": "inicio"}
    assert lig.fichas_existentes(["persona:ti", "persona:fantasma"]) == {"persona:ti"}
    assert lig.construido_de("porta") == [("persona", "persona:ti"), ("capacidade", "capacidade:operacao")]
    [processo] = lig.processos_de_rotina()
    assert processo.chave == "missao:ronda"
    assert processo.gatilhos == ("gatilho:manha",)
    assert processo.produz == ("capacidade:operacao",)


def test_abertura_sem_leitor_levanta_sem_banco() -> None:
    lig = postura_casa.Ligacoes(LeitorFora())
    for chamada in (lambda: lig.perfil("ti"), lambda: lig.ativadas(["x"]), lig.processos_de_rotina,
                    lambda: lig.fichas_existentes(["persona:ti"]), lig.construido_de):
        with pytest.raises(postura_casa.SemBanco):
            chamada()


def test_postura_nao_abre_conexao_nem_resolve_segredo_de_banco() -> None:
    texto = (RAIZ / "lib" / "postura" / "casa.py").read_text(encoding="utf-8")
    for proibido in ("psycopg", "CASA_PG", "_dsn", "_senha_do_armario"):
        assert proibido not in texto, proibido
