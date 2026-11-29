# componente: componente:verbo-repo
"""A mudança nasce sem `altera` e o primeiro commit liga o componente (#4557)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

_DIR_TESTES = Path(__file__).resolve().parent
if str(_DIR_TESTES) not in sys.path:
    sys.path.insert(0, str(_DIR_TESTES))

import yaml
from _apoio_dev import SAIDA_NEGATIVA, DubleMudancas, criar_ambiente, criar_forge_local, erro_json, git_teste
from dev import adaptadores


def _abrir(tmp_path: Path) -> tuple[object, DubleMudancas, Path]:
    bare, _, _ = criar_forge_local(tmp_path, arquivo_inicial="app.txt", conteudo_inicial="linha 1\n")
    mud = DubleMudancas(componente_inicial=None)
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)}, mudancas=mud)
    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4557"])[0] == 0
    wt = amb.bancada_dir / "wt" / "platafirma-demo" / "engenharia" / "4557"
    return amb, mud, wt


def test_abrir_nao_exige_componente(tmp_path: Path) -> None:
    _, mud, _ = _abrir(tmp_path)
    assert mud.estado("platafirma-demo", "4557") == "escrita"
    assert mud.componentes("platafirma-demo", "4557") == frozenset()


def test_primeiro_commit_sem_componente_recusa_sem_commitar(tmp_path: Path) -> None:
    amb, mud, wt = _abrir(tmp_path)
    antes = git_teste(wt, "rev-parse", "HEAD")
    (wt / "x.txt").write_text("v1\n", encoding="utf-8")
    rc, _, err = amb.rodar(["commitar", "bancada", "platafirma-demo", "4557", "x.txt"], stdin_texto="feat: x")
    assert rc == SAIDA_NEGATIVA
    assert erro_json(err)["codigo"] == "mudanca-sem-componente"
    assert git_teste(wt, "rev-parse", "HEAD") == antes
    assert git_teste(wt, "diff", "--cached", "--name-only") == ""
    assert mud.componentes("platafirma-demo", "4557") == frozenset()


def test_primeiro_commit_liga_o_componente_do_cabecalho(tmp_path: Path) -> None:
    amb, mud, wt = _abrir(tmp_path)
    (wt / "a.py").write_text("# componente: componente:verbo-dev\nx = 1\n", encoding="utf-8")
    (wt / "nota.txt").write_text("sem cabeçalho\n", encoding="utf-8")
    rc, _, err = amb.rodar(
        ["commitar", "bancada", "platafirma-demo", "4557", "a.py", "nota.txt"], stdin_texto="feat: a"
    )
    assert rc == 0, err
    assert mud.componentes("platafirma-demo", "4557") == frozenset({"componente:verbo-dev"})

    (wt / "nota.txt").write_text("depois do primeiro, sem cabeçalho passa\n", encoding="utf-8")
    rc, _, err = amb.rodar(["commitar", "bancada", "platafirma-demo", "4557", "nota.txt"], stdin_texto="docs: nota")
    assert rc == 0, err
    assert mud.componentes("platafirma-demo", "4557") == frozenset({"componente:verbo-dev"})


class _EscritorGravado:
    def __init__(self) -> None:
        self.payloads: list[dict] = []

    def enviar_escrita(self, pedido: object, argv: list[str], payload: bytes) -> None:
        del pedido, argv
        self.payloads.append(yaml.safe_load(payload.decode("utf-8")))


def test_adaptador_grava_os_campos_da_classe_e_preserva_altera(monkeypatch) -> None:
    escritor = _EscritorGravado()
    adapt = adaptadores.AdaptadorMudancas.__new__(adaptadores.AdaptadorMudancas)
    adapt._escritor = escritor
    adapt._env = {"PF_CADEIRA": "engenharia"}
    adapt._socket_escritor = None
    estado = {"altera": frozenset({"componente:verbo-dev"})}
    monkeypatch.setattr(
        adapt, "_ler_ficha_completa", lambda repo, card: ("escrita", "v1", estado["altera"]), raising=False
    )
    monkeypatch.setattr(adaptadores, "parsear_pedido", lambda *a, **k: object())
    monkeypatch.setattr(adaptadores, "carregar_politica", lambda: None)
    monkeypatch.setattr(adaptadores, "ler_token_descritor", lambda: "")

    adapt.transitar("platafirma-demo", "4557", "escrita", "julgada")
    ficha = escritor.payloads[-1]["fichas"][0]
    assert ficha["dados"] == {"estado": "julgada", "nome-do-repositorio": "platafirma-demo", "numero-do-card": "4557"}
    assert ficha["ligacoes"] == {"altera": ["componente:verbo-dev"]}


class _LeitorEmbrulhado:
    def ler(self, ctx: object, chaves: list[str], classe: str) -> dict:
        del ctx, chaves, classe
        conteudo = {
            "chave": "mudanca:platafirma-demo:4557",
            "dados": {"estado": ["escrita"]},
            "ligacoes": {"chegada": {}, "saida": {"altera": ["componente:verbo-dev"]}},
        }
        return {"ok": True, "resultado": {"versao": "01a22940-1d63-7a0e-b0c5-6b7a690f57e6", "conteudo": json.dumps(conteudo)}}


def test_adaptador_le_a_resposta_embrulhada_do_leitor() -> None:
    adapt = adaptadores.AdaptadorMudancas.__new__(adaptadores.AdaptadorMudancas)
    adapt._leitor = _LeitorEmbrulhado()
    adapt._env = {"PF_CADEIRA": "engenharia"}
    estado, versao, altera = adapt._ler_ficha_completa("platafirma-demo", "4557")
    assert (estado, versao) == ("escrita", "01a22940-1d63-7a0e-b0c5-6b7a690f57e6")
    assert altera == frozenset({"componente:verbo-dev"})
