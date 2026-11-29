# componente: componente:harness
"""Provas de fronteira entre as três stacks (porta, verbos e leitor-escritor — story #4515)."""

from __future__ import annotations

import ast
import dataclasses
import http.server
import io
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Self

import pytest

RAIZ = Path(__file__).resolve().parents[1]
LIB = RAIZ / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

from cliente_io.escritor import (
    ClienteEscritor,
    ConfigCliente,
    TransporteEscritor,
    consultar_saude,
    enviar_escrita,
)
from cliente_io.escritor_borda import carregar_politica
from cliente_io.escritor_tipos import (
    ContextoEscrita,
    PedidoEscrita,
    PoliticaEscrita,
    RecusaEscrita,
)
from cliente_io.leitor import (
    ClienteLeitor,
    ContextoChamada,
    ErroClienteLeitor,
    TransporteLeitor,
)
from cliente_io.quadro import VERSAO_PROTOCOLO
from cliente_io.recusa import CAMPOS as CAMPOS_SEIS

_MODULOS_PROIBIDOS_FORA_DA_PROPRIA_MORADA = frozenset({"leitura", "escrita", "porta"})
_RE_MODULO_SHELL_PROIBIDO = re.compile(r"\bpython3?\s+-m\s+(?:leitura|escrita)\b")


def _ler_quadro_bruto(conn: socket.socket) -> bytes:
    cab = b""
    while len(cab) < 4:
        pedaco = conn.recv(4 - len(cab))
        if not pedaco:
            raise EOFError("cabecalho truncado")
        cab += pedaco
    (tam,) = struct.unpack(">I", cab)
    corpo = b""
    while len(corpo) < tam:
        pedaco = conn.recv(tam - len(corpo))
        if not pedaco:
            raise EOFError("corpo truncado")
        corpo += pedaco
    return corpo


def _escrever_quadro_bruto(conn: socket.socket, payload: dict[str, Any]) -> None:
    dados = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    conn.sendall(struct.pack(">I", len(dados)) + dados)


class _ServidorSoqueteTeste:
    """Servidor AF_UNIX efêmero em thread para exercitar protocolos N-1 e validação de versão."""

    def __init__(self, sock_path: Path, handler: Any) -> None:
        self.sock_path = sock_path
        self._handler = handler
        self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._srv.bind(str(sock_path))
        self._srv.listen(8)
        self._srv.settimeout(0.2)
        self._parar = threading.Event()
        self.recebidos: list[dict[str, Any] | bytes] = []
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._parar.set()
        self._srv.close()
        self._thread.join(timeout=2.0)
        self.sock_path.unlink(missing_ok=True)

    def _loop(self) -> None:
        while not self._parar.is_set():
            try:
                conn, _ = self._srv.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with conn:
                try:
                    bruto = _ler_quadro_bruto(conn)
                except EOFError:
                    continue
                resp = self._handler(bruto, self.recebidos)
                if resp is not None:
                    _escrever_quadro_bruto(conn, resp)


class _ServidorOlariaVazio:
    """Servidor HTTP local hermético respondendo fichas vazias para o gate de terceiros do release."""

    def __init__(self) -> None:
        corpo = json.dumps({"yaml": "classe: stack\nfichas: []\n"}).encode("utf-8")

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                tam = int(self.headers.get("Content-Length", "0"))
                if tam:
                    self.rfile.read(tam)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(corpo)))
                self.end_headers()
                self.wfile.write(corpo)

            def log_message(self, *_args: object) -> None:
                return

        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self._srv.server_address[1]}"
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._srv.shutdown()
        self._srv.server_close()
        self._thread.join(timeout=2.0)


def _politica_teste(prazo_max_s: int = 5) -> PoliticaEscrita:
    return PoliticaEscrita(
        versao=1,
        entrada_max_bytes=1024 * 1024,
        prazo_max_s=prazo_max_s,
        retencao_repeticao_s=60,
        espera_trava_passo_ms=50,
        verbos_ligados=frozenset({"repo", "casa", "ontologia"}),
    )


def _pedido_escrita_teste(prazo_ns: int = 0) -> PedidoEscrita:
    ctx = ContextoEscrita(
        verbo="repo",
        cadeira="ti",
        sujeito="ti",
        sessao_id="s1",
        ordem_id="o1",
        prazo_ns=prazo_ns,
    )
    return PedidoEscrita(
        verbo="repo",
        forma="gravar",
        classe="componente",
        chave="platafirma-harness@4515:README.md",
        versao=None,
        pedido="01960000-0000-7000-8000-000000000001",
        conteudo="novo\n",
        contexto=ctx,
    )


def _coletar_violacoes_stdlib(pacote_dir: Path) -> list[str]:
    stdlib = set(sys.stdlib_module_names) | {"__future__"}
    modulos_internos = {p.stem for p in pacote_dir.glob("*.py")} | {"cliente_io"}
    violacoes: list[str] = []
    for arq in sorted(pacote_dir.glob("*.py")):
        arvore = ast.parse(arq.read_text(encoding="utf-8"), filename=str(arq))
        for no in ast.walk(arvore):
            if isinstance(no, ast.Import):
                for alias in no.names:
                    raiz_mod = alias.name.split(".", 1)[0]
                    if raiz_mod not in stdlib and raiz_mod not in modulos_internos:
                        violacoes.append(f"{arq.name}:{no.lineno} import {alias.name}")
            elif isinstance(no, ast.ImportFrom) and no.level == 0 and no.module:
                raiz_mod = no.module.split(".", 1)[0]
                if raiz_mod not in stdlib and raiz_mod not in modulos_internos:
                    violacoes.append(f"{arq.name}:{no.lineno} from {no.module}")
    return violacoes


def test_cliente_io_satisfaz_protocolos_e_usa_somente_stdlib(tmp_path: Path) -> None:
    """`ClienteLeitor` e `ClienteEscritor` satisfazem os protocolos e `cliente_io` é stdlib pura."""
    cli_l = ClienteLeitor(tmp_path / "inexistente-leitor.sock")
    cli_e = ClienteEscritor(tmp_path / "inexistente-escritor.sock", politica=_politica_teste())
    assert isinstance(cli_l, TransporteLeitor)
    assert isinstance(cli_e, TransporteEscritor)
    assert VERSAO_PROTOCOLO == 1

    pol_real = carregar_politica(RAIZ / "registro" / "escrita.yaml")
    assert "repo" in pol_real.verbos_ligados

    violacoes = _coletar_violacoes_stdlib(LIB / "cliente_io")
    assert not violacoes, f"dependências fora da stdlib em cliente_io: {violacoes}"


# O servidor da fronteira é o de platafirma-leitor-escritor numa revisão já publicada, subido como
# processo (`python -m leitura.daemon` e `python -m escrita servidor`) a partir da árvore dela: o
# processo é a fronteira que a trava do card permite, e este arquivo não importa código de servidor.

_PDP_FIXTURE = (
    "from dataclasses import dataclass\n"
    "import yaml\n"
    "@dataclass(frozen=True)\n"
    "class Sujeito:\n"
    "    id: str\n"
    "    natureza: str | None = None\n"
    "    papeis: tuple[str, ...] = ()\n"
    "    dominios: tuple[str, ...] = ()\n"
    "    habilitacao: str = 'publico'\n"
    "@dataclass(frozen=True)\n"
    "class Recurso:\n"
    "    tipo: str\n"
    "    id: str\n"
    "    dominio: str\n"
    "@dataclass(frozen=True)\n"
    "class Decisao:\n"
    "    permitido: bool\n"
    "class Politica:\n"
    "    def __init__(self, papel: str) -> None:\n"
    "        self.papel = papel\n"
    "    @classmethod\n"
    "    def de_arquivo(cls, arq):\n"
    "        d = yaml.safe_load(arq.read_text(encoding='utf-8')) or {}\n"
    "        return cls(str(d.get('permitir_papel', 'operador')))\n"
    "def decide(suj, _acao, _rec, pol):\n"
    "    return Decisao(permitido=(pol.papel in suj.papeis))\n"
)


def _git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(
        ["git", *(["-C", str(cwd)] if cwd else []), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout.strip()


def _clone_leitor_escritor() -> Path | None:
    env_repo = os.environ.get("PF_LEITOR_ESCRITOR_REPO", "").strip()
    candidatos: list[Path] = [Path(env_repo)] if env_repo else []
    try:
        from raizes import bancada

        candidatos.append(bancada() / "platafirma-leitor-escritor")
    except Exception:  # noqa: BLE001 -- raiz de bancadas ausente fora do host
        pass
    candidatos.extend(p / "platafirma-leitor-escritor" for p in RAIZ.parents)
    for cand in candidatos:
        if (cand / ".git").exists():
            return cand
    return None


def _rev_publicada(repo: Path) -> str:
    env_rev = os.environ.get("PF_LEITOR_ESCRITOR_REV", "").strip()
    if env_rev:
        return env_rev
    refs = ["refs/remotes/origin/main"]
    refs.extend(
        _git("for-each-ref", "--sort=-committerdate", "--format=%(refname)", "refs/remotes/origin", cwd=repo).splitlines()
    )
    for ref in refs:
        achou = subprocess.run(
            ["git", "-C", str(repo), "cat-file", "-e", f"{ref}:leitura/daemon.py"],
            capture_output=True,
            timeout=15,
            check=False,
        )
        if achou.returncode == 0:
            return ref
    pytest.fail(f"nenhuma revisão publicada de platafirma-leitor-escritor em {repo} tem leitura/daemon.py")


def _arvore_leitor_escritor(destino: Path) -> Path:
    """Árvore de platafirma-leitor-escritor numa revisão anterior à dos verbos desta bancada.

    Ordem: `PF_LEITOR_ESCRITOR_ARVORE`; a release no ar (`current/leitor-escritor`); o clone
    (`PF_LEITOR_ESCRITOR_REPO` ou o da raiz de bancadas), extraído por `git archive` na revisão
    `PF_LEITOR_ESCRITOR_REV` ou na ponta publicada mais recente que traga o leitor.
    """
    env_arv = os.environ.get("PF_LEITOR_ESCRITOR_ARVORE", "").strip()
    if env_arv:
        return Path(env_arv).resolve()
    current = Path(os.environ.get("PF_RELEASE_CURRENT") or "/opt/platafirma/current") / "leitor-escritor"
    if (current / "leitura" / "daemon.py").is_file():
        return current.resolve()
    repo = _clone_leitor_escritor()
    if repo is None:
        pytest.fail(
            "sem árvore de platafirma-leitor-escritor: promova-a, ou aponte PF_LEITOR_ESCRITOR_ARVORE "
            "ou PF_LEITOR_ESCRITOR_REPO"
        )
    rev = _rev_publicada(repo)
    sha = _git("rev-parse", rev, cwd=repo)
    alvo = destino / sha
    alvo.mkdir(parents=True)
    bruto = subprocess.run(
        ["git", "-C", str(repo), "archive", "--format=tar", sha], check=True, capture_output=True, timeout=60
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(bruto)) as tar:
        tar.extractall(alvo, filter="data")
    return alvo


class _ProcessoServidor:
    """Servidor real de platafirma-leitor-escritor como processo filho, pronto quando o soquete aceita."""

    def __init__(self, argv: list[str], *, env: dict[str, str], cwd: Path, sock: Path, log: Path) -> None:
        self.argv = argv
        self.env = env
        self.cwd = cwd
        self.sock = sock
        self.log = log
        self.proc: subprocess.Popen[bytes] | None = None

    def vivo(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _saida(self) -> str:
        try:
            return self.log.read_text(encoding="utf-8", errors="replace")[-4000:]
        except OSError:
            return ""

    def __enter__(self) -> Self:
        with self.log.open("wb") as saida:
            self.proc = subprocess.Popen(  # noqa: S603 -- argv fixo deste teste
                self.argv, env=self.env, cwd=self.cwd, stdout=saida, stderr=subprocess.STDOUT
            )
        limite = time.monotonic() + 20.0
        while time.monotonic() < limite:
            if not self.vivo():
                pytest.fail(f"servidor saiu antes de abrir o soquete: {' '.join(self.argv)}\n{self._saida()}")
            if self.sock.exists():
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
                    try:
                        cli.connect(str(self.sock))
                    except OSError:
                        pass
                    else:
                        return self
            time.sleep(0.05)
        self.__exit__()
        pytest.fail(f"soquete {self.sock} não abriu em 20 s\n{self._saida()}")

    def __exit__(self, *_exc: object) -> None:
        if self.proc is None:
            return
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)


@pytest.fixture
def fronteira_real(tmp_path: Path) -> Iterator[dict[str, Any]]:
    """Leitor e escritor reais da revisão publicada de platafirma-leitor-escritor, como processos."""
    arvore = _arvore_leitor_escritor(tmp_path / "leitor-escritor")
    release = arvore.name

    current = tmp_path / "current"
    verbo_dir = current / "casa" / "referencias" / "instancias" / "verbo"
    verbo_dir.mkdir(parents=True)
    (verbo_dir / "busca.md").write_text("# Busca\n", encoding="utf-8")
    (current / "leitor-escritor").symlink_to(arvore)

    # o escritor exige o clone-base em <raiz>/<repo> e a bancada registrada nele em <raiz>/wt/<repo>/<cadeira>/<chave>
    bancadas = tmp_path / "bancadas"
    base = bancadas / "platafirma-harness"
    base.mkdir(parents=True)
    _git("init", "-q", "-b", "main", str(base))
    _git("config", "user.email", "t@platafirma.local", cwd=base)
    _git("config", "user.name", "Teste", cwd=base)
    (base / "README.md").write_text("v0\n", encoding="utf-8")
    _git("add", "README.md", cwd=base)
    _git("commit", "-q", "-m", "v0", cwd=base)
    wt = bancadas / "wt" / "platafirma-harness" / "ti" / "4515"
    wt.parent.mkdir(parents=True)
    _git("worktree", "add", "-q", "-b", "fabrica/4515", str(wt), cwd=base)

    pdp = tmp_path / "pdp"
    pdp.mkdir()
    (pdp / "pdp.py").write_text(_PDP_FIXTURE, encoding="utf-8")
    (pdp / "politica.yaml").write_text("permitir_papel: operador\n", encoding="utf-8")
    (pdp / "sujeitos.yaml").write_text(
        "sujeitos:\n  ti:\n    natureza: agente\n    papeis: [operador]\n    dominios: [plataforma-runtime]\n",
        encoding="utf-8",
    )

    fora = {
        "CREDENTIALS_DIRECTORY", "LISTEN_FDS", "LISTEN_PID", "PDP_DIR", "PF_PDP_DIR", "PF_ESCRITA_CONFIG",
        "PF_LEITOR_SOCKET", "PF_ESCRITOR_SOCKET", "PF_OLARIA_URL", "PF_BALDE_RAIZ", "PYTHONPATH",
    }
    env = {k: v for k, v in os.environ.items() if k not in fora}
    env.update(
        {
            "PYTHONPATH": str(arvore),
            "PF_RELEASE_CURRENT": str(current),
            "PF_RELEASE_LEITOR_ESCRITOR": release,
            "PF_HARNESS_DIR": str(RAIZ),
            "PF_VISTA_ALCANCE_YAML": str(RAIZ / "registro" / "vista-alcance.yaml"),
            "PF_PORTA_YAML": str(RAIZ / "registro" / "porta.yaml"),
            "PF_RASTREADOR_URL": "http://127.0.0.1:9",
        }
    )
    socks = Path(tempfile.mkdtemp(prefix="pf-fronteira-"))
    sock_l = socks / "leitor.sock"
    sock_e = socks / "escritor.sock"
    leitor = _ProcessoServidor(
        [sys.executable, "-m", "leitura.daemon", "--socket", str(sock_l)],
        env=env,
        cwd=arvore,
        sock=sock_l,
        log=tmp_path / "leitor.log",
    )
    escritor = _ProcessoServidor(
        [
            sys.executable, "-m", "escrita", "servidor",
            "--socket", str(sock_e),
            "--wt", str(bancadas),
            "--estado", str(tmp_path / "estado-escritor"),
            "--release-link", str(current),
            "--pdp-dir", str(pdp),
        ],
        env=env,
        cwd=arvore,
        sock=sock_e,
        log=tmp_path / "escritor.log",
    )
    try:
        with leitor, escritor:
            yield {"leitor": leitor, "escritor": escritor, "release": release, "wt": wt}
    finally:
        shutil.rmtree(socks, ignore_errors=True)


def test_compatibilidade_cliente_n_contra_servidor_n_menos_1(fronteira_real: dict[str, Any]) -> None:
    """`ClienteLeitor` e `ClienteEscritor` desta bancada leem, listam, escrevem e consultam a saúde no servidor real N-1."""
    leitor: _ProcessoServidor = fronteira_real["leitor"]
    escritor: _ProcessoServidor = fronteira_real["escritor"]

    cli_l = ClienteLeitor(leitor.sock)
    ctx_l = ContextoChamada(verbo="busca", sujeito="ti", sessao_id="s1", ordem_id="o1", prazo_ms=5000)
    lido = cli_l.ler(ctx_l, ("verbo:busca",))
    assert lido["ok"] is True, lido
    assert "# Busca" in lido["resultado"]["conteudo"]
    assert lido["release"] == fronteira_real["release"]

    listado = cli_l.listar(ctx_l, "verbo")
    assert listado["ok"] is True, listado
    assert "busca" in json.dumps(listado["resultado"]["itens"], ensure_ascii=False)

    saude = consultar_saude(escritor.sock, timeout_s=5.0)
    assert saude["ok"] is True
    assert saude["servico"] == "escritor"
    assert saude["versao"] == VERSAO_PROTOCOLO
    assert saude["release"] == fronteira_real["release"]

    # arquivo novo na bancada: gravar sem versão prévia, como o contrato do escritor pede para criação
    ped = dataclasses.replace(_pedido_escrita_teste(), chave="platafirma-harness@4515:fronteira.txt")
    cfg = ConfigCliente(politica=_politica_teste(), socket_path=escritor.sock, folga_s=0.5)
    res = enviar_escrita(ped, ["gravar", "componente", ped.chave], b"novo\n", cfg)
    assert res.alterou is True
    assert (fronteira_real["wt"] / "fronteira.txt").read_text(encoding="utf-8") == "novo\n"


def _enviar_quadro_cru(sock_path: Path, bruto: bytes) -> dict[str, Any]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
        cli.settimeout(5.0)
        cli.connect(str(sock_path))
        cli.sendall(struct.pack(">I", len(bruto)) + bruto)
        return json.loads(_ler_quadro_bruto(cli).decode("utf-8"))


def test_versao_invalida_e_json_malformado_recusam_6_campos_sem_derrubar_daemon(fronteira_real: dict[str, Any]) -> None:
    """No servidor real N-1, versão incompatível e JSON quebrado voltam em seis campos (saída 2) e o daemon segue."""
    leitor: _ProcessoServidor = fronteira_real["leitor"]
    escritor: _ProcessoServidor = fronteira_real["escritor"]

    r_v99 = _enviar_quadro_cru(escritor.sock, json.dumps({"versao": 99, "tipo": "saude"}).encode("utf-8"))
    assert r_v99["ok"] is False
    assert r_v99["exit_code"] == 2
    assert set(CAMPOS_SEIS) == set(r_v99["payload"]["erro"].keys())
    assert r_v99["payload"]["erro"]["codigo"] == "protocolo-incompativel"

    r_lixo = _enviar_quadro_cru(escritor.sock, b"{json-quebrado")
    assert r_lixo["ok"] is False
    assert r_lixo["exit_code"] == 2
    assert set(CAMPOS_SEIS) == set(r_lixo["payload"]["erro"].keys())
    assert r_lixo["payload"]["erro"]["codigo"] == "quadro-invalido"

    assert escritor.vivo()
    assert consultar_saude(escritor.sock, timeout_s=5.0)["ok"] is True

    r_l99 = _enviar_quadro_cru(
        leitor.sock, json.dumps({"versao": 99, "forma": "ler", "chaves": ["verbo:busca"]}).encode("utf-8")
    )
    assert r_l99["ok"] is False
    assert r_l99["exit_code"] == 2
    assert set(CAMPOS_SEIS) == set(r_l99["recusa"].keys())
    assert r_l99["recusa"]["codigo"] == "protocolo-incompativel"

    r_llixo = _enviar_quadro_cru(leitor.sock, b"{json-quebrado")
    assert r_llixo["ok"] is False
    assert r_llixo["exit_code"] == 2
    assert set(CAMPOS_SEIS) == set(r_llixo["recusa"].keys())
    assert r_llixo["recusa"]["codigo"] == "quadro-invalido"

    assert leitor.vivo()
    ctx_l = ContextoChamada(verbo="busca", sujeito="ti", sessao_id="s1", ordem_id="o1", prazo_ms=5000)
    assert ClienteLeitor(leitor.sock).ler(ctx_l, ("verbo:busca",))["ok"] is True


def test_falhas_de_soquete_mapeiam_saidas_3_4_5(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Soquete ausente sai 3, permissão negada sai 4 e timeout sai 5 em ambos os clientes."""
    ausente = tmp_path / "nao-existe.sock"
    ctx_l = ContextoChamada(verbo="busca", sujeito="ti", sessao_id="s1", ordem_id="o1", prazo_ms=300)
    with pytest.raises(ErroClienteLeitor) as exc_l3:
        ClienteLeitor(ausente).ler(ctx_l, ("verbo:busca",))
    assert exc_l3.value.recusa.saida == 3

    with pytest.raises(RecusaEscrita) as exc_e3:
        consultar_saude(ausente, timeout_s=0.3)
    assert exc_e3.value.saida == 3

    sock_lento = tmp_path / "lento.sock"
    bloqueio = threading.Event()

    def handler_lento(_bruto: bytes, _reg: list[Any]) -> dict[str, Any] | None:
        bloqueio.wait(timeout=0.5)
        return None

    with _ServidorSoqueteTeste(sock_lento, handler_lento):
        ctx_curto = ContextoChamada(verbo="busca", sujeito="ti", sessao_id="s1", ordem_id="o1", prazo_ms=100)
        with pytest.raises(ErroClienteLeitor) as exc_l5:
            ClienteLeitor(sock_lento).ler(ctx_curto, ("verbo:busca",))
        assert exc_l5.value.recusa.saida == 5

        ped_curto = _pedido_escrita_teste(prazo_ns=time.monotonic_ns() + 80_000_000)
        cfg_curto = ConfigCliente(politica=_politica_teste(prazo_max_s=1), socket_path=sock_lento, folga_s=0.02)
        with pytest.raises(RecusaEscrita) as exc_e5:
            enviar_escrita(ped_curto, ["gravar", "componente", ped_curto.chave], b"x\n", cfg_curto)
        assert exc_e5.value.saida == 5
        bloqueio.set()

    def _connect_negado(_self: socket.socket, _endereco: Any) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(socket.socket, "connect", _connect_negado)
    with pytest.raises(ErroClienteLeitor) as exc_l4:
        ClienteLeitor(ausente).ler(ctx_l, ("verbo:busca",))
    assert exc_l4.value.recusa.saida == 4

    with pytest.raises(RecusaEscrita) as exc_e4:
        consultar_saude(ausente, timeout_s=0.3)
    assert exc_e4.value.saida == 4


def _criar_repo_forge(forge: Path, clones: Path, nome: str) -> str:
    bare = forge / f"{nome}.git"
    wt = clones / nome
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True, timeout=15)
    wt.mkdir(parents=True)
    subprocess.run(["git", "-C", str(wt), "init", "-q", "-b", "main"], check=True, timeout=15)
    subprocess.run(["git", "-C", str(wt), "config", "user.name", "Teste"], check=True, timeout=15)
    subprocess.run(["git", "-C", str(wt), "config", "user.email", "t@platafirma.local"], check=True, timeout=15)
    (wt / "README.md").write_text(f"{nome} v1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(wt), "add", "README.md"], check=True, timeout=15)
    subprocess.run(["git", "-C", str(wt), "commit", "-q", "-m", "v1"], check=True, timeout=15)
    subprocess.run(["git", "-C", str(wt), "remote", "add", "origin", str(bare)], check=True, timeout=15)
    subprocess.run(["git", "-C", str(wt), "push", "-q", "origin", "main"], check=True, timeout=15)
    return subprocess.run(
        ["git", "-C", str(wt), "rev-parse", "HEAD"], check=True, capture_output=True, text=True, timeout=15
    ).stdout.strip()


def _novo_commit_forge(clones: Path, nome: str, marca: str) -> str:
    wt = clones / nome
    (wt / "README.md").write_text(f"{nome} {marca}\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(wt), "commit", "-q", "-am", marca], check=True, timeout=15)
    subprocess.run(["git", "-C", str(wt), "push", "-q", "origin", "main"], check=True, timeout=15)
    return subprocess.run(
        ["git", "-C", str(wt), "rev-parse", "HEAD"], check=True, capture_output=True, text=True, timeout=15
    ).stdout.strip()


def _montar_fixture_tres_stacks(tmp_path: Path, url_olaria: str) -> tuple[Path, Path, Path, Path, dict[str, str], dict[str, str]]:
    forge = tmp_path / "forge"
    clones = tmp_path / "clones"
    prod = tmp_path / "opt"
    inst = tmp_path / "srv"
    stubs = tmp_path / "stubs"
    casa = tmp_path / "home"
    for d in (forge, clones, prod, inst, stubs, casa):
        d.mkdir(parents=True)

    shas = {
        "platafirma-porta": _criar_repo_forge(forge, clones, "platafirma-porta"),
        "platafirma-leitor-escritor": _criar_repo_forge(forge, clones, "platafirma-leitor-escritor"),
        "platafirma-harness": _criar_repo_forge(forge, clones, "platafirma-harness"),
    }
    familias = tmp_path / "familias.json"
    familias.write_text(json.dumps({k: str(forge / f"{k}.git") for k in shas}), encoding="utf-8")
    venvs = tmp_path / "venvs.json"
    venvs.write_text("{}", encoding="utf-8")

    sysd_log = tmp_path / "sysd.log"
    sysd_log.write_text("", encoding="utf-8")
    root_log = tmp_path / "root-sysd.log"
    root_log.write_text("", encoding="utf-8")

    root_stub_corpo = "\n".join(
        [
            "#!/usr/bin/env bash",
            f"printf 'root:%s\\n' \"$*\" >> '{root_log}'",
            "if [ \"${FALHAR_ROOT_RESTART:-0}\" = 1 ]; then echo 'falha simulada' >&2; exit 1; fi",
            "exit 0",
            "",
        ]
    )
    for nome, corpo in (
        ("acervo", "#!/usr/bin/env bash\necho '[]'\n"),
        ("docker", "#!/usr/bin/env bash\nexit 0\n"),
        ("systemctl", f"#!/usr/bin/env bash\nprintf 'user:%s\\n' \"$*\" >> '{sysd_log}'\nexit 0\n"),
        ("systemd-run", f"#!/usr/bin/env bash\nprintf 'run:%s\\n' \"$*\" >> '{sysd_log}'\nexit 0\n"),
        ("root-systemctl", root_stub_corpo),
    ):
        arq = stubs / nome
        arq.write_text(corpo, encoding="utf-8")
        arq.chmod(0o755)
    (stubs / "infra").symlink_to(RAIZ / "bin" / "infra")
    (stubs / "ops").symlink_to(RAIZ / "bin" / "ops")

    env = {
        **os.environ,
        "HOME": str(casa),
        "PATH": f"{stubs}:/usr/bin:/bin",
        "OLARIA_URL": url_olaria,
        "OLARIA_CHAVE": "chave-teste",
        "PF_RELEASE_RAIZ": str(prod),
        "PLATAFIRMA_RELEASE": str(prod / "current"),
        "PLATAFIRMA_INSTANCIA": str(inst),
        "PLATAFIRMA_FAMILIAS": str(familias),
        "PLATAFIRMA_VENVS": str(venvs),
        "PLATAFIRMA_ARQUIVO_BANCADA": str(tmp_path / "sem-bancada"),
        "PF_RELEASE_PORTA": "1",
        "PF_RELEASE_LEITOR_ESCRITOR": "1",
        "PF_SYSTEMCTL_ROOT": str(stubs / "root-systemctl"),
        "PF_EXPURGO_SEM_DOCKER": "1",
        "PF_EXPURGO_SEM_PROC": "1",
        "PF_RELEASE_EXPURGO_DOCKER": "0",
        "PF_VISTA_ALCANCE_DESLIGADO": "1",
        "PF_PIPELINES_DESLIGADO": "1",
        "PF_AJUDA_DESLIGADO": "1",
    }
    return clones, prod, sysd_log, root_log, shas, env


def test_promocao_independente_preserva_outras_stacks_e_nao_reinicia_porta(tmp_path: Path) -> None:
    """Promover `platafirma-harness` ou `platafirma-leitor-escritor` não altera `porta` nem a reinicia."""
    bin_release = str(RAIZ / "bin" / "ops")
    with _ServidorOlariaVazio() as olaria_srv:
        clones, prod, sysd_log, root_log, shas, env = _montar_fixture_tres_stacks(tmp_path, olaria_srv.url)
        for repo, sha in shas.items():
            r = subprocess.run(
                [bin_release, "promover", repo, sha], env=env, capture_output=True, text=True, timeout=30, check=False
            )
            assert r.returncode == 0, f"{repo}: {r.stdout}\n{r.stderr}"

        assert (prod / "current" / "porta").resolve().name == shas["platafirma-porta"]
        assert (prod / "current" / "leitor-escritor").resolve().name == shas["platafirma-leitor-escritor"]
        assert (prod / "current" / "harness").resolve().name == shas["platafirma-harness"]

        sysd_log.write_text("", encoding="utf-8")
        root_log.write_text("", encoding="utf-8")
        sha_h2 = _novo_commit_forge(clones, "platafirma-harness", "v2")
        r_h2 = subprocess.run(
            [bin_release, "promover", "platafirma-harness", sha_h2],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert r_h2.returncode == 0, f"{r_h2.stdout}\n{r_h2.stderr}"
        assert (prod / "current" / "harness").resolve().name == sha_h2
        assert (prod / "current" / "porta").resolve().name == shas["platafirma-porta"]
        assert (prod / "current" / "leitor-escritor").resolve().name == shas["platafirma-leitor-escritor"]
        assert "restart porta" not in sysd_log.read_text(encoding="utf-8")
        assert root_log.read_text(encoding="utf-8") == ""

        sha_le2 = _novo_commit_forge(clones, "platafirma-leitor-escritor", "v2")
        r_le2 = subprocess.run(
            [bin_release, "promover", "platafirma-leitor-escritor", sha_le2],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert r_le2.returncode == 0, f"{r_le2.stdout}\n{r_le2.stderr}"
        assert (prod / "current" / "leitor-escritor").resolve().name == sha_le2
        assert (prod / "current" / "porta").resolve().name == shas["platafirma-porta"]
        assert "restart leitor.service escritor.service" in root_log.read_text(encoding="utf-8")
        assert "restart porta" not in sysd_log.read_text(encoding="utf-8")

        sha_le3 = _novo_commit_forge(clones, "platafirma-leitor-escritor", "v3")
        r_le3 = subprocess.run(
            [bin_release, "promover", "platafirma-leitor-escritor", sha_le3],
            env={**env, "FALHAR_ROOT_RESTART": "1"},
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert r_le3.returncode == 5, f"esperava exit 5 na falha de restart: {r_le3.returncode}\n{r_le3.stderr}"


def _imports_proibidos_em_arquivo_py(arq: Path) -> list[str]:
    texto = arq.read_text(encoding="utf-8")
    arvore = ast.parse(texto, filename=str(arq))
    achados: list[str] = []
    for no in ast.walk(arvore):
        if isinstance(no, ast.Import):
            for alias in no.names:
                topo = alias.name.split(".", 1)[0]
                if topo in _MODULOS_PROIBIDOS_FORA_DA_PROPRIA_MORADA:
                    achados.append(f"{arq.relative_to(RAIZ)}:{no.lineno} import {alias.name}")
        elif isinstance(no, ast.ImportFrom) and no.level == 0 and no.module:
            topo = no.module.split(".", 1)[0]
            if topo in _MODULOS_PROIBIDOS_FORA_DA_PROPRIA_MORADA:
                achados.append(f"{arq.relative_to(RAIZ)}:{no.lineno} from {no.module}")
    return achados


def _violacoes_em_arquivo_fronteira(arq: Path) -> list[str]:
    try:
        texto = arq.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    primeira = texto.splitlines()[0] if texto else ""
    eh_py = arq.suffix == ".py" or ("python" in primeira and primeira.startswith("#!"))
    if eh_py:
        try:
            return _imports_proibidos_em_arquivo_py(arq)
        except SyntaxError:
            return []
    return [
        f"{arq.relative_to(RAIZ)}:{idx} {linha.strip()}"
        for idx, linha in enumerate(texto.splitlines(), start=1)
        if _RE_MODULO_SHELL_PROIBIDO.search(linha.split("#", 1)[0])
    ]


def _coletar_violacoes_fronteira_harness() -> list[str]:
    violacoes: list[str] = []
    ignorar_prefixos = (RAIZ / "lib" / "leitura", RAIZ / "lib" / "escrita")
    for pasta in (RAIZ / "bin", RAIZ / "lib", RAIZ / "pesquisa"):
        for arq in sorted(pasta.rglob("*")) if pasta.is_dir() else ():
            if arq.is_file() and "__pycache__" not in arq.parts and not any(
                arq == p or p in arq.parents for p in ignorar_prefixos
            ):
                violacoes.extend(_violacoes_em_arquivo_fronteira(arq))
    return violacoes


def test_zero_imports_cruzados_nos_verbos_do_harness() -> None:
    """Nenhum verbo ou biblioteca do harness fora de `lib/leitura` e `lib/escrita` importa `leitura`, `escrita` ou `porta`."""
    violacoes = _coletar_violacoes_fronteira_harness()
    assert not violacoes, "imports/chamadas diretas de leitura/escrita/porta detectadas:\n" + "\n".join(violacoes)
