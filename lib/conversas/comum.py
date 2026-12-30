"""Formas comuns às traduções: a linha lida, o sinal, a fala e a chamada desdobrada."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

# O programa cliente roda na conta do dono a partir do posto, e é dele que o pedido, o agente e a
# ferramenta própria do programa tratam.
SOBRE_POSTO = "repositorio:platafirma-posto"
SOBRE_CLAUDE = "llm:claude"
SOBRE_GEMINI = "llm:gemini"
# A chamada ganhou o argumento na 2, e a telemetria troca pela maior o fato que já tem.
_VERSAO_DO_TIPO = {"chamada": 2}
# Texto de um arquivo ao lado da conversa, ou None quando ele ainda não chegou.
LerAoLado = Callable[[str], str | None]
_RE_VERBO = re.compile(r"(?:mcp_+)?claudinho-mcp(?:_+|:)([a-z][a-z_-]*)")
_RE_SESSAO = re.compile(
    r"sessao_id[\\\"':\s]+([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r"(?:\s*·\s*cadeira:\s*([a-z][a-z-]*))?"
)


@dataclass(frozen=True, slots=True)
class Linha:
    """Uma linha da parte, com o lugar dela em bytes no arquivo inteiro."""

    inicio: int
    fim: int
    texto: str
    obj: dict[str, Any] | None
    ts: datetime | None


@dataclass(frozen=True, slots=True)
class Original:
    """Linha original que acompanha o sinal; `papel` é `linha` ou `retorno`."""

    posicao: int
    ts: datetime
    conteudo: str
    papel: str = "linha"


@dataclass(frozen=True, slots=True)
class Fala:
    """O que o dono disse num envio, com cada texto colado à parte."""

    cliente: str
    conversa: str
    envio: str
    texto: str
    colagens: tuple[str, ...]
    lugar: str
    motivo_da_falta: str | None = None


@dataclass(slots=True)
class Sinal:
    """Um sinal da conversa, com as linhas da parte que ele explica na conta da fonte."""

    instrumento: str
    tipo: str
    ts: datetime
    origem: str
    sobre: str
    payload: dict[str, Any]
    conversa: str
    linhas: tuple[int, ...] = ()
    originais: tuple[Original, ...] = ()
    sessao: str | None = None
    turno: str | None = None
    quem: str | None = None
    execucao: str | None = None
    etapa: str | None = None
    etapa_mae: str | None = None
    fala: Fala | None = None
    # Só quando o sinal traz mais que a versão corrente do tipo, para trocar o que já foi gravado.
    versao: int | None = None

    @property
    def sinal_id(self) -> str:
        """UUID v7 calculado da chave do fato e do instante, igual em toda releitura."""
        ms = max(0, int(self.ts.timestamp() * 1000)) & ((1 << 48) - 1)
        resumo = hashlib.sha256(f"{self.instrumento}|{self.origem}".encode()).digest()
        rand_a = int.from_bytes(resumo[:2], "big") & 0x0FFF
        rand_b = int.from_bytes(resumo[2:10], "big") & ((1 << 62) - 1)
        return str(uuid.UUID(int=(ms << 80) | (0x7 << 76) | (rand_a << 64) | (0x2 << 62) | rand_b))

    def trocar_o_gravado(self) -> None:
        """Sobe a versão do sinal, para a telemetria trocar por ele o que uma leitura errada gravou."""
        self.versao = (self.versao or _VERSAO_DO_TIPO.get(self.tipo, 1)) + 1

    def corpo(self, fonte_id: str) -> dict[str, Any]:
        """O sinal na forma de `padrao-de-interface:esquema-de-coleta`."""
        opcionais = {
            "sessao": self.sessao, "turno": self.turno, "quem": self.quem,
            "execucao": self.execucao, "etapa": self.etapa, "etapa_mae": self.etapa_mae,
        }
        return {
            "sinal_id": self.sinal_id,
            "esfera": "negocio",
            "instrumento": self.instrumento,
            "tipo_de_sinal": self.tipo,
            "schema_v": self.versao or _VERSAO_DO_TIPO.get(self.tipo, 1),
            "ts": self.ts.isoformat(timespec="milliseconds"),
            "origem": self.origem,
            "sobre": self.sobre,
            "conversa": self.conversa,
            "payload": {k: v for k, v in self.payload.items() if v is not None},
            "original": [
                {
                    "fonte_id": fonte_id, "posicao": o.posicao, "papel": o.papel,
                    "ts": o.ts.isoformat(timespec="milliseconds"),
                    "conteudo": o.conteudo.replace("\x00", "\ufffd"),
                }
                for o in self.originais
            ],
            **{k: v for k, v in opcionais.items() if v is not None},
        }


@dataclass(slots=True)
class Contexto:
    """O que a casa já sabe da conversa no ponto em que a leitura recomeça."""

    sessao: str | None = None
    quem: str | None = None
    turno_n: int = 0


@dataclass(slots=True)
class Traducao:
    """Os sinais da parte e quantas linhas dela a casa pode confirmar."""

    linhas: list[Linha]
    confirmadas: int
    sinais: list[Sinal] = field(default_factory=list)
    # Arquivos ao lado já usados pelas linhas confirmadas.
    ao_lado: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ItemDeChamada:
    """Uma chamada como a porta a conta: o pedido em lote vira um item por posição."""

    sufixo: str
    sobre: str
    ato: str
    argumento: str | None
    lote_n: int | None
    sessao: str | None


def ler_instante(bruto: Any) -> datetime | None:
    """Instante ISO-8601 com fuso, em UTC e cortado no milissegundo; None quando não se lê."""
    if not isinstance(bruto, str):
        return None
    try:
        instante = datetime.fromisoformat(bruto.strip())
    except ValueError:
        return None
    if instante.tzinfo is None:
        return None
    instante = instante.astimezone(UTC)
    return instante.replace(microsecond=instante.microsecond // 1000 * 1000)


def separar_linhas(dados: bytes, inicio: int, campo_do_instante: str) -> list[Linha]:
    """Linhas inteiras da parte; o pedaço final sem quebra de linha fica para o envio seguinte."""
    linhas: list[Linha] = []
    posicao = 0
    while (quebra := dados.find(b"\n", posicao)) >= 0:
        texto = dados[posicao:quebra].decode("utf-8", errors="replace")
        try:
            obj = json.loads(texto)
        except ValueError:
            obj = None
        obj = obj if isinstance(obj, dict) else None
        ts = ler_instante(obj.get(campo_do_instante)) if obj else None
        linhas.append(Linha(inicio + posicao, inicio + quebra + 1, texto, obj, ts))
        posicao = quebra + 1
    return linhas


def ler_ate_a_parada(
    dados: bytes, inicio: int, campo_do_instante: str, limite: datetime, *, ate_o_fim: bool
) -> tuple[list[Linha], bool]:
    """As linhas da parte e se a conversa está parada, com a última linha anterior a `limite`.

    Na conversa parada entra também o pedaço final sem quebra de linha, que não se completa mais.
    """
    linhas = separar_linhas(dados, inicio, campo_do_instante)
    if not ate_o_fim:
        return linhas, False
    corte = dados.rfind(b"\n") + 1
    pedaco = dados[corte:]
    cauda = separar_linhas(pedaco + b"\n", inicio + corte, campo_do_instante) if pedaco else []
    todas = [*linhas, *(replace(linha, fim=linha.fim - 1) for linha in cauda)]
    ultimo = next((linha.ts for linha in reversed(todas) if linha.ts is not None), None)
    parada = ultimo is not None and ultimo < limite
    return (todas if parada else linhas), parada


def verbo_da_casa(nome: str) -> str | None:
    """O verbo da porta no nome que o programa dá à ferramenta, ou None na ferramenta dele."""
    casou = _RE_VERBO.fullmatch(nome)
    return casou.group(1) if casou else None


def _objeto(bruto: Any) -> dict[str, Any]:
    if isinstance(bruto, str):
        try:
            bruto = json.loads(bruto)
        except ValueError:
            return {}
    return bruto if isinstance(bruto, dict) else {}


def _lista(bruto: Any) -> list[Any]:
    if isinstance(bruto, str):
        try:
            bruto = json.loads(bruto)
        except ValueError:
            return [bruto]
    return bruto if isinstance(bruto, list) else []


def _argumento(item: dict[str, Any]) -> str | None:
    # A porta grava os argumentos juntos por espaço, e é assim que as duas chamadas se comparam.
    return " ".join(str(a) for a in _lista(item.get("args"))) or None


def _uuid(bruto: Any) -> str | None:
    try:
        return str(uuid.UUID(bruto)) if isinstance(bruto, str) else None
    except ValueError:
        return None


def desdobrar_chamada(nome: str, entrada: Any) -> tuple[str, list[ItemDeChamada]]:
    """Nome da ferramenta e um item por chamada que a porta registraria."""
    corpo = _objeto(entrada)
    if nome == "call_mcp_tool" and corpo.get("ServerName") == "claudinho-mcp":
        nome = f"mcp_claudinho-mcp_{corpo.get('ToolName')}"
        corpo = _objeto(corpo.get("Arguments"))
    verbo = verbo_da_casa(nome)
    if verbo is None:
        argumento = json.dumps(corpo, ensure_ascii=False) if corpo else None
        return nome, [ItemDeChamada("", SOBRE_POSTO, nome, argumento, None, None)]
    sessao = _uuid(corpo.get("sessao_id"))
    lote = [item for item in _lista(corpo.get("lote")) if isinstance(item, dict)]
    if not lote:
        ato = str(corpo.get("ato") or verbo)
        return nome, [ItemDeChamada("", f"verbo:{verbo}", ato, _argumento(corpo), None, sessao)]
    return nome, [
        ItemDeChamada(
            f":{n}", f"verbo:{item.get('verbo') or verbo}", str(item.get("ato") or verbo),
            _argumento(item), n, sessao,
        )
        for n, item in enumerate(lote)
    ]


def cadeira_da_abertura(nome: str, entrada: Any) -> str | None:
    """A cadeira que a chamada de abertura nomeia, quando ela é uma."""
    corpo = _objeto(entrada)
    if verbo_da_casa(nome) != "expediente" or corpo.get("ato") not in ("abrir", "chegar"):
        return None
    cadeira = corpo.get("cadeira")
    return cadeira if isinstance(cadeira, str) and cadeira else None


def sem_a_fala(texto: str, nome: str, entrada: Any) -> str:
    """A linha original sem a fala do dono, que a chamada de abertura repete em `pergunta`."""
    fala = _objeto(entrada).get("pergunta")
    if verbo_da_casa(nome) != "expediente" or not isinstance(fala, str) or not fala.strip():
        return texto
    for cru in (False, True):
        escrita = json.dumps(fala, ensure_ascii=cru)[1:-1]
        # O argumento guardado como texto dentro do JSON leva a escrita duas vezes.
        for forma in (json.dumps(escrita, ensure_ascii=cru)[1:-1], escrita):
            texto = texto.replace(forma, "[fala no balde]")
    return texto


def sessao_no_texto(texto: str) -> tuple[str, str | None] | None:
    """Sessão e cadeira que a abertura escreveu na conversa."""
    casou = _RE_SESSAO.search(texto)
    return (casou.group(1), casou.group(2)) if casou else None


class Marcos:
    """Onde a conversa diz a sessão da casa, para cada linha achar a que vale nela."""

    def __init__(self, contexto: Contexto) -> None:
        self._contexto = contexto
        self._marcos: list[tuple[int, str, str | None]] = []

    def marcar(self, linha: int, sessao: str | None, quem: str | None = None) -> None:
        """Anota a sessão vista na linha; a cadeira já sabida da mesma sessão se mantém."""
        if sessao is None:
            return
        if quem is None:
            anterior = self._marcos[-1][1:] if self._marcos else (self._contexto.sessao, self._contexto.quem)
            quem = anterior[1] if anterior[0] == sessao else None
        self._marcos.append((linha, sessao, quem))

    def em(self, linha: int) -> tuple[str | None, str | None]:
        """A sessão e a cadeira da linha; antes da abertura vale a que ela abre em seguida."""
        vigente: tuple[str | None, str | None] = (self._contexto.sessao, self._contexto.quem)
        for onde, sessao, quem in self._marcos:
            if onde > linha and vigente[0] is not None:
                break
            vigente = (sessao, quem)
            if onde > linha:
                break
        return vigente
