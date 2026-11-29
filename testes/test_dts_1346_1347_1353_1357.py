# componente: componente:verbo-infra
"""Testes de contrato dos DTs #1346, #1347, #1353 e #1357."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest

RAIZ = Path(__file__).resolve().parent.parent


def _carregar_medir_rede():
    caminho = RAIZ / "bin" / "_infra" / "medir-rede"
    loader = importlib.machinery.SourceFileLoader("_medir_rede_dt1346", str(caminho))
    spec = importlib.util.spec_from_loader("_medir_rede_dt1346", loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _subir_mock_cloudflared(ready_connections: int, start_time_s: float) -> tuple[HTTPServer, int]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/ready":
                body = json.dumps({"status": 200, "readyConnections": ready_connections}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/metrics":
                body = (
                    f"cloudflared_tunnel_ha_connections {ready_connections}\n"
                    f"cloudflared_tunnel_tunnel_register_success 7\n"
                    f"process_start_time_seconds {start_time_s}\n"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, int(srv.server_address[1])


def _linha_proc_tcp(porta: int, uid: int = 0) -> str:
    return (
        f"   0: 0100007F:{porta:04X} 00000000:0000 0A "
        f"00000000:00000000 00:00000000 00000000     {uid}        0 12345 1 0000000000000000 100 0 0 10 0\n"
    )


# --- DT #1346: infra medir rede sem /proc/<pid>/fd e sem pular porta ----------


def test_dt1346_descobre_cloudflared_root_sem_fd_por_proc_net_e_start_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Quando /proc/<pid>/fd e ilegivel (unit root), descobre a porta via /proc/net/tcp + process_start_time_seconds."""
    mod = _carregar_medir_rede()
    clk = os.sysconf("SC_CLK_TCK")
    btime = 1700000000
    t_ops = btime + 1000.0
    t_rec = btime + 2000.0

    srv_ops, porta_ops = _subir_mock_cloudflared(4, t_ops)
    srv_rec, porta_rec = _subir_mock_cloudflared(2, t_rec)
    try:
        proc = tmp_path / "proc"
        (proc / "net").mkdir(parents=True)
        (proc / "stat").write_text(f"btime {btime}\n", encoding="utf-8")
        cab = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
        (proc / "net" / "tcp").write_text(
            cab + _linha_proc_tcp(porta_ops, uid=0) + _linha_proc_tcp(porta_rec, uid=0),
            encoding="utf-8",
        )
        for pid, inicio in ((101, t_ops), (202, t_rec)):
            pdir = proc / str(pid)
            pdir.mkdir(parents=True)
            (pdir / "status").write_text("Name:\tcloudflared\nUid:\t0\t0\t0\t0\n", encoding="utf-8")
            ticks = int((inicio - btime) * clk)
            campos_stat = ["S"] + ["0"] * 18 + [str(ticks), "0"]
            (pdir / "stat").write_text(f"{pid} (cloudflared) {' '.join(campos_stat)}\n", encoding="utf-8")
            # /proc/<pid>/fd ausente/ilegivel simula Permissao negada em unit root
            monkeypatch.setattr(mod, "_inodes_dos_sockets", lambda _p, _pr: (_ for _ in ()).throw(mod.eixos.ErroDeLeitura("fd_ilegivel", f"{proc}/{_p}")))

        monkeypatch.setattr(mod, "pid_da_unit", lambda u, sistema=False: 101 if "porta" in u else 202)
        excluidas: set[int] = set()
        r_ops = mod.ler_tunel_da_unit("porta-tunel.service", proc, sistema=True, portas_excluidas=excluidas)
        r_rec = mod.ler_tunel_da_unit("recuperacao-tunnel.service", proc, sistema=True, portas_excluidas=excluidas)

        assert r_ops["metrica"] == f"127.0.0.1:{porta_ops}"
        assert r_ops["conexoes_borda"] == 4
        assert r_rec["metrica"] == f"127.0.0.1:{porta_rec}"
        assert r_rec["conexoes_borda"] == 2
    finally:
        srv_ops.shutdown()
        srv_rec.shutdown()


def test_dt1346_mede_porta_mesmo_quando_tunel_ops_ou_lateral_falha(monkeypatch: pytest.MonkeyPatch) -> None:
    """Falha em um tunel (inclusive ops) nao pula porta_pela_sonda()."""
    mod = _carregar_medir_rede()
    chamou_porta = {"n": 0}

    def fake_tuneis(_proc: Path):
        lidos = [("wiki", None, {"conexoes_borda": 4, "reconexoes_acumuladas": 1, "metrica": "127.0.0.1:20243"})]
        falhos = [
            {"tunel": "ops", "estado_leitura": "nao_consegui_olhar", "causa": "metrica_fora", "fonte": "cloudflared"},
            {"tunel": "recuperacao", "estado_leitura": "nao_consegui_olhar", "causa": "metrica_fora", "fonte": "cloudflared"},
        ]
        return lidos, falhos

    def fake_porta():
        chamou_porta["n"] += 1
        return {
            "estado_leitura": "lida",
            "latencia_externa_ms": 42.5,
            "dur_ms_porta": 12.0,
            "erros_transporte": 0,
            "erro_verbo": 0,
        }

    monkeypatch.setattr(mod, "_ler_os_tuneis", fake_tuneis)
    monkeypatch.setattr(mod, "porta_pela_sonda", fake_porta)
    monkeypatch.setattr(mod, "_consumidores", lambda _l: [])

    res = mod.medir()
    assert chamou_porta["n"] == 1
    ops = next(t for t in res["tuneis"] if t["tunel"] == "ops")
    assert ops["latencia_externa_ms"] == 42.5
    assert ops["dur_ms_porta"] == 12.0
    assert ops["erros_transporte"] == 0


# --- DT #1347: metrica abertura sem MANIFEST.json e sem zero calado -----------


def test_dt1347_metrica_abertura_sem_args_mede_casa_nova_e_nao_engole_erro(tmp_path: Path) -> None:
    casa = tmp_path / "casa"
    (casa / "instancias" / "persona").mkdir(parents=True)
    (casa / "instancias" / "cultura").mkdir(parents=True)
    (casa / "instancias" / "persona" / "engenharia.md").write_text(
        "# Gabriel\n\nEntidade: persona\n\nPersona de engenharia.\n\n## Nomes\n\n- cadeira **engenharia**: nenhum\n",
        encoding="utf-8",
    )
    (casa / "instancias" / "cultura" / "da-casa.md").write_text(
        "# Cultura\n\nEntidade: cultura\n\n## Premissas\n\nCultura da casa nova.\n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["PF_CASA_RAIZ"] = str(casa)
    env.pop("PF_FITA", None)

    ok = subprocess.run(
        [sys.executable, str(RAIZ / "bin" / "metrica"), "abertura"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert ok.returncode == 0, ok.stderr
    assert "TOTAL (1 cadeiras)" in ok.stdout
    assert "0  TOTAL" not in ok.stdout

    # Sem cultura (erro de leitura), nunca devolve 0 TOTAL com exit 0
    (casa / "instancias" / "cultura" / "da-casa.md").unlink()
    falha = subprocess.run(
        [sys.executable, str(RAIZ / "bin" / "metrica"), "abertura"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert falha.returncode == 3
    assert "0  TOTAL" not in falha.stdout


# --- DT #1353: repo sincronizar aponta familia de registro/familias.json ------


def test_dt1353_familia_do_repo_resolve_espelho_para_familia_declarada(tmp_path: Path) -> None:
    familias = tmp_path / "familias.json"
    familias.write_text(
        json.dumps({"platafirma-casa": "https://github.com/plcarvalho301/platafirma-casa.git"}),
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["PLATAFIRMA_FAMILIAS"] = str(familias)
    cmd = (
        f'source <(sed -n "/^familia_do_repo()/,/^}}/p" "{RAIZ / "bin" / "repo"}"); '
        'GIT=git PLATAFIRMA_RELEASE=/nonexistent familia_do_repo platafirma-casa-espelho ""'
    )
    p = subprocess.run(
        ["bash", "-c", cmd],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "platafirma-casa"


# --- DT #1357: release ler confina realpath a raiz servida --------------------


def test_dt1357_release_ler_recusa_symlink_que_escapa_com_codigo_4(tmp_path: Path) -> None:
    prod = tmp_path / "prod"
    inst = tmp_path / "inst"
    fam = prod / "demo"
    tmp_repo = fam / "tmp"
    tmp_repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(tmp_repo)], timeout=15, check=True)
    (tmp_repo / "ok.txt").write_text("dentro\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(tmp_repo), "add", "ok.txt"],
        timeout=15,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(tmp_repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init"],
        timeout=15,
        check=True,
    )
    subprocess.run(["git", "-C", str(tmp_repo), "checkout", "-q", "--detach", "HEAD"], timeout=15, check=True)
    sha = subprocess.run(
        ["git", "-C", str(tmp_repo), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    ).stdout.strip()
    arv = fam / sha
    tmp_repo.rename(arv)
    fora = tmp_path / "segredo.txt"
    fora.write_text("fora-da-raiz\n", encoding="utf-8")
    (arv / "fuga.txt").symlink_to(fora)
    (fam / "current").symlink_to(arv)

    familias = tmp_path / "familias.json"
    familias.write_text(json.dumps({"demo": "https://example.invalid/demo.git"}), encoding="utf-8")

    env = dict(os.environ)
    env["PF_RELEASE_RAIZ"] = str(prod)
    env["PLATAFIRMA_RELEASE"] = str(prod / "current")
    env["PLATAFIRMA_INSTANCIA"] = str(inst)
    env["PLATAFIRMA_FAMILIAS"] = str(familias)
    arv.chmod(0o555)
    try:
        p_fuga = subprocess.run(
            [str(RAIZ / "bin" / "release"), "ler", "demo", "fuga.txt"],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        assert p_fuga.returncode == 4, (p_fuga.stdout, p_fuga.stderr)
        assert "escapa" in p_fuga.stderr
        assert "fora-da-raiz" not in p_fuga.stdout

        p_ok = subprocess.run(
            [str(RAIZ / "bin" / "release"), "ler", "demo", "ok.txt"],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        assert p_ok.returncode == 0, p_ok.stderr
        assert "dentro" in p_ok.stdout
    finally:
        arv.chmod(0o755)
