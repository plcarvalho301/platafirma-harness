# componente: componente:suite
"""Prova de comportamento da guarda da subida no pipeline compilado (#4509).

Cobre em ambiente hermético os dez quesitos funcionais da peça 4420.p4 (regras 4420.r15 e 4420.r18):
compilação/invariantes v2, consumidor intacto, raio estourado fora de abrange, consumidor quebrado,
paciência esgotada fora do cache vs corte por tempo_maximo (saída 5), chamada sem consome declarado,
incidente dentro/fora do raio, catálogo indisponível (saída 3), permanência em julgada com volta a
escrita no sincronizar e ausência de bloqueio novo no caminho real até o ar (Políticas 0004 e 0007).
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest
import yaml

HARNESS_ROOT = Path(__file__).resolve().parents[1]
BIN_OPS = HARNESS_ROOT / "bin" / "ops"
ESQUEMA_PIPELINE = HARNESS_ROOT / "registro" / "esquemas" / "pipeline.schema.json"
PORTA_YAML = HARNESS_ROOT / "registro" / "porta.yaml"
PIPELINE_FONTE = HARNESS_ROOT / "testes" / "pipelines" / "guarda-subida.yaml"

for _pasta in (HARNESS_ROOT / "lib", HARNESS_ROOT / "bin", HARNESS_ROOT / "testes"):
    if str(_pasta) not in sys.path:
        sys.path.insert(0, str(_pasta))

import _apoio_dev as apoio_dev  # noqa: E402
from despacho.suite import laudo_para_veredito_guarda  # noqa: E402
from pipelines import gerar as pipelines_gerar  # noqa: E402
from suite.consulta import DubleLeitorOlaria  # noqa: E402
from suite.esteira import DubleExecutorIsolado  # noqa: E402
from suite.executor import OpcoesExecucaoTeste  # noqa: E402
from suite.motor import julgar_guarda_subida  # noqa: E402
from suite.subida import calcular_raio_subida  # noqa: E402

SAIDA_OK = 0
SAIDA_USO = 2
SAIDA_DEPENDENCIA = 3
SAIDA_TEMPO = 5
PACIENCIA_YAML_S = 900
TEMPO_MAX_BASE_S = 1080
TEMPO_MAX_PIPELINE_S = 1200
SUJEITO_TESTE = "99999999-9999-4999-8999-999999999999"

_POLITICA_TESTE_YAML = textwrap.dedent(
    """\
    versao: 1
    eixos:
      dominio:
        plataforma: {rotulo: Admin}
        plataforma-runtime: {rotulo: Runtime, pai: plataforma}
        mensageria: {rotulo: Mensageria, pai: plataforma}
      papel:
        teste_op: {rotulo: Teste}
      unidade-organizacional:
        pf: {rotulo: PF}
      tema: {}
    regras:
      - id: permite-teste-4509
        efeito: permite
        motivo: teste guarda subida 4509
        quando: {papel: teste_op, dominio: plataforma}
        acoes: ['*']
        sobre: ['*']
    """
)

_SUJEITOS_TESTE_YAML = textwrap.dedent(
    f"""\
    versao: 1
    sujeitos:
      {SUJEITO_TESTE}:
        natureza: pessoa
        papeis: [teste_op]
        dominios: [plataforma]
    """
)


class _GravadorMemoria:
    def gravar(self, *_args: Any, **_kwargs: Any) -> None:
        return None


def _resolver_release_e_porta() -> tuple[Path, Path, Path]:
    release_dir = Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"))
    porta_env = (os.environ.get("PF_PORTA_DIR") or "").strip()
    porta_dir = Path(porta_env) if porta_env else (release_dir / "porta")
    if not porta_env and not (porta_dir / "porta" / "despachar" / "entrada.py").is_file():
        padrao = Path("/opt/platafirma/current")
        if (padrao / "porta" / "porta" / "despachar" / "entrada.py").is_file():
            release_dir = padrao
            porta_dir = padrao / "porta"
    if not (porta_dir / "porta" / "despachar" / "entrada.py").is_file():
        pytest.fail(
            f"platafirma-porta ausente em '{porta_dir}' "
            "(defina PLATAFIRMA_RELEASE ou PF_PORTA_DIR com a release servida)"
        )
    candidatos_py = [
        release_dir / "venv" / "porta" / "bin" / "python",
        *sorted((release_dir.parent / "venv").glob("porta-*/bin/python")),
    ]
    py_porta = next((p for p in candidatos_py if p.is_file()), Path(sys.executable))
    return release_dir, porta_dir, py_porta


def _rodar_git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _escrever_arquivo(raiz: Path, rel: str, conteudo: str) -> None:
    arq = raiz / rel
    arq.parent.mkdir(parents=True, exist_ok=True)
    arq.write_text(conteudo, encoding="utf-8")


def _criar_repo_subida(
    tmp_path: Path,
    *,
    arquivos_extra: dict[str, str] | None = None,
) -> tuple[Path, str]:
    repo = tmp_path / "repo_candidato"
    repo.mkdir(parents=True, exist_ok=True)
    _rodar_git(repo, "init", "-b", "main")
    _rodar_git(repo, "config", "user.email", "ti@platafirma.local")
    _rodar_git(repo, "config", "user.name", "TI Teste")

    _escrever_arquivo(repo, "lib/fornecedor/api.py", "def calcular():\n    return 1\n")
    _escrever_arquivo(repo, "lib/consumidor/uso.py", "def usar():\n    return 1\n")
    _escrever_arquivo(repo, "lib/outro/mod.py", "def aux():\n    return 2\n")
    _escrever_arquivo(repo, "lib/isolado/mod.py", "def nada():\n    return 0\n")

    _escrever_arquivo(
        repo,
        "tests/test_consumidor.py",
        "# componente: componente:consumidor\n\n"
        "def test_consumidor_ok():\n"
        "    assert True\n\n"
        "def test_consumidor_lento():\n"
        "    assert True\n",
    )
    _escrever_arquivo(
        repo,
        "tests/test_fornecedor_incidente.py",
        "# componente: componente:fornecedor\n"
        "import pytest\n\n"
        "@pytest.mark.incidente(4101)\n"
        "def test_incidente_no_raio():\n"
        "    assert True\n",
    )
    _escrever_arquivo(
        repo,
        "tests/test_isolado_incidente.py",
        "# componente: componente:isolado\n"
        "import pytest\n\n"
        "@pytest.mark.incidente(4202)\n"
        "def test_incidente_fora_do_raio():\n"
        "    assert True\n",
    )

    if arquivos_extra:
        for rel, corpo in arquivos_extra.items():
            _escrever_arquivo(repo, rel, corpo)

    _rodar_git(repo, "add", ".")
    _rodar_git(repo, "commit", "-m", "feat: arvore candidata guarda subida (#4509)")
    sha_head = _rodar_git(repo, "rev-parse", "HEAD")
    return repo, sha_head


def _fichario_padrao() -> dict[str, list[dict[str, Any]]]:
    return {
        "componente": [
            {
                "chave": "componente:fornecedor",
                "classe": "componente",
                "dados": {"caminho": ["lib/fornecedor"]},
                "ligacoes": {
                    "saida": {
                        "expoe": ["interface:fornecedor"],
                        "versiona-se-em": ["repositorio:platafirma-harness"],
                    }
                },
            },
            {
                "chave": "componente:consumidor",
                "classe": "componente",
                "dados": {"caminho": ["lib/consumidor"]},
                "ligacoes": {
                    "saida": {
                        "consome": ["interface:fornecedor"],
                        "versiona-se-em": ["repositorio:platafirma-harness"],
                    }
                },
            },
            {
                "chave": "componente:outro",
                "classe": "componente",
                "dados": {"caminho": ["lib/outro"]},
                "ligacoes": {
                    "saida": {
                        "versiona-se-em": ["repositorio:platafirma-harness"],
                    }
                },
            },
            {
                "chave": "componente:isolado",
                "classe": "componente",
                "dados": {"caminho": ["lib/isolado"]},
                "ligacoes": {
                    "saida": {
                        "versiona-se-em": ["repositorio:platafirma-harness"],
                    }
                },
            },
        ],
        "interface": [
            {
                "chave": "interface:fornecedor",
                "classe": "interface",
                "ligacoes": {"saida": {"exposta-por": ["componente:fornecedor"]}},
            }
        ],
    }


def _compilar_pipeline_em(arvore: Path, sha: str) -> Path:
    (arvore / "registro" / "esquemas").mkdir(parents=True, exist_ok=True)
    (arvore / "registro" / "pipelines" / "fontes").mkdir(parents=True, exist_ok=True)
    shutil.copy2(ESQUEMA_PIPELINE, arvore / "registro" / "esquemas" / "pipeline.schema.json")
    shutil.copy2(PORTA_YAML, arvore / "registro" / "porta.yaml")
    shutil.copy2(PIPELINE_FONTE, arvore / "registro" / "pipelines" / "fontes" / "guarda-subida.yaml")

    def _fichario() -> tuple[str, dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        return (
            "fornada-4509",
            {
                "guarda-subida": {
                    "chave": "pipeline:guarda-subida",
                    "ligacoes": {"saida": {"entra-por": ["interface-de-verbo:ops"]}},
                }
            },
            {"guarda-subida": {"chave": "configuracao:guarda-subida"}},
        )

    itens = pipelines_gerar.compilar_pipelines(
        arvore=arvore,
        sha=sha,
        ensaio=False,
        consultar_fichario=_fichario,
    )
    assert len(itens) == 1
    assert itens[0].slug == "guarda-subida"
    return itens[0].caminho


def _instalar_script(caminho: Path, corpo: str) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(corpo, encoding="utf-8")
    caminho.chmod(caminho.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _instalar_duble_dev(
    harness_dir: Path,
    log_path: Path,
    sha_base: str,
    estado_path: Path | None = None,
) -> None:
    corpo = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json, sys
        from pathlib import Path

        args = sys.argv[1:]
        ato = args[0] if args else ""
        with Path({str(log_path)!r}).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({{"verbo": "dev", "ato": ato, "args": args[1:]}}) + "\\n")
        estado_arq = {repr(str(estado_path)) if estado_path is not None else "None"}
        if ato == "base":
            if estado_arq:
                Path(estado_arq).write_text("julgada", encoding="utf-8")
            print(json.dumps({{"sha": {sha_base!r}, "estado": "julgada"}}))
            sys.exit(0)
        if ato == "mesclar":
            if estado_arq:
                Path(estado_arq).write_text("juntada", encoding="utf-8")
            print(json.dumps({{"ok": True, "sha": {sha_base!r}, "args": args[1:]}}))
            sys.exit(0)
        sys.stderr.write(f"ato inesperado: {{ato}}\\n")
        sys.exit(2)
        """
    )
    _instalar_script(harness_dir / "bin" / "dev", corpo)


def _instalar_duble_ops_verificar(
    harness_dir: Path,
    log_path: Path,
    cenario_json: Path,
) -> None:
    corpo = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json, sys, time
        from pathlib import Path

        for p in ({str(HARNESS_ROOT / "lib")!r}, {str(HARNESS_ROOT / "bin")!r}):
            if p not in sys.path:
                sys.path.insert(0, p)

        from despacho.suite import laudo_para_veredito_guarda
        from suite.admissao import OlariaIndisponivelErro
        from suite.esteira import DubleExecutorIsolado
        from suite.executor import OpcoesExecucaoTeste
        from suite.motor import ErroLaudoSuite, julgar_guarda_subida


        class _GravadorMemoria:
            def gravar(self, *_args, **_kwargs):
                return None


        class _LeitorMemoria:
            def __init__(self, por_classe, *, fora_do_ar=False):
                self._por_classe = por_classe or {{}}
                self._fora_do_ar = fora_do_ar

            def ler_fichas(self, classe):
                if self._fora_do_ar:
                    raise OlariaIndisponivelErro("Olaria indisponível no cenário de teste")
                return list(self._por_classe.get(classe) or [])


        args = sys.argv[1:]
        with Path({str(log_path)!r}).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({{"verbo": "ops", "args": args}}) + "\\n")

        cfg = json.loads(Path({str(cenario_json)!r}).read_text(encoding="utf-8"))
        alvo_arg = args[1] if len(args) > 1 else "repositorio:platafirma-harness"
        sha_arg = args[2] if len(args) > 2 and not args[2].startswith("-") else cfg["sha"]

        if cfg.get("estourar_tempo_maximo"):
            sys.stderr.write(json.dumps({{"codigo": "tempo-esgotado", "detalhe": "corte por tempo_maximo"}}) + "\\n")
            sys.exit(5)

        leitor = _LeitorMemoria(cfg.get("fichario"), fora_do_ar=bool(cfg.get("catalogo_fora")))
        grav = _GravadorMemoria()

        def _executor_lento(_raiz, casos):
            atrasos = cfg.get("atrasos_s") or {{}}
            resultados = cfg.get("resultados_casos") or {{}}
            saida = {{}}
            for cid in casos:
                atraso = float(atrasos.get(cid, 0.0))
                t0 = time.monotonic()
                if atraso > 0:
                    time.sleep(atraso)
                dur = time.monotonic() - t0
                ok = bool(resultados.get(cid, True))
                saida[cid] = {{
                    "ok": ok,
                    "aprovado": ok,
                    "parada": "concluiu" if ok else "falhou",
                    "duracao_s": dur,
                    "saida": "" if ok else f"AssertionError em {{cid}}",
                }}
            return saida

        if cfg.get("atrasos_s"):
            executor_iso = _executor_lento
        else:
            executor_iso = DubleExecutorIsolado(cfg.get("resultados_casos") or {{}})

        paciencia_s = float(cfg.get("paciencia_s", 5.0))
        prazo_s = float(cfg.get("prazo_s", max(30.0, paciencia_s + 10.0)))
        opcoes = OpcoesExecucaoTeste(
            alvo=alvo_arg,
            executor_isolado=executor_iso,
            prazo_s=prazo_s,
            prazo_caso_s=None,
            gravador_contexto=grav,
        )
        try:
            laudo = julgar_guarda_subida(
                Path(cfg["repo_dir"]),
                alvo=alvo_arg,
                sha=sha_arg,
                arquivos_mudados=cfg.get("arquivos_mudados") or [],
                abrange=cfg.get("abrange"),
                leitor=leitor,
                opcoes=opcoes,
                paciencia_s=paciencia_s,
            )
        except ErroLaudoSuite as exc:
            sys.stderr.write(json.dumps({{"codigo": exc.codigo, "detalhe": exc.detalhe}}) + "\\n")
            sys.exit(exc.saida)

        envelope = laudo_para_veredito_guarda(laudo, ["suite:subida"])
        print(json.dumps(envelope, ensure_ascii=False))
        sys.exit(0)
        """
    )
    _instalar_script(harness_dir / "bin" / "ops", corpo)


def _preparar_core_para_python(tmp_path: Path, porta_dir: Path, py_porta: Path) -> Path:
    sonda = subprocess.run(
        [
            str(py_porta),
            "-c",
            "import anyio, starlette; from mcp import types; from mcp.server.fastmcp import FastMCP",
        ],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    if sonda.returncode == 0:
        return porta_dir

    core_teste = tmp_path / "core_teste"
    core_teste.mkdir(parents=True, exist_ok=True)
    for entrada in porta_dir.iterdir():
        destino = core_teste / entrada.name
        if not destino.exists() and not destino.is_symlink():
            destino.symlink_to(entrada)
    (core_teste / "mcp" / "server").mkdir(parents=True, exist_ok=True)
    (core_teste / "mcp" / "__init__.py").write_text("from . import types\n", encoding="utf-8")
    (core_teste / "mcp" / "types.py").write_text(
        "class _Stub:\n    def __init__(self, *_a, **_kw):\n        pass\n"
        "def __getattr__(nome: str):\n    return type(nome, (_Stub,), {})\n",
        encoding="utf-8",
    )
    (core_teste / "mcp" / "server" / "__init__.py").write_text("", encoding="utf-8")
    (core_teste / "mcp" / "server" / "fastmcp.py").write_text("class FastMCP:\n    pass\n", encoding="utf-8")
    (core_teste / "starlette" / "middleware").mkdir(parents=True, exist_ok=True)
    (core_teste / "starlette" / "__init__.py").write_text("", encoding="utf-8")
    (core_teste / "starlette" / "middleware" / "__init__.py").write_text("", encoding="utf-8")
    (core_teste / "starlette" / "middleware" / "base.py").write_text(
        "class BaseHTTPMiddleware:\n    pass\n",
        encoding="utf-8",
    )
    (core_teste / "starlette" / "requests.py").write_text("class Request:\n    pass\n", encoding="utf-8")
    (core_teste / "starlette" / "responses.py").write_text(
        "class Response:\n    pass\nclass HTMLResponse(Response):\n    pass\n"
        "class JSONResponse(Response):\n    pass\n",
        encoding="utf-8",
    )
    if not (core_teste / "anyio.py").exists():
        (core_teste / "anyio.py").write_text("pass\n", encoding="utf-8")
    return core_teste


def _instalar_shim_systemd_se_necessario(tmp_path: Path) -> Path | None:
    if shutil.which("systemd-run"):
        sonda = subprocess.run(
            ["systemctl", "--user", "is-system-running"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if sonda.returncode == 0 or sonda.stdout.strip() in {"running", "degraded"}:
            return None

    bin_sys = tmp_path / "bin_sys"
    bin_sys.mkdir(parents=True, exist_ok=True)
    systemd_run_script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import os, re, subprocess, sys
        from datetime import datetime, timezone
        from pathlib import Path

        args = sys.argv[1:]
        sep = args.index("--")
        opts, cmd = args[:sep], args[sep + 1 :]
        env = dict(os.environ)
        cwd = None
        stdout_path = stderr_path = log_path = None
        for opt in opts:
            if opt.startswith("--setenv="):
                k, _, v = opt[len("--setenv=") :].partition("=")
                env[k] = v
            elif opt.startswith("--property=WorkingDirectory="):
                cwd = opt.split("=", 2)[2]
            elif opt.startswith("--property=StandardOutput=append:"):
                stdout_path = Path(opt.split("append:", 1)[1])
            elif opt.startswith("--property=StandardError=append:"):
                stderr_path = Path(opt.split("append:", 1)[1])
            elif opt.startswith("--property=ExecStopPost="):
                m = re.search(r'_\\s+"([^"]+)"', opt)
                if m:
                    log_path = Path(m.group(1))
        proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, check=False)
        if stdout_path is not None:
            stdout_path.parent.mkdir(parents=True, exist_ok=True)
            stdout_path.write_text(proc.stdout, encoding="utf-8")
        if stderr_path is not None:
            stderr_path.parent.mkdir(parents=True, exist_ok=True)
            stderr_path.write_text(proc.stderr, encoding="utf-8")
        if log_path is not None:
            ts = datetime.now(timezone.utc).isoformat()
            res = "success" if proc.returncode == 0 else "exit-code"
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(f"# fim={{ts}} result={{res}} status={{proc.returncode}}\\n")
        sys.exit(0)
        """
    )
    systemctl_script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import sys
        print("LoadState=not-found")
        print("ActiveState=inactive")
        print("SubState=dead")
        print("Result=success")
        print("ExecMainStatus=0")
        sys.exit(0)
        """
    )
    _instalar_script(bin_sys / "systemd-run", systemd_run_script)
    _instalar_script(bin_sys / "systemctl", systemctl_script)
    return bin_sys


def _despachar_guarda_subida(  # noqa: PLR0913 -- fábrica de cenários da guarda da subida
    tmp_path: Path,
    *,
    arquivos_mudados: list[str],
    abrange: list[str] | None,
    fichario: dict[str, list[dict[str, Any]]] | None = None,
    arquivos_extra: dict[str, str] | None = None,
    resultados_casos: dict[str, bool] | None = None,
    atrasos_s: dict[str, float] | None = None,
    paciencia_s: float = 5.0,
    prazo_s: float | None = None,
    catalogo_fora: bool = False,
    estourar_tempo_maximo: bool = False,
) -> tuple[subprocess.CompletedProcess[str], list[dict[str, Any]], Path, str, Path]:
    release_dir, porta_dir_real, py_porta = _resolver_release_e_porta()
    porta_dir = _preparar_core_para_python(tmp_path, porta_dir_real, py_porta)
    repo_dir, sha_head = _criar_repo_subida(tmp_path, arquivos_extra=arquivos_extra)

    harness_dir = tmp_path / "harness_teste"
    instancia_dir = tmp_path / "instancia"
    instancia_dir.mkdir(parents=True, exist_ok=True)
    log_path = tmp_path / "chamadas.jsonl"
    estado_path = tmp_path / "estado_mudanca.txt"

    _compilar_pipeline_em(harness_dir, sha_head[:7])
    _instalar_duble_dev(harness_dir, log_path, sha_head, estado_path=estado_path)

    cenario_json = tmp_path / "cenario.json"
    cenario_json.write_text(
        json.dumps(
            {
                "repo_dir": str(repo_dir),
                "sha": sha_head,
                "arquivos_mudados": arquivos_mudados,
                "abrange": abrange,
                "fichario": fichario if fichario is not None else _fichario_padrao(),
                "resultados_casos": resultados_casos or {},
                "atrasos_s": atrasos_s or {},
                "paciencia_s": paciencia_s,
                "prazo_s": prazo_s if prazo_s is not None else max(30.0, paciencia_s + 10.0),
                "catalogo_fora": catalogo_fora,
                "estourar_tempo_maximo": estourar_tempo_maximo,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    _instalar_duble_ops_verificar(harness_dir, log_path, cenario_json)

    release_teste = tmp_path / "release_teste"
    release_teste.mkdir(parents=True, exist_ok=True)
    (release_teste / "porta").symlink_to(porta_dir)
    if (release_dir / "venv").exists():
        (release_teste / "venv").symlink_to(release_dir / "venv")
    pdp_dir = release_teste / "politica-acesso"
    pdp_dir.mkdir(parents=True, exist_ok=True)
    (pdp_dir / "politica.yaml").write_text(_POLITICA_TESTE_YAML, encoding="utf-8")
    (pdp_dir / "sujeitos.yaml").write_text(_SUJEITOS_TESTE_YAML, encoding="utf-8")
    if porta_dir != porta_dir_real:
        (porta_dir / "acesso").symlink_to(pdp_dir)
        (release_teste / "core").symlink_to(porta_dir)

    env = dict(os.environ)
    env.update(
        {
            "PLATAFIRMA_RELEASE": str(release_teste),
            "PLATAFIRMA_INSTANCIA": str(instancia_dir),
            "PF_HARNESS_DIR": str(harness_dir),
            "PF_PORTA_DIR": str(porta_dir),
            "PF_CORE_DIR": str(porta_dir),
            "PF_PORTA_PYTHON": str(py_porta),
            "PF_PORTA_YAML": str(harness_dir / "registro" / "porta.yaml"),
            "PDP_DIR": str(pdp_dir),
            "PF_CADEIRA": "ti",
            "PF_SUJEITO": SUJEITO_TESTE,
            "PF_SESSAO": "-",
        }
    )
    bin_sys = _instalar_shim_systemd_se_necessario(tmp_path)
    if bin_sys is not None:
        env["PATH"] = f"{bin_sys}:{env.get('PATH', '/usr/bin:/bin')}"

    proc = subprocess.run(
        [str(BIN_OPS), "despachar", "pipeline", "guarda-subida", "--json"],
        input=json.dumps({"repositorio": "platafirma-harness", "card": "4509"}),
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        check=False,
    )
    chamadas = [
        json.loads(ln)
        for ln in (log_path.read_text(encoding="utf-8").splitlines() if log_path.is_file() else [])
        if ln.strip()
    ]
    return proc, chamadas, instancia_dir, sha_head, estado_path


def _decodificar_saida(proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    for fonte in (proc.stdout, proc.stderr):
        linhas = [ln.strip() for ln in fonte.splitlines() if ln.strip()]
        if linhas:
            try:
                obj = json.loads(linhas[-1])
                if isinstance(obj, dict):
                    return obj
            except ValueError:
                continue
    return {}


def test_compilacao_e_invariantes_pipeline_guarda_subida(tmp_path: Path) -> None:
    compilado_path = _compilar_pipeline_em(tmp_path / "arvore", "8a4dfdc")
    dados = yaml.safe_load(compilado_path.read_text(encoding="utf-8"))

    assert dados["versao_esquema"] == 2
    assert dados["pipeline"] == "guarda-subida"
    assert dados["entra_por"] == "ops"
    assert dados["tempo_maximo"] == TEMPO_MAX_PIPELINE_S
    assert dados["cache_vereditos"] == "por_arvore"

    insts = {i["id"]: i for i in dados["instrucoes"]}
    assert list(insts.keys()) == ["base", "mesclar"]

    base = insts["base"]
    assert base["verbo"] == "dev"
    assert base["ato"] == "base"
    assert base["saidas"] == ["sha"]
    assert base["tempo_maximo"] == TEMPO_MAX_BASE_S
    assert base["volta"] == "nenhuma"
    assert len(base["guardas"]) == 1

    guarda = base["guardas"][0]
    assert guarda["id"] == "guarda-subida"
    assert guarda["verbo"] == "ops"
    assert guarda["servico"] == "motor:harness:suite-de-testes"
    assert guarda["reguas"] == ["suite:subida"]
    assert guarda["args"] == ["{base.sha}"]
    assert guarda["paciencia"] == PACIENCIA_YAML_S
    assert guarda["paciencia"] < base["tempo_maximo"] < dados["tempo_maximo"]
    assert guarda["em_veredito"] == {
        "sim": "segue",
        "nao": "para",
        "nao-sei": "para",
        "nao-sei-na-catraca": "segue",
        "escape": "segue",
    }

    mesclar = insts["mesclar"]
    assert mesclar["verbo"] == "dev"
    assert mesclar["ato"] == "mesclar"
    assert "{base.sha}" in mesclar["args"]
    assert not mesclar.get("guardas")


def test_guarda_subida_consumidor_intacto_segue_para_mesclar(tmp_path: Path) -> None:
    proc, chamadas, _inst, sha, _estado = _despachar_guarda_subida(
        tmp_path,
        arquivos_mudados=["lib/fornecedor/api.py"],
        abrange=["componente:fornecedor"],
    )

    assert proc.returncode == SAIDA_OK, f"rc={proc.returncode} stdout={proc.stdout} stderr={proc.stderr}"
    atos_dev = [(c["ato"], c["args"]) for c in chamadas if c["verbo"] == "dev"]
    assert [a for a, _ in atos_dev] == ["base", "mesclar"]
    assert sha in atos_dev[1][1]
    chamadas_ops = [c["args"] for c in chamadas if c["verbo"] == "ops"]
    assert chamadas_ops and sha in chamadas_ops[0]


def test_guarda_subida_raio_estourado_para_com_excedentes(tmp_path: Path) -> None:
    proc, chamadas, _inst, _sha, _estado = _despachar_guarda_subida(
        tmp_path,
        arquivos_mudados=["lib/fornecedor/api.py", "lib/outro/mod.py"],
        abrange=["componente:fornecedor"],
    )

    assert proc.returncode == SAIDA_USO, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    dados = _decodificar_saida(proc)
    erro = dados.get("erro") or {}
    assert erro.get("codigo") == "guarda-recusou"
    apontamentos = (erro.get("parada") or {}).get("apontamentos") or []
    assert any(
        a.get("lugar") == "componente:outro" and "abrange" in str(a.get("exigencia") or "")
        for a in apontamentos
    ), f"apontamentos={apontamentos}"
    assert all(c.get("ato") != "mesclar" for c in chamadas if c["verbo"] == "dev")


def test_guarda_subida_consumidor_quebrado_para_com_caso_e_consumidor(tmp_path: Path) -> None:
    proc, chamadas, _inst, _sha, _estado = _despachar_guarda_subida(
        tmp_path,
        arquivos_mudados=["lib/fornecedor/api.py"],
        abrange=["componente:fornecedor"],
        resultados_casos={"tests/test_consumidor.py::test_consumidor_ok": False},
    )

    assert proc.returncode == SAIDA_USO, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    dados = _decodificar_saida(proc)
    erro = dados.get("erro") or {}
    assert erro.get("codigo") == "guarda-recusou"
    apontamentos = (erro.get("parada") or {}).get("apontamentos") or []
    assert any(
        "test_consumidor_ok" in json.dumps(a, ensure_ascii=False)
        and "componente:consumidor" in json.dumps(a, ensure_ascii=False)
        for a in apontamentos
    )
    assert all(c.get("ato") != "mesclar" for c in chamadas if c["verbo"] == "dev")


def test_guarda_subida_paciencia_esgotada_e_corte_tempo_maximo(tmp_path: Path) -> None:
    proc, chamadas, instancia_dir, _sha, _estado = _despachar_guarda_subida(
        tmp_path / "paciencia",
        arquivos_mudados=["lib/fornecedor/api.py"],
        abrange=["componente:fornecedor"],
        atrasos_s={
            "tests/test_consumidor.py::test_consumidor_ok": 0.005,
            "tests/test_consumidor.py::test_consumidor_lento": 0.08,
        },
        paciencia_s=0.04,
    )

    assert proc.returncode == SAIDA_USO, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert proc.returncode != SAIDA_TEMPO
    dados = _decodificar_saida(proc)
    erro = dados.get("erro") or {}
    assert erro.get("codigo") == "guarda-recusou"
    parada = erro.get("parada") or {}
    assert (parada.get("guarda") or {}).get("constatacao") == "paciencia-esgotada"
    apontamentos = parada.get("apontamentos") or []
    assert any(
        "test_consumidor_lento" in json.dumps(a, ensure_ascii=False)
        and "s" in str(a.get("exigencia") or "")
        for a in apontamentos
    )
    assert all(c.get("ato") != "mesclar" for c in chamadas if c["verbo"] == "dev")
    cache_dir = instancia_dir / "var" / "lib" / "despachar" / "cache-vereditos"
    arquivos_cache = list(cache_dir.glob("*.json")) if cache_dir.is_dir() else []
    assert arquivos_cache == []

    proc_teto, chamadas_teto, _inst_t, _sha_t, _est_t = _despachar_guarda_subida(
        tmp_path / "tempo_maximo",
        arquivos_mudados=["lib/fornecedor/api.py"],
        abrange=["componente:fornecedor"],
        estourar_tempo_maximo=True,
    )
    assert proc_teto.returncode == SAIDA_TEMPO, f"stdout={proc_teto.stdout}\nstderr={proc_teto.stderr}"
    assert all(c.get("ato") != "mesclar" for c in chamadas_teto if c["verbo"] == "dev")


def test_guarda_subida_sem_consumo_declarado_nao_entra_em_consome_e_gera_aviso(tmp_path: Path) -> None:
    repo, sha = _criar_repo_subida(
        tmp_path / "direto",
        arquivos_extra={
            "lib/fornecedor/api.py": "from outro.mod import aux\n\ndef calcular():\n    return aux()\n",
        },
    )
    leitor = DubleLeitorOlaria(
        fichas=[
            *_fichario_padrao()["componente"],
            *_fichario_padrao()["interface"],
        ]
    )
    raio = calcular_raio_subida(
        repo,
        ["lib/fornecedor/api.py"],
        abrange=["componente:fornecedor"],
        leitor=leitor,
    )

    assert "componente:outro" not in raio.consumidores_por_consome
    assert "componente:outro" not in raio.dependentes_nao_tocados
    assert any(
        c.origem == "componente:fornecedor" and c.destino == "componente:outro"
        for c in raio.consumos_ausentes
    )

    laudo = julgar_guarda_subida(
        repo,
        alvo="repositorio:platafirma-harness",
        sha=sha,
        arquivos_mudados=["lib/fornecedor/api.py"],
        abrange=["componente:fornecedor"],
        leitor=leitor,
        opcoes=OpcoesExecucaoTeste(
            alvo="repositorio:platafirma-harness",
            executor_isolado=DubleExecutorIsolado({}),
            prazo_s=30.0,
            gravador_contexto=_GravadorMemoria(),
        ),
        paciencia_s=5.0,
    )
    assert laudo.resultado == "sim"
    envelope = laudo_para_veredito_guarda(laudo, ["suite:subida"])
    assert any(
        a.get("item") == "consumo-nao-declarado"
        and a.get("severidade") == "aviso"
        and "componente:outro" in str(a.get("exigencia") or "")
        for a in envelope["apontamentos"]
    )

    proc, chamadas, _inst, _sha2, _est = _despachar_guarda_subida(
        tmp_path / "pipeline",
        arquivos_mudados=["lib/fornecedor/api.py"],
        abrange=["componente:fornecedor"],
        arquivos_extra={
            "lib/fornecedor/api.py": "from outro.mod import aux\n\ndef calcular():\n    return aux()\n",
        },
    )
    assert proc.returncode == SAIDA_OK, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert [c["ato"] for c in chamadas if c["verbo"] == "dev"] == ["base", "mesclar"]


def test_guarda_subida_incidente_dentro_reprova_e_fora_emite_debito(tmp_path: Path) -> None:
    proc_fora, chamadas_fora, _inst_f, sha_f, _est_f = _despachar_guarda_subida(
        tmp_path / "fora",
        arquivos_mudados=["lib/fornecedor/api.py"],
        abrange=["componente:fornecedor"],
        resultados_casos={"tests/test_isolado_incidente.py::test_incidente_fora_do_raio": False},
    )
    assert proc_fora.returncode == SAIDA_OK, f"stdout={proc_fora.stdout}\nstderr={proc_fora.stderr}"
    atos_fora = [(c["ato"], c["args"]) for c in chamadas_fora if c["verbo"] == "dev"]
    assert [a for a, _ in atos_fora] == ["base", "mesclar"]
    assert sha_f in atos_fora[1][1]

    proc_dentro, chamadas_dentro, _inst_d, _sha_d, _est_d = _despachar_guarda_subida(
        tmp_path / "dentro",
        arquivos_mudados=["lib/fornecedor/api.py"],
        abrange=["componente:fornecedor"],
        resultados_casos={"tests/test_fornecedor_incidente.py::test_incidente_no_raio": False},
    )
    assert proc_dentro.returncode == SAIDA_USO, f"stdout={proc_dentro.stdout}\nstderr={proc_dentro.stderr}"
    dados_d = _decodificar_saida(proc_dentro)
    assert (dados_d.get("erro") or {}).get("codigo") == "guarda-recusou"
    assert all(c.get("ato") != "mesclar" for c in chamadas_dentro if c["verbo"] == "dev")


def test_guarda_subida_catalogo_fora_sai_3_guarda_indisponivel(tmp_path: Path) -> None:
    proc, chamadas, _inst, _sha, _est = _despachar_guarda_subida(
        tmp_path,
        arquivos_mudados=["lib/fornecedor/api.py"],
        abrange=["componente:fornecedor"],
        catalogo_fora=True,
    )

    assert proc.returncode == SAIDA_DEPENDENCIA, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    dados = _decodificar_saida(proc)
    erro = dados.get("erro") or {}
    assert erro.get("codigo") == "guarda-indisponivel"
    efeito = (erro.get("parada") or {}).get("efeito_parcial") or {}
    assert efeito.get("repetir_com_mesmo_pedido") is True
    assert all(c.get("ato") != "mesclar" for c in chamadas if c["verbo"] == "dev")


def test_guarda_subida_recusa_mantem_julgada_e_sincronizar_devolve_escrita(tmp_path: Path) -> None:
    proc, chamadas, _inst, _sha, estado_path = _despachar_guarda_subida(
        tmp_path / "pipeline",
        arquivos_mudados=["lib/fornecedor/api.py", "lib/outro/mod.py"],
        abrange=["componente:fornecedor"],
    )
    assert proc.returncode == SAIDA_USO
    assert all(c.get("ato") != "mesclar" for c in chamadas if c["verbo"] == "dev")
    assert estado_path.read_text(encoding="utf-8").strip() == "julgada"

    bare, _semente, _sha_ini = apoio_dev.criar_forge_local(tmp_path / "dev_real", "platafirma-demo")
    mudancas = apoio_dev.DubleMudancas()
    passes = apoio_dev.DublePasses()
    amb = apoio_dev.criar_ambiente(
        tmp_path / "dev_real",
        {"platafirma-demo": str(bare)},
        mudancas=mudancas,
        passes=passes,
    )
    rc, _, err = amb.rodar(["abrir", "bancada", "platafirma-demo", "4509"])
    assert rc == 0, err
    rc, _, err = amb.rodar(["gravar", "bancada", "platafirma-demo", "4509", "a.txt"], stdin_texto="v1\n")
    assert rc == 0, err
    rc, out_commit, err = amb.rodar(
        ["commitar", "bancada", "platafirma-demo", "4509", "a.txt"],
        stdin_texto="#4509: mudanca teste",
    )
    assert rc == 0, err
    sha_cand = out_commit.strip().splitlines()[0]
    passes.definir("admissao", sha_cand, "sim")
    passes.definir("sincronizacao", sha_cand, "sim")

    rc, _, err = amb.rodar(["base", "bancada", "platafirma-demo", "4509", "--json"])
    assert rc == 0, err
    assert mudancas.estado("platafirma-demo", "4509") == "julgada"

    rc, _, err = amb.rodar(["sincronizar", "bancada", "platafirma-demo", "4509", "--json"])
    assert rc == 0, err
    assert mudancas.estado("platafirma-demo", "4509") == "escrita"
    assert any(de == "julgada" and para == "escrita" for _, _, de, para, _ in mudancas.historico)


def test_caminho_real_sem_bloqueio_novo_da_guarda_subida(tmp_path: Path) -> None:
    assert not (HARNESS_ROOT / "registro" / "pipelines" / "fontes" / "esteira.yaml").exists()

    bare, _semente, _sha_ini = apoio_dev.criar_forge_local(tmp_path, "platafirma-demo")
    mudancas = apoio_dev.DubleMudancas()
    passes = apoio_dev.DublePasses()
    amb = apoio_dev.criar_ambiente(
        tmp_path,
        {"platafirma-demo": str(bare)},
        mudancas=mudancas,
        passes=passes,
    )
    rc, _, err = amb.rodar(["abrir", "bancada", "platafirma-demo", "4509"])
    assert rc == 0, err
    rc, _, err = amb.rodar(["gravar", "bancada", "platafirma-demo", "4509", "ok.txt"], stdin_texto="ok\n")
    assert rc == 0, err
    rc, _, err = amb.rodar(
        ["commitar", "bancada", "platafirma-demo", "4509", "ok.txt"],
        stdin_texto="#4509: caminho real sem bloqueio novo",
    )
    assert rc == 0, err
    rc, _, err = amb.rodar(["mesclar", "bancada", "platafirma-demo", "4509", "--json"])
    assert rc == 0, err
    assert mudancas.estado("platafirma-demo", "4509") == "juntada"
