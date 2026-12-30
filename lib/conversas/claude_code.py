"""Tradução da conversa do Claude Code, a principal e a de cada agente que ela chamou.

O programa grava uma linha por bloco da mensagem, todas com a mesma conta de tokens; a mensagem inteira
é uma inferência, reconhecida pelo número dela. O agente tem arquivo próprio, e o arquivo de dados ao
lado traz a chamada que o criou. O retorno longo vem cortado na conversa, com o caminho do arquivo ao lado
que tem o texto inteiro. A conversa e o agente parados antes do limite não esperam mais nada.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from conversas.comum import (
    SOBRE_CLAUDE,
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
    sem_a_fala,
    separar_linhas,
    sessao_no_texto,
    verbo_da_casa,
)

CLIENTE = "claude-code"
_SEM_MODELO = "<synthetic>"
_MARCA_INTERRUPCAO = "[Request interrupted by user"
_ESPERA_FERRAMENTA = frozenset({None, "tool_use", "pause_turn"})
# A chamada com o retorno inteiro troca a que entrou com ele cortado.
_VERSAO_COM_RETORNO_INTEIRO = 3
_RE_AO_LADO = re.compile(
    r"\A(?:<persisted-output>|Error: result )[^\n]*\n?[^\n]*?saved to:? \S*?/([^/\s]+)/(tool-results/[\w.-]+\.txt)"
)
_RE_COLAGEM = re.compile(
    r'<pasted_content id="([^"]*)">\n*(.*?)\n*</pasted_content(?: id="\1")?>', re.DOTALL
)


@dataclass(frozen=True, slots=True)
class Agente:
    """O agente dono do arquivo, com o que o arquivo de dados ao lado diz dele."""

    agente_id: str
    tipo: str | None
    chamada: str | None
    terminou: bool
    comecou_em: datetime | None = None


@dataclass(slots=True)
class _Mensagem:
    linhas: list[int] = field(default_factory=list)
    corpos: list[dict[str, Any]] = field(default_factory=list)
    chamadas: list[tuple[int, dict[str, Any]]] = field(default_factory=list)
    passou: bool = False
    erro: str | None = None

    @property
    def parada(self) -> str | None:
        return self.corpos[-1].get("stop_reason")


def _blocos(obj: dict[str, Any]) -> list[dict[str, Any]]:
    mensagem = obj.get("message")
    conteudo = mensagem.get("content") if isinstance(mensagem, dict) else None
    if isinstance(conteudo, str):
        return [{"type": "text", "text": conteudo}]
    return [b for b in conteudo if isinstance(b, dict)] if isinstance(conteudo, list) else []


def _texto(blocos: list[dict[str, Any]]) -> str:
    return "\n".join(str(b.get("text") or "") for b in blocos if b.get("type") == "text").strip()


def _texto_do_retorno(bloco: dict[str, Any]) -> str:
    return _texto(_blocos({"message": {"content": bloco.get("content")}}))


def _do_dono(dado: dict[str, Any]) -> bool:
    origem = dado.get("origin")
    return isinstance(origem, dict) and origem.get("kind") == "human" and not dado.get("isMeta")


def _pedido_na_fila(obj: dict[str, Any]) -> dict[str, Any] | None:
    """A mensagem que o dono mandou com o turno correndo, que o programa grava como anexo."""
    anexo = obj.get("attachment")
    if isinstance(anexo, dict) and anexo.get("type") == "queued_command" and _do_dono(anexo):
        return anexo
    return None


class _Leitura:
    """Uma passada pela parte: junta as linhas por mensagem e acha o ponto que se pode confirmar."""

    def __init__(
        self, linhas: list[Linha], contexto: Contexto, agente: Agente | None, ao_lado: LerAoLado,
        *, conversa: str, limite: datetime, acabou: bool, forcar: bool,
    ) -> None:
        self.linhas = linhas
        self.ao_lado: dict[str, int] = {}
        # Pelo número da chamada: a ordem do retorno na linha dele e o texto inteiro.
        self.inteiros: dict[str, tuple[int, str]] = {}
        self._ler_ao_lado = ao_lado
        self._conversa = conversa
        self._limite = limite
        self._faltam: set[str] = set()
        # A última mensagem do agente só entra quando ele termina, porque é dela que sai o fim dele.
        self._agente_corre = agente is not None and not agente.terminou
        self._cadeira: str | None = None
        self.mensagens: dict[str, _Mensagem] = {}
        self.retornos: dict[str, int] = {}
        self.falas: dict[int, dict[str, Any]] = {}
        self.interrupcoes: list[int] = []
        self.marcos = Marcos(contexto)
        self._aberturas: set[str] = set()
        for n, linha in enumerate(linhas):
            if linha.obj is not None and linha.ts is not None:
                self._ler(n, linha.obj)
        self.confirmadas = len(linhas) if forcar else self._ponto_fechado(acabou=acabou)

    def _ler(self, n: int, obj: dict[str, Any]) -> None:
        tipo = obj.get("type")
        if tipo == "assistant":
            self._ler_resposta(n, obj)
        elif tipo == "user":
            self._ler_pedido(n, obj)
        elif tipo == "attachment":
            anexo = obj.get("attachment")
            if isinstance(anexo, dict) and anexo.get("type") == "hook_additional_context":
                achado = sessao_no_texto(str(anexo.get("content")))
                if achado:
                    self.marcos.marcar(n, *achado)
            elif _pedido_na_fila(obj):
                self.falas[n] = obj

    def _ler_resposta(self, n: int, obj: dict[str, Any]) -> None:
        corpo = obj.get("message")
        if not isinstance(corpo, dict) or not corpo.get("id"):
            return
        erro = str(obj.get("apiError") or obj.get("error") or "erro") if obj.get("isApiErrorMessage") else None
        if corpo.get("model") == _SEM_MODELO and erro is None:
            return
        chave = str(corpo["id"])
        if chave not in self.mensagens:
            self._passar()
        mensagem = self.mensagens.setdefault(chave, _Mensagem(erro=erro))
        mensagem.linhas.append(n)
        mensagem.corpos.append(corpo)
        for bloco in _blocos(obj):
            if bloco.get("type") != "tool_use":
                continue
            mensagem.chamadas.append((n, bloco))
            nome, entrada = str(bloco.get("name")), bloco.get("input")
            _, itens = desdobrar_chamada(nome, entrada)
            self.marcos.marcar(n, itens[0].sessao)
            if verbo_da_casa(nome) == "expediente" and itens[0].sessao is None:
                self._aberturas.add(str(bloco.get("id")))
                self._cadeira = cadeira_da_abertura(nome, entrada)

    def _ler_pedido(self, n: int, obj: dict[str, Any]) -> None:
        for ordem, bloco in enumerate(_blocos(obj)):
            if bloco.get("type") != "tool_result":
                continue
            chamada = str(bloco.get("tool_use_id"))
            self.retornos[chamada] = n
            texto = self._buscar_inteiro(n, ordem, chamada, bloco) or str(bloco.get("content"))
            if chamada in self._aberturas and (achado := sessao_no_texto(texto)):
                self.marcos.marcar(n, achado[0], achado[1] or self._cadeira)
        if _do_dono(obj):
            self._passar()
            self.falas[n] = obj
        elif not obj.get("isCompactSummary") and _texto(_blocos(obj)).startswith(_MARCA_INTERRUPCAO):
            self._passar()
            self.interrupcoes.append(n)

    def _buscar_inteiro(self, n: int, ordem: int, chamada: str, bloco: dict[str, Any]) -> str | None:
        """O texto inteiro do retorno longo; None quando ele veio inteiro na linha ou o arquivo falta."""
        casou = _RE_AO_LADO.match(_texto_do_retorno(bloco))
        # A conversa retomada de outra cita os arquivos da primeira, que não vêm com esta.
        if casou is None or casou.group(1) != self._conversa:
            return None
        nome = casou.group(2)
        self.ao_lado[nome] = n
        inteiro = self._ler_ao_lado(nome)
        ts = self.linhas[n].ts
        if inteiro is None and ts is not None and ts >= self._limite:
            self._faltam.add(chamada)
        if not inteiro:
            return None
        self.inteiros[chamada] = (ordem, inteiro)
        return inteiro

    def _passar(self) -> None:
        for mensagem in self.mensagens.values():
            mensagem.passou = True

    def _fechada(self, mensagem: _Mensagem, *, acabou: bool) -> bool:
        if mensagem.passou or acabou:
            return True
        if self._agente_corre:
            return False
        # Sem espera por ferramenta, qualquer linha depois dela mostra que a mensagem acabou.
        return mensagem.parada not in _ESPERA_FERRAMENTA and mensagem.linhas[-1] < len(self.linhas) - 1

    def _ponto_fechado(self, *, acabou: bool) -> int:
        ponto = len(self.linhas)
        alcances = []
        for mensagem in self.mensagens.values():
            falta = any(str(b.get("id")) in self._faltam for _, b in mensagem.chamadas)
            if falta or not self._fechada(mensagem, acabou=acabou):
                ponto = min(ponto, mensagem.linhas[0])
            retornos = [self.retornos.get(str(b.get("id")), 0) for _, b in mensagem.chamadas]
            alcances.append((mensagem.linhas[0], max([mensagem.linhas[-1], *retornos])))
        # A mensagem que começa antes do ponto e acaba depois dele recua o ponto até o começo dela.
        for comeco, fim in sorted(alcances, reverse=True):
            if comeco < ponto <= fim:
                ponto = comeco
        return ponto


class _Tradutor:
    """Monta os sinais das linhas confirmadas."""

    def __init__(
        self, leitura: _Leitura, contexto: Contexto, conversa: str, lugar: str, release: str, agente: Agente | None
    ) -> None:
        self._leitura = leitura
        self._conversa = conversa
        self._lugar = lugar
        self._release = release
        self._agente = agente
        self._turnos = self._contar_turnos(contexto.turno_n)
        self._ultima_chamada: list[tuple[int, str]] = []
        self.sinais: list[Sinal] = []

    def _contar_turnos(self, n: int) -> list[str | None]:
        turnos: list[str | None] = []
        for i, linha in enumerate(self._leitura.linhas):
            # O pedido na fila entra no turno que já corre; só o digitado abre outro.
            if i in self._leitura.falas and (linha.obj or {}).get("type") == "user":
                n += 1
            turnos.append(f"T{n}" if n else None)
        return turnos

    def _original(self, n: int, papel: str = "linha") -> Original:
        linha = self._leitura.linhas[n]
        texto = linha.texto
        for bloco in _blocos(linha.obj or {}):
            if bloco.get("type") == "tool_use":
                texto = sem_a_fala(texto, str(bloco.get("name")), bloco.get("input"))
        return Original(linha.inicio, self._ts(n), texto, papel)

    def _ts(self, n: int) -> datetime:
        ts = self._leitura.linhas[n].ts
        if ts is None:
            raise ValueError("linha sem instante entre as traduzidas")
        return ts

    def _somar(self, n: int, tipo: str, origem: str, sobre: str, payload: dict[str, Any], **campos: Any) -> Sinal:
        sessao, quem = self._leitura.marcos.em(n)
        campos = {"sessao": sessao, **campos}
        if self._agente is not None:
            campos = {"execucao": self._agente.agente_id, "etapa_mae": self._agente.chamada, **campos}
        sinal = Sinal(
            instrumento=f"instrumento:claude-code-{tipo}", tipo=tipo, ts=self._ts(n), origem=origem,
            sobre=sobre, payload={"release": self._release, **payload}, conversa=self._conversa,
            turno=self._turnos[n], quem=quem, **campos,
        )
        self.sinais.append(sinal)
        return sinal

    def traduzir(self) -> list[Sinal]:
        """Os sinais das linhas confirmadas, na ordem em que a conversa os traz."""
        ate = self._leitura.confirmadas
        mensagens = [(c, m) for c, m in self._leitura.mensagens.items() if m.linhas[0] < ate]
        for chave, mensagem in mensagens:
            self._somar_mensagem(chave, mensagem)
        if self._agente is None:
            vistos: set[str] = set()
            for n, obj in self._leitura.falas.items():
                if n < ate:
                    self._somar_envio(n, obj, vistos)
        for n in self._leitura.interrupcoes:
            if n < ate:
                parada = [sid for onde, sid in self._ultima_chamada if onde < n]
                self._somar(
                    n, "interrupcao", str((self._leitura.linhas[n].obj or {}).get("uuid")), SOBRE_POSTO,
                    {"passo_parado": parada[-1] if parada else None},
                    linhas=(n,), originais=(self._original(n),),
                )
        return self.sinais

    def _somar_mensagem(self, chave: str, mensagem: _Mensagem) -> None:
        corpo = mensagem.corpos[-1]
        uso = corpo.get("usage") if isinstance(corpo.get("usage"), dict) else {}
        textos = [
            str(b.get("text") or "")
            for c in mensagem.corpos for b in _blocos({"message": c}) if b.get("type") == "text"
        ]
        primeira = self._leitura.linhas[mensagem.linhas[0]].obj or {}
        payload: dict[str, Any] = {"resposta": "\n".join(textos).strip() or None}
        if mensagem.erro is not None:
            payload |= {"modelo": _SEM_MODELO, "resultado": "erro", "codigo": mensagem.erro}
            chave = str(primeira.get("requestId") or chave)
        else:
            payload |= {
                "modelo": corpo.get("model"),
                "tokens_entrada": uso.get("input_tokens"),
                "tokens_saida": uso.get("output_tokens"),
                "tokens_cache_lido": uso.get("cache_read_input_tokens"),
                "tokens_cache_gravado": uso.get("cache_creation_input_tokens"),
                "fechou_o_turno": mensagem.parada not in _ESPERA_FERRAMENTA,
                "resultado": mensagem.parada,
            }
        self._somar(
            mensagem.linhas[0], "inferencia", chave, SOBRE_CLAUDE, payload, etapa=chave,
            linhas=tuple(mensagem.linhas), originais=tuple(self._original(n) for n in mensagem.linhas),
        )
        for n, bloco in mensagem.chamadas:
            self._somar_chamada(n, bloco, chave)

    def _somar_chamada(self, n: int, bloco: dict[str, Any], mensagem: str) -> None:
        chave = str(bloco.get("id"))
        ferramenta, itens = desdobrar_chamada(str(bloco.get("name")), bloco.get("input"))
        retorno = self._leitura.retornos.get(chave)
        originais = [self._original(n)]
        inteiro = self._leitura.inteiros.get(chave)
        if retorno is not None and inteiro is not None:
            ordem, texto = inteiro
            # Um byte adiante do começo da linha cortada, que nenhuma outra linha usa: no mesmo lugar, a
            # telemetria ficaria com o texto cortado que já tem.
            lugar = self._leitura.linhas[retorno].inicio + 1 + ordem
            originais.append(Original(lugar, self._ts(retorno), texto, "retorno"))
        elif retorno is not None:
            originais.append(self._original(retorno, "retorno"))
        for item in itens:
            campos: dict[str, Any] = {"sessao": item.sessao} if item.sessao else {}
            sinal = self._somar(
                n, "chamada", chave + item.sufixo, item.sobre,
                {
                    "ato": item.ato, "argumento": item.argumento, "ferramenta": ferramenta,
                    "lote_id": chave if item.lote_n is not None else None, "lote_n": item.lote_n,
                },
                etapa=chave, linhas=(n,) if retorno is None else (n, retorno),
                originais=tuple(originais), versao=_VERSAO_COM_RETORNO_INTEIRO if inteiro else None,
                **(campos | {"etapa_mae": mensagem}),
            )
            self._ultima_chamada.append((n, sinal.sinal_id))

    def _somar_envio(self, n: int, obj: dict[str, Any], vistos: set[str]) -> None:
        anexo = _pedido_na_fila(obj)
        if anexo is not None:
            bruto = anexo.get("prompt")
            blocos = _blocos({"message": {"content": bruto}})
            envio = str(anexo.get("source_uuid") or obj.get("uuid"))
        else:
            blocos = _blocos(obj)
            envio = str(obj.get("promptId") or obj.get("uuid"))
        if envio in vistos:
            envio = str(obj.get("uuid"))
        vistos.add(envio)
        colagens: list[str] = []

        def marcar(casou: re.Match[str]) -> str:
            colagens.append(casou.group(2))
            quebras = casou.group(2).count("\n")
            return f"[Pasted text #{len(colagens)} +{quebras} lines]"

        texto = _RE_COLAGEM.sub(marcar, _texto(blocos)).strip()
        fala = Fala(
            cliente=CLIENTE, conversa=self._conversa, envio=envio, texto=texto or "[imagem]",
            colagens=tuple(c for c in colagens if c.strip()),
            lugar=f"{self._lugar}@{self._leitura.linhas[n].inicio}",
        )
        # Sem linha original: a fala fica só no balde, e o sinal leva a chave dela.
        self._somar(n, "envio", envio, SOBRE_POSTO, {}, linhas=(n,), fala=fala)

    def somar_agente(self, *, acabou: bool, parada: bool) -> None:
        """O começo do agente na primeira parte e o fim dele quando o arquivo acabou.

        O agente parado à espera de ferramenta caiu, e a execução que cai fica só com o começo.
        """
        agente = self._agente
        ate = self._leitura.confirmadas
        mensagens = [m for m in self._leitura.mensagens.values() if m.linhas[0] < ate]
        if agente is None or not mensagens:
            return
        comeco = agente.comecou_em
        dados = {"passo": agente.tipo, "modelo": mensagens[-1].corpos[-1].get("model")}
        if comeco is None:
            primeira = mensagens[0].linhas[0]
            comeco = self._ts(primeira)
            self._somar(primeira, "execucao", f"{agente.agente_id}:inicio", SOBRE_POSTO, {**dados, "fase": "inicio"})
        if acabou or (parada and mensagens[-1].parada not in _ESPERA_FERRAMENTA):
            ultima = mensagens[-1].linhas[-1]
            duracao = int((self._ts(ultima) - comeco).total_seconds() * 1000)
            self._somar(
                ultima, "execucao", f"{agente.agente_id}:fim", SOBRE_POSTO,
                {**dados, "fase": "fim", "dur_ms": max(0, duracao), "motivo_parada": mensagens[-1].parada},
            )


def _ler_cauda(dados: bytes, inicio: int) -> list[Linha]:
    """O pedaço final sem quebra de linha, que na conversa parada não se completa mais."""
    corte = dados.rfind(b"\n") + 1
    cauda = dados[corte:]
    if not cauda:
        return []
    return [replace(linha, fim=linha.fim - 1) for linha in separar_linhas(cauda + b"\n", inicio + corte, "timestamp")]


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
    agente: Agente | None = None,
    ate_o_fim: bool = False,
    forcar: bool = False,
) -> Traducao:
    """Traduz a parte e diz até que linha não há mensagem nem chamada em aberto.

    `ate_o_fim` diz que a parte alcança o fim do arquivo; `forcar` confirma tudo o que veio, para a
    mensagem maior que o teto da parte não parar a conversa. A parte que chega ao fim com a última linha
    anterior a `limite` também se confirma inteira.
    """
    linhas = separar_linhas(dados, inicio, "timestamp")
    cauda = _ler_cauda(dados, inicio) if ate_o_fim else []
    ultimo = next((linha.ts for linha in reversed([*linhas, *cauda]) if linha.ts is not None), None)
    parada = ate_o_fim and ultimo is not None and ultimo < limite
    if parada:
        linhas += cauda
    acabou = ate_o_fim and agente is not None and agente.terminou
    leitura = _Leitura(
        linhas, contexto, agente, ao_lado,
        conversa=conversa, limite=limite, acabou=acabou, forcar=forcar or parada,
    )
    tradutor = _Tradutor(leitura, contexto, conversa, lugar, release, agente)
    tradutor.traduzir()
    tradutor.somar_agente(acabou=acabou and leitura.confirmadas == len(linhas), parada=parada)
    usados = tuple(nome for nome, n in leitura.ao_lado.items() if n < leitura.confirmadas)
    return Traducao(linhas, leitura.confirmadas, tradutor.sinais, usados)


def instante_da_parte(dados: bytes, inicio: int, campo: str) -> datetime | None:
    """Instante da primeira linha datada da parte."""
    return next((linha.ts for linha in separar_linhas(dados, inicio, campo) if linha.ts is not None), None)


def primeiro_instante(dados: bytes) -> datetime | None:
    """Instante da primeira resposta da parte, que diz em que ponto da conversa o agente começou."""
    for linha in separar_linhas(dados, 0, "timestamp"):
        if linha.ts is not None and (linha.obj or {}).get("type") == "assistant":
            return linha.ts
    return None
