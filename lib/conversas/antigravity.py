"""Tradução da conversa do Antigravity, pela versão completa dela.

Cada passo é uma linha: o pedido do dono, a resposta do modelo com as chamadas que ela pede, e um passo
por retorno, na ordem das chamadas. O retorno longo vem cortado, e o texto inteiro está num arquivo ao
lado, que a casa recebe antes da conversa.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from conversas.comum import (
    SOBRE_GEMINI,
    SOBRE_POSTO,
    Contexto,
    Fala,
    LerAoLado,
    Linha,
    Marcos,
    Original,
    Sinal,
    Traducao,
    cadeira_da_abertura,
    desdobrar_chamada,
    ler_ate_a_parada,
    ler_instante,
    sem_a_fala,
    sessao_no_texto,
    verbo_da_casa,
)

CLIENTE = "antigravity"
_AGENTE = "invoke_subagent"
_CORRENDO = "RUNNING"
_RE_PEDIDO = re.compile(r"<USER_REQUEST>\n?(.*?)\n?</USER_REQUEST>", re.DOTALL)
_RE_AO_LADO = re.compile(r"full output in a file at file://\S*/\.system_generated/(steps/\d+/output\.txt)")
_RE_ACABOU = re.compile(r"^Completed At: (\S+)", re.MULTILINE)


@dataclass(slots=True)
class _Resposta:
    linha: int
    obj: dict[str, Any]
    chamadas: list[dict[str, Any]]
    retornos: list[int] = field(default_factory=list)
    passou: bool = False


class _Leitura:
    """Uma passada pela parte: liga cada retorno à chamada e acha o ponto que se pode confirmar."""

    def __init__(self, linhas: list[Linha], contexto: Contexto, ao_lado: LerAoLado, *, forcar: bool) -> None:
        self.linhas = linhas
        self.respostas: list[_Resposta] = []
        self.pedidos: list[int] = []
        self.inteiros: dict[int, str] = {}
        self.ao_lado: dict[int, str] = {}
        self.marcos = Marcos(contexto)
        self._ler_ao_lado = ao_lado
        self._faltam: set[int] = set()
        for n, linha in enumerate(linhas):
            if linha.obj is not None and linha.ts is not None:
                self._ler(n, linha.obj)
        self.confirmadas = len(linhas) if forcar else self._ponto_fechado()

    def _ler(self, n: int, obj: dict[str, Any]) -> None:
        tipo = obj.get("type")
        if tipo == "USER_INPUT":
            self._passar()
            if obj.get("source") == "USER_EXPLICIT":
                self.pedidos.append(n)
        elif tipo == "PLANNER_RESPONSE":
            self._passar()
            chamadas = [c for c in obj.get("tool_calls") or [] if isinstance(c, dict)]
            self.respostas.append(_Resposta(n, obj, chamadas))
            for chamada in chamadas:
                _, itens = desdobrar_chamada(str(chamada.get("name")), chamada.get("args"))
                self.marcos.marcar(n, itens[0].sessao)
        elif obj.get("source") == "MODEL" and self.respostas:
            self._ler_retorno(n, obj, self.respostas[-1])

    def _ler_retorno(self, n: int, obj: dict[str, Any], resposta: _Resposta) -> None:
        if len(resposta.retornos) >= len(resposta.chamadas):
            return
        chamada = resposta.chamadas[len(resposta.retornos)]
        resposta.retornos.append(n)
        texto = str(obj.get("content") or "")
        if casou := _RE_AO_LADO.search(texto):
            self.ao_lado[n] = casou.group(1)
            inteiro = self._ler_ao_lado(casou.group(1))
            if inteiro is None:
                self._faltam.add(resposta.linha)
            else:
                self.inteiros[n] = texto = inteiro
        nome, entrada = str(chamada.get("name")), chamada.get("args")
        nome, _ = desdobrar_chamada(nome, entrada)
        if verbo_da_casa(nome) == "expediente" and (achado := sessao_no_texto(texto)):
            self.marcos.marcar(n, achado[0], achado[1] or cadeira_da_abertura(nome, entrada))

    def _passar(self) -> None:
        if self.respostas:
            self.respostas[-1].passou = True

    def _ponto_fechado(self) -> int:
        for resposta in self.respostas:
            completa = len(resposta.retornos) == len(resposta.chamadas)
            if resposta.linha in self._faltam or not (completa or resposta.passou):
                return resposta.linha
        return len(self.linhas)


class _Tradutor:
    """Monta os sinais das linhas confirmadas."""

    def __init__(self, leitura: _Leitura, contexto: Contexto, conversa: str, lugar: str, release: str) -> None:
        self._leitura = leitura
        self._conversa = conversa
        self._lugar = lugar
        self._release = release
        self._turnos: list[str | None] = []
        n = contexto.turno_n
        for i in range(len(leitura.linhas)):
            n += i in leitura.pedidos
            self._turnos.append(f"T{n}" if n else None)
        self.sinais: list[Sinal] = []

    def _ts(self, n: int) -> datetime:
        ts = self._leitura.linhas[n].ts
        if ts is None:
            raise ValueError("linha sem instante entre as traduzidas")
        return ts

    def _somar(self, n: int, tipo: str, origem: str, sobre: str, payload: dict[str, Any], **campos: Any) -> None:
        sessao, quem = self._leitura.marcos.em(n)
        self.sinais.append(
            Sinal(
                instrumento=f"instrumento:antigravity-{tipo}", tipo=tipo, origem=origem, sobre=sobre,
                payload={"release": self._release, **payload}, conversa=self._conversa,
                turno=self._turnos[n], quem=quem, **({"ts": self._ts(n), "sessao": sessao} | campos),
            )
        )

    def traduzir(self) -> list[Sinal]:
        """Os sinais das linhas confirmadas."""
        ate = self._leitura.confirmadas
        for n in self._leitura.pedidos:
            if n < ate:
                self._somar_envio(n)
        for resposta in self._leitura.respostas:
            if resposta.linha < ate:
                self._somar_resposta(resposta)
        return self.sinais

    def _passo(self, n: int) -> str:
        return f"{self._conversa}:{(self._leitura.linhas[n].obj or {}).get('step_index')}"

    def _somar_envio(self, n: int) -> None:
        obj = self._leitura.linhas[n].obj or {}
        conteudo = str(obj.get("content") or "")
        casou = _RE_PEDIDO.search(conteudo)
        texto = (casou.group(1) if casou else conteudo).strip()
        fala = Fala(
            cliente=CLIENTE, conversa=self._conversa, envio=f"passo-{obj.get('step_index')}",
            texto=texto or "[imagem]", colagens=(), lugar=f"{self._lugar}@{self._leitura.linhas[n].inicio}",
        )
        # Sem linha original: a fala fica só no balde, e o sinal leva a chave dela.
        self._somar(n, "envio", self._passo(n), SOBRE_POSTO, {}, linhas=(n,), fala=fala)

    def _somar_resposta(self, resposta: _Resposta) -> None:
        obj, n = resposta.obj, resposta.linha
        chave = str(obj.get("response_id") or self._passo(n))
        linha = self._leitura.linhas[n]
        texto = linha.texto
        for chamada in resposta.chamadas:
            nome, entrada = str(chamada.get("name")), chamada.get("args")
            if nome == "call_mcp_tool" and isinstance(entrada, dict):
                nome, entrada = f"mcp_claudinho-mcp_{entrada.get('ToolName')}", entrada.get("Arguments")
            texto = sem_a_fala(texto, nome, entrada)
        original = Original(linha.inicio, self._ts(n), texto)
        self._somar(
            n, "inferencia", chave, SOBRE_GEMINI,
            {
                "modelo": obj.get("model"), "resposta": str(obj.get("content") or "").strip() or None,
                "tokens_entrada": obj.get("input_tokens"), "tokens_saida": obj.get("output_tokens"),
                "tokens_cache_lido": obj.get("cache_read_tokens"),
                "fechou_o_turno": not resposta.chamadas, "resultado": obj.get("status"),
            },
            etapa=chave, linhas=(n,), originais=(original,),
        )
        for i, chamada in enumerate(resposta.chamadas):
            retorno = resposta.retornos[i] if i < len(resposta.retornos) else None
            self._somar_chamada(f"{self._passo(n)}:{i}", chamada, original, n, retorno, chave)

    def _somar_chamada(
        self, chave: str, chamada: dict[str, Any], original: Original, n: int, retorno: int | None, mae: str
    ) -> None:
        ferramenta, itens = desdobrar_chamada(str(chamada.get("name")), chamada.get("args"))
        originais = (original, *(self._retorno(retorno) if retorno is not None else ()))
        for item in itens:
            campos: dict[str, Any] = {"sessao": item.sessao} if item.sessao else {}
            self._somar(
                n, "chamada", chave + item.sufixo, item.sobre,
                {
                    "ato": item.ato, "argumento": item.argumento, "ferramenta": ferramenta,
                    "lote_id": chave if item.lote_n is not None else None, "lote_n": item.lote_n,
                },
                etapa=chave, etapa_mae=mae, originais=originais,
                linhas=(n,) if retorno is None else (n, retorno), **campos,
            )
        if ferramenta == _AGENTE:
            self._somar_agente(chave, chamada, n, retorno)

    def _fim_do_retorno(self, n: int) -> datetime:
        casou = _RE_ACABOU.search(str((self._leitura.linhas[n].obj or {}).get("content") or ""))
        return (ler_instante(casou.group(1)) if casou else None) or self._ts(n)

    def _retorno(self, n: int) -> tuple[Original, ...]:
        linha = self._leitura.linhas[n]
        fim = self._fim_do_retorno(n)
        inteiro = self._leitura.inteiros.get(n)
        if inteiro is None:
            return (Original(linha.inicio, fim, linha.texto, "retorno"),)
        # O texto inteiro ocupa o byte seguinte ao da linha cortada, que nenhuma outra linha usa.
        return (Original(linha.inicio + 1, fim, inteiro, "retorno"),)

    def _somar_agente(self, chave: str, chamada: dict[str, Any], n: int, retorno: int | None) -> None:
        entrada = chamada.get("args") if isinstance(chamada.get("args"), dict) else {}
        dados = {"passo": entrada.get("AgentType") or entrada.get("Name") or _AGENTE}
        campos = {"execucao": chave, "etapa_mae": chave}
        self._somar(n, "execucao", f"{chave}:inicio", SOBRE_POSTO, {**dados, "fase": "inicio"}, **campos)
        if retorno is None:
            return
        obj = self._leitura.linhas[retorno].obj or {}
        # O agente que segue em segundo plano fica só com o começo: a conversa não grava o fim dele.
        if obj.get("status") == _CORRENDO:
            return
        fim = self._fim_do_retorno(retorno)
        duracao = int((fim - self._ts(n)).total_seconds() * 1000)
        self._somar(
            retorno, "execucao", f"{chave}:fim", SOBRE_POSTO,
            {**dados, "fase": "fim", "dur_ms": max(0, duracao), "motivo_parada": obj.get("status")},
            ts=fim, **campos,
        )


def traduzir(
    dados: bytes,
    inicio: int,
    contexto: Contexto,
    ao_lado: LerAoLado,
    *,
    conversa: str,
    lugar: str,
    release: str,
    limite: datetime,
    ate_o_fim: bool = False,
    forcar: bool = False,
) -> Traducao:
    """Traduz a parte e diz até que linha não há chamada sem retorno nem retorno sem o texto inteiro.

    A parte que chega ao fim do arquivo com a última linha anterior a `limite` se confirma inteira, porque
    o que falta na conversa parada não vem mais.
    """
    linhas, parada = ler_ate_a_parada(dados, inicio, "created_at", limite, ate_o_fim=ate_o_fim)
    leitura = _Leitura(linhas, contexto, ao_lado, forcar=forcar or parada)
    tradutor = _Tradutor(leitura, contexto, conversa, lugar, release)
    usados = tuple(nome for n, nome in leitura.ao_lado.items() if n < leitura.confirmadas)
    return Traducao(linhas, leitura.confirmadas, tradutor.traduzir(), usados)
