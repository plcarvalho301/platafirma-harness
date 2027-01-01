"""Motor rodador de bateria (motor:harness:rodador-de-bateria, componente:rodador-de-bateria).

Dispara casos de uma bateria pelo despacho de delegação, guarda os fatos brutos de
cada execução em var/bateria da instância, compara entregas por texto contra o esperado
e fecha o placar por critério usando fechar_bateria.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

SAIDA_OK = 0
SAIDA_DIVERGENTE = 1
SAIDA_USO = 2
SAIDA_DEPENDENCIA = 3
SAIDA_INDETERMINAVEL = 5

ORCAMENTO_PADRAO_S = 540
FOLGA_DISPARO_S = 20
INTERVALO_POLL_S = 4.0
MAX_PARALELO = 32
PARALELO_PADRAO = 12
REPETICOES_PADRAO = 3

LEITORES_VALIDOS: tuple[str, ...] = ("haiku", "helium", "direta")
TIPOS_CASO: tuple[str, ...] = ("lugar-unico", "espalhada", "regra-excecao", "sem-resposta")
TIPOS_FONTE: tuple[str, ...] = ("codigo", "casa", "card", "obra")


class ErroRodador(RuntimeError):
    """Erro base do rodador de bateria com código de saída fechado."""

    def __init__(self, saida: int, codigo: str, mensagem: str) -> None:
        super().__init__(mensagem)
        self.saida = saida
        self.codigo = codigo
        self.mensagem = mensagem


class ErroEntrada(ErroRodador):
    """Bloco de casos ou argumento mal formado: sai 2."""

    def __init__(self, codigo: str, mensagem: str) -> None:
        super().__init__(SAIDA_USO, codigo, mensagem)


class ErroDependencia(ErroRodador):
    """Despacho ou fonte sem resposta, ou cota esgotada: sai 3 sem contar a rodada."""

    def __init__(self, codigo: str, mensagem: str) -> None:
        super().__init__(SAIDA_DEPENDENCIA, codigo, mensagem)


@dataclass(frozen=True, slots=True)
class FonteCaso:
    """Uma fonte declarada num caso da bateria."""

    tipo: str
    identificador: str
    repositorio: str = ""
    caminho: str = ""
    revisao: str = ""
    chave: str = ""

    def descrever_alvo(self) -> str:
        """Texto que o leitor recebe no parâmetro alvo."""
        if self.tipo == "codigo":
            return f"repositorio:{self.repositorio} {self.caminho} revisao {self.revisao}"
        return self.chave or self.identificador


@dataclass(frozen=True, slots=True)
class TrechoEsperado:
    """Um trecho obrigatório do esperado de um caso com resposta."""

    fonte: str
    linhas: tuple[int, ...] = ()
    texto: str | None = None
    descricao: str = ""


@dataclass(frozen=True, slots=True)
class CasoBateria:
    """Um caso individual da bateria com pergunta, fontes e esperado."""

    id: str
    tipo: str
    embolado: bool
    pergunta: str
    fontes: tuple[FonteCaso, ...]
    esperado: tuple[TrechoEsperado, ...]


PAPEIS_TRIPLA: tuple[str, ...] = ("sujeito", "verbo", "objeto")


@dataclass(frozen=True, slots=True)
class CorteCriterio:
    """Parâmetros opcionais de fechamento de um critério em fechar_bateria."""

    nome: str
    taxa_corte: float | None = None
    margem: float | None = None
    amostra_minima: int = 1


@dataclass(frozen=True, slots=True)
class TriplaEsperada:
    """Oração traduzida em sujeito, verbo, objeto e marca de negação."""

    sujeito: str | None = None
    verbo: str | None = None
    objeto: str | None = None
    negada: bool = False

    def elementos(self) -> tuple[tuple[str, str], ...]:
        """Devolve os pares `(papel, valor)` preenchidos nesta tripla."""
        itens: list[tuple[str, str]] = []
        for papel in PAPEIS_TRIPLA:
            valor = getattr(self, papel)
            if valor:
                itens.append((papel, valor))
        if self.negada:
            itens.append(("negada", "sim"))
        return tuple(itens)

    def como_dict(self) -> dict[str, Any]:
        """Serializa a tripla omitindo campos nulos."""
        dados: dict[str, Any] = {}
        for papel in PAPEIS_TRIPLA:
            valor = getattr(self, papel)
            if valor:
                dados[papel] = valor
        if self.negada:
            dados["negada"] = True
        return dados


@dataclass(frozen=True, slots=True)
class ExemploTripla:
    """Frase-exemplo ou negativo contrastivo (triplas vazias) para comparação por sentido."""

    texto: str
    triplas: tuple[TriplaEsperada, ...] = ()


@dataclass(frozen=True, slots=True)
class RegraTripla:
    """Regra determinística (frase literal ou molde) que emite triplas."""

    padrao: str
    triplas: tuple[TriplaEsperada, ...]


@dataclass(frozen=True, slots=True)
class CasoTripla:
    """Caso real da bateria de tradução em triplas sujeito, verbo e objeto."""

    id: str
    fatia: str
    bloco: str
    fala: str
    esperado: tuple[TriplaEsperada, ...] = ()
    linha: int = 0
    negacao: bool = False
    motivo: str = ""


@dataclass(frozen=True, slots=True)
class DefinicaoBateriaTriplas:
    """Definição completa de uma bateria de tradução da fala em triplas."""

    slug: str
    origem: str
    cortes: dict[str, CorteCriterio]
    frases_literais: tuple[RegraTripla, ...]
    moldes: tuple[RegraTripla, ...]
    exemplos_sentido: tuple[ExemploTripla, ...]
    casos: tuple[CasoTripla, ...]


@dataclass(frozen=True, slots=True)
class DefinicaoBateria:
    """Definição completa carregada de um insumo, ficha ou arquivo."""

    slug: str
    origem: str
    casos: tuple[CasoBateria, ...]
    cortes: dict[str, CorteCriterio]


@dataclass(frozen=True, slots=True)
class RegistroExecucao:
    """Fatos brutos de uma rodada de execução guardados em var/bateria."""

    caso_id: str
    repeticao: int
    leitor: str
    execucao_id: str
    estado: str
    desfecho: str
    modelo_slug: str
    modelo_execucao: str
    nivel_raciocinio: str
    executor: str
    conta_pagadora: str
    harness_sha: str
    tokens: dict[str, Any] = field(default_factory=dict)
    custo_usd: float | None = None
    dur_ms: int = 0
    entrega: str = ""
    erro: str = ""
    registrada_em: str = ""

    def como_dict(self) -> dict[str, Any]:
        """Serializa o registro sem nenhum veredito pré-calculado."""
        return {
            "caso_id": self.caso_id,
            "repeticao": self.repeticao,
            "leitor": self.leitor,
            "execucao_id": self.execucao_id,
            "estado": self.estado,
            "desfecho": self.desfecho,
            "modelo_slug": self.modelo_slug,
            "modelo_execucao": self.modelo_execucao,
            "nivel_raciocinio": self.nivel_raciocinio,
            "executor": self.executor,
            "conta_pagadora": self.conta_pagadora,
            "harness_sha": self.harness_sha,
            "tokens": dict(self.tokens),
            "custo_usd": self.custo_usd,
            "dur_ms": self.dur_ms,
            "bytes_entrega": len(self.entrega.encode("utf-8")),
            "entrega": self.entrega,
            "erro": self.erro,
            "registrada_em": self.registrada_em,
        }

    @classmethod
    def de_dict(cls, dados: dict[str, Any]) -> RegistroExecucao:
        """Reconstrói RegistroExecucao a partir do JSON salvo em disco."""
        return cls(
            caso_id=str(dados.get("caso_id") or ""),
            repeticao=int(dados.get("repeticao") or 0),
            leitor=str(dados.get("leitor") or ""),
            execucao_id=str(dados.get("execucao_id") or ""),
            estado=str(dados.get("estado") or ""),
            desfecho=str(dados.get("desfecho") or ""),
            modelo_slug=str(dados.get("modelo_slug") or ""),
            modelo_execucao=str(dados.get("modelo_execucao") or ""),
            nivel_raciocinio=str(dados.get("nivel_raciocinio") or "padrao"),
            executor=str(dados.get("executor") or ""),
            conta_pagadora=str(dados.get("conta_pagadora") or ""),
            harness_sha=str(dados.get("harness_sha") or ""),
            tokens=dict(dados.get("tokens") or {}),
            custo_usd=(
                float(dados["custo_usd"])
                if dados.get("custo_usd") is not None
                else None
            ),
            dur_ms=int(dados.get("dur_ms") or 0),
            entrega=str(dados.get("entrega") or ""),
            erro=str(dados.get("erro") or ""),
            registrada_em=str(dados.get("registrada_em") or ""),
        )


@dataclass(frozen=True, slots=True)
class VereditoRodada:
    """Resultado determinístico calculado na hora para uma única rodada."""

    caso_id: str
    repeticao: int
    execucao_id: str
    criterio_1: bool | None
    criterio_2: bool
    criterio_3: bool | None
    passou: bool
    citou_esperado: bool
    motivos: tuple[str, ...] = ()
