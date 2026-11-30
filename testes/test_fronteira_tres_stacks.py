# componente: componente:harness-controle
"""Provas de fronteira entre as três stacks (porta, verbos e leitor-escritor — story #4515)."""

from __future__ import annotations

import ast
import json
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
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

_MODULOS_PROIBIDOS_FORA_DA_PROPRIA_MORADA = frozenset(
    {"leitura", "escrita", "porta", "abertura", "postura"}
)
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


def _gravar_projecoes_vazias(raiz: Path) -> None:
    """Projeção `current` hermética (política 0012) sem terceiros, stacks nem bancos: o gate de
    terceiros do release lê daqui, sem leitor único no ar."""
    atual = raiz / "current"
    atual.mkdir(parents=True)
    proc = {"versao_formato": 1, "ficha": ["classe:stack"], "fornada": "fornada-teste",
            "revisao": "abc1234", "digest": "0" * 64}
    for nome, corpo in (("terceiros.json", {"terceiros": []}), ("stacks.json", {"stacks": []}),
                        ("bancos.json", {"bancos": {}})):
        (atual / nome).write_text(json.dumps({"procedencia": proc, **corpo}), encoding="utf-8")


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

    pol_real = carregar_politica(RAIZ / "testes" / "fixtures" / "escrita.yaml")
    assert "repo" in pol_real.verbos_ligados

    violacoes = _coletar_violacoes_stdlib(LIB / "cliente_io")
    assert not violacoes, f"dependências fora da stdlib em cliente_io: {violacoes}"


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


def _montar_fixture_tres_stacks(tmp_path: Path) -> tuple[Path, Path, Path, Path, dict[str, str], dict[str, str]]:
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

    projecoes = tmp_path / "projecoes"
    _gravar_projecoes_vazias(projecoes)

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

    daemons = tmp_path / "daemons"
    (daemons / "leitor-escritor" / shas["platafirma-leitor-escritor"]).mkdir(parents=True)
    (daemons / "current").mkdir(parents=True)
    (daemons / "current" / "leitor-escritor").symlink_to(
        daemons / "leitor-escritor" / shas["platafirma-leitor-escritor"]
    )

    env = {
        **os.environ,
        "HOME": str(casa),
        "PATH": f"{stubs}:/usr/bin:/bin",
        "PF_PROJECOES_DIR": str(projecoes),
        "PF_RELEASE_RAIZ": str(prod),
        "PF_DAEMONS_RAIZ": str(daemons),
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
    clones, prod, sysd_log, root_log, shas, env = _montar_fixture_tres_stacks(tmp_path)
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
    assert r_le2.returncode == 4, f"{r_le2.stdout}\n{r_le2.stderr}"
    assert "espera-do-dono" in r_le2.stderr
    assert (prod / "current" / "leitor-escritor").resolve().name == sha_le2
    assert (prod / "current" / "porta").resolve().name == shas["platafirma-porta"]
    # Os daemons rodam da árvore root de daemons (DT #1388, 4420.r30): promover o
    # leitor-escritor troca só a release, sai 4 quando a árvore diverge e não reinicia nada como root.
    assert not root_log.exists() or "restart" not in root_log.read_text(encoding="utf-8")
    assert "restart porta" not in sysd_log.read_text(encoding="utf-8")

    sha_le3 = _novo_commit_forge(clones, "platafirma-leitor-escritor", "v3")
    daemons_dir = Path(env["PF_DAEMONS_RAIZ"])
    (daemons_dir / "leitor-escritor" / sha_le3).mkdir(parents=True, exist_ok=True)
    (daemons_dir / "current" / "leitor-escritor").unlink()
    (daemons_dir / "current" / "leitor-escritor").symlink_to(daemons_dir / "leitor-escritor" / sha_le3)
    r_le3 = subprocess.run(
        [bin_release, "promover", "platafirma-leitor-escritor", sha_le3],
        env={**env, "FALHAR_ROOT_RESTART": "1"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert r_le3.returncode == 0, f"com árvore convergida sai 0 sem restart root: {r_le3.returncode}\n{r_le3.stderr}"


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
    pastas = (RAIZ / "bin", RAIZ / "lib", RAIZ / "pesquisa", RAIZ / "controle" / "harness_controle")
    for pasta in pastas:
        for arq in sorted(pasta.rglob("*")) if pasta.is_dir() else ():
            if arq.is_file() and "__pycache__" not in arq.parts:
                violacoes.extend(_violacoes_em_arquivo_fronteira(arq))
    return violacoes


def test_zero_imports_cruzados_nos_verbos_do_harness() -> None:
    """Nenhum verbo, biblioteca ou controle do harness importa leitura, escrita, porta, abertura ou postura."""
    violacoes = _coletar_violacoes_fronteira_harness()
    assert not violacoes, "imports/chamadas diretas entre stacks detectadas:\n" + "\n".join(violacoes)


def test_porta_cli_recusa_com_saida_3_quando_release_porta_ausente(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Quando `platafirma-porta` está ausente na release, `porta_cli`, `persona` e `expediente` saem 3."""
    from cliente_io.porta_cli import chamar_abertura_json, chamar_postura_cli

    monkeypatch.setenv("PF_PORTA_DIR", str(tmp_path / "porta-inexistente"))
    saida, rc = chamar_abertura_json("abrir", {"cadeira": "ti", "pergunta": "oi"})
    assert rc == 3
    assert saida["ok"] is False
    assert saida["codigo"] == "porta-indisponivel"

    rc_p, _out_p, err_p = chamar_postura_cli(["cultura"])
    assert rc_p == 3
    assert "platafirma-porta indisponível" in err_p
