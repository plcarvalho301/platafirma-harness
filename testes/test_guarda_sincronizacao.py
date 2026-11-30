# sobre: motor:harness:suite-de-testes
# componente: componente:suite
"""Prova de comportamento da guarda da sincronização no pipeline compilado (#4508)."""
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
PIPELINE_FONTE = HARNESS_ROOT / "testes" / "pipelines" / "guarda-sincronizacao.yaml"

for _pasta in (HARNESS_ROOT / "lib", HARNESS_ROOT / "bin"):
    if str(_pasta) not in sys.path:
        sys.path.insert(0, str(_pasta))

from pipelines import gerar as pipelines_gerar  # noqa: E402

SAIDA_OK = 0
SAIDA_USO = 2
SAIDA_DEPENDENCIA = 3
SAIDA_TEMPO = 5
PACIENCIA_YAML_S = 300
TEMPO_MAX_SINCRONIZAR_S = 360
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
      - id: permite-teste-4508
        efeito: permite
        motivo: teste guarda sincronizacao 4508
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

_GABARITO_COBERTURA = textwrap.dedent(
    """\
    # Gabarito da cobertura

    Entidade: gabarito
    Rev: 1

    ## Critérios

    | # | alvo | o que confere | fonte | detector | severidade | cura |
    |---|---|---|---|---|---|---|
    | CB1 | componente alterado | componente alterado sem ficha de teste do tipo `comportamento` | WELC | `predicado COMPONENTE_SEM_TESTE_COMPORTAMENTO` | bloqueante | Escreva teste comportamento. |
    | CB2 | componente de verbo | verbo com substrato sem ficha de teste do tipo `fronteira` | Esteira da casa | `predicado VERBO_SEM_TESTE_FRONTEIRA` | bloqueante | Escreva teste fronteira. |
    | CB3 | serviço na promoção | serviço na stack sem ficha de `composicao` nem `fronteira` fornecedora | CD | `predicado SERVICO_SEM_TESTE_PROMOCAO` | bloqueante | Escreva teste promoção. |
    | CB4 | stack na promoção | stack em promoção sem ficha de teste do tipo `composicao` | CD | `predicado STACK_SEM_COBERTURA_COMPOSICAO` | bloqueante | Escreva teste composicao. |

    ## Cláusula da catraca

    - **Escopo:** aplica-se a `CB1`, `CB2`, `CB3` e `CB4` unicamente para componente, serviço ou stack legados que ainda não ganharam a primeira ficha de teste exigida pelo critério.
    - **Marca no veredito, herança no laudo e data de fim:** antes de `2026-12-31`, devolve `nao-sei` com marca da catraca e data de fim.
    """
)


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


def _criar_repo_git_candidato(tmp_path: Path, *, caminho_alterado: str, incluir_teste: bool) -> tuple[Path, str, str]:
    repo = tmp_path / "repo_candidato"
    repo.mkdir(parents=True, exist_ok=True)
    _rodar_git(repo, "init", "-b", "main")
    _rodar_git(repo, "config", "user.email", "ti@platafirma.local")
    _rodar_git(repo, "config", "user.name", "TI Teste")
    (repo / "README.md").write_text("# demo\n", encoding="utf-8")
    _rodar_git(repo, "add", "README.md")
    _rodar_git(repo, "commit", "-m", "base inicial")
    sha_main = _rodar_git(repo, "rev-parse", "HEAD")

    alvo = repo / caminho_alterado
    alvo.parent.mkdir(parents=True, exist_ok=True)
    alvo.write_text("VALOR = 1\n", encoding="utf-8")
    if incluir_teste:
        arq_teste = repo / "tests" / "test_mod_demo.py"
        arq_teste.parent.mkdir(parents=True, exist_ok=True)
        arq_teste.write_text(
            "# componente: componente:mod-demo\n\n"
            "def test_ok():\n"
            "    assert True\n\n"
            "def test_reprova():\n"
            "    assert True\n\n"
            "def test_caso_rapido():\n"
            "    assert True\n\n"
            "def test_caso_lento():\n"
            "    assert True\n",
            encoding="utf-8",
        )
    _rodar_git(repo, "add", ".")
    _rodar_git(repo, "commit", "-m", "feat: altera componente (#4508)")
    sha_head = _rodar_git(repo, "rev-parse", "HEAD")
    return repo, sha_main, sha_head


def _compilar_pipeline_em(arvore: Path, sha: str) -> Path:
    (arvore / "registro" / "esquemas").mkdir(parents=True, exist_ok=True)
    (arvore / "registro" / "pipelines" / "fontes").mkdir(parents=True, exist_ok=True)
    shutil.copy2(ESQUEMA_PIPELINE, arvore / "registro" / "esquemas" / "pipeline.schema.json")
    shutil.copy2(PORTA_YAML, arvore / "registro" / "porta.yaml")
    shutil.copy2(PIPELINE_FONTE, arvore / "registro" / "pipelines" / "fontes" / "guarda-sincronizacao.yaml")

    def _fichario() -> tuple[str, dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        return (
            "fornada-4508",
            {
                "guarda-sincronizacao": {
                    "chave": "pipeline:guarda-sincronizacao",
                    "ligacoes": {"saida": {"entra-por": ["interface-de-verbo:ops"]}},
                }
            },
            {"guarda-sincronizacao": {"chave": "configuracao:guarda-sincronizacao"}},
        )

    itens = pipelines_gerar.compilar_pipelines(
        arvore=arvore,
        sha=sha,
        ensaio=False,
        consultar_fichario=_fichario,
    )
    assert len(itens) == 1
    assert itens[0].slug == "guarda-sincronizacao"
    return itens[0].caminho


def _instalar_script(caminho: Path, corpo: str) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(corpo, encoding="utf-8")
    caminho.chmod(caminho.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _instalar_duble_dev(harness_dir: Path, log_path: Path, sha_sincronizado: str) -> None:
    corpo = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json, sys
        from pathlib import Path

        args = sys.argv[1:]
        ato = args[0] if args else ""
        with Path({str(log_path)!r}).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({{"verbo": "dev", "ato": ato, "args": args[1:]}}) + "\\n")
        if ato == "sincronizar":
            print(json.dumps({{"sha": {sha_sincronizado!r}}}))
            sys.exit(0)
        if ato == "base":
            print(json.dumps({{"ok": True, "args": args[1:]}}))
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
        import json, os, sys, time
        from datetime import date
        from pathlib import Path

        for p in ({str(HARNESS_ROOT / "lib")!r}, {str(HARNESS_ROOT / "bin")!r}):
            if p not in sys.path:
                sys.path.insert(0, p)

        from _lint.servico import julgar as julgar_lint
        from despacho.suite import laudo_para_veredito_guarda
        from suite.esteira import DubleExecutorIsolado
        from suite.executor import ErroExecutorTestes, OpcoesExecucaoTeste
        from suite.motor import ErroLaudoSuite, julgar_guarda_sincronizacao


        class _GravadorMemoria:
            def gravar(self, *_args, **_kwargs):
                return None


        class _FicharioMemoria:
            def __init__(self, dados):
                self._fichas = dados.get("fichas") or {{}}
                self._testes = dados.get("testes") or []
                self._componentes = dados.get("componentes") or []

            def ficha(self, chave):
                return self._fichas.get(chave)

            def fichas_de_teste(self, _repositorio=None):
                return list(self._testes)

            def fichas_da_classe(self, classe, _repositorio=None):
                return list(self._componentes) if classe == "componente" else []


        args = sys.argv[1:]
        with Path({str(log_path)!r}).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({{"verbo": "ops", "args": args}}) + "\\n")

        cfg = json.loads(Path({str(cenario_json)!r}).read_text(encoding="utf-8"))
        os.environ["PF_LINT_ACERVO"] = cfg["acervo_script"]
        alvo_arg = args[1] if len(args) > 1 else "repositorio:platafirma-harness"
        sha_arg = args[2] if len(args) > 2 and not args[2].startswith("-") else cfg["sha"]

        hoje = date.fromisoformat(cfg["hoje"])
        fichario = _FicharioMemoria(cfg["fichario"])
        grav = _GravadorMemoria()

        def _jurado_cobertura(alvo_lint, *, prazo_s):
            return julgar_lint(
                ["gabarito:cobertura"],
                [alvo_lint],
                prazo_s=prazo_s,
                gravador_contexto=grav,
                fichario=fichario,
                hoje=hoje,
            )[0]

        def _executor_mudo(_raiz, _casos):
            raise ErroExecutorTestes(3, "dependencia-sem-resposta", "executor de testes não respondeu")

        def _executor_lento(raiz, casos):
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
                    "duracao_s": dur,
                    "saida": "" if ok else f"AssertionError em {{cid}}",
                }}
            return saida

        if cfg.get("executor_mudo"):
            executor_iso = _executor_mudo
        elif cfg.get("atrasos_s"):
            executor_iso = _executor_lento
        else:
            executor_iso = DubleExecutorIsolado(cfg.get("resultados_casos") or {{}})

        paciencia_s = float(cfg.get("paciencia_s", 5.0))
        opcoes = OpcoesExecucaoTeste(
            alvo=alvo_arg,
            executor_isolado=executor_iso,
            prazo_s=max(30.0, paciencia_s + 10.0),
            prazo_caso_s=1.0,
            gravador_contexto=grav,
        )
        try:
            laudo = julgar_guarda_sincronizacao(
                cfg.get("chaves_fichas") or [],
                Path(cfg["repo_dir"]),
                alvo=alvo_arg,
                sha=sha_arg,
                sha_main=cfg["sha_main"],
                familia="platafirma-harness",
                opcoes=opcoes,
                jurado_cobertura=_jurado_cobertura,
                paciencia_s=paciencia_s,
            )
        except ErroLaudoSuite as exc:
            sys.stderr.write(json.dumps({{"codigo": exc.codigo, "detalhe": exc.detalhe}}) + "\\n")
            sys.exit(exc.saida)

        envelope = laudo_para_veredito_guarda(laudo, ["gabarito:cobertura"], hoje=hoje)
        print(json.dumps(envelope, ensure_ascii=False))
        sys.exit(0)
        """
    )
    _instalar_script(harness_dir / "bin" / "ops", corpo)


def _instalar_acervo_cobertura(tmp_path: Path) -> Path:
    dados_arq = tmp_path / "gabarito_cobertura.json"
    dados_arq.write_text(json.dumps({"cobertura": _GABARITO_COBERTURA}, ensure_ascii=False), encoding="utf-8")
    script = tmp_path / "acervo_cobertura.py"
    _instalar_script(
        script,
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"mapa = json.loads(open({str(dados_arq)!r}, encoding='utf-8').read())\n"
        "chave = sys.argv[-1] if sys.argv else ''\n"
        "if chave in mapa:\n"
        "    print(mapa[chave])\n"
        "    sys.exit(0)\n"
        "sys.exit(1)\n",
    )
    return script


def _preparar_core_para_python(tmp_path: Path, porta_dir: Path, py_porta: Path) -> Path:
    """Usa `porta_dir` direto se `py_porta` já importa `mcp.types`; senão cria espelho com stub mínimo."""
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
    sonda_bot = subprocess.run(
        [str(py_porta), "-c", "import porta.bot"],
        env={**os.environ, "PYTHONPATH": str(core_teste)},
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    if sonda_bot.returncode != 0:
        ult = (sonda_bot.stderr or sonda_bot.stdout).strip().splitlines()[-1:] or [""]
        pytest.fail(f"import porta.bot falhou: {ult[0][:220]}", pytrace=False)
    return core_teste


def _instalar_shim_systemd_se_necessario(tmp_path: Path) -> Path | None:
    """Usa systemd-run --user real quando disponível; em contêiner sem barramento, roda o worker por subprocesso."""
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
        stub_dir = Path({str(tmp_path / "stub_porta_deps")!r})
        if stub_dir.is_dir():
            pp = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = f"{{pp}}:{{stub_dir}}" if pp else str(stub_dir)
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


def _despachar_guarda(
    tmp_path: Path,
    *,
    caminho_alterado: str,
    incluir_teste: bool,
    chaves_fichas: list[str],
    fichario: dict[str, Any],
    hoje: str = "2026-11-30",
    resultados_casos: dict[str, bool] | None = None,
    atrasos_s: dict[str, float] | None = None,
    paciencia_s: float = 5.0,
    executor_mudo: bool = False,
) -> tuple[subprocess.CompletedProcess[str], list[dict[str, Any]], Path, str]:
    release_dir, porta_dir_real, py_porta = _resolver_release_e_porta()
    porta_dir = _preparar_core_para_python(tmp_path, porta_dir_real, py_porta)
    repo_dir, sha_main, sha_head = _criar_repo_git_candidato(
        tmp_path,
        caminho_alterado=caminho_alterado,
        incluir_teste=incluir_teste,
    )
    harness_dir = tmp_path / "harness_teste"
    instancia_dir = tmp_path / "instancia"
    instancia_dir.mkdir(parents=True, exist_ok=True)
    log_path = tmp_path / "chamadas.jsonl"
    acervo_script = _instalar_acervo_cobertura(tmp_path)

    _compilar_pipeline_em(harness_dir, sha_head[:7])
    _instalar_duble_dev(harness_dir, log_path, sha_head)

    cenario_json = tmp_path / "cenario.json"
    cenario_json.write_text(
        json.dumps(
            {
                "acervo_script": str(acervo_script),
                "repo_dir": str(repo_dir),
                "sha": sha_head,
                "sha_main": sha_main,
                "hoje": hoje,
                "chaves_fichas": chaves_fichas,
                "fichario": fichario,
                "resultados_casos": resultados_casos or {},
                "atrasos_s": atrasos_s or {},
                "paciencia_s": paciencia_s,
                "executor_mudo": executor_mudo,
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
        [str(BIN_OPS), "despachar", "pipeline", "guarda-sincronizacao", "--json"],
        input=json.dumps({"repositorio": "platafirma-harness", "card": "4508"}),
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
    return proc, chamadas, instancia_dir, sha_head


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


def _fichario_componente_coberto() -> dict[str, Any]:
    comp = {
        "chave": "componente:mod-demo",
        "classe": "componente",
        "dados": {"caminho": "lib/mod_demo.py"},
        "ligacoes": {"saida": {"versiona-se-em": ["repositorio:platafirma-harness"]}},
    }
    teste = {
        "chave": "teste:mod-demo",
        "classe": "teste",
        "dados": {"tipo-de-teste": ["comportamento"]},
        "ligacoes": {"saida": {"trata-de": ["componente:mod-demo"]}},
    }
    return {
        "fichas": {"componente:mod-demo": comp, "teste:mod-demo": teste},
        "componentes": [comp],
        "testes": [teste],
    }


def _fichario_componente_legado_sem_teste() -> dict[str, Any]:
    comp = {
        "chave": "componente:legado",
        "classe": "componente",
        "dados": {"caminho": "lib/legado.py"},
        "ligacoes": {"saida": {"versiona-se-em": ["repositorio:platafirma-harness"]}},
    }
    return {
        "fichas": {"componente:legado": comp},
        "componentes": [comp],
        "testes": [],
    }


def test_compilacao_e_invariantes_pipeline_guarda_sincronizacao(tmp_path: Path) -> None:
    compilado_path = _compilar_pipeline_em(tmp_path / "arvore", "bccbd08")
    dados = yaml.safe_load(compilado_path.read_text(encoding="utf-8"))

    assert dados["versao_esquema"] == 2
    assert dados["pipeline"] == "guarda-sincronizacao"
    assert dados["entra_por"] == "ops"
    assert dados["cache_vereditos"] == "por_arvore"

    insts = {i["id"]: i for i in dados["instrucoes"]}
    assert list(insts.keys()) == ["sincronizar", "base"]

    sinc = insts["sincronizar"]
    assert sinc["verbo"] == "dev"
    assert sinc["ato"] == "sincronizar"
    assert sinc["saidas"] == ["sha"]
    assert sinc["tempo_maximo"] == TEMPO_MAX_SINCRONIZAR_S
    assert sinc["volta"] == "nenhuma"
    assert len(sinc["guardas"]) == 1

    guarda = sinc["guardas"][0]
    assert guarda["id"] == "guarda-sincronizacao"
    assert guarda["verbo"] == "ops"
    assert guarda["servico"] == "motor:harness:suite-de-testes"
    assert guarda["reguas"] == ["gabarito:cobertura"]
    assert guarda["args"] == ["{sincronizar.sha}"]
    assert guarda["paciencia"] == PACIENCIA_YAML_S
    assert guarda["paciencia"] < sinc["tempo_maximo"]
    assert guarda["em_veredito"] == {
        "sim": "segue",
        "nao": "para",
        "nao-sei": "para",
        "nao-sei-na-catraca": "segue",
        "escape": "segue",
    }

    base = insts["base"]
    assert base["verbo"] == "dev"
    assert base["ato"] == "base"
    assert "{sincronizar.sha}" in base["args"]
    assert not base.get("guardas")


def test_guarda_aprovada_segue_para_base_com_sha_sincronizado(tmp_path: Path) -> None:
    proc, chamadas, _inst, sha = _despachar_guarda(
        tmp_path,
        caminho_alterado="lib/mod_demo.py",
        incluir_teste=True,
        chaves_fichas=["teste:mod-demo"],
        fichario=_fichario_componente_coberto(),
    )

    assert proc.returncode == SAIDA_OK, f"rc={proc.returncode} stdout={proc.stdout} stderr={proc.stderr}"
    atos_dev = [(c["ato"], c["args"]) for c in chamadas if c["verbo"] == "dev"]
    assert [a for a, _ in atos_dev] == ["sincronizar", "base"]
    assert sha in atos_dev[1][1]
    chamadas_ops = [c["args"] for c in chamadas if c["verbo"] == "ops"]
    assert chamadas_ops and sha in chamadas_ops[0]


def test_caso_reprovado_para_com_guarda_recusou_e_proximo(tmp_path: Path) -> None:
    proc, chamadas, _inst, sha = _despachar_guarda(
        tmp_path,
        caminho_alterado="lib/mod_demo.py",
        incluir_teste=True,
        chaves_fichas=["teste:mod-demo"],
        fichario=_fichario_componente_coberto(),
        resultados_casos={"tests/test_mod_demo.py::test_reprova": False},
    )

    assert proc.returncode == SAIDA_USO, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    dados = _decodificar_saida(proc)
    erro = dados.get("erro") or {}
    assert erro.get("codigo") == "guarda-recusou"
    assert "ops verificar" in str(erro.get("proximo") or "")
    assert sha in str(erro.get("proximo") or "")
    apontamentos = (erro.get("parada") or {}).get("apontamentos") or []
    assert any("test_reprova" in json.dumps(a, ensure_ascii=False) for a in apontamentos)
    assert all(c.get("ato") != "base" for c in chamadas if c["verbo"] == "dev")


def test_paciencia_esgotada_devolve_nao_com_casos_mais_lentos_fora_do_cache(tmp_path: Path) -> None:
    proc, chamadas, instancia_dir, _sha = _despachar_guarda(
        tmp_path,
        caminho_alterado="lib/mod_demo.py",
        incluir_teste=True,
        chaves_fichas=["teste:mod-demo"],
        fichario=_fichario_componente_coberto(),
        atrasos_s={
            "tests/test_mod_demo.py::test_caso_rapido": 0.005,
            "tests/test_mod_demo.py::test_caso_lento": 0.08,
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
        "test_caso_lento" in json.dumps(a, ensure_ascii=False)
        and "s" in str(a.get("exigencia") or "")
        for a in apontamentos
    )
    assert all(c.get("ato") != "base" for c in chamadas if c["verbo"] == "dev")
    cache_dir = instancia_dir / "var" / "lib" / "despachar" / "cache-vereditos"
    arquivos_cache = list(cache_dir.glob("*.json")) if cache_dir.is_dir() else []
    assert arquivos_cache == []


def test_componente_legado_sem_teste_segue_na_catraca_e_barra_apos_data_fim(tmp_path: Path) -> None:
    proc_antes, chamadas_antes, _inst_a, sha_a = _despachar_guarda(
        tmp_path / "antes_catraca",
        caminho_alterado="lib/legado.py",
        incluir_teste=False,
        chaves_fichas=[],
        fichario=_fichario_componente_legado_sem_teste(),
        hoje="2026-11-30",
    )
    assert proc_antes.returncode == SAIDA_OK, f"stdout={proc_antes.stdout}\nstderr={proc_antes.stderr}"
    atos_antes = [(c["ato"], c["args"]) for c in chamadas_antes if c["verbo"] == "dev"]
    assert [a for a, _ in atos_antes] == ["sincronizar", "base"]
    assert sha_a in atos_antes[1][1]

    proc_depois, chamadas_depois, _inst_d, _sha_d = _despachar_guarda(
        tmp_path / "apos_catraca",
        caminho_alterado="lib/legado.py",
        incluir_teste=False,
        chaves_fichas=[],
        fichario=_fichario_componente_legado_sem_teste(),
        hoje="2027-01-05",
    )
    assert proc_depois.returncode in (SAIDA_DEPENDENCIA, SAIDA_USO), f"stdout={proc_depois.stdout}\nstderr={proc_depois.stderr}"
    dados_depois = _decodificar_saida(proc_depois)
    assert (dados_depois.get("erro") or {}).get("codigo") == "guarda-inconclusiva"
    assert all(c.get("ato") != "base" for c in chamadas_depois if c["verbo"] == "dev")


def test_executor_mudo_para_com_saida_3_e_guarda_indisponivel(tmp_path: Path) -> None:
    proc, chamadas, _inst, _sha = _despachar_guarda(
        tmp_path,
        caminho_alterado="lib/mod_demo.py",
        incluir_teste=True,
        chaves_fichas=["teste:mod-demo"],
        fichario=_fichario_componente_coberto(),
        executor_mudo=True,
    )

    assert proc.returncode == SAIDA_DEPENDENCIA, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    dados = _decodificar_saida(proc)
    erro = dados.get("erro") or {}
    assert erro.get("codigo") == "guarda-indisponivel"
    efeito = (erro.get("parada") or {}).get("efeito_parcial") or {}
    assert efeito.get("repetir_com_mesmo_pedido") is True
    assert all(c.get("ato") != "base" for c in chamadas if c["verbo"] == "dev")
