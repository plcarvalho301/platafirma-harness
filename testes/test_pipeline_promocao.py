# componente: componente:verbo-ops
"""test_pipeline_promocao — prova ponta a ponta do pipeline da promoção na bancada (card #4506).

Cobre em ambiente hermético (sem derrubar produção nem tocar rede externa):
- compilação real de registro/pipelines/fontes/promocao.yaml contra pipeline.schema.json e porta.yaml;
- troca concluída via ops promover (com chave ligada): montar -> guarda-release -> subir-desenvolvimento ->
  guarda-promocao -> trocar, nesta ordem, current atualizado e evento fim-da-troca concluida lido por ops ler execucao;
- recusa da guarda da release dentro da esteira: para com guarda-recusou, guarda:guarda-release em onde,
  parada de dentro em causa e current intacto;
- convergência parcial parando no meio: sair 5 com troca-parcial e evento troca-parcial, e repetição do
  mesmo pedido retomando do passo/stack pendente sem abrir outra promoção;
- promoção fora da esteira rodando o mesmo pipeline;
- chave ausente por padrão, PF_PIPELINE_PROMOCAO=0 forçando desligado e remoção da chave pela conta do agente
  mantendo ops promover pelo caminho padrão sem despachar pipeline:promocao.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import textwrap
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

HARNESS_ROOT = Path(__file__).resolve().parents[1]
PIPELINE_SRC = HARNESS_ROOT / "registro" / "pipelines" / "fontes" / "promocao.yaml"
ESQUEMA_PIPELINE = HARNESS_ROOT / "registro" / "esquemas" / "pipeline.schema.json"
PORTA_YAML = HARNESS_ROOT / "registro" / "porta.yaml"

if str(HARNESS_ROOT / "lib") not in sys.path:
    sys.path.insert(0, str(HARNESS_ROOT / "lib"))

from pipelines import gerar as pipelines_gerar  # noqa: E402

SAIDA_OK = 0
SAIDA_USO = 2
SAIDA_INDETERMINAVEL = 5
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
      - id: permite-teste-4506
        efeito: permite
        motivo: teste pipeline promocao 4506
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

_PIPELINE_ESTEIRA_ANINHADA = textwrap.dedent(
    """\
    versao_esquema: 2
    pipeline: esteira-teste
    entra_por: ops
    parametros:
      - nome: stack
        tipo: texto
        obrigatorio: true
      - nome: sha
        tipo: texto
        obrigatorio: true
    tempo_maximo: 600
    cache_vereditos: nenhum
    instrucoes:
      - id: promover
        verbo: ops
        ato: promover
        substrato: "release:{stack}:{sha}"
        args:
          - arvore-da-release
          - "release:{stack}:{sha}"
        tempo_maximo: 300
        em_saida:
          "0": segue
          "1": para
          "2": para
          "3": para
          "4": para
          "5": para
        volta: nenhuma
    """
)


@dataclass(frozen=True)
class AmbientePromocao:
    harness_dir: Path
    rel_raiz: Path
    inst_dir: Path
    env: dict[str, str]
    log_path: Path
    chave_pipeline: Path
    ops_bin: Path


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    return proc.stdout.strip()


def _instalar_script(caminho: Path, corpo: str) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(corpo, encoding="utf-8", newline="\n")
    caminho.chmod(caminho.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _resolver_release_e_porta() -> tuple[Path, Path, Path]:
    release_dir = Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"))
    porta_env = (os.environ.get("PF_PORTA_DIR") or "").strip()
    porta_dir = Path(porta_env) if porta_env else (release_dir / "porta")
    if not porta_env and not (porta_dir / "porta" / "despachar" / "entrada.py").is_file():
        padrao = Path("/opt/platafirma/current")
        if (padrao / "porta" / "porta" / "despachar" / "entrada.py").is_file():
            release_dir = padrao
            porta_dir = padrao / "porta"
    assert (porta_dir / "porta" / "despachar" / "entrada.py").is_file(), f"porta ausente em {porta_dir}"
    candidatos_py = [
        release_dir / "venv" / "porta" / "bin" / "python",
        *sorted((release_dir.parent / "venv").glob("porta-*/bin/python")),
    ]
    py_porta = next((p for p in candidatos_py if p.is_file()), Path(sys.executable))
    return release_dir, porta_dir, py_porta


def _preparar_porta_para_python(tmp_path: Path, porta_dir: Path, py_porta: Path) -> Path:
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

    core_teste = tmp_path / "stub_porta_deps"
    core_teste.mkdir(parents=True, exist_ok=True)
    for entrada in porta_dir.iterdir():
        dest = core_teste / entrada.name
        if not dest.exists() and not dest.is_symlink():
            dest.symlink_to(entrada)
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
        "class BaseHTTPMiddleware:\n    pass\n", encoding="utf-8"
    )
    (core_teste / "starlette" / "requests.py").write_text("class Request:\n    pass\n", encoding="utf-8")
    (core_teste / "starlette" / "responses.py").write_text(
        "class Response:\n    pass\nclass HTMLResponse(Response):\n    pass\n"
        "class JSONResponse(Response):\n    pass\n",
        encoding="utf-8",
    )
    (core_teste / "anyio.py").write_text("pass\n", encoding="utf-8")
    return core_teste


def _instalar_shim_systemd(tmp_path: Path) -> Path:
    bin_sys = tmp_path / "bin_sys"
    bin_sys.mkdir(parents=True, exist_ok=True)
    _instalar_script(
        bin_sys / "systemd-run",
        textwrap.dedent(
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
            proc = subprocess.run(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
            if stdout_path is not None:
                stdout_path.parent.mkdir(parents=True, exist_ok=True)
                stdout_path.write_text(proc.stdout, encoding="utf-8")
            if stderr_path is not None:
                stderr_path.parent.mkdir(parents=True, exist_ok=True)
                stderr_path.write_text(proc.stderr, encoding="utf-8")
            if log_path is not None:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                ts = datetime.now(timezone.utc).isoformat()
                res = "success" if proc.returncode == 0 else "exit-code"
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(f"# fim={{ts}} result={{res}} status={{proc.returncode}}\\n")
            sys.exit(0)
            """
        ),
    )

    _instalar_script(
        bin_sys / "systemctl",
        textwrap.dedent(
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
        ),
    )
    _instalar_script(
        bin_sys / "python3",
        f'#!/usr/bin/env bash\nexec "{sys.executable}" "$@"\n',
    )
    if shutil.which("jq") is None:
        _instalar_script(
            bin_sys / "jq",
            textwrap.dedent(
                f"""\
                #!{sys.executable}
                import json, sys
                args = sys.argv[1:]
                chave = ""
                arq = ""
                i = 0
                while i < len(args):
                    if args[i] == "--arg" and i + 2 < len(args):
                        if args[i + 1] == "f":
                            chave = args[i + 2]
                        i += 3
                        continue
                    if not args[i].startswith("-"):
                        arq = args[i]
                    i += 1
                dados = json.loads(open(arq, encoding="utf-8").read()) if arq else {{}}
                fams = dados.get("familias", dados) if isinstance(dados, dict) else {{}}
                val = fams.get(chave) if isinstance(fams, dict) else None
                if isinstance(val, str):
                    print(val)
                """
            ),
        )
    return bin_sys


def _criar_origem_e_release(
    tmp_path: Path,
    *,
    familia: str,
    stacks_info: list[dict[str, Any]],
) -> tuple[Path, Path, str, str, str]:
    origem = tmp_path / f"origem-{familia}"
    origem.mkdir(parents=True, exist_ok=True)
    _git(origem, "init", "-b", "main")
    _git(origem, "config", "user.name", "Teste 4506")
    _git(origem, "config", "user.email", "teste4506@platafirma.local")

    (origem / "README.md").write_text("# v1\n", encoding="utf-8")
    _git(origem, "add", "-A")
    _git(origem, "commit", "-m", "base: v1 na main (#4506)")
    sha_v1 = _git(origem, "rev-parse", "HEAD")

    (origem / "README.md").write_text("# v2\n", encoding="utf-8")
    _git(origem, "add", "-A")
    _git(origem, "commit", "-m", "feat: v2 na main (#4506)")
    sha_v2 = _git(origem, "rev-parse", "HEAD")

    (origem / "README.md").write_text("# v3\n", encoding="utf-8")
    _git(origem, "add", "-A")
    _git(origem, "commit", "-m", "feat: v3 na main (#4506)")
    sha_v3 = _git(origem, "rev-parse", "HEAD")

    rel_raiz = tmp_path / "release_raiz"
    dir_fam = rel_raiz / familia
    dir_fam.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "clone", "--bare", "--quiet", str(origem), str(dir_fam / ".repo.git")],
        check=True,
        timeout=15,
    )
    subprocess.run(
        [
            "git",
            "--git-dir",
            str(dir_fam / ".repo.git"),
            "fetch",
            "-q",
            "origin",
            "+refs/heads/*:refs/remotes/origin/*",
        ],
        check=True,
        timeout=15,
    )
    arvore_v1 = dir_fam / sha_v1
    subprocess.run(
        ["git", "--git-dir", str(dir_fam / ".repo.git"), "worktree", "add", "-q", "--detach", str(arvore_v1), sha_v1],
        check=True,
        timeout=15,
    )
    for raiz_w, dirs_w, arqs_w in os.walk(arvore_v1, topdown=False):
        for arq_w in arqs_w:
            p = Path(raiz_w) / arq_w
            if not p.is_symlink():
                p.chmod(p.stat().st_mode & ~0o222)
        for d_w in dirs_w:
            p = Path(raiz_w) / d_w
            if not p.is_symlink():
                p.chmod(p.stat().st_mode & ~0o222)
    arvore_v1.chmod(arvore_v1.stat().st_mode & ~0o222)
    (dir_fam / "current").symlink_to(sha_v1)

    proj = rel_raiz / "projecoes" / "current"
    proj.mkdir(parents=True, exist_ok=True)
    (proj / "familias.json").write_text(
        json.dumps(
            {
                "procedencia": {"versao_formato": 1},
                "familias": {familia: str(origem)},
            }
        ),
        encoding="utf-8",
    )
    (proj / "stacks.json").write_text(
        json.dumps(
            {
                "procedencia": {"versao_formato": 1},
                "stacks": stacks_info,
            }
        ),
        encoding="utf-8",
    )
    (proj / "terceiros.json").write_text(
        json.dumps(
            {
                "procedencia": {"versao_formato": 1},
                "terceiros": [],
            }
        ),
        encoding="utf-8",
    )
    return rel_raiz, proj, sha_v1, sha_v2, sha_v3


def _preparar_ambiente(
    tmp_path: Path,
    *,
    familia: str,
    stacks_info: list[dict[str, Any]],
    compilar_promocao: bool = True,
    incluir_esteira: bool = False,
    guardas_cfg: Mapping[str, Any] | None = None,
    stacks_cfg: Mapping[str, Any] | None = None,
    ativar_chave: bool = True,
) -> tuple[AmbientePromocao, str, str, str]:
    release_dir, porta_dir_real, py_porta = _resolver_release_e_porta()
    porta_dir = _preparar_porta_para_python(tmp_path, porta_dir_real, py_porta)
    rel_raiz, proj_dir, sha_v1, sha_v2, sha_v3 = _criar_origem_e_release(
        tmp_path,
        familia=familia,
        stacks_info=stacks_info,
    )

    harness_dir = tmp_path / "harness_teste"
    (harness_dir / "bin" / "_release").mkdir(parents=True, exist_ok=True)
    (harness_dir / "registro" / "esquemas").mkdir(parents=True, exist_ok=True)
    (harness_dir / "registro" / "pipelines" / "fontes").mkdir(parents=True, exist_ok=True)

    (harness_dir / "bin" / "_ops").symlink_to(HARNESS_ROOT / "bin" / "_ops")
    (harness_dir / "bin" / "_release" / "registro.py").symlink_to(HARNESS_ROOT / "bin" / "_release" / "registro.py")
    (harness_dir / "lib").symlink_to(HARNESS_ROOT / "lib")
    (harness_dir / "registro" / "verbos").symlink_to(HARNESS_ROOT / "registro" / "verbos")
    shutil.copy2(HARNESS_ROOT / "bin" / "ops", harness_dir / "bin" / "ops-real")
    (harness_dir / "bin" / "ops-real").chmod(0o755)
    shutil.copy2(ESQUEMA_PIPELINE, harness_dir / "registro" / "esquemas" / "pipeline.schema.json")
    shutil.copy2(PORTA_YAML, harness_dir / "registro" / "porta.yaml")

    venvs_vazio = tmp_path / "venvs_vazio.json"
    venvs_vazio.write_text(json.dumps({"repositorios": {}}), encoding="utf-8")

    if compilar_promocao:
        shutil.copy2(PIPELINE_SRC, harness_dir / "registro" / "pipelines" / "fontes" / "promocao.yaml")
        pipelines_ficha: dict[str, dict[str, Any]] = {
            "promocao": {
                "chave": "pipeline:promocao",
                "ligacoes": {"saida": {"entra-por": ["interface-de-verbo:ops"]}},
            },
        }
        configs_ficha: dict[str, dict[str, Any]] = {
            "promocao": {
                "chave": "configuracao:promocao",
                "caminho": "registro/pipelines/fontes/promocao.yaml",
            }
        }
        if incluir_esteira:
            (harness_dir / "registro" / "pipelines" / "fontes" / "esteira-teste.yaml").write_text(
                _PIPELINE_ESTEIRA_ANINHADA,
                encoding="utf-8",
            )
            pipelines_ficha["esteira-teste"] = {
                "chave": "pipeline:esteira-teste",
                "ligacoes": {"saida": {"entra-por": ["interface-de-verbo:ops"]}},
            }
            configs_ficha["esteira-teste"] = {
                "chave": "configuracao:esteira-teste",
                "caminho": "registro/pipelines/fontes/esteira-teste.yaml",
            }
        artefatos = pipelines_gerar.compilar_pipelines(
            arvore=harness_dir,
            sha=sha_v2[:7],
            consultar_fichario=lambda: ("fornada-4506", pipelines_ficha, configs_ficha),
        )
        assert any(a.slug == "promocao" for a in artefatos)

    inst_dir = tmp_path / "instancia"
    inst_dir.mkdir(parents=True, exist_ok=True)
    pontos_dir = inst_dir / "var" / "release"
    pontos_dir.mkdir(parents=True, exist_ok=True)
    chave_pipeline = pontos_dir / "pipeline-promocao.ativo"
    if ativar_chave:
        chave_pipeline.write_text("ativo-teste-4506\n", encoding="utf-8")

    log_path = tmp_path / "chamadas.jsonl"
    cenario_json = tmp_path / "cenario.json"
    estado_stacks_json = tmp_path / "estado_stacks.json"
    estado_stacks_json.write_text(json.dumps({"tentativas": {}}), encoding="utf-8")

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
        if not (porta_dir / "acesso").exists():
            (porta_dir / "acesso").symlink_to(pdp_dir)
        if not (release_teste / "core").exists():
            (release_teste / "core").symlink_to(porta_dir)

    bin_sys = _instalar_shim_systemd(tmp_path)

    env_base: dict[str, str] = {
        "PLATAFIRMA_RELEASE": str(release_teste),
        "PLATAFIRMA_INSTANCIA": str(inst_dir),
        "PF_RELEASE_RAIZ": str(rel_raiz),
        "PF_HARNESS_DIR": str(harness_dir),
        "PF_PORTA_DIR": str(porta_dir),
        "PF_CORE_DIR": str(porta_dir),
        "PF_PORTA_PYTHON": str(py_porta),
        "PF_OPS_PYTHON": sys.executable,
        "PF_PORTA_YAML": str(harness_dir / "registro" / "porta.yaml"),
        "PF_PROJECOES_DIR": str(rel_raiz / "projecoes"),
        "PLATAFIRMA_FAMILIAS": str(proj_dir / "familias.json"),
        "PLATAFIRMA_TOPOLOGIA": str(proj_dir / "stacks.json"),
        "PLATAFIRMA_VENVS": str(venvs_vazio),
        "PF_PROJECOES_DESLIGADO": "1",
        "PF_RELEASE_PORTA": "0",
        "PF_RELEASE_EXPURGO_DOCKER": "0",
        "PF_PORTA_DEV": "0",
        "PDP_DIR": str(pdp_dir),
        "PF_CADEIRA": "ti",
        "PF_SUJEITO": SUJEITO_TESTE,
        "PF_SESSAO": "-",
        "OPS_LOG_DIR": str(inst_dir / "var" / "log" / "ops"),
        "TMPDIR": str(tmp_path),
        "PATH": f"{bin_sys}:{os.environ.get('PATH', '/usr/bin:/bin')}",
    }

    cenario_json.write_text(
        json.dumps(
            {
                "guardas": dict(guardas_cfg or {}),
                "stacks": dict(stacks_cfg or {}),
                "env": env_base,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    _instalar_script(
        harness_dir / "bin" / "_release" / "stack",
        textwrap.dedent(
            f"""\
            #!{sys.executable}
            import json, sys
            from pathlib import Path

            LOG_PATH = Path({str(log_path)!r})
            CENARIO = json.loads(Path({str(cenario_json)!r}).read_text(encoding="utf-8"))
            ESTADO_PATH = Path({str(estado_stacks_json)!r})

            acao = sys.argv[1] if len(sys.argv) > 1 else ""
            stack = sys.argv[2] if len(sys.argv) > 2 else ""
            sha = sys.argv[3] if len(sys.argv) > 3 else ""

            def registrar(extra=None):
                item = {{"verbo": "stack-ajudante", "acao": acao, "stack": stack, "sha": sha}}
                if extra:
                    item.update(extra)
                with LOG_PATH.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(item, ensure_ascii=False) + "\\n")

            if acao == "tem-declaracao-dev":
                sys.exit(1)

            if acao == "promover":
                st = json.loads(ESTADO_PATH.read_text(encoding="utf-8"))
                tentativas = st.setdefault("tentativas", {{}})
                n = int(tentativas.get(stack, 0)) + 1
                tentativas[stack] = n
                ESTADO_PATH.write_text(json.dumps(st), encoding="utf-8")

                cfg_st = (CENARIO.get("stacks") or {{}}).get(stack) or {{}}
                falhar_tentativas = set(cfg_st.get("falhar_tentativas") or [])
                if n in falhar_tentativas:
                    registrar({{"rc": 5, "tentativa": n}})
                    sys.stderr.write(f"stack {{stack}} falhou na tentativa {{n}}\\n")
                    sys.exit(5)
                registrar({{"rc": 0, "tentativa": n}})
                print(f"stack {{stack}} promovida em {{sha[:7]}}")
                sys.exit(0)

            registrar({{"rc": 0}})
            sys.exit(0)
            """
        ),
    )

    _instalar_script(
        harness_dir / "bin" / "ops",
        textwrap.dedent(
            f"""\
            #!{sys.executable}
            import json, os, subprocess, sys
            from pathlib import Path

            OPS_REAL = Path({str(harness_dir / "bin" / "ops-real")!r})
            LOG_PATH = Path({str(log_path)!r})
            CENARIO = json.loads(Path({str(cenario_json)!r}).read_text(encoding="utf-8"))

            for k, v in (CENARIO.get("env") or {{}}).items():
                if k in ("PATH", "TMPDIR"):
                    os.environ[k] = str(v)
                else:
                    os.environ.setdefault(k, str(v))

            args = sys.argv[1:]
            ato = args[0] if args else ""

            def registrar(extra=None):
                item = {{"ato": ato, "args": args[1:]}}
                if extra:
                    item.update(extra)
                with LOG_PATH.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(item, ensure_ascii=False) + "\\n")

            if ato == "subir":
                registrar({{"rc": 0}})
                print(json.dumps({{"subiu_dev": True, "args": args[1:]}}, ensure_ascii=False))
                sys.exit(0)

            if ato == "verificar":
                reguas = []
                for idx, tok in enumerate(args):
                    if tok == "--regua" and idx + 1 < len(args):
                        reguas.append(args[idx + 1])
                regua = reguas[0] if reguas else ""
                guardas = CENARIO.get("guardas") or {{}}
                if regua == "gabarito:release":
                    cfg_g = guardas.get("guarda-release") or {{"resultado": "sim"}}
                    motor = "servico:harness:lint"
                    item_ap = "RL2"
                else:
                    cfg_g = guardas.get("guarda-promocao") or {{"resultado": "sim"}}
                    motor = "motor:harness:suite-de-testes"
                    item_ap = "CB4"
                resultado = str(cfg_g.get("resultado") or "sim")
                aponts = []
                if resultado != "sim":
                    aponts = [
                        {{
                            "item": item_ap,
                            "alvo": args[2] if len(args) > 2 else "release",
                            "lugar": "arvore-da-release",
                            "exigencia": f"regra {{regua}} exigida",
                            "severidade": "bloqueante",
                            "cura": f"corrija {{item_ap}} e tente novamente",
                        }}
                    ]
                payload = {{
                    "versao_contrato": 1,
                    "veredito": {{
                        "resultado": resultado,
                        "constatacao": "conforme" if resultado == "sim" else "divergente",
                        "modo": "enquadrou",
                        "quesito": regua,
                        "chave": f"teste4506|{{motor}}|{{regua}}|casa:harness",
                        "motor": motor,
                    }},
                    "apontamentos": aponts,
                }}
                registrar({{"rc": 0, "regua": regua, "resultado": resultado}})
                print(json.dumps(payload, ensure_ascii=False))
                sys.exit(0)

            proc = subprocess.run(
                [str(OPS_REAL), *args],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )
            registrar({{"rc": proc.returncode}})
            sys.stdout.write(proc.stdout)
            sys.stderr.write(proc.stderr)
            sys.exit(proc.returncode)
            """
        ),
    )

    env_final = dict(os.environ)
    env_final.update(env_base)
    return (
        AmbientePromocao(
            harness_dir=harness_dir,
            rel_raiz=rel_raiz,
            inst_dir=inst_dir,
            env=env_final,
            log_path=log_path,
            chave_pipeline=chave_pipeline,
            ops_bin=harness_dir / "bin" / "ops",
        ),
        sha_v1,
        sha_v2,
        sha_v3,
    )


def _ler_chamadas(log_path: Path) -> list[dict[str, Any]]:
    if not log_path.is_file():
        return []
    return [json.loads(ln) for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _decodificar_json(proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    for texto in (proc.stdout, proc.stderr):
        linhas = [ln.strip() for ln in texto.splitlines() if ln.strip()]
        if linhas:
            try:
                obj = json.loads(linhas[-1])
                if isinstance(obj, dict):
                    return obj
            except ValueError:
                continue
    return {}


def _ler_eventos_fim_troca(inst_dir: Path) -> list[dict[str, Any]]:
    ops_dir = inst_dir / "var" / "log" / "ops"
    eventos: list[dict[str, Any]] = []
    if not ops_dir.is_dir():
        return eventos
    for arq in sorted(ops_dir.glob("ops-*.jsonl")):
        for ln in arq.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            reg = json.loads(ln)
            if reg.get("evento") == "execucao" and reg.get("alvo_classe") == "fim-da-troca":
                eventos.append(reg)
    return eventos


def test_compilacao_real_e_troca_concluida_com_duas_guardas(tmp_path: Path) -> None:
    """Compila promocao.yaml real; com as duas guardas abrindo, roda montar->subir->trocar e emite concluida."""
    amb, _sha_v1, sha_v2, _sha_v3 = _preparar_ambiente(
        tmp_path,
        familia="platafirma-app",
        stacks_info=[{"slug": "app", "repo": "platafirma-app", "reversao": {"via": "release"}}],
    )

    compilado = yaml.safe_load((amb.harness_dir / "registro" / "pipelines" / "promocao.yaml").read_text(encoding="utf-8"))
    assert compilado["pipeline"] == "promocao"
    assert compilado["entra_por"] == "ops"
    assert [i["id"] for i in compilado["instrucoes"]] == ["montar", "subir-desenvolvimento", "trocar"]
    assert all(i["em_saida"]["4"] == "para" for i in compilado["instrucoes"])
    assert compilado["instrucoes"][2]["volta"] == "nenhuma"

    proc = subprocess.run(
        [str(amb.ops_bin), "promover", "arvore-da-release", f"release:app:{sha_v2}", "--json"],
        capture_output=True,
        text=True,
        timeout=60,
        env=amb.env,
        check=False,
    )
    assert proc.returncode == SAIDA_OK, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert os.readlink(amb.rel_raiz / "platafirma-app" / "current") == sha_v2
    assert not (amb.rel_raiz / "platafirma-app" / "anterior").exists()

    chamadas = _ler_chamadas(amb.log_path)
    ordem = [
        (
            "montar"
            if c.get("ato") == "promover" and "--etapa" in c.get("args", []) and "montar" in c.get("args", [])
            else "trocar"
            if c.get("ato") == "promover" and "--etapa" in c.get("args", []) and "trocar" in c.get("args", [])
            else "subir-desenvolvimento"
            if c.get("ato") == "subir"
            else f"guarda:{c.get('regua')}"
            if c.get("ato") == "verificar"
            else None
        )
        for c in chamadas
    ]
    sequencia = [et for et in ordem if et is not None]
    assert sequencia == [
        "montar",
        "guarda:gabarito:release",
        "subir-desenvolvimento",
        "guarda:gabarito:cobertura",
        "trocar",
    ], f"sequencia={sequencia}"

    subidas = [c for c in chamadas if c.get("ato") == "subir"]
    assert subidas and sha_v2 in subidas[0]["args"]

    eventos = _ler_eventos_fim_troca(amb.inst_dir)
    assert len(eventos) == 1
    exec_id_troca = eventos[0]["execucao_id"]
    leitura = subprocess.run(
        [str(amb.ops_bin), "ler", "execucao", exec_id_troca, "--json"],
        capture_output=True,
        text=True,
        timeout=15,
        env=amb.env,
        check=False,
    )
    assert leitura.returncode == SAIDA_OK, f"stdout={leitura.stdout}\nstderr={leitura.stderr}"
    dado_ev = json.loads(leitura.stdout)
    assert dado_ev["release"] == f"release:app:{sha_v2}"
    assert dado_ev["desfecho"] == "concluida"
    assert dado_ev["estado"] == "concluida"
    assert dado_ev["exit_code"] == SAIDA_OK


def test_recusa_guarda_release_dentro_da_esteira_sobe_como_causa_sem_tocar_current(tmp_path: Path) -> None:
    """Dentro da esteira, recusa da guarda-release para com guarda-recusou, guarda:guarda-release em onde e causa."""
    amb, sha_v1, sha_v2, _sha_v3 = _preparar_ambiente(
        tmp_path,
        familia="platafirma-app",
        stacks_info=[{"slug": "app", "repo": "platafirma-app", "reversao": {"via": "release"}}],
        incluir_esteira=True,
        guardas_cfg={"guarda-release": {"resultado": "nao"}},
    )

    proc = subprocess.run(
        [
            str(amb.ops_bin),
            "despachar",
            "pipeline",
            "esteira-teste",
            "--param",
            "stack=app",
            "--param",
            f"sha={sha_v2}",
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        env=amb.env,
        check=False,
    )
    assert proc.returncode == SAIDA_USO, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    dados = _decodificar_json(proc)
    erro = dados.get("erro") or {}
    assert erro.get("codigo") == "guarda-recusou"
    parada = erro.get("parada") or {}
    assert (parada.get("guarda") or {}).get("id") == "guarda-release"
    causa = parada.get("causa") or {}
    assert "guarda:guarda-release" in str(causa.get("onde") or "")
    assert (causa.get("parada") or {}).get("pipeline") == "promocao"
    assert os.readlink(amb.rel_raiz / "platafirma-app" / "current") == sha_v1

    chamadas = _ler_chamadas(amb.log_path)
    assert not any(c.get("ato") == "subir" for c in chamadas)
    assert not _ler_eventos_fim_troca(amb.inst_dir)


def test_convergencia_parcial_sai_5_troca_parcial_e_retoma_mesmo_pedido(tmp_path: Path) -> None:
    """Stack recusada no meio sai 5 com troca-parcial e evento; repetir o mesmo pedido retoma só o pendente."""
    amb, _sha_v1, sha_v2, _sha_v3 = _preparar_ambiente(
        tmp_path,
        familia="platafirma-app",
        stacks_info=[
            {"slug": "app-a", "repo": "platafirma-app", "reversao": {"via": "release"}},
            {"slug": "app-b", "repo": "platafirma-app", "reversao": {"via": "release"}},
        ],
        stacks_cfg={"app-b": {"falhar_tentativas": [1]}},
    )

    proc1 = subprocess.run(
        [str(amb.ops_bin), "promover", "arvore-da-release", f"release:app-a:{sha_v2}", "--json"],
        capture_output=True,
        text=True,
        timeout=60,
        env=amb.env,
        check=False,
    )
    assert proc1.returncode == SAIDA_INDETERMINAVEL, f"stdout={proc1.stdout}\nstderr={proc1.stderr}"
    dados1 = _decodificar_json(proc1)
    assert (dados1.get("erro") or {}).get("codigo") == "troca-parcial"

    eventos1 = _ler_eventos_fim_troca(amb.inst_dir)
    assert len(eventos1) == 1
    leitura1 = subprocess.run(
        [str(amb.ops_bin), "ler", "execucao", eventos1[0]["execucao_id"], "--json"],
        capture_output=True,
        text=True,
        timeout=15,
        env=amb.env,
        check=False,
    )
    assert leitura1.returncode == SAIDA_OK
    dado_ev1 = json.loads(leitura1.stdout)
    assert dado_ev1["release"] == f"release:app-a:{sha_v2}"
    assert dado_ev1["desfecho"] == "troca-parcial"
    assert dado_ev1["exit_code"] == SAIDA_INDETERMINAVEL

    # Repete o mesmo pedido: montar e subir-desenvolvimento não rodam de novo, e só app-b converge.
    amb.log_path.unlink(missing_ok=True)
    proc2 = subprocess.run(
        [str(amb.ops_bin), "promover", "arvore-da-release", f"release:app-a:{sha_v2}", "--json"],
        capture_output=True,
        text=True,
        timeout=60,
        env=amb.env,
        check=False,
    )
    assert proc2.returncode == SAIDA_OK, f"stdout={proc2.stdout}\nstderr={proc2.stderr}"
    chamadas2 = _ler_chamadas(amb.log_path)
    assert not any(c.get("ato") == "promover" and "montar" in c.get("args", []) for c in chamadas2)
    assert not any(c.get("ato") == "subir" for c in chamadas2)
    stacks_rodadas_2 = [c["stack"] for c in chamadas2 if c.get("verbo") == "stack-ajudante" and c.get("acao") == "promover"]
    assert stacks_rodadas_2 == ["app-b"], f"stacks_rodadas_2={stacks_rodadas_2}"

    eventos2 = _ler_eventos_fim_troca(amb.inst_dir)
    assert len(eventos2) == 2
    assert eventos2[-1]["desfecho"] == "concluida"


def test_promocao_fora_da_esteira_roda_mesmo_pipeline(tmp_path: Path) -> None:
    """Promover revisão da main por fora da esteira (ex.: platafirma-casa) roda o mesmo pipeline:promocao."""
    amb, _sha_v1, sha_v2, _sha_v3 = _preparar_ambiente(
        tmp_path,
        familia="platafirma-casa",
        stacks_info=[],
    )
    proc = subprocess.run(
        [str(amb.ops_bin), "promover", "arvore-da-release", f"release:casa:{sha_v2}", "--json"],
        capture_output=True,
        text=True,
        timeout=60,
        env=amb.env,
        check=False,
    )
    assert proc.returncode == SAIDA_OK, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert os.readlink(amb.rel_raiz / "platafirma-casa" / "current") == sha_v2
    eventos = _ler_eventos_fim_troca(amb.inst_dir)
    assert len(eventos) == 1
    assert eventos[0]["release"] == f"release:casa:{sha_v2}"
    assert eventos[0]["desfecho"] == "concluida"


def test_chave_desligada_ou_env_zero_mantem_caminho_padrao_sem_despachar_pipeline(tmp_path: Path) -> None:
    """Sem chave (padrão) ou com PF_PIPELINE_PROMOCAO=0, ops promover segue cmd_promover sem despachar pipeline."""
    amb, _sha_v1, sha_v2, sha_v3 = _preparar_ambiente(
        tmp_path,
        familia="platafirma-casa",
        stacks_info=[],
        compilar_promocao=False,
        ativar_chave=False,
    )
    assert not amb.chave_pipeline.exists()

    # 1. Padrão (chave ausente e sem promocao.yaml compilado): roda cmd_promover direto.
    proc_padrao = subprocess.run(
        [str(amb.ops_bin), "promover", "arvore-da-release", f"release:casa:{sha_v2}"],
        capture_output=True,
        text=True,
        timeout=30,
        env=amb.env,
        check=False,
    )
    assert proc_padrao.returncode == SAIDA_OK, f"stdout={proc_padrao.stdout}\nstderr={proc_padrao.stderr}"
    assert os.readlink(amb.rel_raiz / "platafirma-casa" / "current") == sha_v2
    assert not _ler_eventos_fim_troca(amb.inst_dir)

    # 2. Chave presente + PF_PIPELINE_PROMOCAO=0: força desligado sem passar pela main (Política 0007).
    amb.chave_pipeline.write_text("ativo\n", encoding="utf-8")
    env_desligado = {**amb.env, "PF_PIPELINE_PROMOCAO": "0"}
    proc_env_zero = subprocess.run(
        [str(amb.ops_bin), "promover", "arvore-da-release", f"release:casa:{sha_v3}"],
        capture_output=True,
        text=True,
        timeout=30,
        env=env_desligado,
        check=False,
    )
    assert proc_env_zero.returncode == SAIDA_OK, f"stdout={proc_env_zero.stdout}\nstderr={proc_env_zero.stderr}"
    assert os.readlink(amb.rel_raiz / "platafirma-casa" / "current") == sha_v3
    assert not _ler_eventos_fim_troca(amb.inst_dir)

    # 3. Conta do agente apaga o arquivo de estado para desligar em definitivo.
    amb.chave_pipeline.unlink()
    assert not amb.chave_pipeline.exists()
