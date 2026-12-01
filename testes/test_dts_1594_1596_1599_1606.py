# componente: componente:verbo-ops
"""Provas de contrato dos DTs 1594, 1596, 1599 e 1606 em `platafirma-harness`."""
from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

RAIZ = Path(__file__).resolve().parents[1]
LIB = RAIZ / "lib"
for p in (LIB, RAIZ / "bin"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from _lint.servico import _normalizar_veredito_valkey
from dev.adaptadores import _veredito_casa_guarda
from suite.esteira import _SCRIPT_PYTEST_WORKER, DubleExecutorIsolado
from verificador import (
    AlvoVerificado,
    AmbienteVerificacao,
    Apontamento,
    VereditoItem,
    VistaVerificar,
)
from verificador import executar as verificador_executar
from verificador.tipos import MOTOR_SUITE_TESTES, REGUAS_SUITE_CANONICAS, SERVICO_LINT


def _escrever_stub_docker(pasta_bin: Path, estado_arq: Path) -> Path:
    stub = pasta_bin / "docker"
    stub.write_text(
        f"""#!{sys.executable}
import json, pathlib, sys

estado_arq = pathlib.Path({str(estado_arq)!r})
estado = json.loads(estado_arq.read_text(encoding="utf-8"))
args = sys.argv[1:]
estado.setdefault("chamadas", []).append(args)

def _salvar():
    estado_arq.write_text(json.dumps(estado), encoding="utf-8")

if args[:2] == ["ps", "-a"]:
    for nome in sorted(estado.get("conteineres", {{}})):
        print(nome)
    _salvar()
    raise SystemExit(0)

if args[:1] == ["inspect"]:
    alvo = args[-1]
    item = estado.get("conteineres", {{}}).get(alvo)
    _salvar()
    if item is None:
        raise SystemExit(1)
    print(json.dumps([item]))
    raise SystemExit(0)

if args[:1] == ["rm"]:
    alvo = args[-1]
    estado.get("conteineres", {{}}).pop(alvo, None)
    _salvar()
    print(alvo)
    raise SystemExit(0)

if args[:2] == ["network", "ls"]:
    for nome in sorted(estado.get("redes", {{}})):
        print(nome)
    _salvar()
    raise SystemExit(0)

if args[:2] == ["network", "inspect"]:
    alvo = args[-1]
    item = estado.get("redes", {{}}).get(alvo)
    _salvar()
    if item is None:
        raise SystemExit(1)
    print(json.dumps([item]))
    raise SystemExit(0)

if args[:2] == ["network", "rm"]:
    alvo = args[-1]
    estado.get("redes", {{}}).pop(alvo, None)
    _salvar()
    print(alvo)
    raise SystemExit(0)

if args[:2] == ["volume", "ls"]:
    for nome in sorted(estado.get("volumes", {{}})):
        print(nome)
    _salvar()
    raise SystemExit(0)

if args[:2] == ["volume", "inspect"]:
    alvo = args[-1]
    item = estado.get("volumes", {{}}).get(alvo)
    _salvar()
    if item is None:
        raise SystemExit(1)
    print(json.dumps([item]))
    raise SystemExit(0)

if args[:2] == ["volume", "rm"]:
    alvo = args[-1]
    estado.get("volumes", {{}}).pop(alvo, None)
    _salvar()
    print(alvo)
    raise SystemExit(0)

_salvar()
raise SystemExit(1)
""",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    return stub


def _rodar_remover_stub(
    tmp_path: Path,
    estado_inicial: dict[str, Any],
    args_remover: list[str],
    *,
    topo_json: dict[str, Any] | None,
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any], Path]:
    pasta_bin = tmp_path / "stub-bin"
    pasta_bin.mkdir(exist_ok=True)
    estado_arq = tmp_path / "docker-estado.json"
    estado_arq.write_text(json.dumps(estado_inicial), encoding="utf-8")
    _escrever_stub_docker(pasta_bin, estado_arq)

    removidos_dir = tmp_path / "removidos"
    env = dict(os.environ)
    env["PATH"] = f"{pasta_bin}:{env.get('PATH', '')}"
    env["PF_SUJEITO"] = "agente:ti"
    env["INFRA_REMOVIDOS"] = str(removidos_dir)
    if topo_json is not None:
        topo_arq = tmp_path / "stacks.json"
        topo_arq.write_text(json.dumps(topo_json), encoding="utf-8")
        env["DEPLOY_TOPO_ARQUIVO"] = str(topo_arq)
    else:
        env["DEPLOY_TOPO_ARQUIVO"] = str(tmp_path / "inexistente.json")

    cmd_args = " ".join(f'"{a}"' for a in args_remover)
    script = f'set -euo pipefail; source "{RAIZ}/bin/_ops/_infra_lib.sh"; remover {cmd_args}'
    proc = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
        check=False,
    )
    return proc, json.loads(estado_arq.read_text(encoding="utf-8")), removidos_dir


# ==================================================================== DT 1594
def test_dt1594_limpar_instancia_remove_sobra_compose_nao_registrada_e_bloqueia_registrada(
    tmp_path: Path,
) -> None:
    compose_core = tmp_path / "core-compose.yml"
    compose_core.write_text("name: platafirma-core\nservices: {}\n", encoding="utf-8")
    topo = {
        "procedencia": {"versao_formato": 1},
        "stacks": [
            {"slug": "core", "projeto": "", "compose": str(compose_core)},
            {"slug": "rastreador", "projeto": "rastreador", "compose": ""},
        ],
    }
    vol_anon = "42fe0fa3bb11746391165f80d98713e67ac2b4258d9ef865e34aa7c313c2b047"
    estado = {
        "conteineres": {
            "fxbd282c0-app-fixo": {
                "Name": "/fxbd282c0-app-fixo",
                "Created": "2026-11-30T01:59:53Z",
                "Config": {
                    "Image": "postgres:16",
                    "Labels": {"com.docker.compose.project": "fxbd282c0"},
                },
                "State": {"Status": "exited"},
                "Mounts": [],
                "NetworkSettings": {"Ports": {}},
            },
            "platafirma-core-cloudflared-1": {
                "Name": "/platafirma-core-cloudflared-1",
                "Created": "2026-11-30T01:00:00Z",
                "Config": {
                    "Image": "cloudflare/cloudflared",
                    "Labels": {"com.docker.compose.project": "platafirma-core"},
                },
                "State": {"Status": "running"},
                "Mounts": [],
                "NetworkSettings": {"Ports": {}},
            },
        },
        "redes": {
            "fxbd282c0_default": {
                "Name": "fxbd282c0_default",
                "Driver": "bridge",
                "Scope": "local",
                "Created": "2026-11-30T01:59:53Z",
                "Labels": {"com.docker.compose.project": "fxbd282c0"},
                "Containers": {},
            },
            "rastreador_default": {
                "Name": "rastreador_default",
                "Driver": "bridge",
                "Scope": "local",
                "Created": "2026-11-30T01:00:00Z",
                "Labels": {"com.docker.compose.project": "rastreador"},
                "Containers": {},
            },
        },
        "volumes": {
            vol_anon: {
                "Name": vol_anon,
                "Driver": "local",
                "CreatedAt": "2026-11-30T01:59:53Z",
                "Labels": {"com.docker.volume.anonymous": ""},
            },
            "fxbd282c0_dados": {
                "Name": "fxbd282c0_dados",
                "Driver": "local",
                "CreatedAt": "2026-11-30T01:59:53Z",
                "Labels": {
                    "com.docker.compose.project": "fxbd282c0",
                    "com.docker.compose.volume": "dados",
                },
            },
        },
    }

    # 1. Contêiner não registrado: --ver mostra removível: sim
    p_ver, _, _ = _rodar_remover_stub(tmp_path, estado, ["fxbd282c0-app-fixo", "--ver"], topo_json=topo)
    assert p_ver.returncode == 0, p_ver.stderr
    assert "removível: sim" in p_ver.stdout

    # 2. Contêiner não registrado: remoção usa `docker rm -f -v` e guarda inspeção
    p_rm, est_rm, rem_dir = _rodar_remover_stub(tmp_path, estado, ["fxbd282c0-app-fixo"], topo_json=topo)
    assert p_rm.returncode == 0, p_rm.stderr
    assert "fxbd282c0-app-fixo" not in est_rm["conteineres"]
    assert any(c[:3] == ["rm", "-f", "-v"] for c in est_rm["chamadas"]), est_rm["chamadas"]
    assert list(rem_dir.glob("fxbd282c0-app-fixo-*.json"))

    # 3. Rede de projeto não registrado: removida com inspeção guardada
    p_net, est_net, rem_dir = _rodar_remover_stub(tmp_path, estado, ["fxbd282c0_default"], topo_json=topo)
    assert p_net.returncode == 0, p_net.stderr
    assert "fxbd282c0_default" not in est_net["redes"]
    assert list(rem_dir.glob("rede-fxbd282c0_default-*.json"))

    # 4. Volume anônimo: removido com inspeção guardada; volume nomeado: recusado (exit 2)
    p_vol, est_vol, rem_dir = _rodar_remover_stub(tmp_path, estado, [vol_anon], topo_json=topo)
    assert p_vol.returncode == 0, p_vol.stderr
    assert vol_anon not in est_vol["volumes"]
    assert list(rem_dir.glob(f"volume-{vol_anon}-*.json"))

    p_nom, _, _ = _rodar_remover_stub(tmp_path, estado, ["fxbd282c0_dados"], topo_json=topo)
    assert p_nom.returncode == 2
    assert "volume nomeado" in p_nom.stderr

    # 5. Contêiner e rede de stack registrada (via compose name: e via slug): seguem para ops derrubar
    p_reg, _, _ = _rodar_remover_stub(tmp_path, estado, ["platafirma-core-cloudflared-1", "--ver"], topo_json=topo)
    assert p_reg.returncode == 2
    assert "ops derrubar core" in p_reg.stderr

    p_reg_net, _, _ = _rodar_remover_stub(tmp_path, estado, ["rastreador_default", "--ver"], topo_json=topo)
    assert p_reg_net.returncode == 2
    assert "ops derrubar rastreador" in p_reg_net.stderr

    # 6. Projeção ausente falha fechado (exit 2)
    p_fc, _, _ = _rodar_remover_stub(tmp_path, estado, ["fxbd282c0-app-fixo", "--ver"], topo_json=None)
    assert p_fc.returncode == 2


# ==================================================================== DT 1596
def test_dt1596_pytest_worker_fixa_rootdir_na_raiz_com_pyproject_em_subpasta(tmp_path: Path) -> None:
    assert '--rootdir={Path.cwd().resolve()}' in _SCRIPT_PYTEST_WORKER

    # Simula platafirma-conhecimento: rag/ tem pyproject.toml, ontologia/tests/ está ao lado
    (tmp_path / "rag" / "tests").mkdir(parents=True)
    (tmp_path / "rag" / "pyproject.toml").write_text('[project]\nname = "rag"\n', encoding="utf-8")
    (tmp_path / "rag" / "tests" / "test_rag_ok.py").write_text(
        "def test_rag_passa():\n    assert 1 == 1\n", encoding="utf-8"
    )
    (tmp_path / "ontologia" / "tests").mkdir(parents=True)
    (tmp_path / "ontologia" / "tests" / "test_olaria_leitura.py").write_text(
        "def test_olaria_ok():\n    assert True\n\ndef test_olaria_falha():\n    assert False\n",
        encoding="utf-8",
    )

    saida_dir = tmp_path / "_saida"
    saida_dir.mkdir()
    worker = saida_dir / "_pytest_worker.py"
    worker.write_text(_SCRIPT_PYTEST_WORKER, encoding="utf-8")
    pedidos = [
        "ontologia/tests/test_olaria_leitura.py::test_olaria_ok",
        "ontologia/tests/test_olaria_leitura.py::test_olaria_falha",
        "rag/tests/test_rag_ok.py::test_rag_passa",
    ]
    arq_lote = saida_dir / "lote.json"
    rel_lote = saida_dir / "res.json"
    arq_lote.write_text(json.dumps(pedidos), encoding="utf-8")

    env = dict(os.environ)
    env["ESTEIRA_LOTE_REL"] = str(rel_lote)
    env["ESTEIRA_BASETEMP"] = str(saida_dir / "pytest_tmp")
    proc = subprocess.run(
        [sys.executable, str(worker), str(arq_lote)],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 1, proc.stderr
    dados = json.loads(rel_lote.read_text(encoding="utf-8"))
    assert dados["ontologia/tests/test_olaria_leitura.py::test_olaria_ok"]["parada"] == "concluiu"
    assert dados["ontologia/tests/test_olaria_leitura.py::test_olaria_falha"]["parada"] == "falhou"
    assert dados["rag/tests/test_rag_ok.py::test_rag_passa"]["parada"] == "concluiu"


# ==================================================================== DT 1599 + DT 1606
def _criar_repo_git_duas_revisoes(tmp_path: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "demo-repo"
    (repo / "mod_a").mkdir(parents=True)
    (repo / "mod_b").mkdir(parents=True)
    (repo / "testes").mkdir(parents=True)
    (repo / "mod_a" / "core.py").write_text("VAL = 1\n", encoding="utf-8")
    (repo / "mod_b" / "outro.py").write_text("VAL = 2\n", encoding="utf-8")
    (repo / "testes" / "test_mod_a.py").write_text(
        "# componente: componente:mod-a\ndef test_a():\n    assert True\n", encoding="utf-8"
    )
    (repo / "testes" / "test_mod_b.py").write_text(
        "# componente: componente:mod-b\ndef test_b():\n    assert True\n", encoding="utf-8"
    )

    def _git(*cmd: str) -> str:
        r = subprocess.run(
            ["git", "-C", str(repo), *cmd],
            capture_output=True,
            text=True,
            check=True,
        )
        return r.stdout.strip()

    _git("init", "-b", "main")
    _git("config", "user.email", "ti@platafirma.local")
    _git("config", "user.name", "TI")
    _git("add", ".")
    _git("commit", "-m", "base")
    sha_main = _git("rev-parse", "HEAD")

    (repo / "mod_a" / "core.py").write_text("VAL = 99\n", encoding="utf-8")
    _git("add", "mod_a/core.py")
    _git("commit", "-m", "altera mod_a")
    sha_head = _git("rev-parse", "HEAD")
    return repo, sha_main, sha_head


def test_dt1599_suite_sincronizacao_roda_testes_da_construcao_alterada_e_cobertura(
    tmp_path: Path,
) -> None:
    assert "suite:sincronizacao" in REGUAS_SUITE_CANONICAS

    repo, sha_main, sha_head = _criar_repo_git_duas_revisoes(tmp_path)

    class _FicharioVazio:
        def ler_regua(self, _chave: str) -> None:
            return None

        def regua_padrao(self, _classe: str) -> None:
            return None

        def ler_alvo(self, _chave: str) -> None:
            return None

        def linhagem_compativel(self, classe: str, sobre: tuple[str, ...]) -> bool:
            return classe in sobre

    class _LeitorComp:
        def ler_fichas(self, classe: str) -> list[dict[str, Any]]:
            if classe == "componente":
                return [
                    {"chave": "componente:mod-a", "dados": {"caminho": ["mod_a"]}},
                    {"chave": "componente:mod-b", "dados": {"caminho": ["mod_b"]}},
                ]
            return []

    class _GravadorMemoria:
        def __init__(self) -> None:
            self.chaves: list[str] = []

        def gravar(self, chave: str, valor: dict[str, Any], **_kw: Any) -> None:
            self.chaves.append(chave)

    vista = VistaVerificar(
        verbos_aceitam=frozenset({"ops"}),
        alcance_por_verbo={"ops": frozenset({"repositorio", "release"})},
    )
    alvo = AlvoVerificado(
        chave="repositorio:demo-repo",
        classe="repositorio",
        slug="demo-repo",
        versao=sha_head,
        raiz=repo,
        familia="demo-repo",
        sha=sha_head,
        sha_main=sha_main,
    )

    def _lint_cobertura_ok(_reguas: Any, alvos_lint: Any, **_kw: Any) -> list[VereditoItem]:
        return [
            VereditoItem(
                alvo=alvos_lint[0].chave,
                resultado="sim",
                constatacao="conforme",
                apontamentos=(),
                quesito="gabarito:cobertura",
                motor=SERVICO_LINT,
                versao_servico="test",
            )
        ]

    duble = DubleExecutorIsolado(
        {
            "testes/test_mod_a.py::test_a": True,
            "testes/test_mod_b.py::test_b": False,  # não tocado — não deve rodar
        }
    )
    grav = _GravadorMemoria()
    amb = AmbienteVerificacao(
        vista=vista,
        fichario=_FicharioVazio(),
        fichario_lint=_LeitorComp(),
        leitor_arvore=lambda _ch, _sub: alvo,
        executor_isolado=duble,
        executor_lint=_lint_cobertura_ok,
        gravador_contexto=grav,
    )

    out, err = io.StringIO(), io.StringIO()
    rc = verificador_executar(
        "ops",
        ["repositorio:demo-repo", sha_head, "--regua", "suite:sincronizacao", "--json"],
        ambiente=amb,
        stdout=out,
        stderr=err,
    )
    assert rc == 0, err.getvalue()
    dados = json.loads(out.getvalue())
    assert dados["veredito"]["motor"] == MOTOR_SUITE_TESTES
    assert dados["veredito"]["quesito"] == "suite:sincronizacao"
    assert dados["veredito"]["resultado"] == "sim"
    # Rodou exatamente o teste de mod-a e NÃO rodou mod-b
    casos_rodados = [c for _, ids in duble.chamadas for c in ids]
    assert casos_rodados == ["testes/test_mod_a.py::test_a"]
    # Gravou o veredito da suíte no contexto efêmero (Valkey)
    assert any("suite:sincronizacao" in ch for ch in grav.chaves), grav.chaves

    # Se o teste de mod-a falhar, suite:sincronizacao devolve resultado nao/divergente
    duble_falha = DubleExecutorIsolado({"testes/test_mod_a.py::test_a": False})
    amb_falha = AmbienteVerificacao(
        vista=vista,
        fichario=_FicharioVazio(),
        fichario_lint=_LeitorComp(),
        leitor_arvore=lambda _ch, _sub: alvo,
        executor_isolado=duble_falha,
        executor_lint=_lint_cobertura_ok,
        gravador_contexto=_GravadorMemoria(),
    )
    out_f, err_f = io.StringIO(), io.StringIO()
    rc_f = verificador_executar(
        "ops",
        ["repositorio:demo-repo", sha_head, "--regua", "suite:sincronizacao", "--json"],
        ambiente=amb_falha,
        stdout=out_f,
        stderr=err_f,
    )
    assert rc_f == 0, err_f.getvalue()
    dados_f = json.loads(out_f.getvalue())
    assert dados_f["veredito"]["resultado"] == "nao"
    assert dados_f["veredito"]["constatacao"] == "divergente"

    # Se a cobertura falhar, suite:sincronizacao devolve resultado nao mesmo com testes verdes
    def _lint_cobertura_nao(_reguas: Any, alvos_lint: Any, **_kw: Any) -> list[VereditoItem]:
        return [
            VereditoItem(
                alvo=alvos_lint[0].chave,
                resultado="nao",
                constatacao="divergente",
                apontamentos=(
                    Apontamento(
                        item="CB1",
                        alvo=alvos_lint[0].chave,
                        lugar="componente:mod-a",
                        exigencia="componente sem teste de comportamento",
                        severidade="bloqueante",
                        cura="escrever teste",
                    ),
                ),
                quesito="gabarito:cobertura",
                motor=SERVICO_LINT,
                versao_servico="test",
            )
        ]

    amb_cob = AmbienteVerificacao(
        vista=vista,
        fichario=_FicharioVazio(),
        fichario_lint=_LeitorComp(),
        leitor_arvore=lambda _ch, _sub: alvo,
        executor_isolado=DubleExecutorIsolado({"testes/test_mod_a.py::test_a": True}),
        executor_lint=_lint_cobertura_nao,
        gravador_contexto=_GravadorMemoria(),
    )
    out_c, err_c = io.StringIO(), io.StringIO()
    rc_c = verificador_executar(
        "ops",
        ["repositorio:demo-repo", sha_head, "--regua", "suite:sincronizacao", "--json"],
        ambiente=amb_cob,
        stdout=out_c,
        stderr=err_c,
    )
    assert rc_c == 0, err_c.getvalue()
    assert json.loads(out_c.getvalue())["veredito"]["resultado"] == "nao"


def test_dt1606_esteira_guarda_sincronizacao_casa_servico_com_suite_e_passes() -> None:
    doc = yaml.safe_load(
        (RAIZ / "registro" / "pipelines" / "fontes" / "esteira.yaml").read_text(encoding="utf-8")
    )
    guarda = next(
        g
        for inst in doc["instrucoes"]
        for g in inst.get("guardas") or ()
        if g.get("id") == "guarda-sincronizacao"
    )
    assert guarda["servico"] == MOTOR_SUITE_TESTES
    assert guarda["reguas"] == ["suite:sincronizacao"]

    chave = (
        "veredito:repositorio:platafirma-core@abc1234"
        "|motor:harness:suite-de-testes@def5678|suite:sincronizacao|casa:harness"
    )
    assert _veredito_casa_guarda("sincronizacao", chave, {"resultado": "sim"}) is True
    assert _normalizar_veredito_valkey({"chave": chave, "resultado": "sim"}).get("guarda") == "sincronizacao"
