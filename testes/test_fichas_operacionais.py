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
import yaml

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
    """`ler` por chave, `listar` por classe e `ler_fichas_da_classe` por classe, na forma do leitor único vivo.

    Como o vivo, o `listar` devolve a classe inteira mesmo com filtro; o lote vem dentro de `resultado`, em YAML, com as
    fichas em `fichas` e, no lote de `shape`, as classes em `classes`; a classe que mora fora do fichário é recusada.
    """

    def __init__(self, fichas: list[dict], lotes: dict | None = None) -> None:
        self.fichas = {f["chave"]: f for f in fichas}
        # classes com documento: o `ler` devolve o documento, e as fichas so saem no lote da classe
        self.lotes = lotes or {}
        self.chamadas: list[tuple[str, Any]] = []

    def _documento(self, chave: str) -> bool:
        nome = chave.split(":", 1)[-1]
        return chave not in self.fichas and any(
            nome in {f.get("chave"), f.get("slug")} for lote in self.lotes.values() for f in lote)

    def ler_fichas_da_classe(self, _ctx: Any, classe: str) -> dict:
        self.chamadas.append(("lote", classe))
        if classe == "card":
            return {"ok": False, "exit_code": 1, "recusa": {
                "codigo": "classe-fora-do-verbo", "saida": 1,
                "cura": "a classe 'card' mora em 'rastreador' e não é servida pelo fichário do banco"}}
        corpo = {"classes": self.lotes.get(classe, [])} if classe == "shape" else {
            "classe": classe, "fichas": self.lotes.get(classe, [])}
        return {"ok": True, "exit_code": 0, "resultado": {
            "classe": classe, "versao": "v1", "yaml": yaml.safe_dump(corpo, allow_unicode=True)}}

    def ler(self, _ctx: Any, chaves: Any, **_kw: Any) -> dict:
        self.chamadas.append(("ler", tuple(chaves)))
        itens = []
        for chave in chaves:
            if self._documento(chave):
                itens.append({"ok": True, "resultado": {"chave": chave, "conteudo": "# documento", "parcial": False}})
                continue
            ficha = self.fichas.get(chave)
            if ficha is None:
                itens.append({"ok": False, "recusa": {"codigo": "termo-nao-casou", "saida": 1}})
                continue
            texto = json.dumps(ficha, ensure_ascii=False)
            itens.append({"ok": True, "resultado": {"chave": chave, "conteudo": texto, "parcial": False,
                                                    "bytes": [0, len(texto.encode())], "versao": "v1"}})
        return {"ok": True, "exit_code": 0, "resultados": itens}

    def listar(self, _ctx: Any, classe: str, *, filtros: Any = (), **_kw: Any) -> dict:
        self.chamadas.append(("listar", classe, tuple(filtros)))
        if classe in self.lotes:
            chaves = [f.get("chave") or f.get("slug") for f in self.lotes[classe]]
        else:
            chaves = [c for c in self.fichas if c.startswith(f"{classe}:")]
        return {"ok": True, "resultado": {"classe": classe, "versao": "v1", "total": len(chaves),
                                          "itens": [{"chave": c} for c in chaves], "parcial": False}}


class LeitorFora:
    def ler(self, *_a: Any, **_kw: Any) -> dict:
        raise _fora()

    listar = ler
    ler_fichas_da_classe = ler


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
        # a forma das fichas vivas: instrumento:sinal-<eixo>, ligado ao componente:verbo-sinal
        _ficha("instrumento:sinal-rede", {"padrao-s": [60]}, saida={"faz-parte-de": ["componente:verbo-sinal"]}),
        _ficha("instrumento:sinal-ram", {"padrao-s": [120]}, saida={"faz-parte-de": ["componente:verbo-sinal"]}),
        _ficha("instrumento:detector-morte", {"padrao-s": [60]}),
        _ficha("instrumento:busca:sinal-ram", {"padrao-s": [300]}, saida={"faz-parte-de": ["servico:busca:motor-busca"]}),
        _ficha("instrumento:busca:sinal-cpu", {"padrao-s": [180]}, saida={"faz-parte-de": ["stack:busca"]}),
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
        cadencia.carregar(LeitorFalso([_ficha("instrumento:sinal-ram", {"padrao-s": [90]})]))


def test_slugs_das_stacks_vem_das_fichas_de_stack() -> None:
    leitor = LeitorFalso([_ficha("stack:leitor-escritor"), _ficha("stack:busca")])
    assert fo.slugs_das_stacks(leitor) == ["busca", "leitor-escritor"]


def test_ligacoes_da_abertura_leem_pelo_leitor() -> None:
    # a chave humana nem sempre leva a classe: persona `ti`, postura `vigilante`; essas classes tem documento
    # a ligação de um alvo só chega como texto, e a de vários como lista; o mesmo vale para o atributo
    lotes = {
        "shape": [
            {"slug": "motor", "restricoes": [{"propriedade": "enderecos"}]},
            {"slug": "missao", "mae": "processo", "restricoes": [{"propriedade": "entrega"}]},
        ],
        "persona": [{"chave": "ti", "ligacoes": {"postura-preferencial": "vigilante"}}],
        "postura": [{"chave": "vigilante"}],
        "cenario": [{"chave": "novo", "ligacoes": {"ativa": ["inicio"]}}],
        "missao": [
            {"chave": "missao:ronda", "dados": {"entrega": "rotina"}, "ligacoes": {"produz": "capacidade:operacao"}},
            {"chave": "missao:avulsa", "dados": {"entrega": "sob-demanda"}},
        ],
        "gatilho": [{"chave": "manha", "ligacoes": {"saida": {"dispara": ["ronda"]}, "chegada": {}}}],
    }
    fichas = [_ficha("roteiro:porta", saida={"construido-de": ["ti", "vigilante"]})]
    leitor = LeitorFalso(fichas, lotes=lotes)
    lig = postura_casa.Ligacoes(leitor)
    assert lig.perfil("ti") == "vigilante"
    assert lig.perfil("desconhecida") is None
    assert lig.ativadas(["novo", "outro"]) == {"novo": "inicio"}
    assert lig.fichas_existentes(["ti", "fantasma"]) == {"ti"}
    assert lig.construido_de("porta") == [("persona", "ti", 0), ("postura", "vigilante", 1)]
    [processo] = lig.processos_de_rotina()
    assert processo.chave == "missao:ronda"
    assert processo.gatilhos == ("gatilho:manha",)
    assert processo.produz == ("capacidade:operacao",)
    # só desce ao lote da classe que declara `entrega`: `motor` não se lê
    assert ("lote", "motor") not in leitor.chamadas


def test_lote_de_classe_fora_do_fichario_vem_vazio() -> None:
    assert fo.fichas_do_lote("card", LeitorFalso([])) == []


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
