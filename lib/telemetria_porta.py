"""telemetria_porta — tradutor do registro bruto da porta para a API da telemetria.

Lê o bruto diário (`var/log/ops/ops-AAAA-MM-DD.jsonl`) exclusivamente por `lib/oplog.py`,
traduz cada linha legível para `padrao-de-interface:esquema-de-coleta`, envia lotes de até
1.000 sinais à `api:telemetria-api` com a linha original inteira e fecha a conta da fonte.
Consulta `vista.fonte` pela conta `leitura` para achar dias fechados pendentes desde `--desde`
(padrão `2026-12-28`). Nunca imprime conteúdo de linha, argumento nem segredo.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

import oplog
import oplog_extracao
import raizes

INICIO = date(2026, 12, 28)
LOTE = 1000
SCHEMA_V = 1
# A versão 3 da chamada traz turno_fonte, classe_fonte e origem_sessao; a maior troca o sinal já gravado.
SCHEMA_V_CHAMADA = 3
# A versão 2 da execução pareia inicio e fim pela chave <execucao>:<fase> e traz o gasto.
SCHEMA_V_EXECUCAO = 2
TIMEOUT_PADRAO_S = 180.0
API_URL_PADRAO = "http://127.0.0.1:8114"
DB_HOST_PADRAO = "127.0.0.1"
DB_PORT_PADRAO = 5441
DB_NAME_PADRAO = "telemetria"
DB_USER_PADRAO = "leitura"
_HTTP_OK = 200
_HTTP_ERRO_CLIENTE = 400
_HTTP_ERRO_SERVIDOR = 500
_HTTP_INDISPONIVEL = 503
_ARGC_CONFERIR_PORTA = 2
_VAZIO = (None, "", "-")
_RE_CARD = re.compile(r"^(?:#|card:)(\d+)$")
_PASTA_SEGREDOS = ("segredos", "telemetria")

USO = """uso: linhagem-ops [--dia AAAA-MM-DD ...] [--recarregar AAAA-MM-DD[..AAAA-MM-DD] ...] [--desde AAAA-MM-DD]
     linhagem-ops --seco AAAA-MM-DD ... | --sessoes AAAA-MM-DD ...
     linhagem-ops --conferir-porta <dir>
sem argumento: todo dia fechado desde 2026-12-28 sem conta fechada em vista.fonte, em ordem.
  --dia             carrega esse dia na telemetria (idempotente); pode repetir
  --recarregar      recarrega esse dia ou janela AAAA-MM-DD..AAAA-MM-DD; pode repetir
  --desde           muda o primeiro dia da busca de dias pendentes (padrão 2026-12-28)
  --incluir-aberto  permite carregar o dia aberto em execução explícita com --dia
  --sessoes         leva ao registro durável as sessões do dia (não chama a telemetria)
  --seco            lê o dia e imprime só contagens, sem chamar a API nem o banco
  --conferir-porta  delega ao portão AST de oplog_extracao
exit: 0 ok · 1 conta não fechou · 2 uso · 3 API ou banco fora · 4 token recusado · 5 indeterminável"""


class Falha(Exception):
    """Erro operacional com código de saída da família 1..5."""

    def __init__(self, codigo: int, mensagem: str, titulo: str | None = None) -> None:
        super().__init__(mensagem)
        self.codigo = codigo
        self.titulo = titulo


@dataclass(frozen=True, slots=True)
class ConfigTelemetria:
    """Configuração de conexão à API de escrita e ao banco de leitura da telemetria."""

    api_url: str
    token: str
    timeout_s: float
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str


@dataclass(slots=True)
class LeituraDia:
    """Resultado da tradução de um arquivo bruto em sinais prontos para envio."""

    dia: str
    endereco: str
    ausente: bool
    bytes_total: int = 0
    sha256: str = ""
    lidas: int = 0
    ilegiveis: int = 0
    sem_interesse: int = 0
    de: datetime | None = None
    ate: datetime | None = None
    sinais: list[dict[str, Any]] = field(default_factory=list)
    por_tipo: Counter[str] = field(default_factory=Counter)
    por_instrumento: Counter[str] = field(default_factory=Counter)
    por_esfera: Counter[str] = field(default_factory=Counter)


def _erro_stderr(mensagem: str) -> None:
    sys.stderr.write(f"{mensagem}\n")


def _ler_segredo(nome_env: str, arquivo: str, *, alias_env: str = "") -> str:
    valor = os.environ.get(nome_env, "").strip()
    if not valor and alias_env:
        valor = os.environ.get(alias_env, "").strip()
    if valor:
        return valor
    caminho = raizes.instancia().joinpath(*_PASTA_SEGREDOS, arquivo)
    try:
        return caminho.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""
    except OSError as exc:
        raise Falha(3, f"falha ao ler credencial {arquivo}: {exc.strerror}") from None


def carregar_config() -> ConfigTelemetria:
    """Carrega endereços e credenciais da telemetria do ambiente ou do cofre da instância."""
    timeout_raw = os.environ.get("LINHAGEM_TIMEOUT_S", str(TIMEOUT_PADRAO_S)).strip()
    try:
        timeout_s = float(timeout_raw)
    except ValueError as exc:
        raise Falha(2, f"LINHAGEM_TIMEOUT_S inválido: {timeout_raw}") from exc
    if timeout_s <= 0:
        raise Falha(2, f"LINHAGEM_TIMEOUT_S deve ser positivo: {timeout_raw}")
    port_raw = os.environ.get("TELEMETRIA_DB_PORT", str(DB_PORT_PADRAO)).strip()
    try:
        db_port = int(port_raw)
    except ValueError as exc:
        raise Falha(2, f"TELEMETRIA_DB_PORT inválido: {port_raw}") from exc
    api_url = (os.environ.get("TELEMETRIA_API_URL") or API_URL_PADRAO).strip().rstrip("/")
    parsed = urllib.parse.urlparse(api_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise Falha(2, f"TELEMETRIA_API_URL inválida: {api_url}")
    return ConfigTelemetria(
        api_url=api_url,
        token=_ler_segredo("TELEMETRIA_TOKEN", "TELEMETRIA_TOKEN"),
        timeout_s=timeout_s,
        db_host=(os.environ.get("TELEMETRIA_DB_HOST") or DB_HOST_PADRAO).strip(),
        db_port=db_port,
        db_name=(os.environ.get("TELEMETRIA_DB_NAME") or DB_NAME_PADRAO).strip(),
        db_user=(os.environ.get("TELEMETRIA_DB_USER") or DB_USER_PADRAO).strip(),
        db_password=_ler_segredo(
            "TELEMETRIA_DB_PASSWORD",
            "LEITURA_PASSWORD",
            alias_env="LEITURA_PASSWORD",
        ),
    )


def endereco_da_fonte(dia: str) -> str:
    """Endereço canônico da fonte do bruto diário em `registro.fonte`."""
    return f"porta/{oplog.nome_do_dia(dia)}"


def _texto(valor: Any) -> str | None:
    if valor in _VAZIO:
        return None
    if isinstance(valor, str):
        limpo = valor.strip()
        return limpo if limpo and limpo != "-" else None
    return None


def _inteiro(valor: Any, *, minimo: int | None = None) -> int | None:
    if valor in _VAZIO or isinstance(valor, bool):
        return None
    if isinstance(valor, float) and valor == int(valor):
        valor = int(valor)
    if isinstance(valor, int):
        if minimo is not None and valor < minimo:
            return None
        return valor
    return None


def _numero(valor: Any) -> float | None:
    if valor in _VAZIO or isinstance(valor, bool):
        return None
    if isinstance(valor, (int, float)):
        return float(valor)
    return None


def _uuid_str(valor: Any) -> str | None:
    txt = _texto(valor)
    if not txt or txt.lower().startswith("urn:"):
        return None
    try:
        return str(uuid.UUID(txt))
    except ValueError:
        return None


def _card_str(valor: Any) -> str | None:
    txt = _texto(valor)
    if not txt:
        return None
    casou = _RE_CARD.fullmatch(txt)
    if casou:
        return f"#{int(casou.group(1))}"
    return txt


def _ts_da_linha(reg: dict[str, Any], dia: str) -> datetime:
    bruto = reg.get("ts")
    if isinstance(bruto, str) and bruto.strip():
        txt = bruto.strip()
        if txt.endswith("Z"):
            txt = txt[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(txt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=oplog_extracao.FUSO)
            return dt.astimezone(UTC)
        except ValueError:
            pass
    return datetime.fromisoformat(f"{dia}T00:00:00").replace(tzinfo=oplog_extracao.FUSO).astimezone(UTC)


def _limpar_payload(bruto: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in bruto.items() if v is not None}


def _tokens_por_peca(reg: dict[str, Any]) -> dict[str, Any] | None:
    pecas = reg.get("tokens_pecas")
    saida: dict[str, Any] = {}
    if isinstance(pecas, dict):
        itens = list(pecas.items())
    elif isinstance(pecas, list):
        itens = [
            (p["peca"], p.get("tokens"))
            for p in pecas
            if isinstance(p, dict) and isinstance(p.get("peca"), str)
        ]
    else:
        itens = []
    for k, v in itens[:60]:
        if isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool):
            saida[k] = v
    return saida or None


def _payload_chamada(reg: dict[str, Any], release: str) -> dict[str, Any]:
    classe = oplog_extracao.classe_do_giro(reg)
    causa = _texto(reg.get("causa"))
    if not causa and classe == "execucao":
        causa = _texto(oplog.classificar(reg).get("causa"))
    fases = reg.get("fases") if isinstance(reg.get("fases"), dict) else None
    ato = _texto(reg.get("ato")) or (_texto(reg.get("evento")) if reg.get("evento") == "malote" else None)
    return _limpar_payload({
        "release": release,
        "ato": ato,
        "ferramenta": _texto(reg.get("ferramenta")) or _texto(reg.get("tool")),
        "exit_code": _inteiro(reg.get("exit_code")),
        "classe": classe,
        "causa": causa,
        "dur_ms": _inteiro(reg.get("dur_ms"), minimo=0),
        "fases": fases,
        "bytes_produzidos": _inteiro(reg.get("bytes_produzidos"), minimo=0),
        "bytes_servidos": _inteiro(reg.get("bytes_servidos"), minimo=0),
        "tokens": _inteiro(reg.get("tokens"), minimo=0),
        "metodo_tokens": _texto(reg.get("metodo_tokens")),
        "lote_id": _texto(reg.get("lote_id")),
        "lote_n": _inteiro(reg.get("lote_n"), minimo=0),
        "motor": _texto(reg.get("motor")),
        "voltas": _inteiro(reg.get("voltas"), minimo=0),
        "codigo_original": _texto(reg.get("codigo_original")),
        "desvio": _texto(reg.get("desvio")),
        "molde": _texto(reg.get("molde")),
        "proximo_verbo": _texto(reg.get("proximo_verbo")),
        "proximo_ato": _texto(reg.get("proximo_ato")),
        "turno_fonte": _texto(reg.get("turno_fonte")),
        "classe_fonte": _texto(reg.get("classe_fonte")) or oplog.classificar(reg)["classe_fonte"],
        "origem_sessao": _uuid_str(reg.get("origem_sessao")),
    })


def _payload_acesso(reg: dict[str, Any], tipo_part: str, release: str) -> dict[str, Any]:
    caminho_raw = reg.get("path") if isinstance(reg.get("path"), str) else None
    caminho = caminho_raw.split("?", 1)[0] if caminho_raw else None
    status = _inteiro(reg.get("status") if reg.get("status") is not None else reg.get("status_http"), minimo=100)
    if tipo_part == "http_req":
        resultado = "ok" if (status is None or status < _HTTP_ERRO_CLIENTE) else "recusado"
    else:
        resultado = "recusado"
    motivo = _texto(reg.get("regra")) or _texto(reg.get("motivo"))
    cliente = _texto(reg.get("cliente")) or _texto(reg.get("azp")) or _texto(reg.get("client_id"))
    return _limpar_payload({
        "release": release,
        "operacao": tipo_part,
        "resultado": resultado,
        "motivo": motivo,
        "cliente": cliente,
        "caminho": caminho,
        "status_http": status,
        "origem_requisicao": _texto(reg.get("origem_requisicao")),
    })


def _payload_abertura(reg: dict[str, Any], release: str) -> dict[str, Any]:
    return _limpar_payload({
        "release": release,
        "superficie": _texto(reg.get("superficie")),
        "chapeu": _texto(reg.get("chapeu")),
        "tamanho_do_pacote": _inteiro(reg.get("tokens_total") or reg.get("tamanho_do_pacote"), minimo=0),
        "tokens_por_peca": _tokens_por_peca(reg),
        "versao_do_montador": _texto(reg.get("versao_do_montador") or reg.get("mapa_v")),
        "dur_ms": _inteiro(reg.get("dur_ms"), minimo=0),
    })


def _payload_fecho(reg: dict[str, Any], release: str) -> dict[str, Any]:
    return _limpar_payload({
        "release": release,
        "motivo_parada": _texto(reg.get("motivo_parada") or reg.get("motivo")),
        "tokens": _inteiro(reg.get("tokens"), minimo=0),
        "origem_dos_tokens": _texto(reg.get("origem_dos_tokens") or reg.get("fonte_tokens")),
    })


def _primeiro_inteiro(valores: tuple[Any, ...], *, minimo: int | None = None) -> int | None:
    for bruto in valores:
        valor = _inteiro(bruto, minimo=minimo)
        if valor is not None:
            return valor
    return None


def _primeiro_numero(valores: tuple[Any, ...]) -> float | None:
    for bruto in valores:
        valor = _numero(bruto)
        if valor is not None:
            return valor
    return None


def _payload_execucao(reg: dict[str, Any], release: str) -> dict[str, Any]:
    estado = _texto(reg.get("estado"))
    fase = _texto(reg.get("fase")) or ("inicio" if estado == "em_andamento" else "fim")
    gasto = reg.get("gasto") if isinstance(reg.get("gasto"), dict) else {}
    limites = reg.get("limites") if isinstance(reg.get("limites"), dict) else {}
    teto = limites.get("teto") if isinstance(limites.get("teto"), dict) else {}
    parada = reg.get("parada") if isinstance(reg.get("parada"), dict) else {}
    base: dict[str, Any] = {
        "release": release,
        "fase": fase,
        "passo": _texto(reg.get("passo") or reg.get("papel") or reg.get("encargo") or reg.get("alvo_chave")),
        "modelo": _texto(reg.get("modelo")),
        "teto_chamadas": _primeiro_inteiro(
            (reg.get("teto_chamadas"), reg.get("teto_giros"), teto.get("chamadas")),
            minimo=0,
        ),
    }
    if fase != "inicio":
        base.update({
            "exit_code": _inteiro(reg.get("exit_code")),
            "motivo_parada": _texto(
                reg.get("motivo_parada") or reg.get("motivo") or parada.get("motivo") or reg.get("desfecho")
            ),
            "dur_ms": _inteiro(reg.get("dur_ms"), minimo=0),
            "chamadas_usadas": _primeiro_inteiro(
                (reg.get("chamadas_usadas"), reg.get("giros"), gasto.get("turnos")),
                minimo=0,
            ),
            "custo_k": _primeiro_numero((reg.get("custo_k"), gasto.get("custo_usd"))),
        })
    return _limpar_payload(base)


def _classificar_linha(
    reg: dict[str, Any],
    release: str,
) -> tuple[str, str, str, str, dict[str, Any]]:
    """Retorna `(esfera, tipo_de_sinal, instrumento, sobre, payload)` para uma linha legível."""
    origem_ev = oplog_extracao.origem_do_evento(reg)
    eh_sonda = origem_ev == "sonda"
    try:
        tipo_part = oplog_extracao.tipo_particao(reg)
    except oplog_extracao.SemTraducao:
        nome_ev = _texto(reg.get("evento")) or "desconhecido"
        esfera = "plataforma" if eh_sonda else "negocio"
        return (
            esfera,
            "aviso",
            "instrumento:porta-aviso",
            "servico:porta:porta",
            _limpar_payload({"release": release, "nome": nome_ev}),
        )

    if tipo_part in ("giro", "malote"):
        tool = _texto(reg.get("tool"))
        sobre = f"verbo:{tool}" if tool else "servico:porta:porta"
        esfera = "plataforma" if eh_sonda else "negocio"
        return (esfera, "chamada", "instrumento:porta-chamada", sobre, _payload_chamada(reg, release))

    if tipo_part == "turno":
        chave_fala = _texto(reg.get("chave_da_fala") or reg.get("fala_id"))
        return (
            "negocio",
            "envio",
            "instrumento:porta-envio",
            "servico:porta:porta",
            _limpar_payload({"release": release, "chave_da_fala": chave_fala}),
        )

    if tipo_part == "abertura":
        return ("negocio", "abertura", "instrumento:porta-abertura", "servico:porta:porta", _payload_abertura(reg, release))

    if tipo_part == "fecho":
        return ("negocio", "fecho", "instrumento:porta-fecho", "servico:porta:porta", _payload_fecho(reg, release))

    if tipo_part == "execucao":
        return ("negocio", "execucao", "instrumento:porta-delegacao", "servico:porta:porta", _payload_execucao(reg, release))

    if tipo_part in ("http_req", "auth_negada", "pep_negou"):
        tem_cadeira = bool(_texto(reg.get("cadeira")) or _uuid_str(reg.get("sessao_id")))
        esfera = "negocio" if (tipo_part == "pep_negou" and tem_cadeira and not eh_sonda) else "plataforma"
        return (esfera, "acesso", "instrumento:porta-acesso", "servico:porta:porta", _payload_acesso(reg, tipo_part, release))

    esfera = "plataforma" if eh_sonda else "negocio"
    conteudo = _texto(reg.get("motivo") or reg.get("regra") or reg.get("escopo"))
    return (
        esfera,
        "aviso",
        "instrumento:porta-aviso",
        "servico:porta:porta",
        _limpar_payload({"release": release, "nome": tipo_part, "conteudo": conteudo}),
    )


def traduzir_linha(
    dia: str,
    linha_n: int,
    bruta: bytes,
    reg: dict[str, Any],
    release_padrao: str,
) -> tuple[datetime, dict[str, Any]]:
    """Traduz uma linha JSONL legível da porta para um sinal pronto para `POST /sinais`."""
    ts = _ts_da_linha(reg, dia)
    ts_iso = ts.isoformat(timespec="milliseconds")
    release = _texto(reg.get("mapa_v")) or release_padrao
    esfera, tipo, instrumento, sobre, payload = _classificar_linha(reg, release)
    evento_uuid = _uuid_str(reg.get("evento_id"))
    execucao = oplog_extracao.execucao_da_linha(reg)
    chave_exec = execucao or _texto(reg.get("execucao_id"))
    if tipo == "execucao" and chave_exec:
        origem = f"{chave_exec}:{payload.get('fase') or 'fim'}"
    else:
        origem = evento_uuid or oplog.evento_id_da_linha(dia, linha_n)

    sessao_raw = reg.get("sessao_id")
    sessao = None if (execucao and sessao_raw == execucao) else _uuid_str(sessao_raw)
    quem = _texto(reg.get("cadeira"))
    if esfera == "plataforma":
        sessao = None
        quem = None

    texto_original = bruta.decode("utf-8", errors="replace").replace("\x00", "\ufffd")
    schema_v = (
        SCHEMA_V_CHAMADA
        if tipo == "chamada"
        else (SCHEMA_V_EXECUCAO if tipo == "execucao" else SCHEMA_V)
    )
    sinal: dict[str, Any] = {
        "esfera": esfera,
        "instrumento": instrumento,
        "tipo_de_sinal": tipo,
        "schema_v": schema_v,
        "ts": ts_iso,
        "origem": origem,
        "sobre": sobre,
        "payload": payload,
        "_posicao": linha_n,
        "_original_texto": texto_original,
    }
    if evento_uuid:
        sinal["sinal_id"] = evento_uuid
    opcionais = {
        "conversa": _texto(reg.get("conversa_id") or reg.get("conversa")),
        "sessao": sessao,
        "turno": _texto(reg.get("turno_id") or reg.get("turno")),
        "ordem": _texto(reg.get("ordem_id") or reg.get("ordem")),
        "execucao": execucao,
        "quem": quem,
        "card": _card_str(reg.get("escopo") or reg.get("card")),
        "rastro": _uuid_str(reg.get("rastro")),
        "etapa": _texto(reg.get("etapa")),
        "etapa_mae": _texto(reg.get("etapa_mae")),
    }
    for k, v in opcionais.items():
        if v is not None:
            sinal[k] = v
    return ts, sinal


def ler_dia(dia: str, diretorio_: str | os.PathLike[str] | None = None) -> LeituraDia:
    """Lê e traduz o arquivo bruto de um dia sem chamar rede nem banco."""
    endereco = endereco_da_fonte(dia)
    dados = oplog.conteudo_do_dia(dia, diretorio_)
    if dados is None:
        return LeituraDia(dia=dia, endereco=endereco, ausente=True)

    release_padrao = oplog_extracao.versao_do_extrator()
    leitura = LeituraDia(
        dia=dia,
        endereco=endereco,
        ausente=False,
        bytes_total=len(dados),
        sha256=hashlib.sha256(dados).hexdigest(),
    )
    for linha_n, bruta, reg in oplog.linhas_do_dia(dados):
        leitura.lidas += 1
        if reg is None:
            leitura.ilegiveis += 1
            continue
        if oplog_extracao.fora_da_particao(reg):
            leitura.sem_interesse += 1
            continue
        ts, sinal = traduzir_linha(dia, linha_n, bruta, reg, release_padrao)
        if leitura.de is None or ts < leitura.de:
            leitura.de = ts
        if leitura.ate is None or ts > leitura.ate:
            leitura.ate = ts
        leitura.sinais.append(sinal)
        leitura.por_tipo[sinal["tipo_de_sinal"]] += 1
        leitura.por_instrumento[sinal["instrumento"]] += 1
        leitura.por_esfera[sinal["esfera"]] += 1
    return leitura


def _traduzir_erro_http(metodo: str, caminho: str, status: int, obj: Any) -> Falha:
    titulo = obj.get("title") if isinstance(obj, dict) else None
    detalhe = obj.get("detail") if isinstance(obj, dict) else None
    msg = f"{metodo} {caminho}: HTTP {status}"
    if titulo:
        msg += f" ({titulo})"
    if detalhe:
        msg += f": {detalhe}"
    if status == _HTTP_INDISPONIVEL:
        codigo = 3
    elif status >= _HTTP_ERRO_SERVIDOR:
        codigo = 5
    elif status in (401, 403):
        codigo = 4
    elif status in (404, 409):
        codigo = 1
    else:
        codigo = 2
    return Falha(codigo, msg, str(titulo) if titulo else None)


class ClienteTelemetria:
    """Cliente HTTP mínimo da `api:telemetria-api` usando apenas biblioteca padrão."""

    def __init__(self, cfg: ConfigTelemetria) -> None:
        self._base = cfg.api_url
        self._token = cfg.token
        self._timeout = cfg.timeout_s

    def _enviar(self, req: urllib.request.Request, metodo: str, caminho: str) -> tuple[int, bytes]:
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, exc.read()
            except (OSError, ValueError, http.client.HTTPException):
                return exc.code, b""
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                raise Falha(5, f"{metodo} {caminho}: tempo esgotado após {self._timeout:g}s") from None
            raise Falha(3, f"{metodo} {caminho}: API indisponível ({exc.reason})") from None
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise Falha(5, f"{metodo} {caminho}: conexão interrompida ({type(exc).__name__})") from None

    def chamar(self, metodo: str, caminho: str, corpo: dict[str, Any] | None = None) -> dict[str, Any]:
        """Executa chamada JSON autenticada e traduz erros HTTP em `Falha`."""
        url = f"{self._base}{caminho}"
        headers = {"Accept": "application/json"}
        dados: bytes | None = None
        if corpo is not None:
            dados = json.dumps(corpo, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        req = urllib.request.Request(url, data=dados, method=metodo, headers=headers)
        status, bruto = self._enviar(req, metodo, caminho)
        obj = _decodificar_json(bruto)
        if status == _HTTP_OK and isinstance(obj, dict):
            return obj
        raise _traduzir_erro_http(metodo, caminho, status, obj)


def _decodificar_json(bruto: bytes) -> Any:
    if not bruto:
        return None
    try:
        return json.loads(bruto.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None


def _tentar_operacao(operacao: Callable[[], dict[str, Any]]) -> tuple[dict[str, Any] | None, Falha | None]:
    try:
        return operacao(), None
    except Falha as falha:
        return None, falha


def _com_retomada(
    operacao: Callable[[], dict[str, Any]],
    *,
    tentativas: int = 3,
    espera: Callable[[float], object] = time.sleep,
) -> dict[str, Any]:
    for tentativa in range(tentativas):
        resultado, falha = _tentar_operacao(operacao)
        if falha is None and resultado is not None:
            return resultado
        if falha is None or falha.codigo not in (3, 5) or tentativa == tentativas - 1:
            raise falha or Falha(5, "falha desconhecida na chamada")
        espera(2 ** (tentativa + 1))
    raise AssertionError("inalcançável")  # pragma: no cover


def consultar_fontes_fechadas(cfg: ConfigTelemetria) -> dict[str, set[str]]:
    """Consulta `vista.fonte` pela conta `leitura` devolvendo `endereco -> {sha256_hex}` fechados."""
    try:
        import psycopg
    except ImportError as exc:
        raise Falha(3, f"driver psycopg ausente ao consultar vista.fonte: {exc}") from None
    if not cfg.db_password:
        raise Falha(3, "credencial LEITURA_PASSWORD ausente para consultar vista.fonte")
    try:
        with psycopg.connect(
            host=cfg.db_host,
            port=cfg.db_port,
            dbname=cfg.db_name,
            user=cfg.db_user,
            password=cfg.db_password,
            connect_timeout=10,
            options=(
                "-c statement_timeout=30000 "
                "-c idle_in_transaction_session_timeout=30000 "
                "-c default_transaction_read_only=on"
            ),
        ) as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT endereco, sha256
                  FROM vista.fonte
                 WHERE endereco LIKE 'porta/ops-%.jsonl'
                   AND conta_fecha IS TRUE
                """
            )
            fechadas: dict[str, set[str]] = {}
            for endereco, sha_hex in cur.fetchall():
                fechadas.setdefault(str(endereco), set()).add(str(sha_hex).lower())
            return fechadas
    except Falha:
        raise
    except Exception as exc:  # noqa: BLE001 — erro de conexão/driver ao banco
        raise Falha(3, f"falha ao consultar vista.fonte: {type(exc).__name__}") from None


def dias_pendentes(
    cfg: ConfigTelemetria,
    hoje: date,
    inicio: date = INICIO,
    diretorio_: str | os.PathLike[str] | None = None,
) -> list[str]:
    """Dias fechados no disco desde `inicio` cuja fonte ainda não fechou conta em `vista.fonte`."""
    fechadas = consultar_fontes_fechadas(cfg)
    no_disco = oplog.dias_no_disco(diretorio_)
    pendentes: list[str] = []
    for dia in sorted(no_disco):
        d = date.fromisoformat(dia)
        if d < inicio or d >= hoje:
            continue
        dados = oplog.conteudo_do_dia(dia, diretorio_)
        if dados is None:
            continue
        sha_hex = hashlib.sha256(dados).hexdigest()
        if sha_hex not in fechadas.get(endereco_da_fonte(dia), set()):
            pendentes.append(dia)
    return pendentes


def _montar_lote(sinais: list[dict[str, Any]], fonte_id: str) -> list[dict[str, Any]]:
    lote: list[dict[str, Any]] = []
    for item in sinais:
        copia = {k: v for k, v in item.items() if not k.startswith("_")}
        copia["original"] = [{
            "fonte_id": fonte_id,
            "posicao": item["_posicao"],
            "ts": item["ts"],
            "conteudo": item["_original_texto"],
            "papel": "linha",
        }]
        lote.append(copia)
    return lote


def carregar_dia(
    api: ClienteTelemetria,
    leitura: LeituraDia,
    *,
    espera: Callable[[float], object] = time.sleep,
) -> dict[str, Any]:
    """Abre a fonte, envia todos os lotes para `POST /sinais` e fecha a conta da fonte."""
    if leitura.ausente:
        return {
            "dia": leitura.dia,
            "endereco": leitura.endereco,
            "ausente": True,
            "lidas": 0,
            "entraram": 0,
            "repetidas": 0,
            "sem_interesse": 0,
            "perdidas": 0,
            "conta_fecha": True,
        }

    corpo_abertura: dict[str, Any] = {"endereco": leitura.endereco, "sha256": leitura.sha256}
    if leitura.de is not None:
        corpo_abertura["de"] = leitura.de.isoformat()
    if leitura.ate is not None:
        corpo_abertura["ate"] = leitura.ate.isoformat()

    aberta = _com_retomada(lambda: api.chamar("POST", "/fontes", corpo_abertura), espera=espera)
    fonte_id = str(aberta["fonte_id"])

    entraram = repetidas = incompletos = perdidos_api = 0
    sem_destino: Counter[str] = Counter()
    for inicio in range(0, len(leitura.sinais), LOTE):
        fatia = leitura.sinais[inicio : inicio + LOTE]
        lote = _montar_lote(fatia, fonte_id)
        resp = _com_retomada(lambda lote=lote: api.chamar("POST", "/sinais", {"sinais": lote}), espera=espera)
        entraram += int(resp.get("entraram", 0))
        repetidas += int(resp.get("repetidos", 0))
        incompletos += int(resp.get("incompletos", 0))
        perdidos_api += int(resp.get("perdidos", 0))
        for k, v in (resp.get("sem_destino") or {}).items():
            sem_destino[str(k)] += int(v)

    perdidas_total = leitura.ilegiveis + perdidos_api
    corpo_conta: dict[str, Any] = {
        "lidas": leitura.lidas,
        "entraram": entraram,
        "repetidas": repetidas,
        "sem_interesse": leitura.sem_interesse,
        "perdidas": perdidas_total,
        "sem_destino": dict(sorted(sem_destino.items())),
    }
    if leitura.de is not None:
        corpo_conta["de"] = leitura.de.isoformat()
    if leitura.ate is not None:
        corpo_conta["ate"] = leitura.ate.isoformat()

    fechada = _com_retomada(
        lambda: api.chamar("POST", f"/fontes/{fonte_id}/conta", corpo_conta),
        espera=espera,
    )
    if not fechada.get("conta_fecha"):
        raise Falha(
            1,
            f"{leitura.dia}: conta da fonte não fechou (diferenca={fechada.get('diferenca')})",
            "ContaNaoFecha",
        )
    return {
        "dia": leitura.dia,
        "fonte_id": fonte_id,
        "endereco": leitura.endereco,
        "sha256": leitura.sha256[:12],
        "lidas": leitura.lidas,
        "entraram": entraram,
        "repetidas": repetidas,
        "sem_interesse": leitura.sem_interesse,
        "perdidas": perdidas_total,
        "incompletos": incompletos,
        "sem_destino": dict(sorted(sem_destino.items())),
        "conta_fecha": True,
    }


def _relatorio_seco(leitura: LeituraDia) -> dict[str, Any]:
    return {
        "dia": leitura.dia,
        "endereco": leitura.endereco,
        "ausente": leitura.ausente,
        "bytes": leitura.bytes_total,
        "sha256": leitura.sha256,
        "lidas": leitura.lidas,
        "traduzidos": len(leitura.sinais),
        "sem_interesse": leitura.sem_interesse,
        "ilegiveis": leitura.ilegiveis,
        "por_esfera": dict(sorted(leitura.por_esfera.items())),
        "por_tipo": dict(sorted(leitura.por_tipo.items())),
        "por_instrumento": dict(sorted(leitura.por_instrumento.items())),
    }


def _linha_resumo(res: dict[str, Any]) -> str:
    if res.get("ausente"):
        return f"linhagem-ops {res['dia']}: ausente endereco={res['endereco']}"
    return (
        f"linhagem-ops {res['dia']}: conta_fecha={res['conta_fecha']} "
        f"endereco={res['endereco']} lidas={res['lidas']} entraram={res['entraram']} "
        f"repetidas={res['repetidas']} sem_interesse={res['sem_interesse']} "
        f"perdidas={res['perdidas']} incompletos={res['incompletos']} "
        f"sha256={res['sha256']} fonte={res['fonte_id']}"
    )


def _dias_da_janela(texto: str) -> list[str]:
    de, _, ate = texto.partition("..")
    a, b = date.fromisoformat(de), date.fromisoformat(ate or de)
    if b < a:
        raise ValueError(texto)
    return [(a + timedelta(days=n)).isoformat() for n in range((b - a).days + 1)]


def _parse_args(argv: list[str]) -> dict[str, Any]:
    dias: list[str] = []
    secos: list[str] = []
    recargas: list[str] = []
    sessoes: list[str] = []
    desde = INICIO
    incluir_aberto = False
    args = list(argv)
    while args:
        arg = args.pop(0)
        if arg == "--dia":
            dias.append(date.fromisoformat(args.pop(0)).isoformat())
        elif arg == "--seco":
            secos.append(date.fromisoformat(args.pop(0)).isoformat())
        elif arg == "--recarregar":
            recargas.extend(_dias_da_janela(args.pop(0)))
        elif arg == "--sessoes":
            sessoes.extend(_dias_da_janela(args.pop(0)))
        elif arg == "--desde":
            desde = date.fromisoformat(args.pop(0))
        elif arg == "--incluir-aberto":
            incluir_aberto = True
        elif arg in ("-h", "--help", "--ajuda"):
            return {"ajuda": True}
        else:
            raise ValueError(arg)
    return {
        "ajuda": False,
        "dias": dias,
        "secos": secos,
        "recargas": recargas,
        "sessoes": sessoes,
        "desde": desde,
        "incluir_aberto": incluir_aberto,
    }


def _filtrar_dias_fechados(
    alvos: list[str],
    data_hoje: date,
    *,
    permitir_aberto: bool,
) -> tuple[list[str], int]:
    validos: list[str] = []
    pior = 0
    for dia in alvos:
        if date.fromisoformat(dia) >= data_hoje and not permitir_aberto:
            _erro_stderr(f"linhagem-ops {dia}: dia ainda aberto, não se extrai")
            pior = max(pior, 2)
        else:
            validos.append(dia)
    return validos, pior


def _carregar_lista(
    alvos: list[str],
    cliente: ClienteTelemetria,
    diretorio_: str | os.PathLike[str] | None,
    saida: Callable[[str], object],
) -> int:
    pior = 0
    for dia in alvos:
        leitura = ler_dia(dia, diretorio_)
        res, falha = _tentar_operacao(lambda leitura=leitura: carregar_dia(cliente, leitura))
        if falha is not None:
            _erro_stderr(f"linhagem-ops {dia}: {falha}")
            pior = max(pior, falha.codigo)
            continue
        if res is not None:
            saida(_linha_resumo(res))
    return pior


def _resolver_alvos(
    opts: dict[str, Any],
    cfg: ConfigTelemetria,
    data_hoje: date,
    diretorio_: str | os.PathLike[str] | None,
) -> tuple[list[str], bool]:
    explicitos = sorted({*opts["dias"], *opts["recargas"]})
    if explicitos:
        return explicitos, bool(opts["incluir_aberto"])
    return dias_pendentes(cfg, data_hoje, opts["desde"], diretorio_), False


def main(
    argv: list[str],
    api: ClienteTelemetria | None = None,
    hoje: date | None = None,
    saida: Callable[[str], object] = print,
    diretorio_: str | os.PathLike[str] | None = None,
) -> int:
    """Ponto de entrada de `bin/_infra/linhagem-ops`."""
    if len(argv) == _ARGC_CONFERIR_PORTA and argv[0] == "--conferir-porta":
        return oplog_extracao.main(argv, saida=saida)
    try:
        opts = _parse_args(argv)
    except (IndexError, ValueError):
        _erro_stderr(USO)
        return 2
    if opts["ajuda"]:
        saida(USO)
        return 0
    if opts["secos"]:
        for dia in opts["secos"]:
            saida(json.dumps(_relatorio_seco(ler_dia(dia, diretorio_)), ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    if opts["sessoes"]:
        return oplog_extracao.main(["--sessoes", *opts["sessoes"]], saida=saida, diretorio_=diretorio_)

    try:
        cfg = carregar_config()
        data_hoje = hoje or oplog_extracao.hoje_local()
        alvos, permitir_aberto = _resolver_alvos(opts, cfg, data_hoje, diretorio_)
    except Falha as falha:
        _erro_stderr(f"linhagem-ops: {falha}")
        return falha.codigo
    if not alvos:
        saida("linhagem-ops: nenhum dia pendente")
        return 0
    validos, pior_filtro = _filtrar_dias_fechados(alvos, data_hoje, permitir_aberto=permitir_aberto)
    pior_carga = _carregar_lista(validos, api or ClienteTelemetria(cfg), diretorio_, saida)
    return max(pior_filtro, pior_carga)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))
