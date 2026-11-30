# sobre: componente:verbo-fila
"""Testes de contrato da resposta do dono pelo botão e pelo texto (#4565; regras 4521.r10, r11, r12 e r15).

Exercitam cmd_enviar, cmd_ler e cmd_status do módulo bin/_fila/streams.py contra uma malha em memória
e um servidor HTTP local que simula POST / e GET /<topico>/json?poll=1&since=... do ntfy.
"""
from __future__ import annotations

import http.server
import importlib.util
import json
import re
import threading
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[2]
STREAMS = RAIZ / "bin" / "_fila" / "streams.py"
TESTE_NOTIFICACAO = Path(__file__).resolve().with_name("test_fila_notificacao.py")
PERSONAS = ("engenharia", "produto", "dados")
CRED_FILA = "fixture-fila-4565"
CRED_BOTAO = "fixture-botao-4565"
CHAVE_ASSINATURA = "fixture-selo-4565"


def _carregar_malha_cls():
    spec = importlib.util.spec_from_file_location("apoio_fila_notificacao_4565", TESTE_NOTIFICACAO)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.MalhaEmMemoria


MalhaEmMemoria = _carregar_malha_cls()


class ServidorNtfy:
    """Servidor HTTP local que simula POST / e GET /<topico>/json?poll=1&since=... do ntfy."""

    def __init__(self, *, status: int = 200, espera_s: float = 0.0, tempo_evento: int = 1_800_000_000):
        self.status = status
        self.espera_s = espera_s
        self.tempo_evento = tempo_evento
        self.chamadas_post: list[dict] = []
        self.chamadas_get: list[dict] = []
        self.mensagens: dict[str, list[dict]] = {}
        self._seq = 0
        self._lock = threading.Lock()
        self._liberar = threading.Event()
        servidor = self

        class _Pedido(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                servidor._tratar_post(self)

            def do_GET(self):
                servidor._tratar_get(self)

            def log_message(self, format, *args):
                return

        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Pedido)
        self.url = f"http://127.0.0.1:{self._srv.server_address[1]}"
        threading.Thread(target=self._srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def _tratar_post(self, handler: http.server.BaseHTTPRequestHandler) -> None:
        tamanho = int(handler.headers.get("Content-Length", "0"))
        bruto = handler.rfile.read(tamanho).decode("utf-8")
        corpo = json.loads(bruto)
        with self._lock:
            self._seq += 1
            nid = f"ntfy-{self._seq}"
            self.chamadas_post.append({
                "path": handler.path,
                "auth": handler.headers.get("Authorization"),
                "bruto": bruto,
                "corpo": corpo,
                "id": nid,
            })
            topico = corpo.get("topic", "")
            ev = {
                "id": nid,
                "time": self.tempo_evento,
                "event": "message",
                "topic": topico,
                "title": corpo.get("title", ""),
                "message": corpo.get("message", ""),
            }
            for extra in ("actions", "sequence_id"):
                if extra in corpo:
                    ev[extra] = corpo[extra]
            if 200 <= self.status < 300:
                self.mensagens.setdefault(topico, []).append(ev)
        if self.espera_s:
            self._liberar.wait(self.espera_s)
        self._responder(handler, "application/json", json.dumps({"id": nid}).encode())

    def _tratar_get(self, handler: http.server.BaseHTTPRequestHandler) -> None:
        parsed = urllib.parse.urlparse(handler.path)
        qs = urllib.parse.parse_qs(parsed.query)
        partes = [p for p in parsed.path.split("/") if p]
        topico = urllib.parse.unquote(partes[0]) if partes else ""
        since = (qs.get("since") or ["all"])[0]
        with self._lock:
            self.chamadas_get.append({
                "path": handler.path,
                "topico": topico,
                "since": since,
                "auth": handler.headers.get("Authorization"),
            })
            lista = list(self.mensagens.get(topico, []))
        if self.espera_s:
            self._liberar.wait(self.espera_s)
        if since != "all":
            idx = next((i for i, m in enumerate(lista) if m["id"] == since), None)
            lista = lista[idx + 1:] if idx is not None else lista
        linhas = [json.dumps({"id": "open-0", "event": "open", "topic": topico})]
        linhas.extend(json.dumps(m, ensure_ascii=False) for m in lista)
        self._responder(handler, "application/x-ndjson", ("\n".join(linhas) + "\n").encode())

    def _responder(self, handler: http.server.BaseHTTPRequestHandler, ctype: str, corpo: bytes) -> None:
        try:
            handler.send_response(self.status)
            handler.send_header("Content-Type", ctype)
            handler.send_header("Content-Length", str(len(corpo)))
            handler.end_headers()
            handler.wfile.write(corpo)
        except OSError:
            pass

    def fechar(self) -> None:
        self._liberar.set()
        self._srv.shutdown()
        self._srv.server_close()


def _executar_acao_botao(acao: dict) -> dict:
    """Executa a ação HTTP exatamente como o app Android do ntfy envia ao servidor."""
    req = urllib.request.Request(
        acao["url"],
        data=acao["body"].encode(),
        method=acao["method"],
        headers=acao["headers"],
    )
    abridor = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with abridor.open(req, timeout=2.0) as resp:
        assert resp.status == 200
        return json.loads(resp.read().decode("utf-8"))


def _publicar_no_topico(url: str, cred: str, payload: dict) -> dict:
    req = urllib.request.Request(
        url + "/",
        data=json.dumps(payload, ensure_ascii=False).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {cred}",
            "Content-Type": "application/json; charset=utf-8",
        },
    )
    abridor = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with abridor.open(req, timeout=2.0) as resp:
        assert resp.status == 200
        return json.loads(resp.read().decode("utf-8"))


def _montar_armario_tmp(tmp_path: Path, monkeypatch) -> tuple[str, str, str]:
    valores = ("seg-fila-armario", "seg-botao-armario", "seg-selo-armario")
    nomes = ("NTFY_FILA_TOKEN", "NTFY_BOTAO_TOKEN", "NTFY_SELO_CHAVE")
    release = tmp_path / "release"
    (release / "core" / "deploy").mkdir(parents=True)
    entradas = "".join(f"  - nome: ntfy/{n}\n    caminho: segredos/ntfy/{n}\n" for n in nomes)
    (release / "core" / "deploy" / "armario-de-chaves.yaml").write_text(f"segredos:\n{entradas}", encoding="utf-8")
    instancia = tmp_path / "instancia"
    (instancia / "segredos" / "ntfy").mkdir(parents=True)
    for nome, val in zip(nomes, valores, strict=True):
        (instancia / "segredos" / "ntfy" / nome).write_text(f"{val}\n", encoding="utf-8")
    for var in ("FILA_NOTIFICACAO_TOKEN", "FILA_BOTAO_TOKEN", "FILA_SELO_CHAVE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("PLATAFIRMA_RELEASE", str(release))
    monkeypatch.setenv("PLATAFIRMA_INSTANCIA", str(instancia))
    return valores


@pytest.fixture(scope="module")
def fila():
    spec = importlib.util.spec_from_file_location("fila_streams_4565", STREAMS)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


@pytest.fixture(autouse=True)
def casa(fila, tmp_path, monkeypatch):
    personas = tmp_path / "casa" / "instancias" / "persona"
    personas.mkdir(parents=True)
    for slug in PERSONAS:
        (personas / f"{slug}.md").write_text(f"# {slug}\n", encoding="utf-8")
    monkeypatch.setattr(fila, "ABERTURA", str(personas))
    monkeypatch.setenv("FILA_NOTIFICACAO_TOKEN", CRED_FILA)
    monkeypatch.setenv("FILA_BOTAO_TOKEN", CRED_BOTAO)
    monkeypatch.setenv("FILA_SELO_CHAVE", CHAVE_ASSINATURA)
    monkeypatch.setenv("FILA_NOTIFICACAO_TIMEOUT_S", "1.0")
    monkeypatch.delenv("FILA_SELO_PRAZO_S", raising=False)
    return personas


@pytest.fixture()
def malha(fila):
    return MalhaEmMemoria(fila.redis)


@pytest.fixture()
def ntfy_factory(monkeypatch):
    abertos: list[ServidorNtfy] = []

    def _sobe(**kwargs) -> ServidorNtfy:
        srv = ServidorNtfy(**kwargs)
        abertos.append(srv)
        monkeypatch.setenv("FILA_NOTIFICACAO_URL", srv.url)
        monkeypatch.setenv("FILA_NOTIFICACAO_PUBLICA_URL", srv.url)
        return srv

    yield _sobe
    for srv in abertos:
        srv.fechar()


@pytest.fixture()
def ntfy(ntfy_factory):
    return ntfy_factory()


def enviar_pedido(fila, malha, capsys, assunto="posso subir a mudança?", *, eu="engenharia") -> str:
    capsys.readouterr()
    args = fila.build_parser().parse_args([
        "enviar", "dono", "--tipo", "pedido", "--assunto", assunto, "--corpo", "corpo sigiloso do pedido",
    ])
    fila.cmd_enviar(malha, eu, args)
    return capsys.readouterr().out.strip().splitlines()[0]


def ler_json(fila, malha, capsys, *argv, eu="engenharia") -> tuple[list[dict], str]:
    capsys.readouterr()
    args = fila.build_parser().parse_args(["ler", "--json", *argv])
    fila.cmd_ler(malha, eu, args)
    capturado = capsys.readouterr()
    return json.loads(capturado.out), capturado.err


def status_caixa(fila, malha, capsys, caixa: str) -> str:
    capsys.readouterr()
    fila.cmd_status(malha, "engenharia", fila.build_parser().parse_args(["status", caixa]))
    return capsys.readouterr().out


def test_pedido_leva_botoes_fixos_sim_e_nao_com_clear_sem_corpo_nem_segredo(fila, malha, ntfy, capsys):
    pedido_id = enviar_pedido(fila, malha, capsys, assunto="#4565: posso validar os botões?")
    saida = capsys.readouterr()

    assert len(ntfy.chamadas_post) == 1
    chamada = ntfy.chamadas_post[0]
    corpo = chamada["corpo"]
    assert corpo["topic"] == "engenharia"
    assert corpo["title"] == "engenharia · pedido"
    assert corpo["message"] == "posso validar os botões?"
    assert "corpo sigiloso" not in chamada["bruto"]

    acoes = corpo["actions"]
    assert [a["label"] for a in acoes] == ["sim", "não"]
    for acao, titulo_esp, resp_esp in zip(acoes, ("respondido: sim", "respondido: não"), ("sim", "nao"), strict=True):
        assert acao["action"] == "http"
        assert acao["method"] == "POST"
        assert acao["clear"] is True
        assert acao["url"] == ntfy.url + "/"
        for k, v in acao["headers"].items():
            k.encode("ascii")
            v.encode("ascii")
        assert acao["headers"]["Authorization"] == f"Bearer {CRED_BOTAO}"
        assert acao["headers"]["Content-Type"] == "application/json; charset=utf-8"
        body = json.loads(acao["body"])
        assert body["topic"] == "engenharia"
        assert body["title"] == titulo_esp
        assert f"pedido={pedido_id} resposta={resp_esp} " in body["message"]
        assert body["message"].startswith("fila-selo:v1 ")

    for seg in (CRED_FILA, CRED_BOTAO, CHAVE_ASSINATURA):
        assert seg not in saida.out + saida.err


def test_toque_nao_grava_recusa_e_toque_sim_grava_resposta_do_dono(fila, malha, ntfy, capsys):
    p1 = enviar_pedido(fila, malha, capsys, assunto="posso fechar o card A?")
    acoes_p1 = {a["label"]: a for a in ntfy.chamadas_post[-1]["corpo"]["actions"]}
    _executar_acao_botao(acoes_p1["não"])

    cartas_1, err_1 = ler_json(fila, malha, capsys)
    assert err_1 == ""
    assert len(cartas_1) == 1
    assert cartas_1[0]["de"] == "dono"
    assert cartas_1[0]["tipo"] == "recusa"
    assert cartas_1[0]["responde"] == p1

    p2 = enviar_pedido(fila, malha, capsys, assunto="posso fechar o card B?")
    acoes_p2 = {a["label"]: a for a in ntfy.chamadas_post[-1]["corpo"]["actions"]}
    _executar_acao_botao(acoes_p2["sim"])

    cartas_2, err_2 = ler_json(fila, malha, capsys)
    assert err_2 == ""
    assert len(cartas_2) == 1
    assert cartas_2[0]["de"] == "dono"
    assert cartas_2[0]["tipo"] == "resposta"
    assert cartas_2[0]["responde"] == p2
    titulos_topico = [m["title"] for m in ntfy.mensagens["engenharia"]]
    assert "respondido: não" in titulos_topico
    assert "respondido: sim" in titulos_topico


def test_toque_repetido_com_ids_distintos_grava_uma_carta_so(fila, malha, ntfy, capsys):
    p1 = enviar_pedido(fila, malha, capsys, assunto="reenvio de toque?")
    acoes = {a["label"]: a for a in ntfy.chamadas_post[-1]["corpo"]["actions"]}
    r1 = _executar_acao_botao(acoes["sim"])
    r2 = _executar_acao_botao(acoes["sim"])
    assert r1["id"] != r2["id"]

    cartas, err = ler_json(fila, malha, capsys)
    assert err == ""
    assert len(cartas) == 1
    assert cartas[0]["de"] == "dono"
    assert cartas[0]["tipo"] == "resposta"
    assert cartas[0]["responde"] == p1


def test_nao_depois_de_sim_no_mesmo_pedido_grava_recusa_no_topo(fila, malha, ntfy, capsys):
    p1 = enviar_pedido(fila, malha, capsys, assunto="posso trocar de ideia?")
    acoes = {a["label"]: a for a in ntfy.chamadas_post[-1]["corpo"]["actions"]}
    _executar_acao_botao(acoes["sim"])
    _executar_acao_botao(acoes["não"])

    cartas, err = ler_json(fila, malha, capsys)
    assert err == ""
    assert len(cartas) == 2
    assert cartas[0]["de"] == "dono"
    assert cartas[0]["tipo"] == "recusa"
    assert cartas[0]["responde"] == p1
    assert cartas[1]["tipo"] == "resposta"
    assert cartas[1]["responde"] == p1


def test_toque_apos_prazo_do_selo_nao_grava_e_acusa_prazo_vencido(fila, malha, ntfy_factory, capsys, monkeypatch):
    ntfy_antigo = ntfy_factory(tempo_evento=1_000_000)
    monkeypatch.setenv("FILA_SELO_PRAZO_S", "-10")
    enviar_pedido(fila, malha, capsys, assunto="selo vencido?")
    acoes = {a["label"]: a for a in ntfy_antigo.chamadas_post[-1]["corpo"]["actions"]}
    _executar_acao_botao(acoes["sim"])

    cartas, err = ler_json(fila, malha, capsys)
    assert cartas == []
    assert "prazo" in err.lower()


def _forja_outro_pedido(p1: str, p2: str, corpo_sim: dict, _corpo_nao: dict) -> dict:
    return {
        "topic": "engenharia",
        "title": "respondido: sim",
        "message": corpo_sim["message"].replace(f"pedido={p1}", f"pedido={p2}"),
    }


def _forja_sim_com_selo_de_nao(_p1: str, _p2: str, _corpo_sim: dict, corpo_nao: dict) -> dict:
    return {
        "topic": "engenharia",
        "title": "respondido: sim",
        "message": corpo_nao["message"].replace("resposta=nao", "resposta=sim"),
    }


def _forja_titulo_divergente(_p1: str, _p2: str, _corpo_sim: dict, corpo_nao: dict) -> dict:
    return {
        "topic": "engenharia",
        "title": "respondido: sim",
        "message": corpo_nao["message"],
    }


@pytest.mark.parametrize(
    "montar_forja",
    [
        pytest.param(_forja_outro_pedido, id="outro_pedido"),
        pytest.param(_forja_sim_com_selo_de_nao, id="sim_com_selo_de_nao"),
        pytest.param(_forja_titulo_divergente, id="titulo_diverge_do_corpo"),
    ],
)
def test_selo_forjado_nao_grava_e_acusa_selo_nao_confere(fila, malha, ntfy, capsys, montar_forja):
    p1 = enviar_pedido(fila, malha, capsys, assunto="pedido 1?")
    acoes_p1 = {a["label"]: a for a in ntfy.chamadas_post[-1]["corpo"]["actions"]}
    p2 = enviar_pedido(fila, malha, capsys, assunto="pedido 2?")
    corpo_sim = json.loads(acoes_p1["sim"]["body"])
    corpo_nao = json.loads(acoes_p1["não"]["body"])

    _publicar_no_topico(ntfy.url, CRED_BOTAO, montar_forja(p1, p2, corpo_sim, corpo_nao))

    cartas, err = ler_json(fila, malha, capsys)
    assert cartas == []
    assert "selo nao confere" in err


def test_texto_livre_com_um_pedido_aberto_responde_ao_pedido(fila, malha, ntfy, capsys):
    p1 = enviar_pedido(fila, malha, capsys, assunto="posso subir hoje?")
    _publicar_no_topico(ntfy.url, CRED_FILA, {"topic": "engenharia", "message": "pode subir hoje sim"})

    cartas, err = ler_json(fila, malha, capsys)
    assert err == ""
    assert len(cartas) == 1
    assert cartas[0]["de"] == "dono"
    assert cartas[0]["tipo"] == "resposta"
    assert cartas[0]["responde"] == p1
    assert cartas[0]["corpo"] == "pode subir hoje sim"


def test_texto_livre_sem_pedido_aberto_grava_mensagem_acionavel_do_dono(fila, malha, ntfy, capsys):
    _publicar_no_topico(ntfy.url, CRED_FILA, {"topic": "engenharia", "message": "confere o cron de hoje"})

    cartas, err = ler_json(fila, malha, capsys)
    assert err == ""
    assert len(cartas) == 1
    assert cartas[0]["de"] == "dono"
    assert cartas[0]["tipo"] == "pedido"
    assert cartas[0]["responde"] == ""
    assert cartas[0]["corpo"] == "confere o cron de hoje"
    assert "1 pendurada(s)" in status_caixa(fila, malha, capsys, "engenharia")


def test_dois_pedidos_abertos_codigos_curtos_e_desambiguacao(fila, malha, ntfy, capsys):
    p1 = enviar_pedido(fila, malha, capsys, assunto="primeiro pedido?")
    assert ntfy.chamadas_post[0]["corpo"]["title"] == "engenharia · pedido"

    p2 = enviar_pedido(fila, malha, capsys, assunto="segundo pedido?")
    assert len(ntfy.chamadas_post) == 3
    repub_p1 = ntfy.chamadas_post[1]["corpo"]
    pub_p2 = ntfy.chamadas_post[2]["corpo"]
    assert repub_p1["sequence_id"] == p1
    m1 = re.fullmatch(r"engenharia · pedido \[([bcdfghjkmnpqrstvwxyz23456789]{4})\]", repub_p1["title"])
    m2 = re.fullmatch(r"engenharia · pedido \[([bcdfghjkmnpqrstvwxyz23456789]{4})\]", pub_p2["title"])
    assert m1 and m2
    cod1, cod2 = m1.group(1), m2.group(1)
    assert cod1 != cod2

    _publicar_no_topico(ntfy.url, CRED_FILA, {"topic": "engenharia", "message": "aprovado, segue"})
    cartas_amb, err_amb = ler_json(fila, malha, capsys)
    assert err_amb == ""
    assert cartas_amb == []
    pergunta = ntfy.chamadas_post[-1]["corpo"]
    assert pergunta["title"] == "engenharia · qual pedido?"
    assert cod1 in pergunta["message"]
    assert cod2 in pergunta["message"]
    assert "primeiro pedido?" in pergunta["message"]
    assert "segundo pedido?" in pergunta["message"]

    cartas_eco, err_eco = ler_json(fila, malha, capsys)
    assert err_eco == ""
    assert cartas_eco == []

    _publicar_no_topico(ntfy.url, CRED_FILA, {"topic": "engenharia", "message": f"#{cod2.upper()} pode ir"})
    cartas_ok, err_ok = ler_json(fila, malha, capsys)
    assert err_ok == ""
    assert len(cartas_ok) == 1
    assert cartas_ok[0]["de"] == "dono"
    assert cartas_ok[0]["tipo"] == "resposta"
    assert cartas_ok[0]["responde"] == p2


def test_eco_das_notificacoes_da_casa_e_descartado_no_ler(fila, malha, ntfy, capsys):
    enviar_pedido(fila, malha, capsys, assunto="pedido da casa?")
    args_h = fila.build_parser().parse_args([
        "enviar", "dono", "--tipo", "handoff", "--assunto", "handoff da casa", "--corpo", "detalhe",
    ])
    fila.cmd_enviar(malha, "engenharia", args_h)

    cartas, err = ler_json(fila, malha, capsys)
    assert err == ""
    assert cartas == []


def test_servidor_fora_do_ar_ou_lento_no_ler_entrega_caixa_e_avisa_em_stderr(fila, malha, ntfy_factory, capsys, monkeypatch):
    args_c1 = fila.build_parser().parse_args([
        "enviar", "engenharia", "--tipo", "pedido", "--assunto", "carta local 1", "--corpo", "oi 1",
    ])
    fila.cmd_enviar(malha, "produto", args_c1)

    morto = ntfy_factory()
    morto.fechar()
    cartas_1, err_1 = ler_json(fila, malha, capsys)
    assert len(cartas_1) == 1
    assert cartas_1[0]["assunto"] == "carta local 1"
    assert "nao colhi" in err_1

    args_c2 = fila.build_parser().parse_args([
        "enviar", "engenharia", "--tipo", "pedido", "--assunto", "carta local 2", "--corpo", "oi 2",
    ])
    fila.cmd_enviar(malha, "produto", args_c2)
    ntfy_factory(espera_s=0.6)
    monkeypatch.setenv("FILA_NOTIFICACAO_TIMEOUT_S", "0.15")
    cartas_2, err_2 = ler_json(fila, malha, capsys)
    assert len(cartas_2) == 1
    assert cartas_2[0]["assunto"] == "carta local 2"
    assert "nao colhi" in err_2


def test_leitura_fria_e_caixa_do_dono_nao_consultam_servidor(fila, malha, ntfy, capsys):
    p1 = enviar_pedido(fila, malha, capsys, assunto="consulta fria?")
    for argv in (["--penduradas"], ["--tudo"], ["--desde", "2026-01-01"], ["--enviadas"], ["--id", p1], ["dono"]):
        ler_json(fila, malha, capsys, *argv)
    assert ntfy.chamadas_get == []


def test_segredos_do_botao_e_selo_vem_do_armario_sem_vazar(fila, malha, ntfy, capsys, monkeypatch, tmp_path):
    assert fila.BOTAO_SEGREDO_PADRAO == "ntfy/NTFY_BOTAO_TOKEN"
    assert fila.SELO_SEGREDO_PADRAO == "ntfy/NTFY_SELO_CHAVE"
    segredos = _montar_armario_tmp(tmp_path, monkeypatch)

    p1 = enviar_pedido(fila, malha, capsys, assunto="valida armário?")
    acoes = {a["label"]: a for a in ntfy.chamadas_post[-1]["corpo"]["actions"]}
    _executar_acao_botao(acoes["não"])
    cartas, err = ler_json(fila, malha, capsys)
    tudo = json.dumps(cartas) + err

    assert len(cartas) == 1
    assert cartas[0]["tipo"] == "recusa"
    assert cartas[0]["responde"] == p1
    for seg in segredos:
        assert seg not in tudo
