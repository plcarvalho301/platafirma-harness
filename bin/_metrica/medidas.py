"""medidas — leva as medidas da máquina e a saúde dos serviços ao banco da telemetria.

Módulo importável, como `eventos` e `cadencia`: `bin/_infra/sinal` conduz a passada e aqui moram três coisas:

  - o sinal: a leitura de cada eixo e o resultado da saúde viram sinais `medida` de
    `padrao-de-interface:esquema-de-coleta`. A chave do fato é o alvo, a grandeza e o minuto, e por isso o reenvio
    não duplica. Leitura que falhou vai sem valor e com a causa, nunca com zero;
  - a fila: um arquivo local com o lote de um minuto em cada linha, gravado antes do envio e reenviado igual
    enquanto a telemetria não confirmar;
  - a conta: por instrumento e minuto, quanto saiu, chegou e se perdeu. Ela segue no lote do minuto seguinte, inclusive
    quando é zero, porque a falta dela é o que mostra a sonda parada.

O token nunca se imprime nem entra em erro.
"""
from __future__ import annotations

import json
import os
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from itertools import groupby, islice
from operator import itemgetter
from pathlib import Path

import eventos  # põe lib/ no caminho de importação
import oplog_extracao
import telemetria_porta
from telemetria_porta import Falha

SCHEMA_V = 1
HOST = "host:casa"
REDE = "instrumento:coleta-rede"
TUNEIS = "instrumento:coleta-tuneis"
SAUDE = "instrumento:coleta-saude-dos-servicos"
CONTA = "instrumento:conta-da-coleta-sonda"
FILA_TETO = 50_000            # linhas, uma por minuto: mais de um mês
LINHAS_POR_PASSADA = 120      # depois de uma parada, a fila esvazia duas horas por minuto
TIMEOUT_S = 10.0
NAO_LIDA = "nao_consegui_olhar"


@dataclass(frozen=True, slots=True)
class MedidaDoHost:
    """O que o eixo do host mede: quem coleta, a grandeza e a unidade dela."""

    instrumento: str
    grandeza: str
    unidade: str


DO_HOST = {
    "cpu": MedidaDoHost("instrumento:coleta-cpu", "processador_em_uso", "threads"),
    "ram": MedidaDoHost("instrumento:coleta-ram", "memoria_em_uso", "bytes"),
    "vram": MedidaDoHost("instrumento:coleta-vram", "memoria_de_video_em_uso", "bytes"),
}
INSTRUMENTOS = (*(m.instrumento for m in DO_HOST.values()), REDE, TUNEIS, SAUDE)

FICHA_DO_TUNEL = {
    "ops": "integracao:tunel-da-porta",
    "wiki": "integracao:tunel-da-borda",
    "recuperacao": "integracao:tunel-de-recuperacao",
}
TUNEL_DA_PORTA = "ops"        # o único que a sonda mede de fora para dentro

# O nome no arquivo do sinal -> a ficha. Quem não tem ficha de serviço leva a da stack; o que é da máquina, a do host.
FICHA_DO_SERVICO = {
    "keycloak": "servico:iam:keycloak",
    "keycloak-db": "stack:iam",
    "landing": "servico:taipa:landing",
    "motor-busca": "stack:busca",
    "acervo-guarda": "servico:acervo-guarda:acervo-guarda",
    "acervo-api": "servico:acervo-api:acervo-api",
    "casa-db": "servico:casa-db:casa-db",
    "analise-db": "servico:analise-db:analise-db",
    "olaria": "servico:olaria:olaria",
    "searxng": "servico:searxng:searxng",
    "cloudflared": "servico:tuneis:cloudflared",
    "borda-ingress": "stack:tuneis",
    "escritor": "servico:leitor-escritor:escritor",
    "porta": "servico:porta:porta",
}
PREFIXO_DA_BORDA = "borda:"


# --- o sinal --------------------------------------------------------------------------------------

def _sinal(tipo: str, instrumento: str, sobre: str, origem: str, minuto: datetime, conteudo: dict) -> dict:
    payload = {campo: valor for campo, valor in conteudo.items() if valor is not None}
    return {"esfera": "plataforma", "instrumento": instrumento, "tipo_de_sinal": tipo, "schema_v": SCHEMA_V,
            "ts": eventos.minuto_iso(minuto), "origem": f"{origem}|{eventos.minuto_iso(minuto)}", "sobre": sobre,
            "payload": {"release": oplog_extracao.versao_do_extrator(), **payload}}


def _medida(  # noqa: PLR0913 — por nome, nunca por posição: são os campos da chave do fato
    instrumento: str, sobre: str, grandeza: str, minuto: datetime, *, alvo: str | None = None, **conteudo: object,
) -> dict:
    return _sinal("medida", instrumento, sobre, f"{alvo or sobre}|{grandeza}", minuto,
                  {"grandeza": grandeza, **conteudo})


def _leitura(valor: float | None, causa: str | None, fonte: str | None = None) -> dict:
    if valor is not None:
        return {"valor": valor, "estado_leitura": "lida"}
    return {"estado_leitura": NAO_LIDA, "causa": causa or "leitura_sem_causa", "fonte": fonte}


def _consumidores(escolhidos: list[dict], fora: list[dict], j: dict) -> list[dict] | None:
    """Os dez maiores pelo nome do programa e, por último, `demais`: a soma de quem ficou fora deles."""
    maiores, omitidos = eventos.consumidores_do_evento(escolhidos, fora, j)
    lista = []
    for c in maiores:
        nome = c.get("executavel") or c.get("conteiner") or c.get("desvio")
        lista.append({"nome": nome, **{k: v for k, v in c.items() if k not in ("posicao", "executavel")}})
    if omitidos.get("consumidores_omitidos"):
        lista.append({"nome": "demais", "valor": omitidos["valor_omitido"], "quantos": omitidos["consumidores_omitidos"]})
    return lista or None


def do_host(j: dict, minuto: datetime, janela_s: int, escolhidos: list[dict], fora: list[dict]) -> list[dict]:
    """A medida de processador, memória ou memória de vídeo, com o teto e os maiores consumidores."""
    m = DO_HOST[j["eixo"]]
    contexto = {campo: j.get(campo) for campo in ("teto", "teto_fonte", "pressao_avg10", "pressao_avg60",
                                                  "pressao_avg300", "cache_bytes")}
    return [_medida(m.instrumento, HOST, m.grandeza, minuto, unidade=m.unidade, janela=janela_s,
                    consumidores=_consumidores(escolhidos, fora, j), **contexto,
                    **_leitura(j.get("valor"), j.get("causa"), j.get("fonte")))]


def da_rede(j: dict, minuto: datetime, janela_s: int, reconexoes: dict[str, int | None]) -> list[dict]:
    """As medidas de cada túnel. O túnel que a leitura não trouxe sai como não lido, com a causa do eixo.

    Transporte e latência só existem no túnel da porta, porque é o único que a sonda chama de fora."""
    lidos = {t["tunel"]: t for t in j.get("tuneis") or []}
    sinais = []
    for nome, sobre in FICHA_DO_TUNEL.items():
        t = lidos.get(nome) or {"causa": j.get("causa") or "tunel_ausente", "fonte": j.get("fonte")}
        causa, fonte = t.get("causa"), t.get("fonte")
        # contador lido e sem diferença: falta a leitura anterior contra a qual comparar
        sem_diferenca = causa or ("contador_ausente" if t.get("reconexoes_acumuladas") is None else "sem_leitura_anterior")
        contagem = {"unidade": "contagem", "janela": janela_s}
        sinais += [
            _medida(REDE, sobre, "conexoes_na_borda", minuto, **contagem, **_leitura(t.get("conexoes_borda"), causa, fonte)),
            _medida(REDE, sobre, "reconexoes", minuto, **contagem, **_leitura(reconexoes.get(nome), sem_diferenca, fonte)),
        ]
        if nome == TUNEL_DA_PORTA:
            erros = t.get("erros_transporte")
            sem_porta = t.get("porta_nao_lida") or causa
            sinais += [
                _medida(REDE, sobre, "erros_de_transporte", minuto, **contagem, **_leitura(erros, sem_porta, fonte)),
                _medida(TUNEIS, sobre, "latencia_externa", minuto, unidade="ms", janela=janela_s,
                        **_leitura(t.get("latencia_externa_ms"), sem_porta or ("erro_de_transporte" if erros else None), fonte)),
            ]
    return sinais


def da_saude(dados: dict, minuto: datetime) -> list[dict]:
    """O estado de cada peça do arquivo do sinal. `sem-sinal` não é estado: é leitura que não houve."""
    sinais = []
    for nome, e in {**dados["servicos"], "runtime": dados["runtime"]}.items():
        sobre = "stack:tuneis" if nome.startswith(PREFIXO_DA_BORDA) else FICHA_DO_SERVICO.get(nome, HOST)
        alvo = sobre if sobre.startswith("servico:") else f"{sobre}/{nome}"
        lida = e["estado"] != "sem-sinal"
        sinais.append(_medida(
            SAUDE, sobre, "saude", minuto, alvo=alvo, fonte=e.get("exercitado"),
            fora_por_decisao=bool(e.get("fora_por_decisao")), estado=e["estado"] if lida else None,
            estado_leitura="lida" if lida else NAO_LIDA, causa=None if lida else e.get("motivo") or "sem_sinal"))
    return sinais


# --- a fila e a conta -----------------------------------------------------------------------------

class Fila:
    """Um arquivo com o lote de um minuto por linha, na ordem em que nasceram."""

    def __init__(self, pasta: Path) -> None:
        self.caminho = pasta / "fila-medida.jsonl"

    def anexar(self, minuto: datetime, sinais: list[dict]) -> None:
        """Põe o lote no fim e só volta com ele no disco. A linha que uma queda deixou pela metade fica isolada."""
        linha = json.dumps({"minuto": eventos.minuto_iso(minuto), "sinais": sinais}, ensure_ascii=False, separators=(",", ":"))
        self.caminho.parent.mkdir(parents=True, exist_ok=True)
        with open(self.caminho, "a+b") as f:
            if f.tell():
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":
                    f.write(b"\n")
            f.write(linha.encode("utf-8") + b"\n")
            f.flush()
            os.fsync(f.fileno())

    def linhas(self) -> Iterator[bytes]:
        try:
            with open(self.caminho, "rb") as f:
                yield from f
        except FileNotFoundError:
            return

    def tirar(self, quantas: int) -> None:
        """Tira as primeiras linhas por troca atômica do arquivo."""
        provisorio = self.caminho.with_name(f".{self.caminho.name}.{os.getpid()}")
        with open(provisorio, "wb") as f:
            f.writelines(islice(self.linhas(), quantas, None))
            f.flush()
            os.fsync(f.fileno())
        os.replace(provisorio, self.caminho)


def _lote(linha: bytes) -> dict:
    """O lote da linha; vazio quando a linha não se lê, para ela sair da fila sem prender as outras."""
    try:
        lote = json.loads(linha)
    except ValueError:
        return {"sinais": []}
    return lote if isinstance(lote, dict) and isinstance(lote.get("sinais"), list) else {"sinais": []}


def _por_instrumento(sinais: list[dict]) -> Counter[str]:
    return Counter(s["instrumento"] for s in sinais if s["tipo_de_sinal"] == "medida")


def _enviar_linhas(fila: Fila, contas: dict[str, Counter[str]], prazo: float) -> tuple[int, str | None]:
    """(linhas confirmadas, erro). Um pedido por instrumento, para a resposta dizer quanto de cada um chegou."""
    confirmadas = 0
    try:
        cfg = replace(telemetria_porta.carregar_config(), timeout_s=TIMEOUT_S)
        if not cfg.token:
            return 0, "sem token da telemetria"
        api = telemetria_porta.ClienteTelemetria(cfg)
        for linha in islice(fila.linhas(), LINHAS_POR_PASSADA):
            if time.monotonic() > prazo:
                return confirmadas, "prazo da passada esgotado"
            sinais = sorted(_lote(linha)["sinais"], key=itemgetter("instrumento"))
            for instrumento, grupo in groupby(sinais, key=itemgetter("instrumento")):
                resposta = api.chamar("POST", "/sinais", {"sinais": list(grupo)})
                contas.setdefault(instrumento, Counter()).update(
                    gravados=resposta["entraram"], repetidos=resposta["repetidos"],
                    recusados=resposta["perdidos"], incompletos=resposta["incompletos"])
            confirmadas += 1
    except Falha as e:
        return confirmadas, str(e)
    return confirmadas, None


def enviar(fila: Fila, emitidos: list[dict], minuto: datetime, prazo: float, *, com_saude: bool) -> tuple[dict, list[dict]]:
    """Envia a fila e devolve (resumo, os sinais `coleta` deste minuto, para o lote seguinte).

    O resumo tem a forma do de `eventos.enviar_fila`, com `pendentes` em minutos e mais `descartados`, as medidas que
    saíram pelo teto. Sem `com_saude`, a passada não olhou os serviços e não presta conta por eles."""
    contas: dict[str, Counter[str]] = {i: Counter() for i in INSTRUMENTOS if com_saude or i != SAUDE}
    for instrumento, n in _por_instrumento(emitidos).items():
        contas[instrumento]["emitidos"] = n
    confirmadas, erro = _enviar_linhas(fila, contas, prazo)

    total = sum(1 for _ in fila.linhas())
    saem = max(confirmadas, total - FILA_TETO)
    mais_antigo: dict[str, datetime] = {}
    for n, linha in enumerate(islice(fila.linhas(), confirmadas, None), start=confirmadas):
        lote = _lote(linha)
        for instrumento, quantos in _por_instrumento(lote["sinais"]).items():
            conta = contas.setdefault(instrumento, Counter())
            conta["descartados" if n < saem else "na_fila"] += quantos
            if n >= saem:
                mais_antigo.setdefault(instrumento, datetime.fromisoformat(lote["minuto"]))
    if saem:
        fila.tirar(saem)

    resumo = {"inseridos": sum(c["gravados"] for c in contas.values()),
              "existentes": sum(c["repetidos"] for c in contas.values()),
              "recusados": [i for i, c in contas.items() for _ in range(c["recusados"])],
              "descartados": sum(c["descartados"] for c in contas.values()),
              "pendentes": total - saem, "erro": erro}
    contas.pop(CONTA, None)              # a conta presta conta das medidas, e não de si
    return resumo, [_conta(i, c, minuto, mais_antigo.get(i)) for i, c in contas.items()]


def _conta(instrumento: str, conta: Counter[str], minuto: datetime, mais_antigo: datetime | None) -> dict:
    campos = ("emitidos", "gravados", "repetidos", "recusados", "descartados", "incompletos", "na_fila")
    atraso = int((minuto - mais_antigo).total_seconds()) if mais_antigo else 0
    return _sinal("coleta", CONTA, instrumento, instrumento, minuto,
                  {"de": eventos.minuto_iso(minuto), "ate": eventos.minuto_iso(minuto + timedelta(minutes=1)),
                   **{campo: conta[campo] for campo in campos}, "atraso_s": atraso})


# --- a leitura ------------------------------------------------------------------------------------

def minutos_lidos(eixo: str, de: datetime, ate: datetime) -> tuple[int, int]:
    """(minutos com medida, minutos com leitura boa) do eixo em [de, ate), por `vista.medida` e pela conta `leitura`.

    A rede responde pelas conexões do túnel da porta. Banco, credencial ou driver ausente sai como `Falha`."""
    if eixo in DO_HOST:
        alvo = (DO_HOST[eixo].instrumento, HOST, DO_HOST[eixo].grandeza)
    else:
        alvo = (REDE, FICHA_DO_TUNEL[TUNEL_DA_PORTA], "conexoes_na_borda")
    cfg = telemetria_porta.carregar_config()
    try:
        import psycopg  # só a leitura à mão precisa do driver; a passada do timer não
    except ImportError as e:
        raise Falha(3, f"driver psycopg ausente: {e}") from None
    try:
        with psycopg.connect(host=cfg.db_host, port=cfg.db_port, dbname=cfg.db_name, user=cfg.db_user,
                             password=cfg.db_password, connect_timeout=10,
                             options="-c statement_timeout=30000 -c default_transaction_read_only=on") as conn:
            linha = conn.execute(
                """
                SELECT count(DISTINCT ts), count(DISTINCT ts) FILTER (WHERE estado_leitura = 'lida')
                  FROM vista.medida
                 WHERE instrumento = %s AND sobre = %s AND grandeza = %s AND ts >= %s AND ts < %s
                """, (*alvo, de, ate)).fetchone()
    except (OSError, psycopg.Error) as e:
        raise Falha(3, f"banco da telemetria indisponível ({type(e).__name__})") from None
    return linha[0], linha[1]
