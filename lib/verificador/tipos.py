"""tipos — estruturas imutáveis de fronteira e protocolos do componente verificador (card #4454)."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol

VERSAO_CONTRATO = 1
PRAZO_PADRAO_S = 60.0
PRAZO_PADRAO_TESTE_S = 300.0
SERVICO_LINT = "servico:harness:lint"
SERVICO_OLARIA = "olaria:olaria"
CHAVE_GABARITO_ONTOLOGIA = "gabarito:framework-da-ontologia"
SERVICO_EXECUTOR_TESTES = "servico:harness:executor-de-testes"
SERVICO_OPS = "servico:harness:ops"
SERVICO_SEG = "servico:harness:seguranca"
SERVICO_ACERVO = "servico:harness:acervo"
SERVICO_TAREFAS = "servico:harness:tarefas"
SERVICO_VISUAL = "servico:harness:visual"
MOTOR_SUITE_TESTES = "motor:harness:suite-de-testes"
REGUA_DECLARADO = "gabarito:declarado"
REGUA_ALCANCE = "gabarito:alcance"
REGUA_PDP = "gabarito:pdp"
REGUA_SESSAO_ORFA = "gabarito:sessao-orfa"
REGUA_FORMA_DE_CARD = "gabarito:forma-de-card"
REGUA_ANTIPADROES_DISCOVERY = "gabarito:antipadroes-de-discovery"
REGUA_ESTADO_CARD_COMMIT = "gabarito:estado-de-card-contra-commit"
REGUA_ANTIPADROES_ACERVO = "gabarito:antipadroes-do-acervo"
REGUA_ACERVO = "gabarito:acervo"
REGUA_COPIA = "gabarito:copia"
REGUA_MARCAS_PT_BR = "gabarito:marcas-pt-br"
REGUA_CONFERIR_DIAGRAMAS = "gabarito:conferir-diagramas"
CLASSE_PROSA_INLINE = "prosa"
CHAVE_PROSA_INLINE = "prosa:inline"
CLASSE_FIGURA_INLINE = "figura"
CHAVE_FIGURA_INLINE = "figura:inline"
CLASSES_VISUAL = frozenset({"figura", "diagrama", "tela"})
REGUAS_PADRAO_CARD = (
    REGUA_FORMA_DE_CARD,
    REGUA_ANTIPADROES_DISCOVERY,
    REGUA_ESTADO_CARD_COMMIT,
)

FORMAS_VERIFICACAO = frozenset({"gabarito", "teste", "bateria", "suite"})
REGUAS_SUITE_CANONICAS = frozenset({"suite:regressivo", "suite:sincronizacao", "suite:subida"})
PLANOS_VERIFICACAO = frozenset({"construcao", "producao"})
CLASSES_PRODUCAO_HOST = frozenset({"agenda", "units", "ambiente", "ingress", "automacao"})

CLASSES_PRODUCAO_COLECAO_OPS = frozenset(
    {
        "servico",
        "verbo",
        "skill",
        "jobs",
        "unit",
        "procedencia",
        "ferramental",
        "dependencias",
        "front",
    }
)
CLASSES_PRODUCAO_OPS = CLASSES_PRODUCAO_COLECAO_OPS | frozenset({"stack", "release"})
CLASSES_PRODUCAO_COLECAO_SEG = frozenset(
    {
        "pdp",
        "sessao-orfa",
        "politica",
        "identidade",
        "isolacao",
        "segredo",
    }
)
CLASSES_PRODUCAO_SEG = CLASSES_PRODUCAO_COLECAO_SEG | frozenset({"alcance", "casco"})
CLASSES_PRODUCAO_SEG_DECLARADO = frozenset(
    {"politica", "identidade", "casco", "isolacao", "segredo"}
)
REGUAS_PADRAO_SEG: Mapping[str, str] = MappingProxyType(
    {
        "alcance": REGUA_ALCANCE,
        "pdp": REGUA_PDP,
        "sessao-orfa": REGUA_SESSAO_ORFA,
        "politica": REGUA_DECLARADO,
        "identidade": REGUA_DECLARADO,
        "casco": REGUA_DECLARADO,
        "isolacao": REGUA_DECLARADO,
        "segredo": REGUA_DECLARADO,
    }
)
CLASSES_PRODUCAO_COLECAO_ACERVO = frozenset({"acervo", "copia"})
CLASSES_PRODUCAO_ACERVO = CLASSES_PRODUCAO_COLECAO_ACERVO
SUBSTRATOS_COPIA_VALIDOS = frozenset({"*", "balde", "banco", "indice"})
REGUAS_PADRAO_ACERVO: Mapping[str, str] = MappingProxyType(
    {
        "acervo": REGUA_ACERVO,
        "copia": REGUA_COPIA,
        "obra": REGUA_ANTIPADROES_ACERVO,
    }
)
CLASSES_ONTOLOGIA_CASA = frozenset(
    {
        "shape",
        "capacidade",
        "estrato",
        "casa",
        "ciclo",
        "conceito",
        "contrato",
        "design-system",
        "dicionario",
        "diretriz",
        "fenomeno",
        "ficha",
        "figura",
        "fluxo-de-valor",
        "gabarito",
        "habilidade",
        "instrucao",
        "laco",
        "missao",
        "modulo",
        "observacao",
        "parada",
        "politica",
        "procedimento",
        "processo",
        "tipo-de-ligacao",
        "verificacao",
        "vinculo",
        "diagrama",
    }
)
CLASSES_PROSA_ALVO = frozenset({CLASSE_PROSA_INLINE, "repositorio", "produto"}) | CLASSES_ONTOLOGIA_CASA
SLUGS_LINT_DETECTORES_EXTRA = frozenset(
    {
        "fossil",
        "repo",
        "superficie",
        "arranque",
        "commit",
        "vocabulario",
        "alcance",
        "chapeu",
        "testes",
    }
)


@dataclass(frozen=True, slots=True)
class PedidoVerificacao:
    """Pedido imutável convertido na borda a partir de `<verbo> verificar …`."""

    verbo: str
    substrato: str | None
    alvos: tuple[str, ...]
    reguas: tuple[str, ...]
    como_json: bool = False
    prazo_s: float = 60.0
    revisao: str | None = None
    sha: str | None = None
    card: str | None = None
    sha_main: str | None = None
    servido: str | None = None
    com_avisos: bool = False
    com_gabarito_movel: bool = False


@dataclass(frozen=True, slots=True)
class AlvoVerificado:
    """Alvo resolvido no plano `construcao` pronto para o serviço que julga."""

    chave: str
    classe: str
    slug: str
    versao: str = "head"
    raiz: Path | None = None
    caminho: str | None = None
    texto: str | None = None
    familia: str = ""
    card: str = ""
    sha: str = ""
    sha_main: str = ""
    sha_anterior: str = ""


@dataclass(frozen=True, slots=True)
class ReguaFicha:
    """Metadados normativos de uma ficha de verificação (`gabarito`, `teste` ou `bateria`)."""

    chave: str
    forma: str
    sobre: tuple[str, ...] = ()
    contra_o_que: str = "construcao"
    garantido_por: str | None = None
    versao: str = "1"
    itens: tuple[str, ...] = ()
    verifica: str | None = None


@dataclass(frozen=True, slots=True)
class ReguaCasada:
    """Conjunto compatível de réguas casadas com a classe de alvo e o serviço que julga."""

    forma: str
    servico: str
    reguas: tuple[ReguaFicha, ...]
    contra_o_que: str = "construcao"

    @property
    def chaves(self) -> tuple[str, ...]:
        return tuple(r.chave for r in self.reguas)


@dataclass(frozen=True, slots=True)
class Apontamento:
    """Achado estruturado emitido por um serviço que julga."""

    item: str
    alvo: str
    lugar: str
    exigencia: str
    severidade: str
    cura: str

    def como_dict(self) -> dict[str, str]:
        return {
            "item": self.item,
            "alvo": self.alvo,
            "lugar": self.lugar,
            "exigencia": self.exigencia,
            "severidade": self.severidade,
            "cura": self.cura,
        }


@dataclass(frozen=True, slots=True)
class MarcaCatraca:
    """Marca da cláusula da catraca gravada no veredito `nao-sei` antes da data de fim."""

    itens: tuple[str, ...]
    data_fim: str

    def como_dict(self) -> dict[str, Any]:
        return {
            "itens": list(self.itens),
            "data_fim": self.data_fim,
        }


@dataclass(frozen=True, slots=True)
class VereditoItem:
    """Veredito individual de um alvo ou ficha inspecionada."""

    alvo: str
    resultado: str
    constatacao: str
    apontamentos: tuple[Apontamento, ...] = ()
    modo: str = "enquadrou"
    quesito: str = ""
    chave: str = ""
    motor: str = ""
    versao_servico: str = ""
    versao_regua: str = ""
    nao_julgados: tuple[str, ...] = ()
    marca_catraca: MarcaCatraca | None = None
    contexto: str = ""
    metodo: str = ""
    reutilizavel: bool | None = None
    motivo_sem_reuso: str = ""
    servido: Mapping[str, Any] | None = None

    def como_dict(self) -> dict[str, Any]:
        dados: dict[str, Any] = {
            "alvo": self.alvo,
            "resultado": self.resultado,
            "constatacao": self.constatacao,
            "apontamentos": [a.como_dict() for a in self.apontamentos],
        }
        if self.chave:
            dados["chave"] = self.chave
        if self.marca_catraca is not None:
            dados["marca_catraca"] = self.marca_catraca.como_dict()
        if self.contexto:
            dados["contexto"] = self.contexto
        if self.metodo:
            dados["metodo"] = self.metodo
        if self.reutilizavel is not None:
            dados["reutilizavel"] = self.reutilizavel
        if self.motivo_sem_reuso:
            dados["motivo_sem_reuso"] = self.motivo_sem_reuso
        if self.servido is not None:
            dados["servido"] = dict(self.servido)
        return dados


@dataclass(frozen=True, slots=True)
class VereditoEmitido:
    """Objeto contratual devolvido na saída 0 pelo verificador."""

    versao_contrato: int
    resultado: str
    constatacao: str
    modo: str
    quesito: str | tuple[str, ...]
    chave: str
    motor: str
    itens: tuple[VereditoItem, ...]
    apontamentos: tuple[Apontamento, ...]
    nao_julgados: tuple[str, ...] = ()
    marca_catraca: MarcaCatraca | None = None

    def como_dict(self) -> dict[str, Any]:
        quesito_val: Any = (
            self.quesito[0]
            if isinstance(self.quesito, tuple) and len(self.quesito) == 1
            else (list(self.quesito) if isinstance(self.quesito, tuple) else self.quesito)
        )
        veredito_obj: dict[str, Any] = {
            "resultado": self.resultado,
            "constatacao": self.constatacao,
            "modo": self.modo,
            "quesito": quesito_val,
            "chave": self.chave,
            "motor": self.motor,
        }
        if self.marca_catraca is not None:
            veredito_obj["marca_catraca"] = self.marca_catraca.como_dict()
        dados: dict[str, Any] = {
            "versao_contrato": self.versao_contrato,
            "veredito": veredito_obj,
            "itens": [item.como_dict() for item in self.itens],
            "apontamentos": [a.como_dict() for a in self.apontamentos],
        }
        if self.nao_julgados:
            dados["nao_julgados"] = list(self.nao_julgados)
        return dados


@dataclass(frozen=True, slots=True)
class VistaVerificar:
    """Espelho local das ligações `aceita` e `alcanca` do bloco `verificar` da vista de alcance."""

    verbos_aceitam: frozenset[str]
    alcance_por_verbo: Mapping[str, frozenset[str]]
    donos_por_classe: Mapping[str, str] = field(default_factory=dict)


class LeitorFichario(Protocol):
    """Interface de leitura do fichário usada por casamento e conteúdos sob retrato único."""

    def ler_regua(self, chave: str) -> ReguaFicha | None: ...

    def regua_padrao(self, classe: str) -> str | None: ...

    def ler_alvo(self, chave: str) -> AlvoVerificado | None: ...

    def linhagem_compativel(self, classe_alvo: str, sobre: Sequence[str]) -> bool: ...


class DelegadorSuite(Protocol):
    """Interface de delegação à suíte de testes que a story #4455 liga ao ato despachar."""

    def despachar_suite(
        self,
        chaves_fichas: Sequence[str],
        arvore: Path,
        *,
        alvo: str,
        prazo_s: float,
    ) -> VereditoEmitido: ...


class ErroVerificacaoParcial(Exception):
    """Recusa na saída 5 que preserva os vereditos individuais das partes já olhadas."""

    def __init__(self, recusa: Any, itens: Sequence[VereditoItem]) -> None:
        super().__init__(getattr(recusa, "cura", "verificação interrompida com parciais"))
        self.recusa = recusa
        self.itens = tuple(itens)


@dataclass(frozen=True, slots=True)
class AmbienteVerificacao:
    """Dependências injetáveis do verificador (sem estado global)."""

    vista: VistaVerificar | None = None
    caminho_vista: Path | None = None
    fichario: LeitorFichario | None = None
    executor_lint: Callable[..., Any] | None = None
    executor_olaria: Callable[..., Any] | None = None
    executor_isolado: Callable[[Path, list[str]], Mapping[str, Any]] | None = None
    delegador_suite: DelegadorSuite | None = None
    leitor_arvore: Callable[[str, str | None], AlvoVerificado | None] | None = None
    gravador_contexto: Any | None = None
    relogio: Callable[[], date] | None = None
    sujeito: str | None = None
    sessao: str | None = None
    prazo_s: float = 60.0
    host: str = "casa"
    stack: str = "harness"
    fichario_lint: Any | None = None
    rastreador: Any | None = None
    git: Any | None = None
    listas_reguas: Mapping[str, Mapping[str, Any]] | None = None
    sonda_entidade: Callable[[str], bool] | None = None
    adaptador_servido: Any | None = None
    topologia: Sequence[Mapping[str, Any]] | None = None
    fichario_producao: Any | None = None

    @property
    def ambiente_chave(self) -> str:
        """Identificador `<host>/<stack>` usado na chave do julgamento."""
        return f"{self.host}/{self.stack}"
