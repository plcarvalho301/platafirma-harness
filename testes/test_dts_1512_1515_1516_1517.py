# componente: componente:verbo-repo
"""Regressão dos DTs 1512, 1515, 1516 e 1517."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import yaml

RAIZ = Path(__file__).resolve().parents[1]
BIN_REPO = RAIZ / "bin" / "repo"
BIN_TAREFAS = RAIZ / "bin" / "tarefas"
BIN_STACK = RAIZ / "bin" / "_release" / "stack"
LIB_RELEASE = RAIZ / "bin" / "_ops" / "_release_lib.sh"
TAREFAS_YAML = RAIZ / "registro" / "verbos" / "tarefas.yaml"
REPO_YAML = RAIZ / "registro" / "verbos" / "repo.yaml"

sys.path.insert(0, str(RAIZ / "lib"))
import ops_dev_implantacao  # noqa: E402


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    r = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    return r.stdout.strip()


def _init_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.name", "Teste")
    _git(path, "config", "user.email", "teste@platafirma.local")


def _subir_rastreador_aposta(corpo_erro: dict) -> tuple[ThreadingHTTPServer, int]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path == "/estados":
                body = json.dumps({"terminais": ["entregue", "descartada"]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_PATCH(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            body = json.dumps(corpo_erro).encode()
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):  # noqa: A002
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


# ---- DT 1516: ajuda de tarefas mover e erro da aposta com --decisao --------


def test_dt1516_ajuda_tarefas_mover_lista_decisao():
    doc = yaml.safe_load(TAREFAS_YAML.read_text(encoding="utf-8"))
    ato_mover = next(a for a in doc["operacoes"] if a["nome"] == "mover")
    flags = [f["flag"] for f in ato_mover.get("flags", [])]
    assert "--decisao <comentário>" in flags

    r = subprocess.run(
        [str(BIN_TAREFAS), "mover", "--help"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert r.returncode == 0, r.stderr
    assert "--decisao <comentário>" in r.stdout


def test_dt1516_erro_aposta_mostra_forma_com_decisao():
    srv, porta = _subir_rastreador_aposta({"erro": "aposta exige decisão: informe decisao"})
    try:
        env = dict(os.environ)
        env["TAREFAS_BASE"] = f"http://127.0.0.1:{porta}"
        r = subprocess.run(
            [str(BIN_TAREFAS), "mover", "4521", "priorizada", "--motivo", "6143"],
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
            check=False,
        )
        assert r.returncode != 0
        assert "tarefas mover <id> priorizada --decisao <n>" in r.stderr
    finally:
        srv.shutdown()
        srv.server_close()


# ---- DT 1517: estágio 4 de promover não busca PR nem move story ------------


def test_dt1517_estagio_card_sem_pr_no_github():
    texto = LIB_RELEASE.read_text(encoding="utf-8")
    assert "resolver_card_do_sha(" not in texto
    assert "pr_fecha_card(" not in texto
    r = subprocess.run(
        ["bash", "-c", f'source "{LIB_RELEASE}"; estagio_card demo abc1234 def5678'],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert r.returncode == 0, r.stderr
    assert "tarefas mover <story> entregue" in r.stdout


# ---- DT 1515: subir-dev usa tag própria de desenvolvimento -----------------


def test_dt1515_reescrever_composicao_usa_tag_dev_sem_pin(tmp_path: Path):
    decl = ops_dev_implantacao.DeclaracaoDesenvolvimento(
        fora=frozenset(),
        redes_leitura=frozenset(),
        redes_fora=frozenset(),
    )
    # build sem image: -> <stack>-dev-<servico>, nunca <projeto_orig>-<servico>
    sem_img = ops_dev_implantacao.reescrever_composicao_desenvolvimento(
        "olaria",
        {"name": "prod-olaria", "services": {"api": {"build": {"context": "."}}}},
        decl,
        instancia_dir=tmp_path,
        sha="abc1234",
    )
    assert sem_img["services"]["api"]["image"] == "olaria-dev-api"
    assert "build" not in sem_img["services"]["api"]

    # build com image: sem pin de sha -> <stack>-dev-<servico>
    sem_pin = ops_dev_implantacao.reescrever_composicao_desenvolvimento(
        "olaria",
        {
            "name": "prod-olaria",
            "services": {"api": {"build": {"context": "."}, "image": "prod-olaria-api:latest"}},
        },
        decl,
        instancia_dir=tmp_path,
        sha="abc1234",
    )
    assert sem_pin["services"]["api"]["image"] == "olaria-dev-api"

    # build com image: pinada no sha -> mantém a imagem pinada
    pinada = ops_dev_implantacao.reescrever_composicao_desenvolvimento(
        "olaria",
        {
            "name": "prod-olaria",
            "services": {"api": {"build": {"context": "."}, "image": "olaria-api:abc1234"}},
        },
        decl,
        instancia_dir=tmp_path,
        sha="abc1234",
    )
    assert pinada["services"]["api"]["image"] == "olaria-api:abc1234"


def test_dt1515_stack_subir_dev_constroi_em_projeto_e_tag_dev():
    texto = BIN_STACK.read_text(encoding="utf-8")
    assert 'PROJETO="${STACK}-dev"' in texto
    assert "image: %s-dev-%s" in texto


# ---- DT 1512: repo mover (forge main, modo de arquivo e --com-historico) ---


def _env_repo_mover(tmp_path: Path, bancada: Path, familias: dict[str, str]) -> dict[str, str]:
    fam_json = tmp_path / "familias.json"
    fam_json.write_text(json.dumps(familias), encoding="utf-8")
    env = dict(os.environ)
    env["HOME"] = str(tmp_path)
    env["PLATAFIRMA_BANCADA"] = str(bancada)
    env["PF_RELEASE_RAIZ"] = str(tmp_path / "release")
    env["PLATAFIRMA_INSTANCIA"] = str(tmp_path / "instancia")
    env["PLATAFIRMA_FAMILIAS"] = str(fam_json)
    env["PF_CADEIRA"] = "engenharia"
    env["PF_SESSAO"] = "s1"
    env["PF_TAREFAS_BIN"] = "/bin/true"
    env["GIT_AUTHOR_NAME"] = "Teste"
    env["GIT_AUTHOR_EMAIL"] = "teste@platafirma.local"
    env["GIT_COMMITTER_NAME"] = "Teste"
    env["GIT_COMMITTER_EMAIL"] = "teste@platafirma.local"
    return env


def _preparar_dest_wt(tmp_path: Path, bancada: Path, env: dict[str, str]) -> Path:
    forge_dest = tmp_path / "forge" / "dest.git"
    forge_dest.parent.mkdir(parents=True, exist_ok=True)
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(forge_dest))
    semente = tmp_path / "semente-dest"
    _init_repo(semente)
    (semente / "README.md").write_text("dest\n", encoding="utf-8")
    _git(semente, "add", "-A")
    _git(semente, "commit", "-q", "-m", "INIT-DEST")
    _git(semente, "remote", "add", "origin", str(forge_dest))
    _git(semente, "push", "-q", "-u", "origin", "main")
    _git(tmp_path, "clone", "-q", str(forge_dest), str(bancada / "dest"))

    r_ab = subprocess.run(
        [str(BIN_REPO), "abrir", "dest", "--slug", "t1"],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert r_ab.returncode == 0, r_ab.stdout + r_ab.stderr
    for linha in r_ab.stdout.splitlines():
        if linha.startswith("bancada aberta:"):
            return Path(linha.split(":", 1)[1].strip().split()[0])
    raise AssertionError(f"caminho da bancada não encontrado em: {r_ab.stdout}")


def test_dt1512_repo_mover_resolve_main_do_forge_e_preserva_modo(tmp_path: Path):
    bancada = tmp_path / "bancada"
    bancada.mkdir()

    # Forge bare da origem com 2 commits: c1 antigo, c2 atual (com despachar/ e script 755)
    forge_orig = tmp_path / "forge" / "orig.git"
    forge_orig.parent.mkdir(parents=True)
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(forge_orig))

    work_orig = tmp_path / "work-orig"
    _init_repo(work_orig)
    (work_orig / "porta").mkdir()
    (work_orig / "porta" / "velho.txt").write_text("v1\n", encoding="utf-8")
    _git(work_orig, "add", "-A")
    _git(work_orig, "commit", "-q", "-m", "c1: porta antigo")
    _git(work_orig, "remote", "add", "origin", str(forge_orig))
    _git(work_orig, "push", "-q", "-u", "origin", "main")

    # Clone-base defasado em $BANCADA/orig (fica em c1, atrás do forge!)
    _git(tmp_path, "clone", "-q", str(forge_orig), str(bancada / "orig"))

    # Avança o forge para c2 sem atualizar $BANCADA/orig
    (work_orig / "porta" / "despachar").mkdir()
    (work_orig / "porta" / "despachar" / "novo.py").write_text("ok = True\n", encoding="utf-8")
    (work_orig / "deploy").mkdir()
    script_sh = work_orig / "deploy" / "podar-derrames.sh"
    script_sh.write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8")
    script_sh.chmod(0o755)
    _git(work_orig, "add", "-A")
    _git(work_orig, "commit", "-q", "-m", "c2: despachar e script 755")
    _git(work_orig, "push", "-q", "origin", "main")

    env = _env_repo_mover(tmp_path, bancada, {"orig": str(forge_orig)})
    dest = _preparar_dest_wt(tmp_path, bancada, env)

    # 1. Pasta porta/ traz c2 do forge (não c1 do clone-base defasado)
    r_dir = subprocess.run(
        [str(BIN_REPO), "mover", "orig@main:porta", "dest@t1:porta"],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert r_dir.returncode == 0, r_dir.stdout + r_dir.stderr
    assert (dest / "porta" / "despachar" / "novo.py").is_file()

    # 2. Arquivo executável preserva bit 755 no worktree e 100755 no índice
    r_file = subprocess.run(
        [str(BIN_REPO), "mover", "orig@main:deploy/podar-derrames.sh", "dest@t1:deploy/podar-derrames.sh"],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert r_file.returncode == 0, r_file.stdout + r_file.stderr
    alvo_sh = dest / "deploy" / "podar-derrames.sh"
    assert alvo_sh.is_file()
    assert stat.S_IMODE(alvo_sh.stat().st_mode) == 0o755
    idx_line = _git(dest, "ls-files", "-s", "--", "deploy/podar-derrames.sh")
    assert idx_line.startswith("100755 "), idx_line


def test_dt1512_repo_mover_recusa_clone_base_atras_do_forge(tmp_path: Path):
    bancada = tmp_path / "bancada"
    bancada.mkdir()

    forge_orig = tmp_path / "forge" / "orig.git"
    forge_orig.parent.mkdir(parents=True)
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(forge_orig))

    work_orig = tmp_path / "work-orig"
    _init_repo(work_orig)
    (work_orig / "a.txt").write_text("v1\n", encoding="utf-8")
    _git(work_orig, "add", "-A")
    _git(work_orig, "commit", "-q", "-m", "c1")
    _git(work_orig, "remote", "add", "origin", str(forge_orig))
    _git(work_orig, "push", "-q", "-u", "origin", "main")

    # Clone-base fica em c1
    _git(tmp_path, "clone", "-q", str(forge_orig), str(bancada / "orig"))

    # Forge avança para c2
    (work_orig / "a.txt").write_text("v2\n", encoding="utf-8")
    _git(work_orig, "add", "-A")
    _git(work_orig, "commit", "-q", "-m", "c2")
    _git(work_orig, "push", "-q", "origin", "main")

    # Forge declarado em familias.json aponta para caminho inexistente -> cai na conferência do clone-base
    env = _env_repo_mover(tmp_path, bancada, {"orig": str(tmp_path / "inexistente.git")})
    _preparar_dest_wt(tmp_path, bancada, env)
    r = subprocess.run(
        [str(BIN_REPO), "mover", "orig@main:a.txt", "dest@t1:a.txt"],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert r.returncode == 3, r.stdout + r.stderr
    assert "está atrás do forge" in r.stderr


def test_dt1512_repo_mover_com_historico_filtra_e_mescla(tmp_path: Path):
    bancada = tmp_path / "bancada"
    bancada.mkdir()

    forge_orig = tmp_path / "forge" / "orig.git"
    forge_orig.parent.mkdir(parents=True)
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(forge_orig))

    work_orig = tmp_path / "work-orig"
    _init_repo(work_orig)
    (work_orig / "porta").mkdir()
    p_sh = work_orig / "porta" / "run.sh"
    p_sh.write_text("#!/usr/bin/env bash\necho 1\n", encoding="utf-8")
    p_sh.chmod(0o755)
    _git(work_orig, "add", "-A")
    _git(work_orig, "commit", "-q", "-m", "HIST-PORTA-1")

    (work_orig / "outro").mkdir()
    (work_orig / "outro" / "segredo.txt").write_text("fora\n", encoding="utf-8")
    _git(work_orig, "add", "-A")
    _git(work_orig, "commit", "-q", "-m", "HIST-OUTRO-NAO-VEM")

    p_sh.write_text("#!/usr/bin/env bash\necho 2\n", encoding="utf-8")
    _git(work_orig, "add", "-A")
    _git(work_orig, "commit", "-q", "-m", "HIST-PORTA-2")

    _git(work_orig, "remote", "add", "origin", str(forge_orig))
    _git(work_orig, "push", "-q", "-u", "origin", "main")

    env = _env_repo_mover(tmp_path, bancada, {"orig": str(forge_orig)})
    dest = _preparar_dest_wt(tmp_path, bancada, env)
    r = subprocess.run(
        [str(BIN_REPO), "mover", "--com-historico", "orig@main:porta", "dest@t1:novo-porta"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "movido (com histórico):" in r.stdout

    alvo = dest / "novo-porta" / "run.sh"
    assert alvo.is_file()
    assert bool(alvo.stat().st_mode & stat.S_IXUSR)
    idx_hist = _git(dest, "ls-files", "-s", "--", "novo-porta/run.sh")
    assert idx_hist.startswith("100755 "), idx_hist
    assert "echo 2" in alvo.read_text(encoding="utf-8")
    assert not (dest / "outro").exists()

    log_msgs = _git(dest, "log", "--format=%s")
    assert "HIST-PORTA-1" in log_msgs
    assert "HIST-PORTA-2" in log_msgs
    assert "INIT-DEST" in log_msgs
    assert "HIST-OUTRO-NAO-VEM" not in log_msgs

    # Ajuda de repo mover lista --com-historico
    doc = yaml.safe_load(REPO_YAML.read_text(encoding="utf-8"))
    ato_mover = next(a for a in doc["operacoes"] if a["nome"] == "mover")
    assert any(f["flag"] == "--com-historico" for f in ato_mover.get("flags", []))
