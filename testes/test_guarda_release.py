# componente: componente:verbo-ops
"""test_guarda_release — prova ponta a ponta da guarda da release em pipeline de teste (card #4511).

Cobre em ambiente hermético (sem importar o core nem tocar Olaria, Valkey ou produção vivos):
- compilação real de testes/pipelines/guarda-release.yaml por lib/pipelines/gerar.py contra
  registro/porta.yaml e registro/esquemas/pipeline.schema.json (versão 2);
- despacho por processo via bin/ops despachar usando o motor de lote real (porta.despachar.entrada),
  ops ler arvore-da-release real emitindo {montar-release.sha}, lib/verificador, servico:harness:lint,
  árvores imutáveis de release com espelho bare .repo.git, Valkey hermético e escapes-do-dono.jsonl;
- cena 1: release montada conforme com os três sins (incluindo catraca com marca_catraca.data_fim)
  dá sim e sobe o passo subir-dev com o sha declarado;
- cena 2: família listada sem os três sins nem contorno para em saída 2 (guarda-recusou) com RL2
  em parada.apontamentos e sem rodar subir-dev; com contorno registrado pela conta do agente em
  escapes-do-dono.jsonl segue em saída 0 sem virar sim (Política 0007);
- cena 3: revisão de platafirma-casa sem os três sins passa em saída 0 sem RL2 e executa subir-dev;
- cena 4: revisão fora da linhagem da main para em saída 2 (guarda-recusou) com RL1, sem subir-dev
  e com a produção (current) intacta;
- cena 5: recusa da guarda no despacho aninhado sobe à esteira como causa, com guarda:guarda-release
  em parada.causa.onde e parada.guarda.id == guarda-release;
- guarda indisponível (lint mudo) para em saída 3 (guarda-indisponivel) sem executar subir-dev.
"""
from __future__ import annotations

import fnmatch
import json
import os
import shutil
import socketserver
import stat
import subprocess
import sys
import textwrap
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

HARNESS_ROOT = Path(__file__).resolve().parents[1]
BIN_OPS = HARNESS_ROOT / "bin" / "ops"
PIPELINE_SRC = HARNESS_ROOT / "testes" / "pipelines" / "guarda-release.yaml"
ESQUEMA_PIPELINE = HARNESS_ROOT / "registro" / "esquemas" / "pipeline.schema.json"
PORTA_YAML = HARNESS_ROOT / "registro" / "porta.yaml"
VISTA_ALCANCE = HARNESS_ROOT / "registro" / "vista-alcance.yaml"

for _pasta in (HARNESS_ROOT / "lib", HARNESS_ROOT / "bin"):
    if str(_pasta) not in sys.path:
        sys.path.insert(0, str(_pasta))

from pipelines import gerar as pipelines_gerar  # noqa: E402
from verificador.tipos import SERVICO_LINT  # noqa: E402

SAIDA_OK = 0
SAIDA_USO = 2
SAIDA_DEPENDENCIA = 3
PACIENCIA_YAML_S = 30
TEMPO_MAX_MONTAR_S = 60
SUJEITO_TESTE = "99999999-9999-4999-8999-999999999999"
DIGEST_VALIDO = "sha256:" + "a" * 64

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
      - id: permite-teste-4511
        efeito: permite
        motivo: teste guarda release 4511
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

_GABARITO_RELEASE = textwrap.dedent(
    """\
    # Gabarito da release

    Entidade: gabarito
    Rev: 1

    ## Famílias sujeitas aos três vereditos da esteira

    - `platafirma-conhecimento`
    - `platafirma-core`
    - `platafirma-harness`
    - `platafirma-motor`
    - `platafirma-posto`
    - `platafirma-rastreador`
    - `platafirma-ui`

    ## Critérios

    | # | alvo | o que confere | fonte | detector | severidade | cura |
    |---|---|---|---|---|---|---|
    | RL1 | revisão da release | sha fora da linhagem da main | ciclo da release | `predicado REVISAO_FORA_DA_MAIN` | bloqueante | Promova revisão da main. |
    | RL2 | árvore da revisão | família listada sem os três sins | Esteira da casa | `predicado ARVORE_SEM_TRES_SINS` | bloqueante | Despache a esteira ou registre escape. |
    | RL3 | árvore da release | parte sem digest ou hash | NIST SP 800-204D | `predicado PARTE_SEM_DIGEST_OU_HASH` | bloqueante | Pine digest ou hash. |
    | RL4 | stack | stack sem volta ou confinamento | BSRS | `predicado STACK_SEM_VOLTA_OU_CONFINAMENTO` | bloqueante | Descreva volta por revert. |
    | RL5 | migração de schema | migração sem sim ou incompatível | DBRE | `predicado MIGRACAO_SEM_SIM_DO_DONO` | bloqueante | Grave sim e torne aditiva. |
    | RL6 | cobertura da stack | stack listada sem teste de composicao | classe teste | `predicado STACK_SEM_TESTE_COMPOSICAO` | bloqueante | Cadastre teste de composicao. |

    ## Cláusula da catraca

    - **Escopo:** vale apenas no item `RL6` para stack legada sem primeira ficha de teste de composição.
    - **Marca no veredito e data de fim:** antes de `2026-12-31`, devolve `nao-sei` com marca da catraca e data de fim.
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
    tempo_maximo: 180
    cache_vereditos: nenhum
    instrucoes:
      - id: promover
        verbo: ops
        ato: despachar
        substrato: pipeline:guarda-release
        args:
          - pipeline
          - guarda-release
          - --param
          - "stack={stack}"
          - --param
          - "sha={sha}"
          - --json
        tempo_maximo: 120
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


def _instalar_script(caminho: Path, conteudo: str) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(conteudo, encoding="utf-8")
    caminho.chmod(caminho.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _encode_resp_bulk(valor: str | None) -> bytes:
    if valor is None:
        return b"$-1\r\n"
    dados = valor.encode("utf-8")
    return f"${len(dados)}\r\n".encode("ascii") + dados + b"\r\n"


def _encode_resp_array(itens: list[bytes]) -> bytes:
    return f"*{len(itens)}\r\n".encode("ascii") + b"".join(itens)


def _ler_comando_resp(rfile: Any) -> list[str] | None:
    primeira = rfile.readline()
    if not primeira:
        return None
    if primeira.startswith(b"*"):
        n = int(primeira[1:].strip())
        partes: list[str] = []
        for _ in range(n):
            tam_ln = rfile.readline()
            if not tam_ln.startswith(b"$"):
                return None
            tam = int(tam_ln[1:].strip())
            bruto = rfile.read(tam)
            rfile.read(2)  # \r\n
            partes.append(bruto.decode("utf-8", errors="replace"))
        return partes
    return primeira.decode("utf-8", errors="replace").strip().split()


class _ServidorValkeyHermetico:
    """Servidor RESP2 hermético em 127.0.0.1:0 para exercitar `_LeitorFicharioReal` via redis-py."""

    def __init__(self, dados_iniciais: Mapping[str, str] | None = None) -> None:
        self.dados: dict[str, str] = dict(dados_iniciais or {})
        self._lock = threading.Lock()
        dono = self

        class _Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                while True:
                    cmd = _ler_comando_resp(self.rfile)
                    if not cmd:
                        break
                    op = cmd[0].upper()
                    if op == "PING":
                        self.wfile.write(b"+PONG\r\n")
                    elif op == "QUIT":
                        self.wfile.write(b"+OK\r\n")
                        self.wfile.flush()
                        break
                    elif op == "CLIENT":
                        self.wfile.write(b"+OK\r\n")
                    elif op == "HELLO":
                        proto = cmd[1] if len(cmd) >= 2 else "2"
                        if proto == "3":
                            self.wfile.write(b"%2\r\n$5\r\nproto\r\n:3\r\n$6\r\nserver\r\n$6\r\nvalkey\r\n")
                        else:
                            self.wfile.write(b"*4\r\n$5\r\nproto\r\n:2\r\n$6\r\nserver\r\n$6\r\nvalkey\r\n")
                    elif op == "GET" and len(cmd) >= 2:
                        with dono._lock:
                            val = dono.dados.get(cmd[1])
                        self.wfile.write(_encode_resp_bulk(val))
                    elif op == "SET" and len(cmd) >= 3:
                        with dono._lock:
                            dono.dados[cmd[1]] = cmd[2]
                        self.wfile.write(b"+OK\r\n")
                    elif op == "SCAN":
                        padrao = "*"
                        for idx, tok in enumerate(cmd):
                            if tok.upper() == "MATCH" and idx + 1 < len(cmd):
                                padrao = cmd[idx + 1]
                                break
                        with dono._lock:
                            chaves = sorted(k for k in dono.dados if fnmatch.fnmatchcase(k, padrao))
                        bloco = _encode_resp_array(
                            [
                                _encode_resp_bulk("0"),
                                _encode_resp_array([_encode_resp_bulk(k) for k in chaves]),
                            ]
                        )
                        self.wfile.write(bloco)
                    else:
                        self.wfile.write(b"+OK\r\n")
                    self.wfile.flush()

        class _Srv(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self._srv = _Srv(("127.0.0.1", 0), _Handler)
        self.host = "127.0.0.1"
        self.porta = int(self._srv.server_address[1])
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def __enter__(self) -> _ServidorValkeyHermetico:
        self._thread.start()
        return self

    def __exit__(self, *_args: Any) -> None:
        self._srv.shutdown()
        self._srv.server_close()
        self._thread.join(timeout=5)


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
    (core_teste / "starlette" / "middleware" / "base.py").write_text("class BaseHTTPMiddleware:\n    pass\n", encoding="utf-8")
    (core_teste / "starlette" / "requests.py").write_text("class Request:\n    pass\n", encoding="utf-8")
    (core_teste / "starlette" / "responses.py").write_text(
        "class Response:\n    pass\nclass HTMLResponse(Response):\n    pass\nclass JSONResponse(Response):\n    pass\n",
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


def _git(repo: Path, *args: str) -> str:
    ident = {
        **os.environ,
        "GIT_AUTHOR_NAME": "TI Teste",
        "GIT_AUTHOR_EMAIL": "ti@platafirma.local",
        "GIT_COMMITTER_NAME": "TI Teste",
        "GIT_COMMITTER_EMAIL": "ti@platafirma.local",
    }
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        env=ident,
        timeout=15,
    )
    return proc.stdout.strip()


def _montar_arvore_release(
    tmp_path: Path,
    *,
    familia: str,
    stack: str,
    fora_da_main: bool = False,
) -> tuple[Path, str, str]:
    origem = tmp_path / f"origem_{familia}"
    origem.mkdir(parents=True, exist_ok=True)
    _git(origem, "init", "-b", "main")
    (origem / "docker-compose.yml").write_text(
        f"services:\n  app:\n    image: ghcr.io/pf/app@{DIGEST_VALIDO}\n",
        encoding="utf-8",
    )
    (origem / "README.md").write_text("# v1\n", encoding="utf-8")
    _git(origem, "add", "-A")
    _git(origem, "commit", "-m", "base: v1 na main (#4511)")
    sha_base = _git(origem, "rev-parse", "HEAD")

    if fora_da_main:
        _git(origem, "checkout", "-b", "ramo-fora-da-main")
    (origem / "README.md").write_text("# v2\n", encoding="utf-8")
    _git(origem, "add", "-A")
    _git(origem, "commit", "-m", "feat: v2 candidata (#4511)")
    sha_cand = _git(origem, "rev-parse", "HEAD")

    rel_raiz = tmp_path / "release_raiz"
    dir_fam = rel_raiz / familia
    dir_fam.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "clone", "--bare", "--quiet", str(origem), str(dir_fam / ".repo.git")],
        check=True,
        timeout=15,
    )

    for sha_item, readme_txt in ((sha_base, "# v1\n"), (sha_cand, "# v2\n")):
        arvore = dir_fam / sha_item
        arvore.mkdir(parents=True, exist_ok=True)
        (arvore / "docker-compose.yml").write_text(
            f"services:\n  app:\n    image: ghcr.io/pf/app@{DIGEST_VALIDO}\n",
            encoding="utf-8",
        )
        (arvore / "README.md").write_text(readme_txt, encoding="utf-8")

    (dir_fam / "current").symlink_to(dir_fam / sha_base)

    proj = rel_raiz / "projecoes" / "current"
    proj.mkdir(parents=True, exist_ok=True)
    (proj / "familias.json").write_text(
        json.dumps(
            {
                "familias": {
                    "platafirma-harness": "git://local/platafirma-harness.git",
                    "platafirma-casa": "git://local/platafirma-casa.git",
                }
            }
        ),
        encoding="utf-8",
    )
    (proj / "stacks.json").write_text(
        json.dumps(
            {
                "procedencia": {"versao_formato": 1},
                "stacks": [
                    {"slug": "verbos", "repo": "platafirma-harness"},
                    {"slug": "casa-site", "repo": "platafirma-casa"},
                    {"slug": stack, "repo": familia},
                ],
            }
        ),
        encoding="utf-8",
    )
    return rel_raiz, sha_base, sha_cand


def _compilar_pipelines_em(harness_dir: Path, sha_curto: str, *, incluir_esteira: bool = False) -> Path:
    (harness_dir / "registro" / "esquemas").mkdir(parents=True, exist_ok=True)
    (harness_dir / "registro" / "pipelines" / "fontes").mkdir(parents=True, exist_ok=True)
    shutil.copy2(ESQUEMA_PIPELINE, harness_dir / "registro" / "esquemas" / "pipeline.schema.json")
    shutil.copy2(PORTA_YAML, harness_dir / "registro" / "porta.yaml")
    shutil.copy2(PIPELINE_SRC, harness_dir / "registro" / "pipelines" / "fontes" / "guarda-release.yaml")

    pipelines_ficha: dict[str, dict[str, Any]] = {
        "guarda-release": {"chave": "pipeline:guarda-release", "entra_por": "ops"},
    }
    configs_ficha: dict[str, dict[str, Any]] = {
        "guarda-release": {
            "chave": "configuracao:guarda-release",
            "caminho": "registro/pipelines/fontes/guarda-release.yaml",
        }
    }
    if incluir_esteira:
        (harness_dir / "registro" / "pipelines" / "fontes" / "esteira-teste.yaml").write_text(
            _PIPELINE_ESTEIRA_ANINHADA,
            encoding="utf-8",
        )
        pipelines_ficha["esteira-teste"] = {"chave": "pipeline:esteira-teste", "entra_por": "ops"}
        configs_ficha["esteira-teste"] = {
            "chave": "configuracao:esteira-teste",
            "caminho": "registro/pipelines/fontes/esteira-teste.yaml",
        }

    artefatos = pipelines_gerar.compilar_pipelines(
        arvore=harness_dir,
        sha=sha_curto,
        consultar_fichario=lambda: ("fornada-4511", pipelines_ficha, configs_ficha),
    )
    assert any(a.slug == "guarda-release" for a in artefatos)
    return harness_dir / "registro" / "pipelines" / "guarda-release.yaml"


def _instalar_ops_wrapper(
    harness_dir: Path,
    log_path: Path,
    marcador_subir: Path,
    cenario_json: Path,
) -> None:
    corpo = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import io
        import json
        import os
        import subprocess
        import sys
        from datetime import date
        from pathlib import Path

        HARNESS_REAL = Path({str(HARNESS_ROOT)!r})
        LOG_PATH = Path({str(log_path)!r})
        MARC_SUBIR = Path({str(marcador_subir)!r})
        CENARIO_JSON = Path({str(cenario_json)!r})

        cfg = json.loads(CENARIO_JSON.read_text(encoding="utf-8"))
        for chave_env, valor_env in (cfg.get("env") or {{}}).items():
            if valor_env is None:
                os.environ.pop(chave_env, None)
            else:
                os.environ[chave_env] = str(valor_env)
        if cfg.get("bin_sys"):
            os.environ["PATH"] = f"{{cfg['bin_sys']}}:{{os.environ.get('PATH', '/usr/bin:/bin')}}"

        args = sys.argv[1:]
        ato = args[0] if args else ""

        def _registrar(evento):
            with LOG_PATH.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(evento, ensure_ascii=False) + "\\n")

        if ato in ("ler", "despachar"):
            proc = subprocess.run(
                [str(HARNESS_REAL / "bin" / "ops"), *args],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )
            _registrar({{"ato": ato, "args": args[1:], "rc": proc.returncode}})
            sys.stdout.write(proc.stdout)
            sys.stderr.write(proc.stderr)
            sys.exit(proc.returncode)

        if ato == "subir":
            _registrar({{"ato": "subir", "args": args[1:], "rc": 0}})
            MARC_SUBIR.write_text(json.dumps({{"args": args[1:]}}), encoding="utf-8")
            print(json.dumps({{"subiu": True, "args": args[1:]}}))
            sys.exit(0)

        if ato == "verificar":
            for pasta in (HARNESS_REAL / "lib", HARNESS_REAL / "bin"):
                if str(pasta) not in sys.path:
                    sys.path.insert(0, str(pasta))
            import verificador
            from _lint.lista import parse_lista
            from _lint.servico import ErroServicoLint, _LeitorFicharioReal
            from verificador import AmbienteVerificacao, ReguaFicha, executar as executar_verificador
            from verificador.portoes import carregar_vista_verificar
            from verificador.tipos import SERVICO_LINT

            class _FicharioVerif:
                def ler_regua(self, chave):
                    if chave == "gabarito:release":
                        return ReguaFicha(
                            chave="gabarito:release",
                            forma="gabarito",
                            sobre=("release", "servico", "stack"),
                            contra_o_que="construcao",
                            garantido_por=SERVICO_LINT,
                            versao="1",
                        )
                    return None

                def regua_padrao(self, _classe):
                    return None

                def ler_alvo(self, _chave):
                    return None

                def linhagem_compativel(self, classe_alvo, sobre):
                    norm = classe_alvo.removeprefix("shape:")
                    return any(s.removeprefix("shape:") == norm for s in sobre)

            class _FicharioOlariaHermetico(_LeitorFicharioReal):
                def ficha(self, chave):
                    return cfg["fichas"].get(chave)

                def fichas_de_teste(self, _repositorio=None):
                    return list(cfg["testes"])

            class _GravadorMem:
                def gravar(self, _chave, _reg, **_kw):
                    return None

            def _lint_mudo(*_a, **_kw):
                raise ErroServicoLint(3, "dependencia-sem-resposta", "servico:harness:lint indisponivel")

            hoje = date.fromisoformat(cfg["hoje"])
            amb = AmbienteVerificacao(
                vista=carregar_vista_verificar(HARNESS_REAL / "registro" / "vista-alcance.yaml"),
                fichario=_FicharioVerif(),
                fichario_lint=_FicharioOlariaHermetico(),
                gravador_contexto=_GravadorMem(),
                relogio=lambda: hoje,
                listas_reguas={{"release": parse_lista(cfg["gabarito_release"])}},
                executor_lint=_lint_mudo if cfg.get("lint_mudo") else None,
                leitor_arvore=verificador._leitor_arvore_padrao,
            )
            out = io.StringIO()
            err = io.StringIO()
            rc = executar_verificador("ops", args[1:], ambiente=amb, stdout=out, stderr=err)
            resultado_v = ""
            if rc == 0 and out.getvalue().strip():
                try:
                    resultado_v = json.loads(out.getvalue())["veredito"]["resultado"]
                except Exception:
                    resultado_v = ""
            _registrar({{"ato": "verificar", "args": args[1:], "rc": rc, "resultado": resultado_v}})
            sys.stdout.write(out.getvalue())
            sys.stderr.write(err.getvalue())
            sys.exit(rc)

        sys.exit(2)
        """
    )
    _instalar_script(harness_dir / "bin" / "ops", corpo)


def _fichario_stack_conforme(stack: str, familia: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    fichas = {
        f"stack:{stack}": {
            "chave": f"stack:{stack}",
            "classe": "stack",
            "dados": {"volta": "revert na main seguido de promocao"},
        }
    }
    testes = [
        {
            "chave": f"teste:composicao-{stack}",
            "classe": "teste",
            "dados": {"tipo-de-teste": ["composicao"]},
            "ligacoes": {
                "saida": {
                    "trata-de": [f"stack:{stack}"],
                    "versiona-se-em": [f"repositorio:{familia}"],
                }
            },
        }
    ]
    return fichas, testes


def _tres_passes_valkey(familia: str, sha: str) -> dict[str, str]:
    return {
        f"ti:veredito:repositorio:{familia}@{sha[:7]}|servico:harness:lint@abc|gabarito:admissao@rev1|casa/harness": json.dumps(
            {
                "chave": f"repositorio:{familia}@{sha[:7]}|servico:harness:lint@abc|gabarito:admissao@rev1|casa/harness",
                "alvo": f"repositorio:{familia}",
                "resultado": "nao-sei",
                "marca_catraca": {"itens": ["AD3"], "data_fim": "2026-12-31"},
            }
        ),
        f"ti:veredito:repositorio:{familia}@{sha[:7]}|motor:harness:suite-de-testes@abc|gabarito:cobertura@rev1|casa/harness": json.dumps(
            {
                "chave": f"repositorio:{familia}@{sha[:7]}|motor:harness:suite-de-testes@abc|gabarito:cobertura@rev1|casa/harness",
                "alvo": f"repositorio:{familia}",
                "resultado": "sim",
            }
        ),
        f"ti:veredito:repositorio:{familia}@{sha[:7]}|servico:harness:lint@abc|gabarito:subida@rev1|casa/harness": json.dumps(
            {
                "chave": f"repositorio:{familia}@{sha[:7]}|servico:harness:lint@abc|gabarito:subida@rev1|casa/harness",
                "alvo": f"repositorio:{familia}",
                "resultado": "sim",
            }
        ),
    }


def _preparar_ambiente_e_despachar(
    tmp_path: Path,
    *,
    familia: str,
    stack: str,
    rel_raiz: Path,
    sha: str,
    valkey_dados: Mapping[str, str] | None = None,
    pipeline_slug: str = "guarda-release",
    incluir_esteira: bool = False,
    lint_mudo: bool = False,
    instancia_dir: Path | None = None,
) -> tuple[subprocess.CompletedProcess[str], list[dict[str, Any]], Path, Path]:
    release_dir, porta_dir_real, py_porta = _resolver_release_e_porta()
    porta_dir = _preparar_core_para_python(tmp_path, porta_dir_real, py_porta)

    harness_dir = tmp_path / "harness_teste"
    inst_dir = instancia_dir or (tmp_path / "instancia")
    inst_dir.mkdir(parents=True, exist_ok=True)
    log_path = tmp_path / "chamadas.jsonl"
    log_path.unlink(missing_ok=True)
    marcador_subir = tmp_path / "subir-dev.chamado"
    marcador_subir.unlink(missing_ok=True)

    _compilar_pipelines_em(harness_dir, sha[:7], incluir_esteira=incluir_esteira)
    fichas, testes = _fichario_stack_conforme(stack, familia)
    cenario_json = tmp_path / "cenario.json"
    _instalar_ops_wrapper(harness_dir, log_path, marcador_subir, cenario_json)

    release_teste = tmp_path / "release_teste"
    release_teste.mkdir(parents=True, exist_ok=True)
    if not (release_teste / "porta").exists():
        (release_teste / "porta").symlink_to(porta_dir)
    if (release_dir / "venv").exists() and not (release_teste / "venv").exists():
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

    bin_sys = _instalar_shim_systemd_se_necessario(tmp_path)

    with _ServidorValkeyHermetico(valkey_dados) as valkey:
        env_hermetico: dict[str, str | None] = {
            "PLATAFIRMA_RELEASE": str(release_teste),
            "PLATAFIRMA_INSTANCIA": str(inst_dir),
            "PF_RELEASE_RAIZ": str(rel_raiz),
            "PF_HARNESS_DIR": str(harness_dir),
            "PF_PORTA_DIR": str(porta_dir),
            "PF_CORE_DIR": str(porta_dir),
            "PF_PORTA_PYTHON": str(py_porta),
            "PF_OPS_PYTHON": sys.executable,
            "PF_PORTA_YAML": str(harness_dir / "registro" / "porta.yaml"),
            "PDP_DIR": str(pdp_dir),
            "PF_CADEIRA": "ti",
            "PF_SUJEITO": SUJEITO_TESTE,
            "PF_SESSAO": "-",
            "FILA_REDIS_HOST": valkey.host,
            "FILA_REDIS_PORT": str(valkey.porta),
            "PF_PROJECOES_DIR": None,
            "PLATAFIRMA_FAMILIAS": None,
            "PLATAFIRMA_TOPOLOGIA": None,
            "PF_ESCAPE_REGISTRO": None,
        }
        cenario_json.write_text(
            json.dumps(
                {
                    "hoje": "2026-11-30",
                    "gabarito_release": _GABARITO_RELEASE,
                    "fichas": fichas,
                    "testes": testes,
                    "lint_mudo": lint_mudo,
                    "env": env_hermetico,
                    "bin_sys": str(bin_sys) if bin_sys is not None else "",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        env = dict(os.environ)
        for k, v in env_hermetico.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
        if bin_sys is not None:
            env["PATH"] = f"{bin_sys}:{env.get('PATH', '/usr/bin:/bin')}"

        proc = subprocess.run(
            [
                str(BIN_OPS),
                "despachar",
                "pipeline",
                pipeline_slug,
                "--param",
                f"stack={stack}",
                "--param",
                f"sha={sha}",
                "--json",
            ],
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
    return proc, chamadas, marcador_subir, inst_dir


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


def test_compilacao_pipeline_guarda_release(tmp_path: Path) -> None:
    """Pipeline compila no esquema v2 com montar-release -> guarda-release -> subir-dev."""
    artefato_path = _compilar_pipelines_em(tmp_path / "arvore", "8a4dfdc")
    dados = yaml.safe_load(artefato_path.read_text(encoding="utf-8"))

    assert dados["versao_esquema"] == 2
    assert dados["pipeline"] == "guarda-release"
    assert dados["entra_por"] == "ops"
    assert dados["cache_vereditos"] == "nenhum"

    insts = {i["id"]: i for i in dados["instrucoes"]}
    assert list(insts.keys()) == ["montar-release", "subir-dev"]

    montar = insts["montar-release"]
    assert montar["verbo"] == "ops"
    assert montar["ato"] == "ler"
    assert montar["saidas"] == ["familia", "sha"]
    assert montar["tempo_maximo"] == TEMPO_MAX_MONTAR_S
    assert len(montar["guardas"]) == 1

    guarda = montar["guardas"][0]
    assert guarda["id"] == "guarda-release"
    assert guarda["verbo"] == "ops"
    assert guarda["servico"] == SERVICO_LINT
    assert guarda["reguas"] == ["gabarito:release"]
    assert "release:{stack}:{montar-release.sha}" in guarda["args"]
    assert guarda["paciencia"] == PACIENCIA_YAML_S
    assert guarda["paciencia"] < montar["tempo_maximo"]
    assert guarda["em_veredito"] == {
        "sim": "segue",
        "nao": "para",
        "nao-sei": "para",
        "nao-sei-na-catraca": "segue",
        "escape": "segue",
    }

    subir = insts["subir-dev"]
    assert subir["verbo"] == "ops"
    assert subir["ato"] == "subir"
    assert "{montar-release.sha}" in subir["args"]


def test_cena1_release_conforme_com_tres_sins_sobe_dev(tmp_path: Path) -> None:
    """Cena 1: release montada conforme com os três sins dá sim e executa subir-dev."""
    rel_raiz, _sha_base, sha_ok = _montar_arvore_release(
        tmp_path,
        familia="platafirma-harness",
        stack="verbos",
    )
    proc, chamadas, marcador_subir, _inst = _preparar_ambiente_e_despachar(
        tmp_path,
        familia="platafirma-harness",
        stack="verbos",
        rel_raiz=rel_raiz,
        sha=sha_ok,
        valkey_dados=_tres_passes_valkey("platafirma-harness", sha_ok),
    )

    assert proc.returncode == SAIDA_OK, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert marcador_subir.is_file()
    subir_dados = json.loads(marcador_subir.read_text(encoding="utf-8"))
    assert sha_ok in subir_dados["args"]
    verifs = [c for c in chamadas if c["ato"] == "verificar"]
    assert verifs and verifs[0]["resultado"] == "sim"


def test_cena2_familia_listada_sem_tres_sins_para_e_segue_com_contorno_sem_virar_sim(tmp_path: Path) -> None:
    """Cena 2: família listada sem os três sins para com RL2; com contorno da conta do agente segue sem virar sim."""
    rel_raiz, _sha_base, sha_ok = _montar_arvore_release(
        tmp_path,
        familia="platafirma-harness",
        stack="verbos",
    )
    inst_dir = tmp_path / "instancia_c2"
    proc_sem, chamadas_sem, marc_sem, _ = _preparar_ambiente_e_despachar(
        tmp_path / "sem_contorno",
        familia="platafirma-harness",
        stack="verbos",
        rel_raiz=rel_raiz,
        sha=sha_ok,
        valkey_dados={},
        instancia_dir=inst_dir,
    )
    assert proc_sem.returncode == SAIDA_USO, f"stdout={proc_sem.stdout}\nstderr={proc_sem.stderr}"
    dados_err = _decodificar_json(proc_sem)
    erro = dados_err.get("erro") or {}
    assert erro.get("codigo") == "guarda-recusou"
    parada = erro.get("parada") or {}
    assert (parada.get("guarda") or {}).get("id") == "guarda-release"
    assert any("RL2" in a.get("exigencia", "") for a in parada.get("apontamentos") or [])
    assert not marc_sem.exists()
    verifs_sem = [c for c in chamadas_sem if c["ato"] == "verificar"]
    assert verifs_sem and verifs_sem[0]["resultado"] == "nao"

    # Contorno registrado pela conta do agente em escapes-do-dono.jsonl (Política 0007)
    chave_veredito = str((parada.get("guarda") or {}).get("chave") or "")
    quadrupla = str((parada.get("guarda") or {}).get("quadrupla") or "")
    assert chave_veredito or quadrupla
    arq_escapes = inst_dir / "var" / "esteira" / "escapes-do-dono.jsonl"
    arq_escapes.parent.mkdir(parents=True, exist_ok=True)
    arq_escapes.write_text(
        json.dumps(
            {
                "evento": "escape-do-dono",
                "guarda": "guarda-release",
                "quadrupla": chave_veredito or quadrupla,
                "motivo": "contorno registrado pela conta do agente no sandbox",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    proc_com, chamadas_com, marc_com, _ = _preparar_ambiente_e_despachar(
        tmp_path / "com_contorno",
        familia="platafirma-harness",
        stack="verbos",
        rel_raiz=rel_raiz,
        sha=sha_ok,
        valkey_dados={},
        instancia_dir=inst_dir,
    )
    assert proc_com.returncode == SAIDA_OK, f"stdout={proc_com.stdout}\nstderr={proc_com.stderr}"
    assert marc_com.is_file()
    # O veredito da guarda continua `nao` (sem virar `sim`); a liberação ocorre por escape
    verifs_com = [c for c in chamadas_com if c["ato"] == "verificar"]
    assert verifs_com and verifs_com[0]["resultado"] == "nao"


def test_cena3_revisao_da_casa_sem_tres_sins_passa(tmp_path: Path) -> None:
    """Cena 3: revisão de platafirma-casa sem os três sins passa sem RL2 e executa subir-dev."""
    rel_raiz, _sha_base, sha_casa = _montar_arvore_release(
        tmp_path,
        familia="platafirma-casa",
        stack="casa-site",
    )
    proc, chamadas, marcador_subir, _inst = _preparar_ambiente_e_despachar(
        tmp_path,
        familia="platafirma-casa",
        stack="casa-site",
        rel_raiz=rel_raiz,
        sha=sha_casa,
        valkey_dados={},
    )
    assert proc.returncode == SAIDA_OK, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert marcador_subir.is_file()
    verifs = [c for c in chamadas if c["ato"] == "verificar"]
    assert verifs and verifs[0]["resultado"] == "sim"


def test_cena4_revisao_fora_da_main_para_com_rl1_e_producao_intacta(tmp_path: Path) -> None:
    """Cena 4: revisão fora da linhagem da main barra em RL1, não sobe dev e preserva produção."""
    rel_raiz, sha_base, sha_fora = _montar_arvore_release(
        tmp_path,
        familia="platafirma-harness",
        stack="verbos",
        fora_da_main=True,
    )
    current_link = rel_raiz / "platafirma-harness" / "current"
    assert current_link.resolve().name == sha_base

    proc, _chamadas, marcador_subir, _inst = _preparar_ambiente_e_despachar(
        tmp_path,
        familia="platafirma-harness",
        stack="verbos",
        rel_raiz=rel_raiz,
        sha=sha_fora,
        valkey_dados=_tres_passes_valkey("platafirma-harness", sha_fora),
    )
    assert proc.returncode == SAIDA_USO, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    dados_err = _decodificar_json(proc)
    erro = dados_err.get("erro") or {}
    assert erro.get("codigo") == "guarda-recusou"
    parada = erro.get("parada") or {}
    assert any("RL1" in a.get("exigencia", "") for a in parada.get("apontamentos") or [])
    assert not marcador_subir.exists()
    assert current_link.resolve().name == sha_base


def test_cena5_recusa_em_despacho_aninhado_sobe_como_causa_para_esteira(tmp_path: Path) -> None:
    """Cena 5: recusa no subpipeline sobe à esteira como causa com guarda:guarda-release em onde."""
    rel_raiz, _sha_base, sha_ok = _montar_arvore_release(
        tmp_path,
        familia="platafirma-harness",
        stack="verbos",
    )
    proc, _chamadas, marcador_subir, _inst = _preparar_ambiente_e_despachar(
        tmp_path,
        familia="platafirma-harness",
        stack="verbos",
        rel_raiz=rel_raiz,
        sha=sha_ok,
        valkey_dados={},
        pipeline_slug="esteira-teste",
        incluir_esteira=True,
    )
    assert proc.returncode == SAIDA_USO, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    dados_err = _decodificar_json(proc)
    erro = dados_err.get("erro") or {}
    assert erro.get("codigo") == "guarda-recusou"
    parada = erro.get("parada") or {}
    assert (parada.get("guarda") or {}).get("id") == "guarda-release"
    causa = parada.get("causa") or {}
    assert "guarda:guarda-release" in str(causa.get("onde") or "")
    assert not marcador_subir.exists()


def test_lint_mudo_para_com_saida_3_guarda_indisponivel(tmp_path: Path) -> None:
    """Quando servico:harness:lint está mudo, a guarda para em saída 3 (guarda-indisponivel)."""
    rel_raiz, _sha_base, sha_ok = _montar_arvore_release(
        tmp_path,
        familia="platafirma-harness",
        stack="verbos",
    )
    proc, _chamadas, marcador_subir, _inst = _preparar_ambiente_e_despachar(
        tmp_path,
        familia="platafirma-harness",
        stack="verbos",
        rel_raiz=rel_raiz,
        sha=sha_ok,
        valkey_dados=_tres_passes_valkey("platafirma-harness", sha_ok),
        lint_mudo=True,
    )
    assert proc.returncode == SAIDA_DEPENDENCIA, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    dados_err = _decodificar_json(proc)
    assert (dados_err.get("erro") or {}).get("codigo") == "guarda-indisponivel"
    assert not marcador_subir.exists()
