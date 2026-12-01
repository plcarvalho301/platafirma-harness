# componente: componente:verbo-metrica
"""Contrato de `metrica abertura` (card #3145, DT #1347).

Mede o pacote real servido por `lib/abertura` sobre `instancias/` da casa nova
(`PF_CASA_RAIZ`), sem depender de `MANIFEST.json` legado nem converter erro de
leitura em `0 TOTAL (0 cadeiras)` com exit 0.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "bin" / "metrica"


def _escreve(base: Path, rel: str, texto: str) -> Path:
    caminho = base / rel
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(texto, encoding="utf-8", newline="\n")
    return caminho


def _monta_raiz(tmp_path: Path) -> Path:
    """Raiz hermetica da casa nova (`instancias/`) com 2 cadeiras fixture + cultura."""
    raiz = tmp_path / "casa-nova"
    _escreve(
        raiz,
        "instancias/persona/teste.md",
        "# Testildo Testonildo\n\nEntidade: persona\n\n"
        "Sou Testildo Testonildo, persona fixture do contrato de `metrica abertura`.\n\n"
        "## Nomes\n\n- cadeira **teste**: nenhum\n",
    )
    _escreve(
        raiz,
        "instancias/persona/outra.md",
        "# Outrilda Outronildo\n\nEntidade: persona\n\n"
        "Sou Outrilda Outronildo, segunda cadeira fixture para exercitar `--tudo`.\n\n"
        "## Nomes\n\n- cadeira **outra**: nenhum\n",
    )
    _escreve(
        raiz,
        "instancias/cultura/da-casa.md",
        "# Cultura da casa\n\nEntidade: cultura\n\n"
        "## Premissas\n\nCultura fixture curta para medir abertura na casa nova.\n",
    )
    return raiz


@pytest.fixture()
def raiz(tmp_path: Path) -> Path:
    return _monta_raiz(tmp_path)


def _run(args: list[str], raiz: Path | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    if raiz is not None:
        env["PF_CASA_RAIZ"] = str(raiz)
    env.pop("PF_FITA", None)
    cmd = [sys.executable, str(SCRIPT), *args]
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60, check=False)


# --- uso e ajuda --------------------------------------------------------------


def test_metrica_sem_arg_imprime_ajuda_exit_0_e_ato_invalido_exit_2():
    proc = _run([])
    assert proc.returncode == 0
    assert "uso:" in proc.stdout.lower()

    invalido = _run(["ato-inexistente-4485"])
    assert invalido.returncode == 2
    assert "ato-desconhecido" in invalido.stderr


def test_metrica_abertura_ajuda_imprime_uso_exit_0():
    proc = _run(["abertura", "--ajuda"])
    assert proc.returncode == 0
    assert "metrica abertura" in proc.stdout
    assert "--tudo" in proc.stdout
    assert "--json" in proc.stdout


# --- abertura <cadeira> --json --------------------------------------------------


def test_abertura_cadeira_json_sobre_fixture(raiz):
    proc = _run(["abertura", "teste", "--json"], raiz)
    assert proc.returncode == 0, proc.stderr
    dados = json.loads(proc.stdout)
    assert dados["metodo_tokens"]
    total = dados["total"]
    assert total["cadeira"] == "teste"
    assert total["pecas"] > 0
    assert total["tokens"] > 0
    pecas_persona = [p for p in dados["pecas"] if p["peca"] == "persona"]
    assert pecas_persona, dados["pecas"]
    assert pecas_persona[0]["frescor"] == "fresco"
    assert pecas_persona[0]["tokens"] > 0


def test_abertura_cadeira_texto_sem_json_tem_cabecalho_e_total(raiz):
    """Default (sem `--json`) e TEXTO — o inverso do resto de `metrica`."""
    proc = _run(["abertura", "teste"], raiz)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith("# teste —")
    with pytest.raises(json.JSONDecodeError):
        json.loads(proc.stdout)


# --- cadeira inexistente e casa ausente ---------------------------------------


def test_abertura_cadeira_inexistente_exit_1(raiz):
    proc = _run(["abertura", "cadeira-que-nao-existe", "--json"], raiz)
    assert proc.returncode == 1
    dados = json.loads(proc.stdout)
    assert "desconhecida" in dados["erro"]
    assert set(dados["cadeiras_validas"]) == {"teste", "outra"}


def test_abertura_morada_nao_publicada_e_dependencia_ausente_exit_3(tmp_path):
    """Sem `instancias/persona`, o erro e dependencia ausente (exit 3), nunca 0 TOTAL com exit 0."""
    raiz = tmp_path / "casa-vazia"
    raiz.mkdir(parents=True)
    proc = _run(["abertura", "teste", "--json"], raiz)
    assert proc.returncode == 3
    dados = json.loads(proc.stdout)
    assert "nao publicad" in dados["erro"]
    assert "desconhecida" not in dados["erro"]


def test_dt1614_metrica_eventos_exclui_termo_nao_casou_dos_giros(tmp_path):
    """DT 1614: `termo_nao_casou` não entra como giro e sai sob `--tipo termo_nao_casou` sem expor o termo."""
    log_dir = tmp_path / "ops-log"
    log_dir.mkdir()
    linhas = [
        {
            "ts": "2026-11-30T21:19:15.013-03:00",
            "evento_id": "019a0000-0000-7000-8000-000000000001",
            "schema_v": 1,
            "evento": "termo_nao_casou",
            "tool": "busca",
            "ato": "consultar",
            "cadeira": "engenharia",
            "sessao_id": "b629c70c-1111-4000-8000-000000000001",
            "ordem_id": "o1",
            "termo": "motorzinho",
            "candidatos_n": 0,
            "origem": "cadeira",
        },
        {
            "ts": "2026-11-30T21:19:15.050-03:00",
            "evento_id": "019a0000-0000-7000-8000-000000000002",
            "schema_v": 1,
            "tool": "busca",
            "ato": "consultar",
            "cadeira": "engenharia",
            "sessao_id": "b629c70c-1111-4000-8000-000000000001",
            "ordem_id": "o1",
            "exit_code": 0,
            "dur_ms": 42,
            "classe": "ok",
            "origem": "cadeira",
        },
    ]
    (log_dir / "ops-2026-11-30.jsonl").write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in linhas) + "\n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["OPS_LOG_DIR"] = str(log_dir)

    proc_giros = subprocess.run(
        [sys.executable, str(SCRIPT), "eventos", "2026-11-30", "--sessao", "b629c70c"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc_giros.returncode == 0, proc_giros.stderr
    dados_giros = json.loads(proc_giros.stdout)
    assert dados_giros["casaram"] == 1
    assert len(dados_giros["eventos"]) == 1
    assert dados_giros["eventos"][0]["tipo"] == "giro"
    assert dados_giros["eventos"][0]["exit_code"] == 0
    assert dados_giros["eventos"][0]["dur_ms"] == 42

    proc_tnc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "eventos",
            "2026-11-30",
            "--sessao",
            "b629c70c",
            "--tipo",
            "termo_nao_casou",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc_tnc.returncode == 0, proc_tnc.stderr
    dados_tnc = json.loads(proc_tnc.stdout)
    assert dados_tnc["casaram"] == 1
    assert dados_tnc["eventos"][0]["tipo"] == "termo_nao_casou"
    assert dados_tnc["eventos"][0]["candidatos_n"] == 0
    assert "motorzinho" not in proc_tnc.stdout
