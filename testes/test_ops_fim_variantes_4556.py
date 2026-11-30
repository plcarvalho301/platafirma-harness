# componente: componente:verbo-ops
"""Provas do card #4556: fim das variantes release/infra e do verbo teste, busca em ops e espera-do-dono do leitor-escritor."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

HARNESS_ROOT = Path(__file__).resolve().parents[1]
if str(HARNESS_ROOT / "lib") not in sys.path:
    sys.path.insert(0, str(HARNESS_ROOT / "lib"))
if str(HARNESS_ROOT / "testes") not in sys.path:
    sys.path.insert(0, str(HARNESS_ROOT / "testes"))

from _ops_variante_apoio import env_variante as _env_variante
from _ops_variante_apoio import extrair_recusa as _extrair_recusa


def _rodar_bin(binario: Path, *args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(binario), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )
from cliente_io.recusa import Recusa
from verificador import _ambiente_padrao
from verificador.borda import converter_chamada

BIN_OPS = HARNESS_ROOT / "bin" / "ops"
BIN_RELEASE = HARNESS_ROOT / "bin" / "release"
BIN_INFRA = HARNESS_ROOT / "bin" / "infra"
BIN_TESTE = HARNESS_ROOT / "bin" / "teste"

GIT_IDENT = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
}


def _escrever_exec(caminho: Path, corpo: str) -> Path:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(corpo, encoding="utf-8", newline="\n")
    caminho.chmod(caminho.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return caminho


def _escrever_json_atomico(caminho: Path, dado: dict) -> None:
    tmp = caminho.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(dado), encoding="utf-8")
    tmp.replace(caminho)


def _path_delator(tmp_path: Path) -> Path:
    pasta = tmp_path / "delatores"
    pasta.mkdir(exist_ok=True)
    for nome in ("docker", "systemctl", "pytest", "uv", "curl"):
        _escrever_exec(
            pasta / nome,
            f"#!/usr/bin/env bash\necho 'DELATOR:{nome} chamado' >&2\nexit 99\n",
        )
    return pasta


def _env_com_delator(tmp_path: Path) -> dict[str, str]:
    env = _env_variante(com_porta=False)
    env["PATH"] = f"{_path_delator(tmp_path)}:{env.get('PATH', '/usr/bin:/bin')}"
    return env


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
        env={**os.environ, **GIT_IDENT},
    )
    return res.stdout.strip()


def _montar_fixture_leitor_escritor(tmp_path: Path, nome: str) -> tuple[Path, Path, str, dict[str, str]]:
    """Cria espelho git, projeções vazias e ambiente hermético para promover platafirma-leitor-escritor."""
    base = tmp_path / nome
    prod = base / "opt"
    inst = base / "srv"
    proj = base / "projecoes" / "current"
    daemons = base / "daemons"
    stubs = base / "stubs"
    origens = base / "origens"
    trabalho = base / "trabalho"
    espelho = prod / "_espelhos" / "platafirma-leitor-escritor.git"
    for p in (prod, inst, proj, daemons, stubs, origens, trabalho, espelho.parent):
        p.mkdir(parents=True, exist_ok=True)

    proc = {
        "versao_formato": 1,
        "ficha": ["classe:stack"],
        "fornada": "fornada-4556",
        "revisao": "abc1234",
        "digest": "0" * 64,
    }
    _escrever_json_atomico(proj / "terceiros.json", {"procedencia": proc, "terceiros": []})
    _escrever_json_atomico(proj / "stacks.json", {"procedencia": proc, "stacks": []})
    _escrever_json_atomico(proj / "bancos.json", {"procedencia": proc, "bancos": {}})

    _git(trabalho, "init", "-b", "main")
    (trabalho / "deploy").mkdir(parents=True, exist_ok=True)
    (trabalho / "deploy" / "setup-arvore-daemons.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
    (trabalho / "README.md").write_text("rev1\n", encoding="utf-8")
    _git(trabalho, "add", ".")
    _git(trabalho, "commit", "-m", "rev1")
    sha = _git(trabalho, "rev-parse", "HEAD")

    forge = base / "forge" / "platafirma-leitor-escritor.git"
    forge.parent.mkdir(parents=True, exist_ok=True)
    _git(base, "clone", "--bare", str(trabalho), str(forge))
    _git(base, "clone", "--bare", str(forge), str(espelho))
    _git(espelho, "update-ref", "refs/remotes/origin/main", sha)

    familias_json = base / "familias.json"
    venvs_json = base / "venvs.json"
    _escrever_json_atomico(familias_json, {"platafirma-leitor-escritor": str(forge)})
    _escrever_json_atomico(venvs_json, {})

    _escrever_exec(stubs / "systemctl", "#!/usr/bin/env bash\nexit 0\n")
    _escrever_exec(stubs / "docker", "#!/usr/bin/env bash\nexit 0\n")
    _escrever_exec(stubs / "tarefas", "#!/usr/bin/env bash\nexit 0\n")

    env = _env_variante(com_porta=False)
    env.update({
        "HOME": str(base / "home"),
        "PF_RELEASE_RAIZ": str(prod),
        "PLATAFIRMA_RELEASE": str(prod / "current"),
        "PLATAFIRMA_INSTANCIA": str(inst),
        "PLATAFIRMA_FAMILIAS": str(familias_json),
        "PLATAFIRMA_VENVS": str(venvs_json),
        "PF_PROJECOES_DIR": str(base / "projecoes"),
        "PF_PROJECOES_DESLIGADO": "1",
        "PF_DAEMONS_RAIZ": str(daemons),
        "PF_DAEMONS_ORIGENS": str(origens),
        "PF_RELEASE_PORTA": "0",
        "PF_PORTA_DEV": "0",
        "PF_SUJEITO": "ti:esteira",
        "PF_OPS_PYTHON": sys.executable,
        "PATH": f"{stubs}:{env.get('PATH', '/usr/bin:/bin')}",
    })
    (base / "home").mkdir(exist_ok=True)
    return prod, daemons, sha, env


@pytest.mark.parametrize(
    ("args", "codigo", "proximo_esperado"),
    [
        (("estado",), "variante-desativada", "ops listar arvore-da-release release"),
        (("estado", "platafirma-harness"), "variante-desativada", "ops ler arvore-da-release release:harness"),
        (("listar", "platafirma-casa", "docs"), "variante-desativada", "ops listar arvore-da-release platafirma-casa docs"),
        (("ler", "platafirma-casa", "README.md"), "variante-desativada", "ops ler arvore-da-release platafirma-casa README.md"),
        (("ler", "execucao", "exec-1"), "variante-desativada", "ops ler execucao exec-1"),
        (("procurar", "platafirma-casa", "termo"), "variante-desativada", "ops ler arvore-da-release platafirma-casa --termo termo"),
        (("telas", "--json"), "variante-desativada", "ops listar instancia telas --json"),
        (("expurgar",), "variante-em-escrita", "ops limpar arvore-da-release"),
        (("migrar", "bancos"), "variante-em-escrita", "ops listar instancia bancos"),
        (("despachar",), "variante-em-escrita", "ops despachar pipeline"),
    ],
)
def test_release_atos_cobertos_saem_2_com_proximo_canonico(
    tmp_path: Path,
    args: tuple[str, ...],
    codigo: str,
    proximo_esperado: str,
) -> None:
    """4420.r31 e Aceite 3: release recusa atos cobertos com saída 2 e proximo canônico em ops."""
    res = _rodar_bin(BIN_RELEASE, *args, env=_env_com_delator(tmp_path))
    assert res.returncode == 2, (res.stdout, res.stderr)
    assert "DELATOR:" not in res.stderr
    erro = _extrair_recusa(res.stderr)
    assert erro["codigo"] == codigo
    assert erro["proximo"] == proximo_esperado


@pytest.mark.parametrize(
    ("args", "codigo", "proximo_prefixo", "trecho_regra"),
    [
        (("estado",), "variante-desativada", "ops listar instancia", "4420.r31"),
        (("saude",), "variante-desativada", "ops ler instancia saude", "4420.r31"),
        (("logs", "porta"), "variante-desativada", "ops ler telemetria porta", "4420.r31"),
        (("imagens",), "variante-desativada", "ops listar instancia imagens", "4420.r31"),
        (("hardware",), "variante-desativada", "ops ler telemetria hardware", "4420.r31"),
        (("limites",), "variante-desativada", "ops ler telemetria limites", "4420.r31"),
        (("gpu",), "variante-desativada", "ops ler telemetria gpu", "4420.r31"),
        (("ps", "core"), "variante-desativada", "ops ler instancia ps core", "4420.r31"),
        (("config", "core"), "variante-desativada", "ops ler instancia config core", "4420.r31"),
        (("medir", "rede"), "variante-desativada", "ops ler telemetria medir rede", "4420.r31"),
        (("pecas",), "variante-desativada", "ops listar instancia pecas", "4420.r31"),
        (("cache", "disco"), "variante-desativada", "ops limpar instancia cache", "4420.r31"),
        (("cache", "vram"), "variante-desativada", "ops reiniciar instancia", "4420.r31"),
        (("pull", "core"), "ato-sem-sucessor", "ops promover arvore-da-release release:core:<sha>", "não tem sucessor no ops"),
        (("build", "core"), "ato-sem-sucessor", "ops promover arvore-da-release release:core:<sha>", "não tem sucessor no ops"),
        (("instalar",), "ato-sem-sucessor", "ops promover arvore-da-release", "não tem sucessor no ops"),
        (("rodar",), "ato-sem-sucessor", "ops --help", "não tem sucessor no ops"),
        (("rodar", "olaria"), "ato-sem-sucessor", "casa --help", "não tem sucessor no ops"),
        (("rodar", "ontologia", "criar"), "ato-sem-sucessor", "casa --help", "não tem sucessor no ops"),
    ],
)
def test_infra_atos_cobertos_e_sem_sucessor_saem_2(
    tmp_path: Path,
    args: tuple[str, ...],
    codigo: str,
    proximo_prefixo: str,
    trecho_regra: str,
) -> None:
    """4420.r31 e Aceite 4: infra recusa atos cobertos e sem sucessor com saída 2 sem executar."""
    res = _rodar_bin(BIN_INFRA, *args, env=_env_com_delator(tmp_path))
    assert res.returncode == 2, (res.stdout, res.stderr)
    assert "DELATOR:" not in res.stderr
    erro = _extrair_recusa(res.stderr)
    assert erro["codigo"] == codigo
    assert erro["proximo"].startswith(proximo_prefixo), erro
    assert trecho_regra in erro["regra"], erro


@pytest.mark.parametrize(
    ("args", "proximo_esperado"),
    [
        (("rodar", "platafirma-harness"), "ops verificar repositorio:platafirma-harness <sha>"),
        (("rodar", "platafirma-harness@4556"), "ops verificar repositorio:platafirma-harness <sha>"),
        (("detectar", "platafirma-harness"), "busca ler teste:<slug>"),
        (("inventario", "platafirma-harness"), "busca consultar --classe teste"),
        (("bench", "rag", "medir.py"), "dev ler --help"),
    ],
)
def test_teste_encerrado_sai_2_sem_rodar_suite(
    tmp_path: Path,
    args: tuple[str, ...],
    proximo_esperado: str,
) -> None:
    """4420.r31 e Aceite 5: teste sai 2 sem executar suíte e devolve o destino canônico em proximo."""
    res = _rodar_bin(BIN_TESTE, *args, env=_env_com_delator(tmp_path))
    assert res.returncode == 2, (res.stdout, res.stderr)
    assert "DELATOR:" not in res.stderr
    erro = _extrair_recusa(res.stderr)
    assert erro["codigo"] == "verbo-encerrado"
    assert erro["proximo"] == proximo_esperado


def test_ops_ler_arvore_termo_busca_e_bloqueia_escape(tmp_path: Path) -> None:
    """ops ler arvore-da-release --termo encontra trechos na árvore e recusa escape de caminho."""
    prod = tmp_path / "opt"
    alvo = prod / "platafirma-casa" / "abc1234"
    (alvo / "docs").mkdir(parents=True)
    (alvo / "docs" / "nota.md").write_text("linha um\nchave_magica_4556 aqui\n", encoding="utf-8")
    (prod / "platafirma-casa" / "current").symlink_to(alvo)

    env = _env_variante(com_porta=False)
    env["PF_RELEASE_RAIZ"] = str(prod)
    env["PLATAFIRMA_RELEASE"] = str(prod / "current")
    env["PF_OPS_PYTHON"] = sys.executable

    ok = _rodar_bin(
        BIN_OPS, "ler", "arvore-da-release", "platafirma-casa", "docs",
        "--termo", "chave_magica_4556", "--json", env=env,
    )
    assert ok.returncode == 0, (ok.stdout, ok.stderr)
    dados = json.loads(ok.stdout)
    assert dados["total"] == 1
    assert dados["ocorrencias"][0]["caminho"] == "docs/nota.md"

    esc = _rodar_bin(
        BIN_OPS, "ler", "arvore-da-release", "platafirma-casa", "../etc",
        "--termo", "root", env=env,
    )
    assert esc.returncode == 2, (esc.stdout, esc.stderr)
    assert _extrair_recusa(esc.stderr)["codigo"] == "caminho-fora-da-raiz"


def test_ops_listar_instancia_telas_e_fichario(tmp_path: Path) -> None:
    """ops listar instancia telas serve a casca e ops listar fichario delega a busca consultar --classe."""
    borda_src = (HARNESS_ROOT / "borda" / "borda.py").read_text(encoding="utf-8")
    assert 'LEITURAS_DA_CASCA = {ROTA_DAS_TELAS: "listar", ROTA_DA_ESPERA: "espera-dono"}' in borda_src
    assert 'ARGS_DA_CASCA = {ROTA_DAS_TELAS: ("instancia", "telas")}' in borda_src

    arvore = tmp_path / "arvore"
    (arvore / "bin").mkdir(parents=True)
    (arvore / "lib").symlink_to(HARNESS_ROOT / "lib")
    (arvore / "registro").symlink_to(HARNESS_ROOT / "registro")
    (arvore / "bin" / "_ops").symlink_to(HARNESS_ROOT / "bin" / "_ops")
    ops_local = _escrever_exec(arvore / "bin" / "ops", BIN_OPS.read_text(encoding="utf-8"))
    _escrever_exec(
        arvore / "bin" / "busca",
        "#!/usr/bin/env bash\nprintf 'BUSCA:%s\\n' \"$*\"\n",
    )
    env = _env_variante(com_porta=False)
    env["PF_OPS_PYTHON"] = sys.executable

    r_fich = _rodar_bin(ops_local, "listar", "fichario", "verbo", env=env)
    assert r_fich.returncode == 0, (r_fich.stdout, r_fich.stderr)
    assert "BUSCA:consultar --classe verbo" in r_fich.stdout

    opt_telas = tmp_path / "opt-telas"
    proj_telas = opt_telas / "projecoes" / "current"
    proj_telas.mkdir(parents=True)
    proc_telas = {
        "versao_formato": 1,
        "ficha": ["classe:tela"],
        "fornada": "fornada-4556",
        "revisao": "abc1234",
        "digest": "0" * 64,
    }
    _escrever_json_atomico(
        proj_telas / "telas.json",
        {
            "procedencia": proc_telas,
            "telas": [{"id": "rastreador", "rotulo": "Rastreador", "href": "https://tarefas.platafirma.org/"}],
        },
    )
    _escrever_json_atomico(proj_telas / "stacks.json", {"procedencia": proc_telas, "stacks": []})
    env_telas = {**env, "PF_RELEASE_RAIZ": str(opt_telas), "PF_PROD_RAIZ": str(opt_telas), "PF_PROJECOES_DIR": str(opt_telas / "projecoes")}
    r_telas = _rodar_bin(BIN_OPS, "listar", "instancia", "telas", "--json", env=env_telas)
    assert r_telas.returncode == 0, (r_telas.stdout, r_telas.stderr)
    assert json.loads(r_telas.stdout) is not None


def test_ops_promover_leitor_escritor_espera_do_dono_4420_r30(tmp_path: Path) -> None:
    """4420.r30 e Aceite 6: promover leitor-escritor sai 4 quando PF_DAEMONS_RAIZ/current diverge e 0 quando coincide."""
    _, daemons_div, sha_div, env_div = _montar_fixture_leitor_escritor(tmp_path, "div")
    rev_antiga = "1111111111111111111111111111111111111111"
    (daemons_div / "leitor-escritor" / rev_antiga).mkdir(parents=True)
    (daemons_div / "current").mkdir(parents=True)
    (daemons_div / "current" / "leitor-escritor").symlink_to(daemons_div / "leitor-escritor" / rev_antiga)

    r_div = _rodar_bin(
        BIN_OPS, "promover", "arvore-da-release", f"release:leitor-escritor:{sha_div}",
        env=env_div,
    )
    assert r_div.returncode == 4, (r_div.stdout, r_div.stderr)
    erro = _extrair_recusa(r_div.stderr)
    assert erro["codigo"] == "espera-do-dono"
    assert sha_div in erro["regra"] and rev_antiga in erro["regra"]
    assert "sudo " in erro["proximo"] and "<clones>" not in erro["proximo"]

    _, daemons_ok, sha_ok, env_ok = _montar_fixture_leitor_escritor(tmp_path, "ok")
    (daemons_ok / "leitor-escritor" / sha_ok).mkdir(parents=True)
    (daemons_ok / "current").mkdir(parents=True)
    (daemons_ok / "current" / "leitor-escritor").symlink_to(daemons_ok / "leitor-escritor" / sha_ok)

    r_ok = _rodar_bin(
        BIN_OPS, "promover", "arvore-da-release", f"release:leitor-escritor:{sha_ok}",
        env=env_ok,
    )
    assert r_ok.returncode == 0, (r_ok.stdout, r_ok.stderr)


def test_ops_verificar_repositorio_com_sha_e_leitor_arvore() -> None:
    """DT 1540: ops verificar repositorio:<repo> <sha> aceita sha, recusa 2º posicional inválido e resolve árvore."""
    ped = converter_chamada("ops", ["repositorio:platafirma-harness", "abc1234", "--regua", "teste:verbo-ops"])
    assert ped.alvos == ("repositorio:platafirma-harness",)
    assert ped.revisao == "abc1234"
    assert ped.reguas == ("teste:verbo-ops",)

    with pytest.raises(Recusa) as exc:
        converter_chamada("ops", ["repositorio:platafirma-harness", "nao-e-sha!"])
    assert exc.value.saida == 2

    amb = _ambiente_padrao()
    assert amb.leitor_arvore is not None
    with pytest.raises(Recusa) as exc_ausente:
        amb.leitor_arvore("repositorio:platafirma-inexistente-4556", "deadbeef")
    assert exc_ausente.value.saida == 1
