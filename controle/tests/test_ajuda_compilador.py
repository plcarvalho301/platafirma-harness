# componente: componente:verbo-release
"""Testes do compilador da ajuda (`lib/ajuda/gerar.py`), extração de classes e ajuda de `bin/release`."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

RAIZ = Path(__file__).resolve().parents[2]
LIB = RAIZ / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

from ajuda.classes import renderizar_ajuda_classe, texto_dos_campos
from ajuda.degraus import TETO_ATO_BYTES, TETO_VERBO_BYTES, gravar_texto_atomico
from ajuda.gerar import (
    SAIDA_COMPILACAO,
    SAIDA_DEPENDENCIA,
    SAIDA_OK,
    DadosFicharioAjuda,
    ErroOlariaIndisponivel,
    FalhaCompilacaoAjuda,
    compilar_ajuda,
    main,
)


def _fichario_falso() -> DadosFicharioAjuda:
    return DadosFicharioAjuda(
        fornada="01a22327-aeb7-77d4-9ab9-438f1db732be",
        verbos={
            "release": {
                "chave": "verbo:release",
                "ligacoes": {
                    "aceita": ["ato:ler", "ato:escrever", "ato:verificar", "ato:despachar"],
                    "alcanca": ["release", "repositorio", "componente"],
                },
            },
            "sem-alcance": {
                "chave": "verbo:sem-alcance",
                "ligacoes": {"aceita": ["ato:ler"], "alcanca": []},
            },
        },
        atos={"ler": {"chave": "ato:ler"}},
        gatilhos={},
    )


def _montar_arvore_base(tmp_path: Path) -> Path:
    arvore = tmp_path / "arvore"
    for rel in (
        "registro/esquemas/verbo.schema.json",
        "registro/atos.yaml",
        "registro/verbos/release.yaml",
    ):
        origem = RAIZ / rel
        gravar_texto_atomico(arvore / rel, origem.read_text(encoding="utf-8"))

    shutil.copytree(RAIZ / "bin", arvore / "bin", symlinks=True)
    porta = {
        "verbos": {
            "release": {"descricao": "opera a release, o que está no ar · atos: estado, promover"},
            "sem-ficha": {"descricao": "verbo ainda sem ficha na Olaria · atos: ler"},
            "sem-alcance": {"descricao": "verbo ainda sem alcanca · atos: ler"},
        }
    }
    gravar_texto_atomico(arvore / "registro" / "porta.yaml", yaml.safe_dump(porta, allow_unicode=True))
    return arvore


def test_compila_release_e_mapa_listando_verbo_sem_ficha_sem_falhar(tmp_path: Path) -> None:
    arvore = _montar_arvore_base(tmp_path)
    saida_dir = tmp_path / "saida_ajuda"
    res = compilar_ajuda(
        arvore=arvore,
        sha="abc1234567890",
        saida_dir=saida_dir,
        consultar_fichario=_fichario_falso,
    )
    assert res.verbos_compilados == ("release",)
    assert "sem-ficha" in res.sem_ficha
    assert "sem-alcance" in res.sem_alcanca

    artefato = yaml.safe_load((saida_dir / "release.yaml").read_text(encoding="utf-8"))
    assert artefato["procedencia"]["fornada"] == "01a22327-aeb7-77d4-9ab9-438f1db732be"
    assert len(artefato["ajuda_verbo"].encode("utf-8")) <= TETO_VERBO_BYTES
    for texto_ato in artefato["ajuda_atos"].values():
        assert len(texto_ato.encode("utf-8")) <= TETO_ATO_BYTES

    mapa = yaml.safe_load((saida_dir / "mapa.yaml").read_text(encoding="utf-8"))
    assert mapa["verbos"]["release"]["alcanca"] == ["componente", "release", "repositorio"]


def test_teto_estourado_ou_ato_fantasma_sai_4_e_nao_grava_nada(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    arvore = _montar_arvore_base(tmp_path)
    saida_dir = tmp_path / "saida_vazia"

    verbo_ruim = yaml.safe_load((arvore / "registro" / "verbos" / "release.yaml").read_text(encoding="utf-8"))
    verbo_ruim["operacoes"].append(
        {
            "nome": "ato-fantasma-inexistente",
            "resumo": "não existe no binário",
            "uso": ["release ato-fantasma-inexistente"],
            "exemplo": "release ato-fantasma-inexistente",
        }
    )
    gravar_texto_atomico(
        arvore / "registro" / "verbos" / "release.yaml",
        yaml.safe_dump(verbo_ruim, allow_unicode=True, sort_keys=False),
    )

    monkeypatch.setattr("ajuda.gerar.consultar_fichario_olaria", _fichario_falso)
    rc = main(["--arvore", str(arvore), "--sha", "deadbeef", "--saida", str(saida_dir)])
    assert rc == SAIDA_COMPILACAO
    assert not saida_dir.exists()

    verbo_gigante = yaml.safe_load((RAIZ / "registro" / "verbos" / "release.yaml").read_text(encoding="utf-8"))
    verbo_gigante["operacoes"][0]["resumo"] = "x" * 2200
    gravar_texto_atomico(
        arvore / "registro" / "verbos" / "release.yaml",
        yaml.safe_dump(verbo_gigante, allow_unicode=True, sort_keys=False),
    )
    with pytest.raises(FalhaCompilacaoAjuda) as exc_info:
        compilar_ajuda(arvore=arvore, sha="deadbeef", saida_dir=saida_dir, consultar_fichario=_fichario_falso)
    msg = exc_info.value.erros[0].formatar()
    assert "release" in msg and "ato:estado" in msg and "teto-ato-2048" in msg
    assert not saida_dir.exists()


def test_olaria_fora_do_ar_sai_3_sem_gravar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    arvore = _montar_arvore_base(tmp_path)
    saida_dir = tmp_path / "saida_olaria_fora"

    def _falhar() -> DadosFicharioAjuda:
        raise ErroOlariaIndisponivel("conexão recusada")

    monkeypatch.setattr("ajuda.gerar.consultar_fichario_olaria", _falhar)
    rc = main(["--arvore", str(arvore), "--sha", "deadbeef", "--saida", str(saida_dir)])
    assert rc == SAIDA_DEPENDENCIA
    assert not saida_dir.exists()


def test_ensaio_valida_e_sai_0_sem_gravar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    arvore = _montar_arvore_base(tmp_path)
    saida_dir = tmp_path / "saida_ensaio"
    monkeypatch.setattr("ajuda.gerar.consultar_fichario_olaria", _fichario_falso)
    rc = main(["--arvore", str(arvore), "--sha", "deadbeef", "--saida", str(saida_dir), "--ensaio"])
    assert rc == SAIDA_OK
    assert not saida_dir.exists()


def test_bin_release_serve_degraus_e_recusa_estruturada() -> None:
    bin_rel = RAIZ / "bin" / "release"
    env = {**os.environ, "PF_HARNESS_DIR": str(RAIZ), "PF_AJUDA_PYTHON": sys.executable}

    r_verbo = subprocess.run([str(bin_rel), "--help"], capture_output=True, text=True, env=env, timeout=10, check=False)
    assert r_verbo.returncode == 0
    assert len(r_verbo.stdout.encode("utf-8")) < TETO_VERBO_BYTES
    assert "release — opera a release" in r_verbo.stdout

    r_ato = subprocess.run([str(bin_rel), "promover", "--help"], capture_output=True, text=True, env=env, timeout=10, check=False)
    assert r_ato.returncode == 0
    assert len(r_ato.stdout.encode("utf-8")) < TETO_ATO_BYTES
    assert "release promover" in r_ato.stdout
    assert "release migrar" not in r_ato.stdout

    r_rec = subprocess.run([str(bin_rel), "banana"], capture_output=True, text=True, env=env, timeout=10, check=False)
    assert r_rec.returncode == 2
    ultima = json.loads(r_rec.stderr.strip().splitlines()[-1])
    assert ultima["erro"]["codigo"] == "ato-desconhecido"
    assert ultima["erro"]["proximo"] != "release --help"


def test_classes_extraidas_renderizam_apenas_classe_pedida() -> None:
    corpo = {
        "envelope": ["classes", "fichas"],
        "classes": {
            "verbo": [{"campo": "forma-de-entrega", "tipo": "texto", "obrigatorio": True, "minimo": 1, "maximo": 1, "exemplo": "servico-na-porta"}],
            "ato": [{"campo": "efeito", "tipo": "texto", "obrigatorio": False, "minimo": 0, "maximo": 1, "exemplo": "leitura"}],
        },
    }
    texto, erro = renderizar_ajuda_classe("casa", "verbo", corpo_ajuda=corpo)
    assert erro == "" and texto is not None
    assert "campos da ficha de verbo" in texto
    assert "campos da ficha de ato" not in texto
    assert texto_dos_campos(corpo, ("verbo",), prog="casa").endswith("\n")
