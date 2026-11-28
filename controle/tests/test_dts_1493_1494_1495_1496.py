# componente: componente:leitura
"""Regressões dos DTs 1494, 1495 e 1496 (lint organizacao, morada rascunho e filtros em busca listar)."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

HARNESS = Path(__file__).resolve().parents[2]
LIB = HARNESS / "lib"
BIN = HARNESS / "bin"
for p in (str(LIB), str(BIN)):
    if p not in sys.path:
        sys.path.insert(0, p)

from _lint import organizacao as lint_org
from leitura.borda import validar_chave
from leitura.moradas import ErroMorada
from leitura.moradas.banco import AdaptadorBanco
from leitura.moradas.rascunho import AdaptadorRascunho
from leitura.resolvedor import resolver_alvo
from leitura.tipos import AlvoResolvido, FiltroCatalogo, SeletorParte


# ------------------------------------------------------------------ DT 1494


def test_dt1494_organizacao_usa_gabarito_vivo_e_detecta_entidade(tmp_path: Path) -> None:
    assert lint_org.CHAVE_LISTA == "antipadroes-de-organizacao-documental"
    doc = tmp_path / "docs" / "ficha.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("# Ficha\n\nEntidade: gabarito\n", encoding="utf-8")
    achados = lint_org.ap4(tmp_path, ["docs/ficha.md"], ["docs/ficha.md"])
    assert len(achados) == 1
    assert "Entidade:" in achados[0][2]


# ------------------------------------------------------------------ DT 1495


def test_dt1495_borda_aceita_chave_rascunho_e_sugere_para_var_tmp() -> None:
    chave = "rascunho:o20261128T204748-d8c0ce/2026-11-28-caminho-da-mudanca.png"
    base, membro, err = validar_chave(chave, verbo="busca")
    assert err is None
    assert base == chave
    assert membro is None

    caminho_solto = "/srv/platafirma/casa/var/tmp/o20261128T204748-d8c0ce/2026-11-28-caminho-da-mudanca.png"
    _, _, err_solto = validar_chave(caminho_solto, verbo="busca")
    assert err_solto is not None
    assert err_solto.saida == 2
    assert err_solto.codigo == "caminho-solto-recusado"
    assert err_solto.proximo == f"busca ler {chave}"


def test_dt1495_adaptador_rascunho_le_png_e_bloqueia_escape(tmp_path: Path) -> None:
    ordem_dir = tmp_path / "o20261128T204748-d8c0ce"
    ordem_dir.mkdir(parents=True)
    png_bytes = b"\x89PNG\r\n\x1a\nfake-png-content"
    arq = ordem_dir / "diagrama.png"
    arq.write_bytes(png_bytes)

    fora = tmp_path.parent / "segredo-fora.txt"
    fora.write_text("nao-ler", encoding="utf-8")
    link = ordem_dir / "link.txt"
    link.symlink_to(fora)

    adapt = AdaptadorRascunho(raiz_tmp=tmp_path)
    alvo_ok, _aviso = resolver_alvo("busca", "rascunho:o20261128T204748-d8c0ce/diagrama.png")
    assert alvo_ok.morada == "rascunho"

    obj = adapt.ler_objeto(alvo_ok, SeletorParte(), 5000)
    assert obj.dados == png_bytes
    assert obj.nome_arquivo == "diagrama.png"

    alvo_link = AlvoResolvido(
        "rascunho:o20261128T204748-d8c0ce/link.txt",
        "rascunho:o20261128T204748-d8c0ce/link.txt",
        "rascunho",
        "rascunho",
        "rascunho:o20261128T204748-d8c0ce/link.txt",
        False,
        None,
    )
    with pytest.raises(ErroMorada) as exc_link:
        adapt.ler_objeto(alvo_link, SeletorParte(), 5000)
    assert exc_link.value.saida == 4
    assert exc_link.value.recusa.codigo == "acesso-negado"


def test_dt1495_skill_diagrama_aponta_chave_rascunho() -> None:
    texto = (HARNESS / "skills" / "diagrama" / "SKILL.md").read_text(encoding="utf-8")
    assert "rascunho:<ordem_id>/" in texto


# ------------------------------------------------------------------ DT 1496


class _CursorGravador:
    def __init__(self, respostas: list[list[tuple[Any, ...]]]) -> None:
        self.chamadas: list[tuple[str, tuple[Any, ...]]] = []
        self._respostas = list(respostas)
        self._atual: list[tuple[Any, ...]] = []

    def __enter__(self) -> _CursorGravador:
        return self

    def __exit__(self, *_a: Any) -> None:
        return None

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.chamadas.append((sql, tuple(params)))
        if "SELECT " not in sql.upper() or "set_config" in sql.lower():
            self._atual = []
        elif self._respostas:
            self._atual = self._respostas.pop(0)
        else:
            self._atual = []

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._atual[0] if self._atual else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._atual)


class _ConexaoFake:
    def __init__(self, cur: _CursorGravador) -> None:
        self._cur = cur

    def __enter__(self) -> _ConexaoFake:
        return self

    def __exit__(self, *_a: Any) -> None:
        return None

    def cursor(self) -> _CursorGravador:
        return self._cur

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None


def test_dt1496_banco_listar_chaves_aplica_filtro_ligacao_e_prop() -> None:
    cur = _CursorGravador(
        [
            [("fornada-1", "dig-1", 174, 1)],
            [
                (2, 0, "shape:pagina-de-wiki", "Página de wiki", "shape"),
                (2, 0, "shape:verbete", "Verbete", "shape"),
            ],
        ]
    )
    adapt = AdaptadorBanco(fabrica_conexao=lambda: _ConexaoFake(cur))
    filtros = (
        FiltroCatalogo(tipo="ligacao", nome="atende-em", valor="canal:wiki"),
        FiltroCatalogo(tipo="prop", nome="modulo", valor="casa"),
    )
    pag = adapt.listar_chaves("shape", filtros, None, 100, None, 5000)

    assert pag.total == 2
    assert [it["chave"] for it in pag.itens] == ["shape:pagina-de-wiki", "shape:verbete"]
    params_filtrados = [p for sql, p in cur.chamadas if "jsonb_to_recordset" in sql]
    assert params_filtrados
    assert '"atende-em"' in params_filtrados[0][0]
    assert '"canal:wiki"' in params_filtrados[0][0]
    assert '"modulo"' in params_filtrados[0][0]


def test_dt1496_banco_listar_chaves_recusa_filtro_nao_suportado() -> None:
    cur = _CursorGravador([])
    adapt = AdaptadorBanco(fabrica_conexao=lambda: _ConexaoFake(cur))
    with pytest.raises(ErroMorada) as exc:
        adapt.listar_chaves(
            "shape",
            (FiltroCatalogo(tipo="filhas", nome="sim", valor=None),),
            None,
            100,
            None,
            5000,
        )
    assert exc.value.saida == 2
    assert exc.value.recusa.codigo == "filtro-nao-suportado"
    assert exc.value.recusa.proximo == "busca consultar --classe shape"
