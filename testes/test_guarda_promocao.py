# componente: componente:suite
"""Prova ponta a ponta da guarda da promoção no pipeline compilado (#4512).

Exercita o pipeline real `testes/pipelines/guarda-promocao.yaml` compilado por
`lib/pipelines/gerar.py` e despachado por `bin/ops despachar` (motor de lote real
`porta.despachar.execucao`), acionando `lib/verificador:executar`, `lib/suite/promocao.py`,
`lib/suite/motor.py`, `lib/suite/executor.py` e `bin/_lint/esteira_cobertura.py`
com dublês apenas nas fronteiras externas (subida/troca, sondas de `exige`, relógio
e falhas injetadas na saída do processo `verificar`).
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

HARNESS_ROOT = Path(__file__).resolve().parents[1]
BIN_OPS = HARNESS_ROOT / "bin" / "ops"
ESQUEMA_PIPELINE = HARNESS_ROOT / "registro" / "esquemas" / "pipeline.schema.json"
PORTA_YAML = HARNESS_ROOT / "registro" / "porta.yaml"
VISTA_ALCANCE = HARNESS_ROOT / "registro" / "vista-alcance.yaml"
PIPELINE_FONTE = HARNESS_ROOT / "testes" / "pipelines" / "guarda-promocao.yaml"

for _pasta in (HARNESS_ROOT / "lib", HARNESS_ROOT / "bin"):
    if str(_pasta) not in sys.path:
        sys.path.insert(0, str(_pasta))

from pipelines import gerar as pipelines_gerar
from verificador.tipos import MOTOR_SUITE_TESTES, VERSAO_CONTRATO

SAIDA_OK = 0
SAIDA_ENGANO = 1
SAIDA_USO = 2
SAIDA_DEPENDENCIA = 3
SAIDA_NEGADA = 4
SAIDA_INDETERMINAVEL = 5
PACIENCIA_PROMOCAO_S = 240
TEMPO_MAX_SUBIR_S = 300
TEMPO_MAX_PIPELINE_S = 600
SHA_RELEASE = "a1b2c3d"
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
      - id: permite-teste-4512
        efeito: permite
        motivo: teste guarda promocao 4512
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

_GABARITO_COBERTURA_MD = textwrap.dedent(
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


@dataclass(frozen=True)
class CenarioGuarda:
    """Parâmetros herméticos de uma execução do pipeline `guarda-promocao`."""

    arquivos_teste: dict[str, str]
    fichario_lint: dict[str, Any]
    hoje: str = "2026-11-30"
    resultados_casos: dict[str, bool] | None = None
    sondas_exige: dict[str, bool] | None = None
    saida_forcada: int | None = None
    payload_forcado: dict[str, Any] | None = None


def _instalar_script(caminho: Path, corpo: str) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(corpo, encoding="utf-8")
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
    if not (porta_dir / "porta" / "despachar" / "entrada.py").is_file():
        pytest.fail(f"platafirma-porta ausente em '{porta_dir}'")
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


def _compilar_pipeline_em(arvore: Path, sha: str) -> Path:
    (arvore / "registro" / "esquemas").mkdir(parents=True, exist_ok=True)
    (arvore / "registro" / "pipelines" / "fontes").mkdir(parents=True, exist_ok=True)
    shutil.copy2(ESQUEMA_PIPELINE, arvore / "registro" / "esquemas" / "pipeline.schema.json")
    shutil.copy2(PORTA_YAML, arvore / "registro" / "porta.yaml")
    shutil.copy2(PIPELINE_FONTE, arvore / "registro" / "pipelines" / "fontes" / "guarda-promocao.yaml")

    def _fichario() -> tuple[str, dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        return (
            "fornada-4512",
            {
                "guarda-promocao": {
                    "chave": "pipeline:guarda-promocao",
                    "ligacoes": {"saida": {"entra-por": ["interface-de-verbo:ops"]}},
                }
            },
            {"guarda-promocao": {"chave": "configuracao:guarda-promocao"}},
        )

    itens = pipelines_gerar.compilar_pipelines(
        arvore=arvore,
        sha=sha,
        ensaio=False,
        consultar_fichario=_fichario,
    )
    assert len(itens) == 1
    assert itens[0].slug == "guarda-promocao"
    return itens[0].caminho


def _instalar_acervo_cobertura(tmp_path: Path) -> Path:
    dados_arq = tmp_path / "gabarito_cobertura.json"
    dados_arq.write_text(
        json.dumps({"cobertura": _GABARITO_COBERTURA_MD}, ensure_ascii=False),
        encoding="utf-8",
    )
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


def _montar_arvore_release(tmp_path: Path, stack: str, sha: str, arquivos_teste: dict[str, str]) -> Path:
    rel_raiz = tmp_path / "releases_raiz"
    arvore = rel_raiz / stack / sha
    arvore.mkdir(parents=True, exist_ok=True)
    for rel_path, conteudo in arquivos_teste.items():
        destino = arvore / rel_path
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text(conteudo, encoding="utf-8")
    return rel_raiz


def _instalar_ops_teste(harness_dir: Path, log_path: Path, cenario_json: Path) -> None:
    corpo = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import io, json, os, sys
        from datetime import date
        from pathlib import Path

        for p in ({str(HARNESS_ROOT / "lib")!r}, {str(HARNESS_ROOT / "bin")!r}):
            if p not in sys.path:
                sys.path.insert(0, p)

        from suite.esteira import DubleExecutorIsolado
        from verificador import executar as executar_verificador
        from verificador.conteudos import leitor_arvore_release
        from verificador.tipos import AmbienteVerificacao, ReguaFicha

        args = sys.argv[1:]
        ato = args[0] if args else ""
        log_arq = Path({str(log_path)!r})
        cfg = json.loads(Path({str(cenario_json)!r}).read_text(encoding="utf-8"))

        def registrar(extra=None):
            item = {{"verbo": "ops", "ato": ato, "args": args[1:]}}
            if extra:
                item.update(extra)
            with log_arq.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(item, ensure_ascii=False) + "\\n")

        if ato in ("subir", "derrubar", "promover"):
            registrar()
            print(json.dumps({{"ok": True, "ato": ato, "args": args[1:]}}))
            sys.exit(0)

        if ato != "verificar":
            registrar()
            sys.stderr.write(f"ato inesperado: {{ato}}\\n")
            sys.exit(2)

        if cfg.get("saida_forcada") is not None:
            rc = int(cfg["saida_forcada"])
            registrar({{"saida_forcada": rc}})
            sys.stderr.write(json.dumps({{"codigo": f"falha-simulada-{{rc}}", "cura": "falha injetada"}}) + "\\n")
            sys.exit(rc)

        if cfg.get("payload_forcado") is not None:
            registrar({{"payload_forcado": True}})
            print(json.dumps(cfg["payload_forcado"], ensure_ascii=False))
            sys.exit(0)

        os.environ["PF_LINT_ACERVO"] = cfg["acervo_script"]
        os.environ["PF_RELEASE_RAIZ"] = cfg["releases_raiz"]

        class _GravadorMemoria:
            def gravar(self, *_a, **_kw):
                return None

        class _FicharioVerificador:
            def ler_regua(self, chave):
                if chave == "gabarito:cobertura":
                    return ReguaFicha(
                        chave="gabarito:cobertura",
                        forma="gabarito",
                        sobre=("componente", "servico", "stack"),
                        contra_o_que="construcao",
                        garantido_por="servico:harness:lint",
                        versao="1",
                    )
                return None

            def regua_padrao(self, _classe):
                return None

            def ler_alvo(self, _chave):
                return None

            def linhagem_compativel(self, classe_alvo, sobre):
                return classe_alvo in sobre

        class _FicharioLintMemoria:
            def __init__(self, dados):
                self._fichas = dados.get("fichas") or {{}}
                self._testes = dados.get("testes") or []

            def ficha(self, chave):
                return self._fichas.get(chave)

            def fichas_de_teste(self, _repositorio=None):
                return list(self._testes)

            def vereditos(self, _familia, _sha):
                return ()

            def decisoes_do_dono(self, _familia, _sha):
                return ()

        executados = []
        duble_base = DubleExecutorIsolado(cfg.get("resultados_casos") or {{}})

        def _executor_gravando(raiz, casos):
            executados.extend(casos)
            return duble_base(raiz, casos)

        sondas_cfg = cfg.get("sondas_exige")
        sonda_fn = (lambda ent: bool(sondas_cfg.get(ent, True))) if sondas_cfg is not None else None
        hoje = date.fromisoformat(cfg["hoje"])

        amb = AmbienteVerificacao(
            caminho_vista=Path({str(VISTA_ALCANCE)!r}),
            fichario=_FicharioVerificador(),
            fichario_lint=_FicharioLintMemoria(cfg["fichario_lint"]),
            leitor_arvore=leitor_arvore_release,
            executor_isolado=_executor_gravando,
            sonda_entidade=sonda_fn,
            gravador_contexto=_GravadorMemoria(),
            relogio=lambda: hoje,
            prazo_s=30.0,
        )
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        rc = executar_verificador("ops", args[1:], ambiente=amb, stdout=out_buf, stderr=err_buf)
        stdout_txt = out_buf.getvalue()
        stderr_txt = err_buf.getvalue()
        veredito_json = None
        if stdout_txt.strip():
            try:
                veredito_json = json.loads(stdout_txt.strip().splitlines()[-1])
            except ValueError:
                veredito_json = None
        registrar({{"rc": rc, "casos_executados": executados, "veredito_json": veredito_json}})
        if stdout_txt:
            sys.stdout.write(stdout_txt)
            sys.stdout.flush()
        if stderr_txt:
            sys.stderr.write(stderr_txt)
            sys.stderr.flush()
        sys.exit(rc)
        """
    )
    _instalar_script(harness_dir / "bin" / "ops", corpo)


def _despachar_guarda_promocao(
    tmp_path: Path,
    cenario: CenarioGuarda,
    *,
    stack: str = "demo",
    sha: str = SHA_RELEASE,
) -> tuple[subprocess.CompletedProcess[str], list[dict[str, Any]]]:
    release_dir, porta_dir_real, py_porta = _resolver_release_e_porta()
    porta_dir = _preparar_porta_para_python(tmp_path, porta_dir_real, py_porta)
    releases_raiz = _montar_arvore_release(tmp_path, stack, sha, cenario.arquivos_teste)

    harness_dir = tmp_path / "harness_teste"
    instancia_dir = tmp_path / "instancia"
    instancia_dir.mkdir(parents=True, exist_ok=True)
    log_path = tmp_path / "chamadas.jsonl"
    acervo_script = _instalar_acervo_cobertura(tmp_path)

    _compilar_pipeline_em(harness_dir, sha)
    cenario_json = tmp_path / "cenario.json"
    cenario_json.write_text(
        json.dumps(
            {
                "acervo_script": str(acervo_script),
                "releases_raiz": str(releases_raiz),
                "hoje": cenario.hoje,
                "fichario_lint": cenario.fichario_lint,
                "resultados_casos": cenario.resultados_casos or {},
                "sondas_exige": cenario.sondas_exige,
                "saida_forcada": cenario.saida_forcada,
                "payload_forcado": cenario.payload_forcado,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    _instalar_ops_teste(harness_dir, log_path, cenario_json)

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
        [str(BIN_OPS), "despachar", "pipeline", "guarda-promocao", "--json"],
        input=json.dumps({"stack": stack, "sha": sha}),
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
    return proc, chamadas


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


def _fichario_stack_coberta() -> dict[str, Any]:
    ficha_stack = {
        "chave": "stack:demo",
        "classe": "stack",
        "ligacoes": {"saida": {"contem": ["servico:demo-api"]}},
    }
    ficha_srv = {"chave": "servico:demo-api", "classe": "servico"}
    teste_stack = {
        "chave": "teste:stack:demo",
        "classe": "teste",
        "dados": {"tipo-de-teste": ["composicao"]},
        "ligacoes": {"saida": {"trata-de": ["stack:demo"]}},
    }
    teste_srv = {
        "chave": "teste:servico:demo-api--interface-demo-http",
        "classe": "teste",
        "dados": {"tipo-de-teste": ["fronteira"], "lado": "fornecedor"},
        "ligacoes": {"saida": {"trata-de": ["servico:demo-api"]}},
    }
    return {
        "fichas": {
            "stack:demo": ficha_stack,
            "servico:demo-api": ficha_srv,
            "teste:stack:demo": teste_stack,
            "teste:servico:demo-api--interface-demo-http": teste_srv,
        },
        "testes": [teste_stack, teste_srv],
    }


def _fichario_stack_sem_composicao() -> dict[str, Any]:
    ficha_stack = {
        "chave": "stack:demo",
        "classe": "stack",
        "ligacoes": {"saida": {}},
    }
    return {
        "fichas": {"stack:demo": ficha_stack},
        "testes": [],
    }


def _arquivos_teste_promocao_completos() -> dict[str, str]:
    return {
        "tests/test_composicao_stack.py": (
            "# sobre: stack:demo\n\n"
            "def test_stack_de_pe():\n"
            "    assert True\n"
        ),
        "tests/test_fronteira_fornecedor.py": (
            "# sobre: servico:demo-api\n"
            "# verifica: interface:demo-http\n\n"
            "def test_contrato_fornecedor():\n"
            "    assert True\n"
        ),
        "tests/test_fronteira_consumidor.py": (
            "# sobre: servico:demo-api\n"
            "# verifica: interface:demo-externa\n"
            "# lado: consumidor\n\n"
            "def test_consumidor_fora_da_promocao():\n"
            "    assert True\n"
        ),
        "tests/test_regra_config.py": (
            "# sobre: componente:cfg-demo\n"
            "# verifica: configuracao:demo-env\n\n"
            "def test_regra_config_preenchida():\n"
            "    assert True\n"
        ),
        "tests/test_com_exige.py": (
            "# sobre: componente:worker-demo\n\n"
            "import pytest\n\n"
            "@pytest.mark.exige('host:casa', 'servico:demo-api', 'modelo:demo-llm')\n"
            "def test_depende_de_ambiente():\n"
            "    assert True\n"
        ),
        "tests/test_comportamento_interno.py": (
            "# sobre: componente:interno-puro\n\n"
            "def test_interno_sem_exige():\n"
            "    assert True\n"
        ),
    }


def test_compilacao_pipeline_guarda_promocao(tmp_path: Path) -> None:
    compilado = _compilar_pipeline_em(tmp_path / "arvore", SHA_RELEASE)
    dados = yaml.safe_load(compilado.read_text(encoding="utf-8"))

    assert dados["versao_esquema"] == 2
    assert dados["pipeline"] == "guarda-promocao"
    assert dados["entra_por"] == "ops"
    assert dados["cache_vereditos"] == "nenhum"
    assert dados["tempo_maximo"] == TEMPO_MAX_PIPELINE_S

    insts = {i["id"]: i for i in dados["instrucoes"]}
    assert list(insts.keys()) == ["subir-desenvolvimento", "trocar"]

    subir = insts["subir-desenvolvimento"]
    assert subir["verbo"] == "ops"
    assert subir["ato"] == "subir"
    assert subir["substrato"] == "instancia:stack:{stack}"
    assert subir["args"] == ["instancia", "stack:{stack}", "--desenvolvimento", "{sha}"]
    assert subir["tempo_maximo"] == TEMPO_MAX_SUBIR_S
    assert subir["volta"] == {
        "verbo": "ops",
        "ato": "derrubar",
        "args": ["instancia", "stack:{stack}", "--desenvolvimento"],
    }

    guarda = subir["guardas"][0]
    assert guarda["id"] == "guarda-promocao"
    assert guarda["verbo"] == "ops"
    assert guarda["servico"] == MOTOR_SUITE_TESTES
    assert guarda["reguas"] == ["gabarito:cobertura"]
    assert guarda["args"] == ["arvore-da-release", "release:{stack}:{sha}"]
    assert guarda["paciencia"] == PACIENCIA_PROMOCAO_S
    assert guarda["paciencia"] < subir["tempo_maximo"]
    assert guarda["em_veredito"] == {
        "sim": "segue",
        "nao": "para",
        "nao-sei": "para",
        "nao-sei-na-catraca": "segue",
        "escape": "segue",
    }

    trocar = insts["trocar"]
    assert trocar["verbo"] == "ops"
    assert trocar["ato"] == "promover"
    assert trocar["substrato"] == "release:{stack}:{sha}"
    assert not trocar.get("guardas")


def test_stack_aprovada_abre_guarda_e_inicia_troca(tmp_path: Path) -> None:
    proc, chamadas = _despachar_guarda_promocao(
        tmp_path,
        CenarioGuarda(
            arquivos_teste=_arquivos_teste_promocao_completos(),
            fichario_lint=_fichario_stack_coberta(),
            sondas_exige={"host:casa": True, "servico:demo-api": True, "modelo:demo-llm": True},
        ),
    )

    assert proc.returncode == SAIDA_OK, f"rc={proc.returncode} stdout={proc.stdout} stderr={proc.stderr}"
    atos = [c["ato"] for c in chamadas]
    assert atos == ["subir", "verificar", "promover"]

    chamada_ver = chamadas[1]
    veredito_json = chamada_ver["veredito_json"]
    assert veredito_json["versao_contrato"] == VERSAO_CONTRATO
    assert veredito_json["veredito"]["motor"] == MOTOR_SUITE_TESTES
    assert veredito_json["veredito"]["resultado"] == "sim"

    executados = set(chamada_ver["casos_executados"])
    assert "tests/test_composicao_stack.py::test_stack_de_pe" in executados
    assert "tests/test_fronteira_fornecedor.py::test_contrato_fornecedor" in executados
    assert "tests/test_regra_config.py::test_regra_config_preenchida" in executados
    assert "tests/test_com_exige.py::test_depende_de_ambiente" in executados
    assert "tests/test_fronteira_consumidor.py::test_consumidor_fora_da_promocao" not in executados
    assert "tests/test_comportamento_interno.py::test_interno_sem_exige" not in executados


@pytest.mark.parametrize(
    ("saida_erro", "codigo_esperado"),
    [
        (SAIDA_ENGANO, "guarda-alvo-ou-regua-inexistente"),
        (SAIDA_USO, "guarda-chamada-invalida"),
        (SAIDA_DEPENDENCIA, "guarda-indisponivel"),
        (SAIDA_NEGADA, "guarda-acesso-negado"),
        (SAIDA_INDETERMINAVEL, "guarda-indeterminavel"),
    ],
)
def test_saida_erro_barra_antes_da_troca(
    tmp_path: Path,
    saida_erro: int,
    codigo_esperado: str,
) -> None:
    proc, chamadas = _despachar_guarda_promocao(
        tmp_path,
        CenarioGuarda(
            arquivos_teste={},
            fichario_lint=_fichario_stack_coberta(),
            saida_forcada=saida_erro,
        ),
    )

    assert proc.returncode == saida_erro, f"stdout={proc.stdout} stderr={proc.stderr}"
    erro = _decodificar_saida(proc).get("erro") or {}
    assert erro.get("codigo") == codigo_esperado
    assert [c["ato"] for c in chamadas] == ["subir", "verificar"]


@pytest.mark.parametrize("versao_invalida", [0, 2, 99, None, "1"])
def test_contrato_desconhecido_barra_antes_da_troca(
    tmp_path: Path,
    versao_invalida: Any,
) -> None:
    payload = {
        "versao_contrato": versao_invalida,
        "veredito": {
            "resultado": "sim",
            "constatacao": "conforme",
            "modo": "enquadrou",
            "quesito": "gabarito:cobertura",
            "chave": f"release:demo:{SHA_RELEASE}",
            "motor": MOTOR_SUITE_TESTES,
        },
        "itens": [],
        "apontamentos": [],
    }
    proc, chamadas = _despachar_guarda_promocao(
        tmp_path,
        CenarioGuarda(
            arquivos_teste={},
            fichario_lint=_fichario_stack_coberta(),
            payload_forcado=payload,
        ),
    )

    assert proc.returncode == SAIDA_INDETERMINAVEL, f"stdout={proc.stdout} stderr={proc.stderr}"
    erro = _decodificar_saida(proc).get("erro") or {}
    assert erro.get("codigo") == "guarda-contrato-desconhecido"
    assert [c["ato"] for c in chamadas] == ["subir", "verificar"]


def test_nao_sei_fora_da_catraca_barra_antes_da_troca(tmp_path: Path) -> None:
    arquivos_sem_casos = {
        "tests/test_composicao_vazia.py": "# sobre: stack:demo\n\n# nenhum caso ativo nesta ficha\n",
    }
    proc, chamadas = _despachar_guarda_promocao(
        tmp_path,
        CenarioGuarda(
            arquivos_teste=arquivos_sem_casos,
            fichario_lint=_fichario_stack_coberta(),
        ),
    )

    assert proc.returncode == SAIDA_DEPENDENCIA, f"stdout={proc.stdout} stderr={proc.stderr}"
    erro = _decodificar_saida(proc).get("erro") or {}
    assert erro.get("codigo") == "guarda-inconclusiva"
    assert [c["ato"] for c in chamadas] == ["subir", "verificar"]
    ver_json = chamadas[1]["veredito_json"]
    assert ver_json["veredito"]["resultado"] == "nao-sei"
    assert "marca_catraca" not in ver_json["veredito"]


def test_stack_sem_composicao_segue_na_catraca_antes_da_data_fim(tmp_path: Path) -> None:
    proc, chamadas = _despachar_guarda_promocao(
        tmp_path,
        CenarioGuarda(
            arquivos_teste={},
            fichario_lint=_fichario_stack_sem_composicao(),
            hoje="2026-12-30",
        ),
    )

    assert proc.returncode == SAIDA_OK, f"stdout={proc.stdout} stderr={proc.stderr}"
    assert [c["ato"] for c in chamadas] == ["subir", "verificar", "promover"]
    veredito = chamadas[1]["veredito_json"]["veredito"]
    assert veredito["resultado"] == "nao-sei"
    assert veredito["marca_catraca"] == {"itens": ["CB4"], "data_fim": "2026-12-31"}


@pytest.mark.parametrize(
    ("hoje", "payload_forcado"),
    [
        ("2027-01-01", None),
        (
            "2026-11-30",
            {
                "versao_contrato": VERSAO_CONTRATO,
                "veredito": {
                    "resultado": "nao-sei",
                    "constatacao": "inconclusivo",
                    "modo": "enquadrou",
                    "quesito": "gabarito:cobertura",
                    "chave": f"release:demo:{SHA_RELEASE}",
                    "motor": MOTOR_SUITE_TESTES,
                    "marca_catraca": {"itens": ["CB4"], "data_fim": "2026-01-01"},
                },
                "itens": [],
                "apontamentos": [],
            },
        ),
    ],
)
def test_stack_sem_composicao_barra_apos_data_fim_da_catraca(
    tmp_path: Path,
    hoje: str,
    payload_forcado: dict[str, Any] | None,
) -> None:
    proc, chamadas = _despachar_guarda_promocao(
        tmp_path,
        CenarioGuarda(
            arquivos_teste={},
            fichario_lint=_fichario_stack_sem_composicao(),
            hoje=hoje,
            payload_forcado=payload_forcado,
        ),
    )

    assert proc.returncode == SAIDA_DEPENDENCIA, f"stdout={proc.stdout} stderr={proc.stderr}"
    erro = _decodificar_saida(proc).get("erro") or {}
    assert erro.get("codigo") == "guarda-inconclusiva"
    assert [c["ato"] for c in chamadas] == ["subir", "verificar"]


@pytest.mark.parametrize("entidade_ausente", ["host:casa", "servico:demo-api", "modelo:demo-llm"])
def test_exige_faltante_sai_5_sem_veredito_e_barra_troca(
    tmp_path: Path,
    entidade_ausente: str,
) -> None:
    sondas = {"host:casa": True, "servico:demo-api": True, "modelo:demo-llm": True}
    sondas[entidade_ausente] = False
    proc, chamadas = _despachar_guarda_promocao(
        tmp_path,
        CenarioGuarda(
            arquivos_teste=_arquivos_teste_promocao_completos(),
            fichario_lint=_fichario_stack_coberta(),
            sondas_exige=sondas,
        ),
    )

    assert proc.returncode == SAIDA_INDETERMINAVEL, f"stdout={proc.stdout} stderr={proc.stderr}"
    erro = _decodificar_saida(proc).get("erro") or {}
    assert erro.get("codigo") == "guarda-indeterminavel"
    assert [c["ato"] for c in chamadas] == ["subir", "verificar"]
    assert chamadas[1]["rc"] == SAIDA_INDETERMINAVEL
    assert chamadas[1]["veredito_json"] is None
