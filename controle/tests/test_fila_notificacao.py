# sobre: componente:verbo-fila
"""Testes de contrato da notificação do dono pela fila (#4563; regras 4521.r1, r3, r4, r5 e r6).

Exercitam cmd_enviar, cmd_ler e cmd_status do módulo de fluxos contra uma malha em memória e um
servidor HTTP local de verdade: nem Valkey nem ntfy reais, e sem dependência nova.
"""
from __future__ import annotations

import http.server
import importlib.util
import json
import os
import socket
import threading
import time
from pathlib import Path

import pytest
import yaml

RAIZ = Path(__file__).resolve().parents[2]
STREAMS = RAIZ / "bin" / "_fila" / "streams.py"
BIN_FILA = RAIZ / "bin" / "fila"
TOKEN = "fixture-token-4563"
BOTAO_TOKEN = "fixture-botao-4563"
SELO_CHAVE = "fixture-selo-4563"
PERSONAS = ("engenharia", "produto", "dados")


class MalhaEmMemoria:
    """Dublê do Valkey com o que a fila usa: Streams com grupo e PEL, índice de msgid e conjuntos."""

    def __init__(self, redis_mod):
        self._redis = redis_mod
        self.streams: dict[str, list[tuple[str, dict]]] = {}
        self.grupos: dict[tuple[str, str], dict] = {}
        self.kv: dict[str, str] = {}
        self.zs: dict[str, dict[str, float]] = {}
        self.conjuntos: dict[str, set] = {}
        self._contador = 0

    @staticmethod
    def _t(id_: str) -> tuple[int, int]:
        ms, _, seq = id_.partition("-")
        return int(ms), int(seq or 0)

    def ping(self):
        return True

    def xadd(self, chave, campos):
        self._contador += 1
        id_ = f"{1_700_000_000_000 + self._contador}-0"
        self.streams.setdefault(chave, []).append((id_, dict(campos)))
        return id_

    def xlen(self, chave):
        return len(self.streams.get(chave, []))

    def xgroup_create(self, chave, grupo, id="0", mkstream=False):
        if (chave, grupo) in self.grupos:
            raise self._redis.exceptions.ResponseError("BUSYGROUP Consumer Group name already exists")
        if chave not in self.streams:
            if not mkstream:
                raise self._redis.exceptions.ResponseError("no such key")
            self.streams[chave] = []
        self.grupos[(chave, grupo)] = {"ponteiro": (0, 0), "pel": {}}

    def xrange(self, chave, min="-", max="+"):
        saida = []
        for id_, campos in self.streams.get(chave, []):
            t = self._t(id_)
            if min != "-":
                piso = self._t(min.lstrip("("))
                if t < piso or (min.startswith("(") and t == piso):
                    continue
            if max != "+":
                teto = self._t(max.lstrip("("))
                if t > teto or (max.startswith("(") and t == teto):
                    continue
            saida.append((id_, dict(campos)))
        return saida

    def xinfo_groups(self, chave):
        saida = []
        for (c, grupo), est in self.grupos.items():
            if c != chave:
                continue
            lag = sum(1 for id_, _ in self.streams.get(c, []) if self._t(id_) > est["ponteiro"])
            ms, seq = est["ponteiro"]
            saida.append({
                "name": grupo, "consumers": 1, "pending": len(est["pel"]),
                "last-delivered-id": f"{ms}-{seq}", "lag": lag,
            })
        return saida

    def xreadgroup(self, grupo, consumidor, streams, count=None, **_):
        resposta = []
        for chave, alvo in streams.items():
            assert alvo == ">"
            est = self.grupos[(chave, grupo)]
            novas = [(i, dict(c)) for i, c in self.streams.get(chave, []) if self._t(i) > est["ponteiro"]]
            if count is not None:
                novas = novas[:count]
            for i, _campos in novas:
                est["ponteiro"] = self._t(i)
                est["pel"][i] = consumidor
            if novas:
                resposta.append([chave, novas])
        return resposta

    def xack(self, chave, grupo, *ids):
        pel = self.grupos[(chave, grupo)]["pel"]
        return sum(1 for i in ids if pel.pop(i, None) is not None)

    def xpending_range(self, chave, grupo, min="-", max="+", count=None):
        pel = self.grupos[(chave, grupo)]["pel"]
        ids = sorted(pel, key=self._t)[:count]
        return [{"message_id": i, "consumer": pel[i], "time_since_delivered": 0, "times_delivered": 1} for i in ids]

    def set(self, chave, valor, nx=False, ex=None):
        if nx and chave in self.kv:
            return None
        self.kv[chave] = valor
        return True

    def get(self, chave):
        return self.kv.get(chave)

    def zadd(self, chave, mapa):
        self.zs.setdefault(chave, {}).update(mapa)
        return len(mapa)

    def zrange(self, chave, ini, fim):
        zs = self.zs.get(chave, {})
        ids = sorted(zs, key=lambda m: zs[m])
        return ids if fim == -1 else ids[ini:fim + 1]

    def zremrangebyscore(self, chave, minimo, maximo):
        zs = self.zs.get(chave, {})
        for m in [m for m, s in zs.items() if s <= float(maximo)]:
            del zs[m]

    def expire(self, chave, segundos):
        return True

    def smembers(self, chave):
        return set(self.conjuntos.get(chave, set()))

    def sadd(self, chave, *membros):
        self.conjuntos.setdefault(chave, set()).update(membros)

    def srem(self, chave, *membros):
        self.conjuntos.get(chave, set()).difference_update(membros)


class ServidorDeAviso:
    """Servidor HTTP local que imita o ntfy: guarda cada POST e responde `status` depois de `espera_s`."""

    def __init__(self, status: int = 200, espera_s: float = 0.0):
        self.status = status
        self.espera_s = espera_s
        self.chamadas: list[dict] = []
        self._liberar = threading.Event()
        servidor = self

        class _Pedido(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                tamanho = int(self.headers.get("Content-Length", "0"))
                bruto = self.rfile.read(tamanho).decode("utf-8")
                servidor.chamadas.append({
                    "path": self.path,
                    "auth": self.headers.get("Authorization"),
                    "bruto": bruto,
                    "corpo": json.loads(bruto),
                })
                if servidor.espera_s:
                    servidor._liberar.wait(servidor.espera_s)
                resposta = b'{"id": "aviso"}'
                try:
                    self.send_response(servidor.status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(resposta)))
                    self.end_headers()
                    self.wfile.write(resposta)
                except OSError:
                    pass

            def log_message(self, format, *args):
                return

        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Pedido)
        self.url = f"http://127.0.0.1:{self._srv.server_address[1]}"
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()

    def fechar(self):
        self._liberar.set()
        self._srv.shutdown()
        self._srv.server_close()


def _url_sem_servidor() -> str:
    """Endereço local em que nada atende: a conexão é recusada na hora."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    porta = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{porta}"


@pytest.fixture(scope="module")
def fila():
    spec = importlib.util.spec_from_file_location("fila_streams_4563", STREAMS)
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
    monkeypatch.setenv("FILA_NOTIFICACAO_TOKEN", TOKEN)
    monkeypatch.setenv("FILA_BOTAO_TOKEN", BOTAO_TOKEN)
    monkeypatch.setenv("FILA_SELO_CHAVE", SELO_CHAVE)
    monkeypatch.setenv("FILA_NOTIFICACAO_PUBLICA_URL", "https://fila.platafirma.org")
    monkeypatch.setenv("FILA_NOTIFICACAO_TIMEOUT_S", "1.0")
    return personas


@pytest.fixture()
def malha(fila):
    return MalhaEmMemoria(fila.redis)


@pytest.fixture()
def servidor(monkeypatch):
    abertos: list[ServidorDeAviso] = []

    def _sobe(**kwargs) -> ServidorDeAviso:
        s = ServidorDeAviso(**kwargs)
        abertos.append(s)
        monkeypatch.setenv("FILA_NOTIFICACAO_URL", s.url)
        return s

    yield _sobe
    for s in abertos:
        s.fechar()


@pytest.fixture()
def aviso(servidor):
    return servidor()


@pytest.fixture()
def parado(monkeypatch):
    monkeypatch.setenv("FILA_NOTIFICACAO_URL", _url_sem_servidor())


def enviar(fila, malha, *argv, eu="engenharia"):
    args = fila.build_parser().parse_args(["enviar", *argv])
    fila.cmd_enviar(malha, eu, args)


def pedido_ao_dono(fila, malha, assunto="teste de pendência", tipo="pedido", *extra):
    enviar(fila, malha, "dono", "--tipo", tipo, "--assunto", assunto, "--corpo", "corpo do pedido", *extra)


def status(fila, malha, caixa, capsys):
    capsys.readouterr()
    fila.cmd_status(malha, "engenharia", fila.build_parser().parse_args(["status", caixa]))
    return capsys.readouterr().out


def ler(fila, malha, capsys, *argv):
    capsys.readouterr()
    fila.cmd_ler(malha, "engenharia", fila.build_parser().parse_args(["ler", *argv]))
    return capsys.readouterr().out


def cartas(malha, caixa):
    return [campos for _id, campos in malha.streams.get(f"caixa:{caixa}", [])]


def test_handoff_sem_o_dono_leva_o_dono_e_notifica_no_topico_do_produto(fila, malha, aviso, capsys):
    enviar(fila, malha, "produto", "--tipo", "handoff", "--assunto", "#4563: teste de notificação",
           "--corpo", "corpo longo que fica na caixa")
    saida = capsys.readouterr()

    assert len(cartas(malha, "produto")) == 1
    assert len(cartas(malha, "dono")) == 1
    assert len(aviso.chamadas) == 1
    chamada = aviso.chamadas[0]
    assert chamada["path"] == "/"
    assert chamada["auth"] == f"Bearer {TOKEN}"
    assert chamada["corpo"] == {
        "topic": "produto",
        "title": "engenharia → produto · handoff",
        "message": "teste de notificação",
    }
    assert "corpo longo" not in chamada["bruto"]
    assert TOKEN not in saida.out + saida.err
    assert "pendurada" not in status(fila, malha, "dono", capsys)
    assert "caixa em dia" in status(fila, malha, "dono", capsys)


@pytest.mark.parametrize("destinos", [["produto"], ["produto", "dono"], ["dono", "produto", "dono"], ["produto", "produto"]])
def test_enviadas_lista_o_dono_uma_vez_mesmo_quando_o_remetente_o_nomeia(fila, malha, aviso, capsys, destinos):
    enviar(fila, malha, *destinos, "--tipo", "handoff", "--assunto", "teste de notificação", "--corpo", "x")

    saida = ler(fila, malha, capsys, "--enviadas")

    assert saida.count("para: dono") == 1
    assert saida.count("para: produto") == 1
    assert len(cartas(malha, "dono")) == 1
    assert len(cartas(malha, "produto")) == 1
    assert len(aviso.chamadas) == 1


def test_handoff_a_varias_cadeiras_da_uma_copia_ao_dono_e_um_aviso_por_topico(fila, malha, aviso):
    enviar(fila, malha, "produto", "dados", "--tipo", "handoff", "--assunto", "passa o trabalho", "--corpo", "x")

    assert len(cartas(malha, "dono")) == 1
    assert sorted((c["corpo"]["topic"], c["corpo"]["title"]) for c in aviso.chamadas) == [
        ("dados", "engenharia → dados · handoff"),
        ("produto", "engenharia → produto · handoff"),
    ]


def test_handoff_so_ao_dono_notifica_no_topico_de_quem_passa(fila, malha, aviso):
    enviar(fila, malha, "dono", "--tipo", "handoff", "--assunto", "passa o trabalho", "--corpo", "x")

    assert len(cartas(malha, "dono")) == 1
    assert [c["corpo"] for c in aviso.chamadas] == [
        {"topic": "engenharia", "title": "engenharia → dono · handoff", "message": "passa o trabalho"},
    ]


def test_pedido_ao_dono_notifica_sem_numero_de_card_sem_corpo_e_entra_tratado(fila, malha, aviso, capsys):
    pedido_ao_dono(fila, malha, assunto="Card 4563 - posso subir a mudança?")

    assert len(cartas(malha, "dono")) == 1
    assert len(aviso.chamadas) == 1
    corpo = aviso.chamadas[0]["corpo"]
    assert corpo["topic"] == "engenharia"
    assert corpo["title"] == "engenharia · pedido"
    assert corpo["message"] == "posso subir a mudança?"
    assert [a["label"] for a in corpo["actions"]] == ["sim", "não"]
    assert "corpo do pedido" not in aviso.chamadas[0]["bruto"]
    assert "caixa em dia" in status(fila, malha, "dono", capsys)


@pytest.mark.parametrize(
    ("tipo", "extra"),
    [("resposta", []), ("decisao", []), ("recusa", []), ("minuta", []), ("demanda", []),
     ("contestacao", ["--ref", "indicador:teste"])],
)
def test_carta_ao_dono_de_outro_tipo_grava_tratada_e_nao_notifica(fila, malha, aviso, capsys, tipo, extra):
    pedido_ao_dono(fila, malha, "só informa", tipo, *extra)

    assert len(cartas(malha, "dono")) == 1
    assert aviso.chamadas == []
    assert "caixa em dia" in status(fila, malha, "dono", capsys)


def test_carta_entre_cadeiras_nao_notifica_nem_toca_a_caixa_do_dono(fila, malha, aviso):
    enviar(fila, malha, "produto", "--tipo", "pedido", "--assunto", "entre cadeiras", "--corpo", "x")

    assert aviso.chamadas == []
    assert cartas(malha, "dono") == []
    assert len(cartas(malha, "produto")) == 1


def test_servidor_parado_em_pedido_envia_com_zero_e_deixa_a_carta_pendurada(fila, malha, parado, capsys):
    pedido_ao_dono(fila, malha)
    saida = capsys.readouterr()

    assert len(cartas(malha, "dono")) == 1
    assert "notificacao nao saiu" in saida.err
    assert TOKEN not in saida.out + saida.err
    resumo = status(fila, malha, "dono", capsys)
    assert "1 pendurada(s)" in resumo
    assert "nova(s)" not in resumo


def test_servidor_parado_em_handoff_grava_nas_caixas_e_o_handoff_nao_se_confirma_sozinho(fila, malha, parado, capsys):
    enviar(fila, malha, "produto", "--tipo", "handoff", "--assunto", "passa o trabalho", "--corpo", "x")
    saida = capsys.readouterr()

    assert len(cartas(malha, "produto")) == 1
    assert len(cartas(malha, "dono")) == 1
    assert "notificacao nao saiu" in saida.err
    assert "1 pendurada(s)" in status(fila, malha, "dono", capsys)
    assert "1 nova(s)" in status(fila, malha, "produto", capsys)
    penduradas = ler(fila, malha, capsys, "dono", "--penduradas")
    assert "tipo: handoff" in penduradas
    assert "estado: pendurada" in penduradas


def test_servidor_lento_nao_segura_o_envio_alem_do_prazo(fila, malha, servidor, capsys, monkeypatch):
    lento = servidor(espera_s=1.0)
    monkeypatch.setenv("FILA_NOTIFICACAO_TIMEOUT_S", "0.2")

    inicio = time.monotonic()
    pedido_ao_dono(fila, malha)
    gasto = time.monotonic() - inicio

    assert len(lento.chamadas) == 1
    assert gasto < 0.9
    assert "notificacao nao saiu" in capsys.readouterr().err
    assert "1 pendurada(s)" in status(fila, malha, "dono", capsys)


def test_prazo_padrao_fica_entre_dois_e_tres_segundos_e_nao_passa_de_tres(fila, monkeypatch):
    monkeypatch.delenv("FILA_NOTIFICACAO_TIMEOUT_S", raising=False)
    monkeypatch.delenv("FILA_NOTIFICACAO_URL", raising=False)

    url, prazo = fila._config_notificacao()

    assert url == "http://127.0.0.1:8112"
    assert 2 <= prazo <= 3
    monkeypatch.setenv("FILA_NOTIFICACAO_TIMEOUT_S", "60")
    assert fila._config_notificacao()[1] == 3.0


def test_servidor_que_recusa_deixa_a_carta_pendurada_sem_vazar_o_token(fila, malha, servidor, capsys):
    servidor(status=401)

    pedido_ao_dono(fila, malha)
    saida = capsys.readouterr()

    assert "401" in saida.err
    assert TOKEN not in saida.out + saida.err
    assert "1 pendurada(s)" in status(fila, malha, "dono", capsys)


def test_token_ausente_nao_publica_e_deixa_a_carta_pendurada(fila, malha, aviso, capsys, monkeypatch, tmp_path):
    monkeypatch.delenv("FILA_NOTIFICACAO_TOKEN")
    monkeypatch.setenv("PLATAFIRMA_RELEASE", str(tmp_path / "sem-release"))

    pedido_ao_dono(fila, malha)

    assert aviso.chamadas == []
    assert "token da fila indisponivel" in capsys.readouterr().err
    assert "1 pendurada(s)" in status(fila, malha, "dono", capsys)


def test_token_vem_do_armario_de_chaves_pelo_nome_e_nao_aparece_na_saida(fila, malha, aviso, capsys, monkeypatch, tmp_path):
    release = tmp_path / "release"
    (release / "core" / "deploy").mkdir(parents=True)
    (release / "core" / "deploy" / "armario-de-chaves.yaml").write_text(
        "segredos:\n"
        "  - nome: ntfy/NTFY_FILA_TOKEN\n"
        "    caminho: segredos/ntfy/NTFY_FILA_TOKEN\n"
        "  - nome: ntfy/NTFY_BOTAO_TOKEN\n"
        "    caminho: segredos/ntfy/NTFY_BOTAO_TOKEN\n"
        "  - nome: ntfy/NTFY_SELO_CHAVE\n"
        "    caminho: segredos/ntfy/NTFY_SELO_CHAVE\n",
        encoding="utf-8",
    )
    instancia = tmp_path / "instancia"
    (instancia / "segredos" / "ntfy").mkdir(parents=True)
    (instancia / "segredos" / "ntfy" / "NTFY_FILA_TOKEN").write_text("token-do-armario\n", encoding="utf-8")
    (instancia / "segredos" / "ntfy" / "NTFY_BOTAO_TOKEN").write_text("botao-do-armario\n", encoding="utf-8")
    (instancia / "segredos" / "ntfy" / "NTFY_SELO_CHAVE").write_text("selo-do-armario\n", encoding="utf-8")
    monkeypatch.delenv("FILA_NOTIFICACAO_TOKEN")
    monkeypatch.delenv("FILA_BOTAO_TOKEN")
    monkeypatch.delenv("FILA_SELO_CHAVE")
    monkeypatch.setenv("PLATAFIRMA_RELEASE", str(release))
    monkeypatch.setenv("PLATAFIRMA_INSTANCIA", str(instancia))

    pedido_ao_dono(fila, malha)
    saida = capsys.readouterr()

    assert [c["auth"] for c in aviso.chamadas] == ["Bearer token-do-armario"]
    for segredo in ("token-do-armario", "botao-do-armario", "selo-do-armario"):
        assert segredo not in saida.out + saida.err


def test_segredo_padrao_bate_com_armario_de_chaves_da_casa(fila):
    assert fila.NOTIFICACAO_SEGREDO_PADRAO == "ntfy/NTFY_FILA_TOKEN"
    candidatos = [
        Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current")) / "core" / "deploy" / "armario-de-chaves.yaml",
        Path("/opt/platafirma/current/core/deploy/armario-de-chaves.yaml"),
    ]
    armario = next((p for p in candidatos if p.is_file()), None)
    if armario is None:
        return
    dados = yaml.safe_load(armario.read_text(encoding="utf-8")) or {}
    entradas = {e.get("nome"): e for e in dados.get("segredos") or [] if isinstance(e, dict)}
    assert fila.NOTIFICACAO_SEGREDO_PADRAO in entradas, (
        f"segredo padrão {fila.NOTIFICACAO_SEGREDO_PADRAO!r} ausente em {armario}"
    )
    leitores = entradas[fila.NOTIFICACAO_SEGREDO_PADRAO].get("leitores") or []
    assert "fila" in leitores, f"fila ausente em leitores de {fila.NOTIFICACAO_SEGREDO_PADRAO!r}: {leitores}"


@pytest.mark.parametrize(
    ("assunto", "esperado"),
    [
        ("#4563: pergunta?", "pergunta?"),
        ("[#4563] pergunta?", "pergunta?"),
        ("Card 4563 - pergunta?", "pergunta?"),
        ("4563 · pergunta?", "pergunta?"),
        ("4563 — pergunta?", "pergunta?"),
        ("2026-11-30 reunião do dono", "2026-11-30 reunião do dono"),
        ("pergunta sobre o #4563 hoje", "pergunta sobre o #4563 hoje"),
        ("12 pedidos pendentes", "12 pedidos pendentes"),
        ("#4563", "#4563"),
    ],
)
def test_enunciado_perde_so_o_numero_de_card_da_frente(fila, assunto, esperado):
    assert fila._enunciado_sem_numero_de_card(assunto) == esperado


def test_dono_e_destinatario_valido_so_com_a_arvore_de_personas_lida(fila, casa, tmp_path, monkeypatch):
    assert "dono" in fila.personas_validas()
    fila.valida_persona("dono")
    vazia = tmp_path / "vazia"
    vazia.mkdir()
    monkeypatch.setattr(fila, "ABERTURA", str(vazia))
    assert fila.personas_validas() is None


def test_cabecalho_do_verbo_declara_dono_dados():
    for caminho in (BIN_FILA, STREAMS):
        linhas = caminho.read_text(encoding="utf-8").splitlines()[:12]
        assert "# dono: dados" in linhas
        assert "# dono: ia" not in linhas
