# componente: componente:verbo-ops
# verifica: configuracao:implantacao-desenvolvimento
"""Suíte de aceite da implantação de desenvolvimento fora do tráfego (story #4504).

Exercita pelo verbo `ops` contra o Docker real e processos reais em raízes isoladas:
1. Subida fora do tráfego (`<stack>-dev`, sem nome fixo, porta efêmera em loopback, sem rede de encontro);
2. Serviço que não fica de pé (healthcheck falha -> guarda dá não, `current` e produção intactos);
3. Serviço fora (`x-platafirma.desenvolvimento.fora` não sobe; escrita em outra stack fora de `fora` barra);
4. Sem declaração (`x-platafirma.desenvolvimento` ausente -> saída 5 sem veredito, troca não começa);
5. Memória sem folga (`MemAvailable` simulado abaixo do limite -> saída 5 sem veredito, nada sobe);
6. Derrubada automática ao fim da guarda (contêiner, rede e volume `-dev` removidos);
7. Mantida (`--manter`, derrubada pela promoção seguinte e por `ops derrubar ... --desenvolvimento`);
8. Órfã (`ops limpar fossil` recolhe `-dev` sem promoção viva e preserva com `.promocao.lock` ativo);
9. Uma por vez (duas promoções concorrentes no host serializadas pela fila de promoção);
10. Stack de host (`--factory porta.app:subir_app --uds` em soquete próprio e `PF_LEITOR_UNICO=false`).
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.exige("host:casa")

HARNESS_ROOT = Path(__file__).resolve().parents[1]
BIN_OPS = HARNESS_ROOT / "bin" / "ops"
for _cam in (HARNESS_ROOT / "lib", HARNESS_ROOT / "controle" / "tests"):
    if str(_cam) not in sys.path:
        sys.path.insert(0, str(_cam))

import ops_dev_implantacao
from _olaria_local import projecao_local
from ajuda.degraus import gravar_texto_atomico

SAIDA_OK = 0
SAIDA_RECUSOU = 2
SAIDA_SEM_VEREDITO = 5
HTTP_OK = 200
PORTA_BASE_TESTE = 29100
IMAGENS_CANDIDATAS = (
    "alpine:3.20",
    "alpine:3.19",
    "alpine:latest",
    "busybox:latest",
    "postgres:16",
    "python:3.12-slim",
)
_CONTADOR_PORTA = 0


@dataclass(frozen=True, slots=True)
class OpcoesComposeTeste:
    """Opções de geração da composição de teste."""

    saude_cmd: str = "exit 0"
    com_bloco_dev: bool = True
    bloco_extra: str = ""
    mem_limit: str = ""
    instancia_bind: str = ""


def _python_de_sistema() -> str:
    casa = str(Path.home())
    for cand in ("/usr/bin/python3.12", "/usr/bin/python3", sys.executable):
        if cand and os.path.isabs(cand) and os.access(cand, os.X_OK) and not cand.startswith(casa):
            return cand
    raise RuntimeError("nenhum python de sistema fora de HOME encontrado")


def _achar_imagem_local() -> str:
    for img in IMAGENS_CANDIDATAS:
        res = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{json .Id}}", img],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return img
    ps = subprocess.run(
        ["docker", "ps", "--format", "{{json .}}"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    for linha in ps.stdout.splitlines():
        if linha.strip():
            img_ps = str(json.loads(linha).get("Image") or "").strip()
            if img_ps:
                return img_ps
    raise RuntimeError("nenhuma imagem Docker local disponível para os testes")


def _proxima_porta_prod() -> int:
    global _CONTADOR_PORTA  # noqa: PLW0603 — sequência determinística por processo de teste
    _CONTADOR_PORTA += 1
    return PORTA_BASE_TESTE + (os.getpid() % 500) * 10 + _CONTADOR_PORTA


def _listar_docker_json(args_cmd: list[str], campo: str) -> list[str]:
    res = subprocess.run(
        [*args_cmd, "--format", "{{json .}}"],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    if res.returncode != 0:
        return []
    saida: list[str] = []
    for ln in res.stdout.splitlines():
        if ln.strip():
            val = str(json.loads(ln).get(campo) or "").strip()
            if val:
                saida.append(val)
    return saida


def _inspecionar_projeto(projeto: str) -> list[dict[str, Any]]:
    cids = _listar_docker_json(
        ["docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={projeto}"],
        "ID",
    )
    if not cids:
        return []
    insp = subprocess.run(
        ["docker", "inspect", *cids],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    return json.loads(insp.stdout or "[]") if insp.returncode == 0 else []


def _limpar_projeto_docker(projeto: str) -> None:
    filtro = f"label=com.docker.compose.project={projeto}"
    cids = _listar_docker_json(["docker", "ps", "-a", "--filter", filtro], "ID")
    if cids:
        subprocess.run(["docker", "rm", "-f", "-v", "--", *cids], capture_output=True, timeout=20, check=False)
    for subcmd in ("network", "volume"):
        nomes = _listar_docker_json(["docker", subcmd, "ls", "--filter", filtro], "Name")
        if nomes:
            subprocess.run(["docker", subcmd, "rm", *nomes], capture_output=True, timeout=20, check=False)


def _limpar_rede_nomeada(nome_rede: str) -> None:
    subprocess.run(["docker", "network", "rm", nome_rede], capture_output=True, timeout=15, check=False)


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    return res.stdout.strip()


def _consultar_unix_health(py_sys: str, caminho_sock: Path) -> tuple[int, dict[str, Any]]:
    codigo_py = (
        "import json, socket, sys\n"
        "s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
        "s.settimeout(3.0)\n"
        "s.connect(sys.argv[1])\n"
        "s.sendall(b'GET /health HTTP/1.0\\r\\nHost: localhost\\r\\n\\r\\n')\n"
        "buf = b''\n"
        "while True:\n"
        "    b = s.recv(4096)\n"
        "    if not b:\n"
        "        break\n"
        "    buf += b\n"
        "s.close()\n"
        "cab, corpo = buf.decode('utf-8').split('\\r\\n\\r\\n', 1)\n"
        "st = int(cab.splitlines()[0].split()[1])\n"
        "sys.stdout.write(json.dumps({'status': st, 'corpo': json.loads(corpo)}))\n"
    )
    res = subprocess.run(
        [py_sys, "-c", codigo_py, str(caminho_sock)],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    lido = json.loads(res.stdout)
    return int(lido["status"]), dict(lido["corpo"])


def _criar_servidor_asgi_uds(destino: Path, py_sys: str) -> Path:
    """Cria lançador compatível com `uvicorn --factory porta.app:subir_app --uds <sock>`."""
    texto = (
        f"#!{py_sys}\n"
        "import asyncio, importlib, sys\n"
        "args = sys.argv[1:]\n"
        "alvo = args[args.index('--factory') + 1]\n"
        "uds = args[args.index('--uds') + 1]\n"
        "mod_nome, fn_nome = alvo.split(':', 1)\n"
        "app = getattr(importlib.import_module(mod_nome), fn_nome)()\n"
        "async def atender(reader, writer):\n"
        "    await reader.read(4096)\n"
        "    inicio = {}\n"
        "    partes = []\n"
        "    async def receive():\n"
        "        return {'type': 'http.request', 'body': b'', 'more_body': False}\n"
        "    async def send(msg):\n"
        "        if msg['type'] == 'http.response.start':\n"
        "            inicio['status'] = msg['status']\n"
        "            inicio['headers'] = msg.get('headers', [])\n"
        "        elif msg['type'] == 'http.response.body':\n"
        "            partes.append(msg.get('body', b''))\n"
        "    await app({'type': 'http', 'method': 'GET', 'path': '/health'}, receive, send)\n"
        "    corpo = b''.join(partes)\n"
        "    linhas = [f\"HTTP/1.1 {inicio.get('status', 200)} OK\\r\\n\".encode()]\n"
        "    for k, v in inicio.get('headers', []):\n"
        "        linhas.append(k + b': ' + v + b'\\r\\n')\n"
        "    linhas.append(f'content-length: {len(corpo)}\\r\\nconnection: close\\r\\n\\r\\n'.encode())\n"
        "    writer.write(b''.join(linhas) + corpo)\n"
        "    await writer.drain()\n"
        "    writer.close()\n"
        "async def main():\n"
        "    srv = await asyncio.start_unix_server(atender, path=uds)\n"
        "    async with srv:\n"
        "        await srv.serve_forever()\n"
        "asyncio.run(main())\n"
    )
    gravar_texto_atomico(destino, texto)
    destino.chmod(0o755)
    return destino


@dataclass
class CenarioOpsDev:
    """Ambiente isolado com espelho git local, registro de stacks e limpeza garantida."""

    tmp: Path
    imagem: str
    py_sys: str
    opt_dir: Path = field(init=False)
    srv_dir: Path = field(init=False)
    stub_bin: Path = field(init=False)
    topo_arq: Path = field(init=False)
    stacks_lista_arq: Path = field(init=False)
    familias_arq: Path = field(init=False)
    venvs_arq: Path = field(init=False)
    gitconfig: Path = field(init=False)
    env_base: dict[str, str] = field(init=False)
    projecoes_dir: Path = field(init=False)
    projetos_limpar: set[str] = field(default_factory=set)
    redes_limpar: set[str] = field(default_factory=set)
    familias_host_limpar: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        self.opt_dir = self.tmp / "opt"
        self.srv_dir = self.tmp / "srv"
        self.stub_bin = self.tmp / "stub-bin"
        self.topo_arq = self.tmp / "topo.json"
        self.stacks_lista_arq = self.tmp / "stacks_lista.json"
        self.familias_arq = self.tmp / "familias.json"
        self.venvs_arq = self.tmp / "venvs.json"
        self.gitconfig = self.tmp / "gitconfig"

        for pasta in (self.opt_dir / "current", self.srv_dir, self.stub_bin):
            pasta.mkdir(parents=True, exist_ok=True)

        gravar_texto_atomico(self.topo_arq, json.dumps({"stacks": {}}))
        gravar_texto_atomico(self.stacks_lista_arq, "[]")
        gravar_texto_atomico(self.familias_arq, "{}")
        gravar_texto_atomico(self.venvs_arq, "{}")
        gravar_texto_atomico(self.gitconfig, "")

        self._instalar_stubs()
        self.projecoes_dir = self.tmp / "projecoes"
        env_olaria = projecao_local(self.projecoes_dir)

        self.env_base = dict(os.environ)
        self.env_base.update(env_olaria)
        self.env_base.update(
            {
                "PF_RELEASE_RAIZ": str(self.opt_dir),
                "PLATAFIRMA_RELEASE": str(self.opt_dir / "current"),
                "PLATAFIRMA_INSTANCIA": str(self.srv_dir),
                "PLATAFIRMA_FAMILIAS": str(self.familias_arq),
                "PLATAFIRMA_VENVS": str(self.venvs_arq),
                "PLATAFIRMA_PYTHON": self.py_sys,
                "DEPLOY_TOPO_ARQUIVO": str(self.topo_arq),
                "DEPLOY_ENV_DIR": str(self.tmp / "run-env"),
                "GIT_CONFIG_GLOBAL": str(self.gitconfig),
                "PF_RELEASE_PORTA": "0",
                "PF_PORTA_DEV": "0",
                "PF_SUJEITO": "claudinho",
                "PF_DEV_TIMEOUT_S": "10",
                "INFRA_FOSSIL_PREFIXO_JOB": f"pf-job-isolado-{uuid.uuid4().hex[:8]}-",
                "PATH": f"{self.stub_bin}{os.pathsep}{self.env_base.get('PATH', '')}",
            }
        )

    def _instalar_stubs(self) -> None:
        acervo = self.stub_bin / "acervo"
        gravar_texto_atomico(
            acervo,
            "#!/usr/bin/env bash\n"
            'if [ "$1" = "ler" ] && [ "$2" = "casa" ] && [ "$3" = "stack" ]; then\n'
            f'  cat "{self.stacks_lista_arq}"\n'
            "  exit 0\n"
            "fi\n"
            'if [ "$1" = "listar" ] && [ "$2" = "casa" ] && [ "$3" = "topologia" ]; then\n'
            f'  cat "{self.stacks_lista_arq}"\n'
            "  exit 0\n"
            "fi\n"
            "exit 1\n",
        )
        acervo.chmod(0o755)

        for util in ("gh", "tarefas"):
            arq = self.stub_bin / util
            gravar_texto_atomico(arq, "#!/usr/bin/env bash\nexit 1\n")
            arq.chmod(0o755)

    def _gravar_stacks(self, lista: list[dict[str, Any]]) -> None:
        """Grava a lista de stacks do cenário e a projeção `stacks.json` que a produção lê (0012)."""
        gravar_texto_atomico(self.stacks_lista_arq, json.dumps(lista))
        arq = self.projecoes_dir / "current" / "stacks.json"
        dados = json.loads(arq.read_text(encoding="utf-8"))
        dados["stacks"] = lista
        gravar_texto_atomico(arq, json.dumps(dados))

    def registrar_familia_e_stack(
        self,
        familia: str,
        stack: str | None,
        compose_rel: str = "docker-compose.yml",
        projeto: str | None = None,
    ) -> tuple[Path, Path]:
        wt = self.tmp / "wt" / familia
        forge = self.tmp / "forge" / f"{familia}.git"
        wt.mkdir(parents=True, exist_ok=True)
        forge.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", "--bare", str(forge)], check=True, timeout=15)

        url_fake = f"https://github.com/exemplo/{familia}.git"
        atual_gitcfg = self.gitconfig.read_text(encoding="utf-8")
        gravar_texto_atomico(self.gitconfig, atual_gitcfg + f'[url "{forge}"]\n    insteadOf = {url_fake}\n')

        fams = json.loads(self.familias_arq.read_text(encoding="utf-8"))
        fams[familia] = url_fake
        gravar_texto_atomico(self.familias_arq, json.dumps(fams))

        _git(wt, "init", "-q", "-b", "main")
        _git(wt, "config", "user.name", "teste")
        _git(wt, "config", "user.email", "teste@local")
        _git(wt, "remote", "add", "origin", str(forge))

        if stack is not None:
            proj_efetivo = projeto or stack
            entrada = {
                "slug": stack,
                "repo": familia,
                "compose": compose_rel,
                "projeto": proj_efetivo,
                "papel": "stack de teste",
                "reversao": {"via": "promover", "janela_min": 1, "quem": "ti"},
            }
            lista = [x for x in json.loads(self.stacks_lista_arq.read_text(encoding="utf-8")) if x.get("slug") != stack]
            lista.append(entrada)
            self._gravar_stacks(lista)

            topo = json.loads(self.topo_arq.read_text(encoding="utf-8"))
            topo["stacks"][stack] = entrada
            gravar_texto_atomico(self.topo_arq, json.dumps(topo))

            self.projetos_limpar.update({stack, f"{stack}-dev"})
            self.redes_limpar.update({f"pf-{stack}", f"pf-{stack}-dev", f"pf-borda-{stack}"})
        else:
            lista = json.loads(self.stacks_lista_arq.read_text(encoding="utf-8"))
            lista.append(
                {
                    "slug": familia.removeprefix("platafirma-"),
                    "repo": familia,
                    "compose": None,
                    "papel": "host",
                    "reversao": {"via": "promover"},
                }
            )
            self._gravar_stacks(lista)
            self.familias_host_limpar.add(familia)

        return wt, forge

    def commitar_e_empurrar(self, wt: Path, arquivos: dict[str, str], msg: str = "rev") -> str:
        for rel, conteudo in arquivos.items():
            arq = wt / rel
            arq.parent.mkdir(parents=True, exist_ok=True)
            gravar_texto_atomico(arq, conteudo)
        _git(wt, "add", "-A")
        _git(wt, "commit", "-q", "-m", msg)
        _git(wt, "push", "-q", "-u", "origin", "main")
        return _git(wt, "rev-parse", "HEAD")

    def rodar_ops(self, *args: str, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = dict(self.env_base)
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [str(BIN_OPS), *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

    def current_de(self, familia: str) -> str:
        cur = self.opt_dir / familia / "current"
        return cur.resolve().name if cur.is_symlink() else ""

    def encerrar(self) -> None:
        pontos = self.srv_dir / "var" / "deploy"
        for fam in self.familias_host_limpar:
            with contextlib.suppress(Exception):
                ops_dev_implantacao.derrubar_host_dev(fam, pontos_dir=pontos)
        for proj in sorted(self.projetos_limpar):
            _limpar_projeto_docker(proj)
        for rede in sorted(self.redes_limpar):
            _limpar_rede_nomeada(rede)


@pytest.fixture
def cenario(tmp_path: Path) -> Iterator[CenarioOpsDev]:
    amb = CenarioOpsDev(tmp=tmp_path, imagem=_achar_imagem_local(), py_sys=_python_de_sistema())
    try:
        yield amb
    finally:
        amb.encerrar()


_OPCOES_COMPOSE_PADRAO = OpcoesComposeTeste()


def _compose_basico(
    stack: str,
    imagem: str,
    porta_host: int,
    opcoes: OpcoesComposeTeste | None = None,
) -> str:
    opc = opcoes if opcoes is not None else _OPCOES_COMPOSE_PADRAO
    bloco_dev = ""
    if opc.com_bloco_dev:
        corpo_dev = opc.bloco_extra if opc.bloco_extra else "    fora: []\n"
        bloco_dev = f"x-platafirma:\n  desenvolvimento:\n{corpo_dev}"
    linha_mem = f"    mem_limit: {opc.mem_limit}\n" if opc.mem_limit else ""
    bind_inst = f"      - {opc.instancia_bind}:/dados-instancia\n" if opc.instancia_bind else ""
    return (
        f"name: {stack}\n"
        f"{bloco_dev}"
        "services:\n"
        "  app:\n"
        f"    image: {imagem}\n"
        f"    container_name: {stack}-app-fixo\n"
        "    stop_grace_period: 0s\n"
        '    entrypoint: ["/bin/sh", "-c"]\n'
        '    command: ["exec sleep 300"]\n'
        f"{linha_mem}"
        "    ports:\n"
        f'      - "127.0.0.1:{porta_host}:8080"\n'
        "    volumes:\n"
        "      - dados:/dados\n"
        f"{bind_inst}"
        "    healthcheck:\n"
        f'      test: ["CMD-SHELL", "{opc.saude_cmd}"]\n'
        "      interval: 1s\n"
        "      timeout: 1s\n"
        "      retries: 1\n"
        "      start_period: 0s\n"
        "    networks:\n"
        "      interna: {}\n"
        "      borda:\n"
        f"        aliases: [{stack}-borda]\n"
        "networks:\n"
        "  interna:\n"
        f"    name: pf-{stack}\n"
        "  borda:\n"
        f"    name: pf-borda-{stack}\n"
        "volumes:\n"
        "  dados: {}\n"
    )


def _subir_producao_inicial(cenario: CenarioOpsDev, familia: str, stack: str, sha1: str) -> str:
    r_prom = cenario.rodar_ops("promover", familia, sha1)
    assert r_prom.returncode == SAIDA_OK, r_prom.stdout + r_prom.stderr
    r_up = cenario.rodar_ops("subir", "instancia", f"stack:{stack}")
    assert r_up.returncode == SAIDA_OK, r_up.stdout + r_up.stderr
    conts = _inspecionar_projeto(stack)
    assert len(conts) == 1
    return str(conts[0]["Id"])


def _criar_gancho_retrato_guarda(cenario: CenarioOpsDev, familia: str, stack: str, retrato_arq: Path) -> Path:
    gancho = cenario.tmp / "guarda_inspeciona.py"
    gravar_texto_atomico(
        gancho,
        f"#!{cenario.py_sys}\n"
        "import json, pathlib, subprocess\n"
        f"stack = {stack!r}\n"
        f"familia = {familia!r}\n"
        f"opt = pathlib.Path({str(cenario.opt_dir)!r})\n"
        "ps = subprocess.run(['docker', 'ps', '-a', '--filter', f'label=com.docker.compose.project={stack}-dev', '--format', '{{json .}}'], capture_output=True, text=True, check=True)\n"
        "ids = [json.loads(l)['ID'] for l in ps.stdout.splitlines() if l.strip()]\n"
        "insp = json.loads(subprocess.run(['docker', 'inspect', *ids], capture_output=True, text=True, check=True).stdout)\n"
        "cur = (opt / familia / 'current').resolve().name\n"
        f"pathlib.Path({str(retrato_arq)!r}).write_text(json.dumps({{'current_durante_guarda': cur, 'dev': insp}}), encoding='utf-8')\n",
    )
    gancho.chmod(0o755)
    return gancho


@dataclass(frozen=True, slots=True)
class ParPromocoesConcorrentes:
    fam_a: str
    sha_a2: str
    fam_b: str
    stack_b: str
    sha_b1: str
    sha_b2: str
    cid_b1: str


def _executar_duas_promocoes_serializadas(
    cenario: CenarioOpsDev,
    par: ParPromocoesConcorrentes,
) -> tuple[str, str]:
    fifo_a_entrou = cenario.tmp / "fifo_a_entrou"
    fifo_liberar_a = cenario.tmp / "fifo_liberar_a"
    os.mkfifo(fifo_a_entrou)
    os.mkfifo(fifo_liberar_a)

    gancho_a = cenario.tmp / "gancho_espera.py"
    gravar_texto_atomico(
        gancho_a,
        f"#!{cenario.py_sys}\n"
        "import pathlib, subprocess, sys\n"
        f"if sys.argv[1] == {par.fam_a!r}:\n"
        f"    pathlib.Path({str(fifo_a_entrou)!r}).write_text('pronto\\n', encoding='utf-8')\n"
        f"    _ = pathlib.Path({str(fifo_liberar_a)!r}).read_text(encoding='utf-8')\n",
    )
    gancho_a.chmod(0o755)

    env_a = dict(cenario.env_base)
    env_a["PF_PROMOVER_GUARDA_CMD"] = str(gancho_a)
    proc_a = subprocess.Popen(
        [str(BIN_OPS), "promover", par.fam_a, par.sha_a2],
        env=env_a,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    proc_b: subprocess.Popen[str] | None = None
    try:
        # Bloqueia de forma determinística no FIFO até A estar dentro da guarda de desenvolvimento.
        sinal = fifo_a_entrou.read_text(encoding="utf-8").strip()
        assert sinal == "pronto"

        proc_b = subprocess.Popen(
            [str(BIN_OPS), "promover", par.fam_b, par.sha_b2],
            env=dict(cenario.env_base),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        # Lê a linha `fila:` de stderr de B (emitida assim que B encontra `.promocao.lock` ocupada).
        assert proc_b.stderr is not None
        primeira_err_b = proc_b.stderr.readline()
        assert "fila:" in primeira_err_b
        assert cenario.current_de(par.fam_b) == par.sha_b1
        conts_b = _inspecionar_projeto(par.stack_b)
        assert len(conts_b) == 1 and conts_b[0]["Id"] == par.cid_b1

        fifo_liberar_a.write_text("seguir\n", encoding="utf-8")
        out_a, err_a = proc_a.communicate(timeout=45)
        out_b, resto_err_b = proc_b.communicate(timeout=60)
        assert proc_a.returncode == SAIDA_OK, out_a + err_a
        assert proc_b.returncode == SAIDA_OK, out_b + primeira_err_b + resto_err_b
        return primeira_err_b + resto_err_b, cenario.current_de(par.fam_b)
    finally:
        with contextlib.suppress(OSError):
            proc_a.kill()
        if proc_b is not None:
            with contextlib.suppress(OSError):
                proc_b.kill()


def test_subida_fora_do_trafego_e_derrubada_ao_fim_da_guarda(cenario: CenarioOpsDev) -> None:
    """Cenas 1 e 6: sobe como `<stack>-dev` isolada da produção durante a guarda e some ao fim."""
    suf = uuid.uuid4().hex[:6]
    stack, familia = f"fxiso{suf}", f"familia-fxiso{suf}"
    porta_prod = _proxima_porta_prod()
    pasta_inst_rw = cenario.srv_dir / "rw-prod"
    pasta_inst_rw.mkdir(parents=True, exist_ok=True)
    opcoes = OpcoesComposeTeste(instancia_bind=str(pasta_inst_rw))

    wt, _ = cenario.registrar_familia_e_stack(familia, stack)
    sha1 = cenario.commitar_e_empurrar(wt, {"docker-compose.yml": _compose_basico(stack, cenario.imagem, porta_prod, opcoes)}, "v1")
    cid_prod_antes = _subir_producao_inicial(cenario, familia, stack, sha1)
    assert cid_prod_antes != "" and cenario.current_de(familia) == sha1

    sha2 = cenario.commitar_e_empurrar(
        wt,
        {"docker-compose.yml": _compose_basico(stack, cenario.imagem, porta_prod, opcoes), "MARCA": "v2\n"},
        "v2",
    )
    retrato_arq = cenario.tmp / "retrato_guarda.json"
    gancho = _criar_gancho_retrato_guarda(cenario, familia, stack, retrato_arq)

    res = cenario.rodar_ops("promover", familia, sha2, env_extra={"PF_PROMOVER_GUARDA_CMD": str(gancho)})
    assert res.returncode == SAIDA_OK, res.stdout + res.stderr

    retrato = json.loads(retrato_arq.read_text(encoding="utf-8"))
    assert retrato["current_durante_guarda"] == sha1
    cont_dev = retrato["dev"][0]
    assert str(cont_dev["Name"]).lstrip("/") != f"{stack}-app-fixo"

    redes_dev = list((cont_dev["NetworkSettings"]["Networks"] or {}).keys())
    assert f"pf-borda-{stack}" not in redes_dev
    assert f"pf-{stack}-dev" in redes_dev

    portas_pub = cont_dev["NetworkSettings"]["Ports"]["8080/tcp"]
    assert portas_pub[0]["HostIp"] == "127.0.0.1"
    assert int(portas_pub[0]["HostPort"]) != porta_prod
    assert "/dados-instancia" not in [m["Destination"] for m in cont_dev.get("Mounts", [])]

    assert _inspecionar_projeto(f"{stack}-dev") == []
    assert _listar_docker_json(["docker", "network", "ls", "--filter", f"name=pf-{stack}-dev"], "Name") == []
    assert _listar_docker_json(["docker", "volume", "ls", "--filter", f"name={stack}-dev-dados"], "Name") == []
    assert cenario.current_de(familia) == sha2


def test_servico_que_nao_fica_de_pe_barra_antes_da_troca(cenario: CenarioOpsDev) -> None:
    """Cena 2: healthcheck falha em `<stack>-dev` -> guarda dá não e produção segue na release anterior."""
    suf = uuid.uuid4().hex[:6]
    stack, familia = f"fxfail{suf}", f"familia-fxfail{suf}"
    porta_prod = _proxima_porta_prod()

    wt, _ = cenario.registrar_familia_e_stack(familia, stack)
    sha1 = cenario.commitar_e_empurrar(wt, {"docker-compose.yml": _compose_basico(stack, cenario.imagem, porta_prod)}, "saudavel")
    cid_prod_v1 = _subir_producao_inicial(cenario, familia, stack, sha1)

    sha_quebrado = cenario.commitar_e_empurrar(
        wt,
        {"docker-compose.yml": _compose_basico(stack, cenario.imagem, porta_prod, OpcoesComposeTeste(saude_cmd="exit 1"))},
        "quebrado",
    )
    res = cenario.rodar_ops("promover", familia, sha_quebrado)
    assert res.returncode == SAIDA_RECUSOU, res.stdout + res.stderr
    assert "guarda-recusou" in res.stderr
    assert cenario.current_de(familia) == sha1

    conts_prod = _inspecionar_projeto(stack)
    assert len(conts_prod) == 1 and conts_prod[0]["Id"] == cid_prod_v1
    assert _inspecionar_projeto(f"{stack}-dev") == []


def test_servico_declarado_fora_nao_sobe_e_escritor_nao_declarado_barra(cenario: CenarioOpsDev) -> None:
    """Cena 3 e Regra nova 1: serviço em `fora` não sobe; escritor externo fora de `fora` dá não."""
    suf = uuid.uuid4().hex[:6]
    stack, familia = f"fxfora{suf}", f"familia-fxfora{suf}"
    rede_ext = f"pf-leitura-ext-{suf}"
    cenario.redes_limpar.add(rede_ext)
    subprocess.run(["docker", "network", "create", rede_ext], check=True, capture_output=True, timeout=15)

    wt, _ = cenario.registrar_familia_e_stack(familia, stack)
    compose_ok = (
        f"name: {stack}\n"
        "x-platafirma:\n"
        "  desenvolvimento:\n"
        "    fora: [tunel, consumidor-fila]\n"
        "    redes_leitura: [outra]\n"
        "services:\n"
        "  api:\n"
        f"    image: {cenario.imagem}\n"
        "    stop_grace_period: 0s\n"
        '    entrypoint: ["/bin/sh", "-c"]\n'
        '    command: ["exec sleep 300"]\n'
        "    environment:\n"
        "      POSTGRES_HOST: banco-outra\n"
        "      POSTGRES_USER: casa_leitor\n"
        "    networks: [outra]\n"
        "  tunel:\n"
        f"    image: {cenario.imagem}\n"
        "    stop_grace_period: 0s\n"
        '    entrypoint: ["/bin/sh", "-c"]\n'
        '    command: ["exec sleep 300"]\n'
        "  consumidor-fila:\n"
        f"    image: {cenario.imagem}\n"
        "    stop_grace_period: 0s\n"
        '    entrypoint: ["/bin/sh", "-c"]\n'
        '    command: ["exec sleep 300"]\n'
        "    environment:\n"
        "      CONSOME_FILA: '1'\n"
        "    networks: [outra]\n"
        "networks:\n"
        "  outra:\n"
        "    external: true\n"
        f"    name: {rede_ext}\n"
    )
    sha1 = cenario.commitar_e_empurrar(wt, {"docker-compose.yml": compose_ok}, "com-fora")
    res_ok = cenario.rodar_ops("promover", familia, sha1, "--manter")
    assert res_ok.returncode == SAIDA_OK, res_ok.stdout + res_ok.stderr

    servicos_dev = [c["Config"]["Labels"]["com.docker.compose.service"] for c in _inspecionar_projeto(f"{stack}-dev")]
    assert servicos_dev == ["api"]

    compose_viola = compose_ok.replace("fora: [tunel, consumidor-fila]", "fora: [tunel]")
    sha2 = cenario.commitar_e_empurrar(wt, {"docker-compose.yml": compose_viola}, "sem-fora-fila")
    res_viola = cenario.rodar_ops("promover", familia, sha2)
    assert res_viola.returncode == SAIDA_RECUSOU, res_viola.stdout + res_viola.stderr
    assert cenario.current_de(familia) == sha1


def test_sem_declaracao_e_memoria_sem_folga_ficam_sem_veredito(cenario: CenarioOpsDev) -> None:
    """Cenas 4 e 5: ausência do bloco ou limite de memória acima do disponível saem 5 sem iniciar a troca."""
    suf = uuid.uuid4().hex[:6]
    stack, familia = f"fxsem{suf}", f"familia-fxsem{suf}"
    porta_prod = _proxima_porta_prod()

    wt, _ = cenario.registrar_familia_e_stack(familia, stack)
    sha1 = cenario.commitar_e_empurrar(wt, {"docker-compose.yml": _compose_basico(stack, cenario.imagem, porta_prod)}, "base")
    assert cenario.rodar_ops("promover", familia, sha1).returncode == SAIDA_OK

    sha_sem_bloco = cenario.commitar_e_empurrar(
        wt,
        {"docker-compose.yml": _compose_basico(stack, cenario.imagem, porta_prod, OpcoesComposeTeste(com_bloco_dev=False))},
        "sem-bloco",
    )
    r_sem = cenario.rodar_ops("promover", familia, sha_sem_bloco, env_extra={"PF_EXIGIR_BLOCO_DEV": "1"})
    assert r_sem.returncode == SAIDA_SEM_VEREDITO, r_sem.stdout + r_sem.stderr
    assert cenario.current_de(familia) == sha1
    assert _inspecionar_projeto(f"{stack}-dev") == []

    meminfo_baixo = cenario.tmp / "meminfo_simulado"
    gravar_texto_atomico(meminfo_baixo, "MemTotal:       1048576 kB\nMemAvailable:    131072 kB\n")
    sha_pesada = cenario.commitar_e_empurrar(
        wt,
        {"docker-compose.yml": _compose_basico(stack, cenario.imagem, porta_prod, OpcoesComposeTeste(mem_limit="512m"))},
        "pesada",
    )
    r_mem = cenario.rodar_ops("promover", familia, sha_pesada, env_extra={"INFRA_MEMINFO": str(meminfo_baixo)})
    assert r_mem.returncode == SAIDA_SEM_VEREDITO, r_mem.stdout + r_mem.stderr
    assert cenario.current_de(familia) == sha1
    assert _inspecionar_projeto(f"{stack}-dev") == []


def test_mantida_substituida_na_proxima_promocao_e_derrubada_pelo_ops(cenario: CenarioOpsDev) -> None:
    """Cena 7: `--manter` preserva `<stack>-dev`, promoção seguinte a derruba antes e `ops derrubar --desenvolvimento` limpa."""
    suf = uuid.uuid4().hex[:6]
    stack, familia = f"fxman{suf}", f"familia-fxman{suf}"
    porta_prod = _proxima_porta_prod()

    wt, _ = cenario.registrar_familia_e_stack(familia, stack)
    sha1 = cenario.commitar_e_empurrar(wt, {"docker-compose.yml": _compose_basico(stack, cenario.imagem, porta_prod)}, "v1")
    cid_prod = _subir_producao_inicial(cenario, familia, stack, sha1)
    assert cid_prod != ""

    sha2 = cenario.commitar_e_empurrar(wt, {"docker-compose.yml": _compose_basico(stack, cenario.imagem, porta_prod), "REV": "2\n"}, "v2")
    assert cenario.rodar_ops("promover", familia, sha2, "--manter").returncode == SAIDA_OK
    cid_dev_v2 = str(_inspecionar_projeto(f"{stack}-dev")[0]["Id"])

    sha3 = cenario.commitar_e_empurrar(wt, {"docker-compose.yml": _compose_basico(stack, cenario.imagem, porta_prod), "REV": "3\n"}, "v3")
    assert cenario.rodar_ops("promover", familia, sha3, "--manter").returncode == SAIDA_OK
    conts_v3 = _inspecionar_projeto(f"{stack}-dev")
    assert len(conts_v3) == 1 and str(conts_v3[0]["Id"]) != cid_dev_v2
    assert subprocess.run(["docker", "inspect", cid_dev_v2], capture_output=True, timeout=10, check=False).returncode != 0

    r_down = cenario.rodar_ops("derrubar", "instancia", f"stack:{stack}", "--desenvolvimento")
    assert r_down.returncode == SAIDA_OK, r_down.stdout + r_down.stderr
    assert _inspecionar_projeto(f"{stack}-dev") == []
    assert _inspecionar_projeto(stack)[0]["State"]["Status"] == "running"


def test_orfa_recolhida_por_ops_limpar_fossil_so_sem_promocao_viva(cenario: CenarioOpsDev) -> None:
    """Cena 8: `ops limpar fossil` preserva `-dev` com `.promocao.lock` retido e recolhe quando órfã."""
    suf = uuid.uuid4().hex[:6]
    stack, familia = f"fxorf{suf}", f"familia-fxorf{suf}"
    porta_prod = _proxima_porta_prod()

    wt, _ = cenario.registrar_familia_e_stack(familia, stack)
    sha1 = cenario.commitar_e_empurrar(wt, {"docker-compose.yml": _compose_basico(stack, cenario.imagem, porta_prod)}, "v1")
    assert cenario.rodar_ops("promover", familia, sha1, "--manter").returncode == SAIDA_OK
    assert len(_inspecionar_projeto(f"{stack}-dev")) == 1

    lock_arq = cenario.srv_dir / "var" / "release" / ".promocao.lock"
    lock_arq.parent.mkdir(parents=True, exist_ok=True)
    with lock_arq.open("a+", encoding="utf-8") as fd_lock:
        fcntl.flock(fd_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        r_viva = cenario.rodar_ops("limpar", "fossil")
        assert r_viva.returncode == SAIDA_OK, r_viva.stdout + r_viva.stderr
        assert f"fica: {stack}-dev (promoção viva na fila)" in r_viva.stdout
        assert len(_inspecionar_projeto(f"{stack}-dev")) == 1
        fcntl.flock(fd_lock, fcntl.LOCK_UN)

    r_orfa = cenario.rodar_ops("limpar", "fossil")
    assert r_orfa.returncode == SAIDA_OK, r_orfa.stdout + r_orfa.stderr
    assert f"saiu: {stack}-dev" in r_orfa.stdout
    assert _inspecionar_projeto(f"{stack}-dev") == []


def test_duas_promocoes_no_mesmo_host_rodam_uma_por_vez(cenario: CenarioOpsDev) -> None:
    """Cena 9: segunda promoção aguarda a fila de promoção mantendo sua produção na release anterior."""
    suf = uuid.uuid4().hex[:6]
    stack_a, fam_a = f"fxa{suf}", f"familia-a-{suf}"
    stack_b, fam_b = f"fxb{suf}", f"familia-b-{suf}"

    wt_a, _ = cenario.registrar_familia_e_stack(fam_a, stack_a)
    wt_b, _ = cenario.registrar_familia_e_stack(fam_b, stack_b)

    sha_a1 = cenario.commitar_e_empurrar(wt_a, {"docker-compose.yml": _compose_basico(stack_a, cenario.imagem, _proxima_porta_prod())}, "a1")
    sha_b1 = cenario.commitar_e_empurrar(wt_b, {"docker-compose.yml": _compose_basico(stack_b, cenario.imagem, _proxima_porta_prod())}, "b1")
    assert cenario.rodar_ops("promover", fam_a, sha_a1).returncode == SAIDA_OK
    cid_b1 = _subir_producao_inicial(cenario, fam_b, stack_b, sha_b1)

    sha_a2 = cenario.commitar_e_empurrar(wt_a, {"docker-compose.yml": _compose_basico(stack_a, cenario.imagem, _proxima_porta_prod()), "M": "a2\n"}, "a2")
    sha_b2 = cenario.commitar_e_empurrar(wt_b, {"docker-compose.yml": _compose_basico(stack_b, cenario.imagem, _proxima_porta_prod()), "M": "b2\n"}, "b2")

    err_b, cur_b_final = _executar_duas_promocoes_serializadas(
        cenario,
        ParPromocoesConcorrentes(
            fam_a=fam_a,
            sha_a2=sha_a2,
            fam_b=fam_b,
            stack_b=stack_b,
            sha_b1=sha_b1,
            sha_b2=sha_b2,
            cid_b1=cid_b1,
        ),
    )
    assert "fila:" in err_b
    assert cur_b_final == sha_b2


def test_stack_de_host_sobe_porta_em_socket_proprio_com_leitor_em_processo(cenario: CenarioOpsDev) -> None:
    """Cena 10: família de host sobe porta de desenvolvimento em soquete próprio sem túnel e com leitor local."""
    uvicorn_fx = _criar_servidor_asgi_uds(cenario.tmp / "uvicorn-fixture", cenario.py_sys)
    familia = "platafirma-porta"
    wt, _ = cenario.registrar_familia_e_stack(familia, None)

    app_py = (
        "import json, os\n"
        "def subir_app():\n"
        "    async def app(scope, receive, send):\n"
        "        corpo = json.dumps({\n"
        "            'ok': True,\n"
        "            'leitor_unico': os.environ.get('PF_LEITOR_UNICO'),\n"
        "            'ambiente': os.environ.get('PF_AMBIENTE_IMPLANTACAO'),\n"
        "            'tunnel_token': os.environ.get('TUNNEL_TOKEN'),\n"
        "            'pythonpath': os.environ.get('PYTHONPATH', ''),\n"
        "        }).encode('utf-8')\n"
        "        await send({'type': 'http.response.start', 'status': 200, 'headers': [(b'content-type', b'application/json')]})\n"
        "        await send({'type': 'http.response.body', 'body': corpo})\n"
        "    return app\n"
    )
    sha1 = cenario.commitar_e_empurrar(wt, {"porta/__init__.py": "", "porta/app.py": app_py}, "porta-host-v1")

    res = cenario.rodar_ops(
        "promover",
        familia,
        sha1,
        "--manter",
        env_extra={
            "PF_PORTA_DEV": "1",
            "PF_PORTA_DEV_UVICORN": str(uvicorn_fx),
            "TUNNEL_TOKEN": "segredo-que-nao-deve-entrar",
        },
    )
    assert res.returncode == SAIDA_OK, res.stdout + res.stderr

    estado_host = json.loads((cenario.srv_dir / "var" / "deploy" / ".dev-host-porta.json").read_text(encoding="utf-8"))
    sock_path = Path(estado_host["socket"])
    assert sock_path.exists()

    status_http, dados_health = _consultar_unix_health(cenario.py_sys, sock_path)
    assert status_http == HTTP_OK
    assert dados_health["ok"] is True
    assert dados_health["leitor_unico"] == "false"
    assert dados_health["ambiente"] == "desenvolvimento"
    assert dados_health["tunnel_token"] is None
    assert sha1 in dados_health["pythonpath"]

    r_down = cenario.rodar_ops("derrubar", "instancia", "stack:porta", "--desenvolvimento")
    assert r_down.returncode == SAIDA_OK, r_down.stdout + r_down.stderr
    assert not sock_path.exists()


def test_servico_com_build_sem_image_e_recusa_de_network_mode(cenario: CenarioOpsDev) -> None:
    """Serviço com `build:` sem `image:` usa tag própria `<stack>-dev-<servico>` sem sobrescrever produção; `network_mode` fora de `fora` barra."""
    suf = uuid.uuid4().hex[:6]
    stack = f"fxbuild{suf}"
    projeto_orig = f"proj-{stack}"
    familia = f"familia-{stack}"
    img_construida = f"{stack}-dev-app"

    decl = ops_dev_implantacao.DeclaracaoDesenvolvimento(fora=frozenset(), redes_leitura=frozenset(), redes_fora=frozenset())
    reescrito = ops_dev_implantacao.reescrever_composicao_desenvolvimento(
        stack,
        {"name": projeto_orig, "services": {"app": {"build": {"context": "."}}}},
        decl,
        instancia_dir=cenario.srv_dir,
    )
    assert reescrito["services"]["app"]["image"] == img_construida
    assert "build" not in reescrito["services"]["app"]

    wt, _ = cenario.registrar_familia_e_stack(familia, stack, projeto=projeto_orig)
    compose_build = (
        f"name: {projeto_orig}\n"
        "x-platafirma:\n"
        "  desenvolvimento:\n"
        "    fora: []\n"
        "services:\n"
        "  app:\n"
        "    build: .\n"
        "    stop_grace_period: 0s\n"
        '    entrypoint: ["/bin/sh", "-c"]\n'
        '    command: ["exec sleep 300"]\n'
        "    healthcheck:\n"
        '      test: ["CMD-SHELL", "exit 0"]\n'
        "      interval: 1s\n"
        "      timeout: 1s\n"
        "      retries: 1\n"
        "      start_period: 0s\n"
    )
    sha1 = cenario.commitar_e_empurrar(
        wt,
        {"Dockerfile": f"FROM {cenario.imagem}\n", "docker-compose.yml": compose_build},
        "build-sem-image",
    )
    try:
        res_ok = cenario.rodar_ops("promover", familia, sha1, "--manter")
        assert res_ok.returncode == SAIDA_OK, res_ok.stdout + res_ok.stderr
        conts_dev = _inspecionar_projeto(f"{stack}-dev")
        assert len(conts_dev) == 1
        assert conts_dev[0]["Config"]["Image"] == img_construida

        compose_host_net = compose_build + "    network_mode: host\n"
        sha2 = cenario.commitar_e_empurrar(
            wt,
            {"Dockerfile": f"FROM {cenario.imagem}\n", "docker-compose.yml": compose_host_net},
            "com-network-mode-host",
        )
        res_recusa = cenario.rodar_ops("promover", familia, sha2)
        assert res_recusa.returncode == SAIDA_RECUSOU, res_recusa.stdout + res_recusa.stderr
        assert "guarda-recusou" in res_recusa.stderr
        assert cenario.current_de(familia) == sha1
    finally:
        _limpar_projeto_docker(f"{stack}-dev")
        subprocess.run(["docker", "image", "rm", "-f", img_construida], capture_output=True, timeout=15, check=False)
