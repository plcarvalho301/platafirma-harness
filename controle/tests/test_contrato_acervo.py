# componente: componente:verbo-acervo
"""Contrato de `acervo` (bin/acervo) — 4268.r5, política 0011 e política 0012.

Prova gramática, recusas no envelope de seis campos para atos retirados da partição casa e `psql`,
delegação da leitura da casa ao leitor único (`busca`) e resposta honesta quando a dependência falha.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
BIN = REPO / "bin" / "acervo"
CAMPOS_RECUSA = {"codigo", "onde", "recebido", "regra", "cura", "proximo"}


def _acervo(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(BIN), *args],
        capture_output=True,
        text=True,
        env={**os.environ, **(env or {})},
        check=False,
    )


def _docker_de_fixture(tmp_path: Path, corpo: str) -> dict[str, str]:
    d = tmp_path / "bin-docker"
    d.mkdir(exist_ok=True)
    p = d / "docker"
    p.write_text("#!/bin/sh\n" + corpo, encoding="utf-8")
    p.chmod(0o755)
    return {"PATH": f"{d}{os.pathsep}{os.environ['PATH']}"}


def _parse_recusa(stderr: str) -> dict[str, str]:
    linhas = [ln for ln in stderr.strip().splitlines() if ln.strip()]
    assert linhas, f"stderr vazio: {stderr!r}"
    envelope = json.loads(linhas[-1])
    assert "erro" in envelope, envelope
    erro = envelope["erro"]
    assert set(erro.keys()) == CAMPOS_RECUSA
    return erro


# --- gramática e ajuda --------------------------------------------------------

def test_acervo_usage_e_ajuda() -> None:
    r = _acervo()
    assert r.returncode == 0
    assert "acervo" in r.stdout.lower()

    r_aj = _acervo("--ajuda")
    assert r_aj.returncode == 0
    assert "acervo" in r_aj.stdout.lower()


def test_acervo_ato_desconhecido() -> None:
    r = _acervo("ato_inexistente")
    assert r.returncode == 2
    assert "ato-desconhecido" in r.stderr
    assert "ato_inexistente" in r.stderr
    assert "ler" in r.stderr and "listar" in r.stderr and "psql" not in r.stderr


# --- recusas em envelope de seis campos (4268.r5 / verbo:acervo) --------------

@pytest.mark.parametrize(
    ("args", "proximo_esperado"),
    [
        (("psql", "--banco", "casa", "--sql", "select 1"), "analise"),
        (("escrever", "casa", "adr", "x"), "casa"),
        (("escrever", "casa", "ferramental", "dev"), "casa"),
        (("escrever", "casa", "stack", "core"), "casa"),
        (("ingerir", "casa", "origem"), "busca"),
        (("curar", "casa", "alias", "x"), "casa nomes"),
        (("registrar", "dev"), "busca listar verbo"),
        (("ferramenta", "dev"), "busca ler verbo"),
        (("ler", "casa", "ferramental", "dev"), "busca ler verbo"),
        (("listar", "casa", "ferramental"), "busca listar verbo"),
        (("listar", "casa", "ferramental", "--retrato"), "busca listar verbo"),
        (("ler", "casa", "citacao", "politica", "0012"), "busca ler politica:0012"),
        (("ler", "casa", "forma", "parecer"), "busca ler shape:<slug>"),
        (("listar", "entidade"), "busca listar shape"),
        (("ler", "casa", "entidade"), "busca listar shape"),
        (("resolver", "adr", "arq:0002"), "busca ler"),
        (("adr", "0110"), "busca ler adr"),
    ],
)
def test_atos_retirados_recusam_com_saida_2_e_seis_campos(args: tuple[str, ...], proximo_esperado: str) -> None:
    r = _acervo(*args)
    assert r.returncode == 2, (args, r.stderr)
    erro = _parse_recusa(r.stderr)
    assert erro["codigo"] == "ato-retirado"
    assert proximo_esperado in erro["proximo"], (args, erro)


# --- dependência fora do ar: nunca «0 linhas», nunca conforme -----------------

def test_dependencia_fora_do_ar_nao_responde_vazio(tmp_path: Path) -> None:
    busca_fora = tmp_path / "busca-fora"
    busca_fora.write_text(f"#!{sys.executable}\nimport sys\nsys.stderr.write('fora\\n')\nsys.exit(3)\n", encoding="utf-8")
    busca_fora.chmod(busca_fora.stat().st_mode | stat.S_IXUSR)

    env_busca = {"PF_BUSCA_BIN": str(busca_fora)}
    for args in (("ler", "casa", "politica", "0012"), ("listar", "casa", "politica")):
        r = _acervo(*args, env=env_busca)
        assert r.returncode in (3, 5), r.stdout + r.stderr
        assert "0 linha" not in r.stdout

    env_docker = _docker_de_fixture(tmp_path, 'echo "Error: No such container" >&2; exit 1\n')
    r_bib = _acervo("listar", "biblioteca", "obra", "--sobre", "qualquer", env=env_docker)
    assert r_bib.returncode in (3, 5), r_bib.stdout + r_bib.stderr
    assert "0 linha" not in r_bib.stdout


# --- cabeçalho, aviso por sessão e atos de biblioteca preservados -------------

def test_camada_d_cabecalho_q1() -> None:
    linhas = BIN.read_text(encoding="utf-8").splitlines()
    text = "\n".join(linhas[:110])
    assert "# capacidade: acervo" in text
    assert "# dono: dados" in text
    assert "# classe: B" in text
    for ato in ("ler", "listar", "escrever", "ingerir", "curar", "extrato"):
        assert f"# le: {ato}=" in text
        assert f"# escreve: {ato}=" in text
    assert "# le: psql=" not in text and "psql (" not in text
    assert "# le: resolver=" not in text and "resolver (leitura" not in text
    assert "# escreve: ler=nada" in text
    assert "# consome: motor_acervo_rest, rag_extractor_pg" in text
    assert "ler (leitura, casa)" in text and "listar (leitura, casa)" in text
    assert "# capacidade-ato: ler=leitura" in text
    assert "# capacidade-ato: listar=descoberta" in text


def test_camada_d_aviso_uma_vez_por_sessao() -> None:
    sess_id = f"test-sess-{os.getpid()}"
    env = {"PF_SESSAO_ID": sess_id}
    r1 = _acervo("bancada", "biblioteca", "lote", env=env)
    assert "acervo: `acervo bancada` e a forma vigente" in r1.stderr
    r2 = _acervo("bancada", "biblioteca", "lote", env=env)
    assert "acervo: `acervo bancada` e a forma vigente" not in r2.stderr
    shutil.rmtree(f"/tmp/platafirma-avisos-{sess_id}", ignore_errors=True)


def test_listar_conceitos_filtros_sql_valido(tmp_path: Path) -> None:
    env = _docker_de_fixture(tmp_path, 'echo "[]"\n')
    r = _acervo("listar", "biblioteca", "conceito", "res", "--desde", "r", "--origem", "diretrizes", env=env)
    assert r.returncode == 0
    assert "nenhum conceito no golden record" in r.stderr
