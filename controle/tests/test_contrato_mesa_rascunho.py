# componente: componente:verbo-mesa
"""Contrato de `mesa rascunho` e limpeza no fechamento (regras 4268.r11, 4268.r12 e 4268.r13)."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
LIB = REPO / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

from cliente_io.lousa import (  # noqa: E402
    ConflitoDeVersao,
    Lousa,
    LousaDeRascunho,
    LousaEmMemoria,
    LousaFixtura,
)

BIN_MESA = REPO / "bin" / "mesa"
BIN_DESCANSAR = REPO / "bin" / "descansar"
CAMPOS_RECUSA = {"codigo", "onde", "recebido", "regra", "cura", "proximo"}


def _env_fixtura(
    tmp_path: Path,
    *,
    fora: bool = False,
    cards: dict[str, Any] | None = None,
    extra: dict[str, str] | None = None,
) -> tuple[dict[str, str], Path]:
    valkey = tmp_path / "valkey.json"
    if not valkey.exists():
        valkey.write_text(json.dumps({"fora": fora}, ensure_ascii=False), encoding="utf-8")
    elif fora:
        dado = json.loads(valkey.read_text(encoding="utf-8"))
        dado["fora"] = True
        valkey.write_text(json.dumps(dado, ensure_ascii=False), encoding="utf-8")
    env = {
        **os.environ,
        "PF_VALKEY_FIXTURE": str(valkey),
        "PF_CADEIRA": "engenharia",
        "PF_SESSAO": "sess-4395",
        "PF_ORDEM_ID": "ordem-4395",
    }
    if cards is not None:
        arq_cards = tmp_path / "cards.json"
        arq_cards.write_text(json.dumps(cards, ensure_ascii=False), encoding="utf-8")
        env["PF_CARDS_FIXTURE"] = str(arq_cards)
    if extra:
        env.update(extra)
    return env, valkey


def _mesa(*args: str, env: dict[str, str], stdin: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(BIN_MESA), *args],
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def _parse_recusa(stderr: str) -> dict[str, str]:
    linhas = [ln for ln in stderr.strip().splitlines() if ln.strip()]
    assert linhas, f"stderr vazio: {stderr!r}"
    envelope = json.loads(linhas[-1])
    assert "erro" in envelope, envelope
    erro = envelope["erro"]
    assert set(erro.keys()) == CAMPOS_RECUSA
    return erro


def test_escrever_ler_listar_apagar_e_pedido_idempotente(tmp_path: Path) -> None:
    """Ciclo completo de `mesa rascunho` e repetição idempotente com `--pedido`."""
    env, _ = _env_fixtura(tmp_path, cards={"4395": {"estado": "em-execucao"}})
    texto = "linha 1\nlinha 2\nlinha 3\n"

    # Criar com --pedido
    r1 = _mesa(
        "rascunho", "escrever", "4395", "nota-plano", "--pedido", "ped-1", "--json",
        env=env, stdin=texto,
    )
    assert r1.returncode == 0, r1.stderr
    d1 = json.loads(r1.stdout)
    assert d1["chave"] == "card:4395/nota-plano"
    assert d1["versao"].startswith("v-")
    assert d1["autor_cadeira"] == "engenharia"
    assert d1["autor_sessao"] == "sess-4395"
    assert d1["ja_gravado"] is False

    # Repetir o mesmo --pedido com mesmo conteúdo -> saída 0 e «já gravado»
    r_rep = _mesa(
        "rascunho", "escrever", "4395", "nota-plano", "--pedido", "ped-1",
        env=env, stdin=texto,
    )
    assert r_rep.returncode == 0, r_rep.stderr
    assert "já gravado" in r_rep.stdout
    assert d1["versao"] in r_rep.stdout

    # Ler com --linhas 2-3
    r_ler = _mesa("rascunho", "ler", "4395", "nota-plano", "--linhas", "2-3", env=env)
    assert r_ler.returncode == 0, r_ler.stderr
    assert f"versão {d1['versao']}" in r_ler.stdout
    assert "linhas 2-3 de 3" in r_ler.stdout
    assert "linha 2\nlinha 3" in r_ler.stdout
    assert "linha 1" not in r_ler.stdout

    # Listar
    r_lis = _mesa("rascunho", "listar", "4395", "--json", env=env)
    assert r_lis.returncode == 0, r_lis.stderr
    dl = json.loads(r_lis.stdout)
    assert dl["total"] == 1
    assert dl["rascunhos"][0]["chave"] == "card:4395/nota-plano"

    # Atualizar com versão vigente
    r2 = _mesa(
        "rascunho", "escrever", "4395", "nota-plano", "--versao", d1["versao"], "--json",
        env=env, stdin="texto atualizado\n",
    )
    assert r2.returncode == 0, r2.stderr
    d2 = json.loads(r2.stdout)
    assert d2["versao"] != d1["versao"]

    # Apagar com versão vigente
    r_del = _mesa("rascunho", "apagar", "4395", "nota-plano", "--versao", d2["versao"], env=env)
    assert r_del.returncode == 0, r_del.stderr

    # Lista vazia sai 0 com contagem zero
    r_vz = _mesa("rascunho", "listar", "4395", "--json", env=env)
    assert r_vz.returncode == 0
    assert json.loads(r_vz.stdout)["total"] == 0


@pytest.mark.parametrize(
    ("trabalho", "nome"),
    [
        ("4395", "/tmp/x.md"),
        ("4395", "../segredo"),
        ("4395", "sub/nota"),
        ("/etc/passwd", "nota"),
        ("platafirma-harness", "nota"),
        ("4395", "~/nota"),
    ],
)
def test_caminho_fisico_recusado_com_saida_2(tmp_path: Path, trabalho: str, nome: str) -> None:
    """Caminho físico no lugar de `<trabalho>` ou `<nome>` recusa com saída 2 e seis campos."""
    env, _ = _env_fixtura(tmp_path)
    r = _mesa("rascunho", "escrever", trabalho, nome, env=env, stdin="conteudo\n")
    assert r.returncode == 2, r.stderr
    erro = _parse_recusa(r.stderr)
    assert erro["codigo"] == "caminho-recusado"
    assert "<trabalho> <nome>" in erro["proximo"]


def test_versao_ou_pedido_divergente_recusa_com_saida_1(tmp_path: Path) -> None:
    """Versão velha, ausência de versão na sobrescrita e `--pedido` divergente saem 1 apontando `ler`."""
    env, _ = _env_fixtura(tmp_path)
    r0 = _mesa(
        "rascunho", "escrever", "4395", "nota-plano", "--pedido", "p-dup", "--json",
        env=env, stdin="v1\n",
    )
    assert r0.returncode == 0

    # Sobrescrita sem --versao
    r_sem = _mesa("rascunho", "escrever", "4395", "nota-plano", env=env, stdin="v2\n")
    assert r_sem.returncode == 1
    e_sem = _parse_recusa(r_sem.stderr)
    assert e_sem["codigo"] == "conflito-de-versao"
    assert e_sem["proximo"] == "mesa rascunho ler card:4395 nota-plano"

    # Atualização com --versao velha
    r_velha = _mesa(
        "rascunho", "escrever", "4395", "nota-plano", "--versao", "v-velha",
        env=env, stdin="v2\n",
    )
    assert r_velha.returncode == 1
    e_velha = _parse_recusa(r_velha.stderr)
    assert e_velha["codigo"] == "conflito-de-versao"
    assert e_velha["proximo"] == "mesa rascunho ler card:4395 nota-plano"

    # Apagar com --versao velha
    r_del = _mesa("rascunho", "apagar", "4395", "nota-plano", "--versao", "v-velha", env=env)
    assert r_del.returncode == 1
    e_del = _parse_recusa(r_del.stderr)
    assert e_del["codigo"] == "conflito-de-versao"
    assert e_del["proximo"] == "mesa rascunho ler card:4395 nota-plano"

    # Mesmo --pedido com conteúdo diferente
    r_div = _mesa(
        "rascunho", "escrever", "4395", "nota-plano", "--pedido", "p-dup",
        env=env, stdin="conteudo diferente\n",
    )
    assert r_div.returncode == 1
    e_div = _parse_recusa(r_div.stderr)
    assert e_div["codigo"] == "pedido-divergente"
    assert e_div["proximo"] == "mesa rascunho ler card:4395 nota-plano"


def test_fechamento_limpa_rascunhos_em_mesa_fez_card_terminal_e_descansar(tmp_path: Path) -> None:
    """Rascunhos expiram em `mesa fez`, card terminal na listagem e `descansar encerrar` (sem apagar card aberto)."""
    env, _ = _env_fixtura(
        tmp_path,
        cards={"4395": {"estado": "em-execucao"}, "4396": {"estado": "entregue"}, "4397": {"estado": "em-execucao"}},
        extra={"OPS_LOG_DIR": str(tmp_path / "oplog")},
    )
    # 1. mesa fez card:4395 apaga os rascunhos de card:4395
    assert _mesa("rascunho", "escrever", "4395", "nota-plano", env=env, stdin="plano\n").returncode == 0
    r_fez = _mesa("fez", "card:4395", env=env)
    assert r_fez.returncode == 0, r_fez.stderr
    r_lis1 = _mesa("rascunho", "listar", "card:4395", "--json", env=env)
    assert r_lis1.returncode == 0
    assert json.loads(r_lis1.stdout)["total"] == 0

    # 2. Card terminal (#4396 entregue) some em listar; card aberto (#4397) permanece
    assert _mesa("rascunho", "escrever", "4396", "fechado", env=env, stdin="fim\n").returncode == 0
    assert _mesa("rascunho", "escrever", "4397", "aberto", env=env, stdin="vivo\n").returncode == 0
    r_lis2 = _mesa("rascunho", "listar", "--json", env=env)
    assert r_lis2.returncode == 0
    chaves = [r["chave"] for r in json.loads(r_lis2.stdout)["rascunhos"]]
    assert "card:4396/fechado" not in chaves
    assert "card:4397/aberto" in chaves

    # 3. descansar encerrar apaga turno:<PF_ORDEM_ID> e sessao:<PF_SESSAO>, mas preserva card:4397
    assert _mesa("rascunho", "escrever", "turno:ordem-4395", "fita", env=env, stdin="tmp\n").returncode == 0
    assert _mesa("rascunho", "escrever", "sessao:sess-4395", "nota", env=env, stdin="tmp2\n").returncode == 0
    r_desc = subprocess.run(
        [sys.executable, str(BIN_DESCANSAR), "encerrar"],
        input="[]",
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert r_desc.returncode == 0, r_desc.stderr
    r_lis3 = _mesa("rascunho", "listar", "--json", env=env)
    assert r_lis3.returncode == 0
    chaves_pos = [r["chave"] for r in json.loads(r_lis3.stdout)["rascunhos"]]
    assert "turno:ordem-4395/fita" not in chaves_pos
    assert "sessao:sess-4395/nota" not in chaves_pos
    assert "card:4397/aberto" in chaves_pos


def test_memoria_fora_do_ar_sai_3_nunca_vazio(tmp_path: Path) -> None:
    """Com memória de trabalho fora do ar, `mesa rascunho` sai 3 com seis campos, nunca lista vazia."""
    env, _ = _env_fixtura(tmp_path, fora=True)
    r = _mesa("rascunho", "listar", env=env)
    assert r.returncode == 3
    erro = _parse_recusa(r.stderr)
    assert erro["codigo"] == "memoria-fora"


def test_concorrencia_watch_multi_exec_levanta_conflito_de_versao() -> None:
    """`Lousa.gravar_rascunho` usa WATCH/MULTI/EXEC e levanta ConflitoDeVersao quando EXEC aborta (nil)."""
    assert isinstance(LousaEmMemoria(), LousaDeRascunho)
    assert isinstance(LousaFixtura("/tmp/nunca-abre.json"), LousaDeRascunho)

    rasc_atual = json.dumps(
        {
            "trabalho": "card:4395",
            "nome": "nota",
            "conteudo": "novo-de-outra-fita",
            "versao": "v-outra-fita",
            "autor_cadeira": "engenharia",
            "autor_sessao": "s2",
            "criado_em": "2026-11-30T00:00:00+00:00",
            "atualizado_em": "2026-11-30T00:00:00+00:00",
            "sha256": "0" * 64,
            "pedidos": [],
        }
    ).encode("utf-8")

    def _ler_cmd(f: Any) -> list[str]:
        cab = f.readline()
        if not cab:
            return []
        n = int(cab[1:-2])
        args: list[str] = []
        for _ in range(n):
            sz = int(f.readline()[1:-2])
            args.append(f.read(sz + 2)[:-2].decode("utf-8"))
        return args

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    porta = srv.getsockname()[1]
    srv.listen(1)
    comandos_vistos: list[str] = []

    def _servidor() -> None:
        conn, _ = srv.accept()
        with conn, conn.makefile("rb") as f:
            hgets = 0
            while True:
                cmd = _ler_cmd(f)
                if not cmd:
                    break
                op = cmd[0].upper()
                comandos_vistos.append(op)
                if op in ("AUTH", "WATCH", "MULTI", "UNWATCH"):
                    conn.sendall(b"+OK\r\n")
                elif op == "HGET":
                    hgets += 1
                    if hgets == 1:
                        conn.sendall(b"$-1\r\n")
                    else:
                        conn.sendall(b"$%d\r\n%b\r\n" % (len(rasc_atual), rasc_atual))
                elif op in ("HSET", "SADD"):
                    conn.sendall(b"+QUEUED\r\n")
                elif op == "EXEC":
                    conn.sendall(b"*-1\r\n")

    t = threading.Thread(target=_servidor, daemon=True)
    t.start()
    try:
        lousa = Lousa(host="127.0.0.1", porta=porta, senha="")
        with pytest.raises(ConflitoDeVersao) as exc_info:
            lousa.gravar_rascunho("4395", "nota", "meu-texto", autor_cadeira="engenharia", autor_sessao="s1")
        assert exc_info.value.versao_atual == "v-outra-fita"
    finally:
        srv.close()
        t.join(timeout=2)
    assert "WATCH" in comandos_vistos and "MULTI" in comandos_vistos and "EXEC" in comandos_vistos
