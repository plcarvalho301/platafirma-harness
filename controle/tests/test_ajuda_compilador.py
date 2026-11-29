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
    gravar_texto_atomico(arvore / "registro/porta.yaml", yaml.safe_dump(porta, allow_unicode=True))
    return arvore


def test_compila_release_e_mapa_condicionando_linha_de_ficha_a_existencia(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    arvore = _montar_arvore_base(tmp_path)
    casa_vazia = tmp_path / "casa_sem_md"
    casa_vazia.mkdir()
    monkeypatch.setenv("PF_CASA_DIR", str(casa_vazia))

    saida_sem_md = tmp_path / "saida_sem_md"
    res = compilar_ajuda(
        arvore=arvore,
        sha="abc1234567890",
        saida_dir=saida_sem_md,
        consultar_fichario=_fichario_falso,
    )
    assert res.verbos_compilados == ("release",)
    assert "sem-ficha" in res.sem_ficha
    assert "sem-alcance" in res.sem_alcanca

    artefato_sem = yaml.safe_load((saida_sem_md / "release.yaml").read_text(encoding="utf-8"))
    assert artefato_sem["procedencia"]["fornada"] == "01a22327-aeb7-77d4-9ab9-438f1db732be"
    assert artefato_sem["tem_ficha"] is False
    assert "ficha:" not in artefato_sem["ajuda_verbo"]
    assert len(artefato_sem["ajuda_verbo"].encode("utf-8")) <= TETO_VERBO_BYTES
    for texto_ato in artefato_sem["ajuda_atos"].values():
        assert "ficha:" not in texto_ato
        assert len(texto_ato.encode("utf-8")) <= TETO_ATO_BYTES

    gravar_texto_atomico(casa_vazia / "referencias" / "instancias" / "verbo" / "release.md", "# Release\n")
    saida_com_md = tmp_path / "saida_com_md"
    compilar_ajuda(
        arvore=arvore,
        sha="abc1234567890",
        saida_dir=saida_com_md,
        consultar_fichario=_fichario_falso,
    )
    artefato_com = yaml.safe_load((saida_com_md / "release.yaml").read_text(encoding="utf-8"))
    assert artefato_com["tem_ficha"] is True
    assert "ficha: busca ler verbo:release" in artefato_com["ajuda_verbo"]

    mapa = yaml.safe_load((saida_com_md / "mapa.yaml").read_text(encoding="utf-8"))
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


def test_bin_release_serve_degraus_e_recusas_sem_duplicidade() -> None:
    bin_rel = RAIZ / "bin" / "release"
    env = {**os.environ, "PF_HARNESS_DIR": str(RAIZ), "PF_AJUDA_PYTHON": sys.executable}

    r_verbo = subprocess.run([str(bin_rel), "--help"], capture_output=True, text=True, env=env, timeout=10, check=False)
    assert r_verbo.returncode == 0
    assert len(r_verbo.stdout.encode("utf-8")) < TETO_VERBO_BYTES
    assert "release — variante de transição do verbo ops" in r_verbo.stdout

    r_ato = subprocess.run([str(bin_rel), "promover", "--help"], capture_output=True, text=True, env=env, timeout=10, check=False)
    assert r_ato.returncode == 0
    assert len(r_ato.stdout.encode("utf-8")) < TETO_ATO_BYTES
    assert "release promover" in r_ato.stdout
    assert "release migrar" not in r_ato.stdout

    r_rec = subprocess.run([str(bin_rel), "banana"], capture_output=True, text=True, env=env, timeout=10, check=False)
    assert r_rec.returncode == 2
    linhas_rec = [ln for ln in r_rec.stderr.splitlines() if ln.strip()]
    assert len(linhas_rec) == 1
    assert "atos: estado · listar" not in r_rec.stderr
    ultima = json.loads(linhas_rec[-1])
    assert ultima["erro"]["codigo"] == "ato-desconhecido"
    assert ultima["erro"]["proximo"] == ""
    assert "expurgar" in ultima["erro"]["cura"] and "despachar" in ultima["erro"]["cura"]

    bin_ops = RAIZ / "bin" / "ops"
    r_exp = subprocess.run([str(bin_ops), "expurgar", "--banana"], capture_output=True, text=True, env=env, timeout=10, check=False)
    assert r_exp.returncode == 2
    linhas_exp = [ln for ln in r_exp.stderr.splitlines() if ln.strip()]
    assert len(linhas_exp) == 1
    erro_exp = json.loads(linhas_exp[-1])["erro"]
    assert erro_exp["codigo"] == "flag-desconhecida"
    assert erro_exp["proximo"] == "ops expurgar --help"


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


def test_consultar_fichario_le_pelo_leitor_unico_sem_http(monkeypatch: pytest.MonkeyPatch) -> None:
    """Política 0012: a ajuda lê verbo, ato, gatilho e shape pelo leitor único, sem segredo nem HTTP."""
    from ajuda.gerar import consultar_fichario_olaria
    from projecoes import compilador

    leitor_falso = object()
    ctx_falso = object()
    chamadas: list[str] = []

    def _ler_falso(leitor: object, ctx: object, classe: str) -> tuple[str, list[dict[str, str]]]:
        assert leitor is leitor_falso
        assert ctx is ctx_falso
        chamadas.append(classe)
        return "fornada-123", [{"chave": f"{classe}:x-{classe}"}]

    monkeypatch.setattr(compilador, "_abrir_cliente_leitor", lambda *a, **k: leitor_falso)
    monkeypatch.setattr(compilador, "_contexto_compilador", lambda *a, **k: ctx_falso)
    monkeypatch.setattr(compilador, "_ler_classe_pelo_leitor", _ler_falso)
    dados = consultar_fichario_olaria()
    assert dados.fornada == "fornada-123"
    assert chamadas == ["verbo", "ato", "gatilho", "shape"]
    assert set(dados.verbos) == {"x-verbo"}
    assert set(dados.gatilhos) == {"x-gatilho"}
    assert dados.esquema_classes == {"classes": {"x-shape": {"chave": "shape:x-shape"}}}


def test_consultar_fichario_leitor_fora_do_ar_vira_erro_de_dependencia(monkeypatch: pytest.MonkeyPatch) -> None:
    from ajuda.gerar import consultar_fichario_olaria
    from projecoes import compilador

    def _falha(*_a: object, **_k: object) -> object:
        raise RuntimeError("soquete ausente")

    monkeypatch.setattr(compilador, "_abrir_cliente_leitor", _falha)
    with pytest.raises(ErroOlariaIndisponivel, match="leitor único indisponível"):
        consultar_fichario_olaria()
