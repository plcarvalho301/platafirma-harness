"""Testes de contrato do encadeamento das coletas do descanso via `fila enviar componente:eventos` (#4490)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[2]
LIB = RAIZ / "lib"
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(LIB), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import oplog
from descanso import coletas
from test_fila_eventos import _EventosStub, _MalhaEspia

BIN_DESCANSAR = str(RAIZ / "bin" / "descansar")
BIN_FILA = RAIZ / "bin" / "fila"


@dataclass(frozen=True)
class _AmbienteColeta:
    casa: Path
    malha_port: int
    eventos_url: str
    oplog_dir: Path
    fichario: Path
    cadeira: str | None = None
    sessao: str | None = None

    def env(self) -> dict[str, str]:
        dados = {
            "PATH": os.environ.get("PATH", ""),
            "PF_CASA_RAIZ": str(self.casa),
            "FILA_REDIS_HOST": "127.0.0.1",
            "FILA_REDIS_PORT": str(self.malha_port),
            "PLATAFIRMA_INSTANCIA": str(self.casa / "instancia-vazia"),
            "EVENTOS_API_URL": self.eventos_url,
            "EVENTOS_NEGOCIO_TOKEN": f"token-4490-{os.getpid()}",
            "OPS_LOG_DIR": str(self.oplog_dir),
            "PF_FICHARIO_FIXTURE": str(self.fichario),
        }
        if self.cadeira is not None:
            dados["PF_CADEIRA"] = self.cadeira
        if self.sessao is not None:
            dados["PF_SESSAO"] = self.sessao
        return dados


@pytest.fixture()
def casa_fake(tmp_path: Path) -> Path:
    personas = tmp_path / "instancias" / "persona"
    personas.mkdir(parents=True)
    for slug in ("dados", "engenharia", "produto", "ti", "busca"):
        (personas / f"{slug}.md").write_text(f"# {slug}\n", encoding="utf-8")
    return tmp_path


@pytest.fixture()
def fichario_fake(tmp_path: Path) -> Path:
    arq = tmp_path / "fichario.json"
    chaves = [
        "dados",
        "engenharia",
        "produto",
        "ti",
        "persona:busca",
        "componente:eventos",
        "capacidade:mensageria",
        "capacidade:busca",
        "chapeu:engenharia-de-dados",
    ]
    arq.write_text(json.dumps(chaves, ensure_ascii=False), encoding="utf-8")
    return arq


@pytest.fixture()
def malha_espia():
    espia = _MalhaEspia()
    try:
        yield espia
    finally:
        espia.fechar()


def test_observacoes_encadeiam_via_fila_preservando_atribuicao_e_descartando_negativa_analitica(
    tmp_path: Path, casa_fake: Path, fichario_fake: Path, malha_espia: _MalhaEspia
) -> None:
    stub = _EventosStub()
    oplog_dir = tmp_path / "oplog"
    oplog_dir.mkdir()
    amb = _AmbienteColeta(casa_fake, malha_espia.port, stub.url, oplog_dir, fichario_fake)
    observacoes = [
        {
            "enunciado": "Quebra de jornada: o usuário precisou repetir a chave duas vezes.",
            "tipo-de-mensagem": "afirmacao",
            "sobre": "capacidade:mensageria",
            "etiqueta": ["capacidade:mensageria"],
            "apoio": ["card:4490"],
        },
        {
            "enunciado": "O dono preferiu declarar as observações direto no encerramento nesta entrega.",
            "tipo-de-mensagem": "decisao",
            "quem": "dono",
            "cita": "conversa:sessao-4490-obs",
            "destinatario": ["dados", "produto"],
            "etiqueta": ["chapeu:engenharia-de-dados"],
            "apoio": ["card:4490#6017"],
        },
        {
            "enunciado": "Busca sem resultado no acervo para termo x.",
            "tipo-de-mensagem": "negativa",
            "fonte": "busca",
            "apoio": ["busca:q-1"],
        },
        {
            "enunciado": "Negativa pura sem citação nem apoio de domínio.",
            "tipo-de-mensagem": "negativa",
            "apoio": ["evento:ev-1"],
        },
        {
            "enunciado": "Não existe ficha de pipeline do descanso em platafirma-casa.",
            "tipo-de-mensagem": "negativa",
            "apoio": ["card:4490"],
            "etiqueta": ["capacidade:mensageria"],
        },
        {
            "enunciado": "O dono confirmou que não quer ficha de métrica por indicador.",
            "tipo-de-mensagem": "negativa",
            "quem": "dono",
            "cita": "conversa:sessao-4490-obs",
        },
        {
            "enunciado": "Atribuição divergente sem citação deve ser recusada sem derrubar o lote.",
            "tipo-de-mensagem": "afirmacao",
            "quem": "dono",
        },
    ]
    ctx = {
        "sessao_id": "sessao-4490-obs",
        "cadeira": "dados",
        "sujeito": "dono-teste",
        "observacoes": observacoes,
        "diretorio": oplog_dir,
        "fila_bin": BIN_FILA,
        "env": amb.env(),
    }
    try:
        res = coletas.coleta_observacoes(ctx)
    finally:
        stub.fechar()

    assert res == {"gravadas": 4, "recusadas": 1, "descartadas": 2}
    assert malha_espia.conexoes == 0
    assert len(stub.chamadas) == 4

    eventos_gravados = [c["body"]["eventos"][0] for c in stub.chamadas]
    assert all(ev["produtor"] == "harness:fila" for ev in eventos_gravados)
    assert all(ev["correlacao"] == "sessao-4490-obs" for ev in eventos_gravados)

    assert eventos_gravados[0]["quem"] == "dados"
    assert eventos_gravados[0]["destinatarios"] == ["dados"]
    assert eventos_gravados[0]["sobre"] == "capacidade:mensageria"
    assert eventos_gravados[0]["etiquetas"] == ["capacidade:mensageria"]
    assert eventos_gravados[0]["apoios"] == ["card:4490"]

    assert eventos_gravados[1]["quem"] == "dono"
    assert eventos_gravados[1]["tipo_de_mensagem"] == "decisao"
    assert eventos_gravados[1]["cita"] == "conversa:sessao-4490-obs"
    assert eventos_gravados[1]["destinatarios"] == ["dados", "produto"]

    assert eventos_gravados[2]["tipo_de_mensagem"] == "negativa"
    assert eventos_gravados[2]["apoios"] == ["card:4490"]

    assert eventos_gravados[3]["tipo_de_mensagem"] == "negativa"
    assert eventos_gravados[3]["quem"] == "dono"
    assert eventos_gravados[3]["cita"] == "conversa:sessao-4490-obs"

    hoje = oplog.hoje_local()
    regs = list(oplog.ler(hoje, hoje, diretorio_=oplog_dir, sessao="sessao-4490-obs"))
    ev_obs = [r for r in regs if r.get("evento") == "coleta_observacoes"]
    assert len(ev_obs) == 1
    assert ev_obs[0]["gravadas"] == 4
    assert ev_obs[0]["recusadas"] == 1
    assert ev_obs[0]["descartadas"] == 2


def test_arestas_encadeiam_via_fila_com_quem_porta_e_sobre_sessao(
    tmp_path: Path, casa_fake: Path, fichario_fake: Path, malha_espia: _MalhaEspia
) -> None:
    stub = _EventosStub()
    oplog_dir = tmp_path / "oplog"
    oplog_dir.mkdir()
    bin_fake = tmp_path / "bin"
    bin_fake.mkdir()
    (bin_fake / "release").write_text(
        "#!/bin/sh\n# dono: ti\n# use para: operar releases no ar\n",
        encoding="utf-8",
    )
    oplog.emitir(
        {
            "evento": "verbo",
            "tool": "release",
            "sessao_id": "sessao-4490-arestas",
            "cadeira": "busca",
            "evento_id": "giro-release-1",
        },
        diretorio_=oplog_dir,
    )
    hoje = oplog.hoje_local()
    amb = _AmbienteColeta(casa_fake, malha_espia.port, stub.url, oplog_dir, fichario_fake)
    ctx = {
        "sessao_id": "sessao-4490-arestas",
        "cadeira": "busca",
        "sujeito": "dono-teste",
        "diretorio": oplog_dir,
        "bin": bin_fake,
        "fila_bin": BIN_FILA,
        "env": amb.env(),
        "hoje": hoje,
    }
    try:
        res = coletas.coleta_arestas(ctx)
    finally:
        stub.fechar()

    assert res == {"arestas": 1, "gravadas": 1, "recusadas": 0}
    assert malha_espia.conexoes == 0
    assert len(stub.chamadas) == 1
    ev = stub.chamadas[0]["body"]["eventos"][0]
    assert ev["produtor"] == "harness:fila"
    assert ev["quem"] == "porta"
    assert ev["destinatarios"] == ["persona:busca"]
    assert ev["sobre"] == "sessao:sessao-4490-arestas"
    assert ev["etiquetas"] == ["persona:busca", "ti"]
    giros = [r for r in oplog.ler(hoje, hoje, diretorio_=oplog_dir, sessao="sessao-4490-arestas") if r.get("tool") == "release"]
    assert len(giros) == 1
    assert ev["apoios"] == [giros[0]["evento_id"]]


def test_falha_em_uma_coleta_registra_coleta_falhou_e_mantem_demais_independentes(
    tmp_path: Path, casa_fake: Path, fichario_fake: Path, malha_espia: _MalhaEspia
) -> None:
    stub = _EventosStub(handler_fn=lambda _dado, _n: (503, {"tipo": "BancoIndisponivel", "detalhe": "fora"}))
    oplog_dir = tmp_path / "oplog"
    oplog_dir.mkdir()
    amb = _AmbienteColeta(casa_fake, malha_espia.port, stub.url, oplog_dir, fichario_fake)
    ctx = {
        "sessao_id": "sessao-4490-falha",
        "cadeira": "dados",
        "sujeito": "dono-teste",
        "observacoes": [{"enunciado": "Sinal que vai falhar no 503."}],
        "diretorio": oplog_dir,
        "fila_bin": BIN_FILA,
        "env": amb.env(),
    }
    try:
        saida = coletas.rodar(ctx)
    finally:
        stub.fechar()

    assert saida["encerramento"] == {"desfecho": "descanso"}
    assert "erro" in saida["observacoes"]
    assert saida["arestas"] == {"arestas": 0, "gravadas": 0, "recusadas": 0}
    assert malha_espia.conexoes == 0

    hoje = oplog.hoje_local()
    regs = list(oplog.ler(hoje, hoje, diretorio_=oplog_dir, sessao="sessao-4490-falha"))
    eventos_emitidos = {r.get("evento") for r in regs}
    assert "sessao_encerrada" in eventos_emitidos
    assert "coleta_falhou" in eventos_emitidos
    assert "coleta_arestas" in eventos_emitidos


def test_descansar_encerrar_devolve_so_despedida_e_executa_coletas_em_filho_destacado(
    tmp_path: Path, casa_fake: Path, fichario_fake: Path, malha_espia: _MalhaEspia
) -> None:
    recebido = threading.Event()

    def _responder(dado: dict, _n: int) -> tuple[int, dict]:
        recebido.set()
        ids = [ev["evento_id"] for ev in dado.get("eventos", [])]
        return 200, {"inseridos": ids, "existentes": []}

    stub = _EventosStub(handler_fn=_responder)
    oplog_dir = tmp_path / "oplog"
    oplog_dir.mkdir()
    pidfile = tmp_path / "descanso.pid"
    valkey_fix = tmp_path / "valkey.json"
    valkey_fix.write_text(json.dumps({"chaves": ["sessao:sessao-4490-e2e"]}), encoding="utf-8")

    amb = _AmbienteColeta(
        casa_fake,
        malha_espia.port,
        stub.url,
        oplog_dir,
        fichario_fake,
        cadeira="dados",
        sessao="sessao-4490-e2e",
    )
    env = amb.env()
    env["PF_DESCANSO_PIDFILE"] = str(pidfile)
    env["PF_VALKEY_FIXTURE"] = str(valkey_fix)
    env["PF_BIN"] = str(RAIZ / "bin")

    entrada = json.dumps(
        [
            {
                "enunciado": "Uso real de conceito confirmado na fita de encerramento.",
                "etiqueta": ["capacidade:mensageria"],
                "apoio": ["card:4490"],
            }
        ],
        ensure_ascii=False,
    )
    try:
        res = subprocess.run(
            [sys.executable, BIN_DESCANSAR, "encerrar"],
            input=entrada,
            text=True,
            capture_output=True,
            env=env,
            timeout=15,
            check=False,
        )
        assert res.returncode == 0, res.stderr
        assert res.stdout.strip() == "sessão encerrada; até a próxima."
        assert recebido.wait(timeout=10.0), "filho destacado do descanso não enviou evento no prazo"
    finally:
        stub.fechar()

    assert len(stub.chamadas) == 1
    ev = stub.chamadas[0]["body"]["eventos"][0]
    assert ev["produtor"] == "harness:fila"
    assert ev["quem"] == "dados"
    assert ev["destinatarios"] == ["dados"]
    assert ev["etiquetas"] == ["capacidade:mensageria"]
    assert ev["correlacao"] == "sessao-4490-e2e"
    assert malha_espia.conexoes == 0


def test_descansar_publicar_recusa_saida_2_apontando_fila_enviar_eventos() -> None:
    res = subprocess.run(
        [sys.executable, BIN_DESCANSAR, "publicar"],
        input='{"enunciado": "teste"}',
        text=True,
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert res.returncode == 2
    assert "fila enviar componente:eventos" in res.stderr
