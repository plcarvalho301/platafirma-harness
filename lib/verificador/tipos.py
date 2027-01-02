"""tipos — estruturas imutáveis de fronteira e protocolos do componente verificador (card #4941)."""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, Protocol, runtime_checkable

VERSAO_CONTRATO = 1
PRAZO_PADRAO_S = 60.0
PRAZO_PADRAO_MS = 60_000
PRAZO_PADRAO_TESTE_S = 300.0
SERVICO_LINT = "servico:verbos:lint"
SERVICO_OLARIA = "servico:olaria:olaria"
ALVO_CATALOGO = "catalogo"
# Um gabarito por nível da ontologia, na ordem em que os resultados saem sem --regua.
GABARITOS_ONTOLOGIA: tuple[str, ...] = (
    "gabarito:ontologia-integridade",
    "gabarito:ontologia-percurso",
    "gabarito:ontologia-fidelidade",
)
SERVICO_EXECUTOR_TESTES = "servico:verbos:executor-de-testes"
SERVICO_OPS = "servico:verbos:ops"
SERVICO_SEG = "servico:verbos:seguranca"
SERVICO_ACERVO = "servico:verbos:acervo"
SERVICO_TAREFAS = "servico:verbos:tarefas"
SERVICO_VISUAL = "servico:verbos:visual"
MOTOR_SUITE_TESTES = "motor:harness:suite-de-testes"
REGUA_DECLARADO = "checklist:declarado"
REGUA_ALCANCE = "checklist:alcance"
REGUA_PDP = "checklist:pdp"
REGUA_SESSAO_ORFA = "checklist:sessao-orfa"
REGUA_ANTIPADROES_ACERVO = "gabarito:antipadroes-do-acervo"
REGUA_ACERVO = "checklist:acervo"
REGUA_COPIA = "checklist:copia"
REGUA_MARCAS_PT_BR = "gabarito:marcas-pt-br"
REGUA_PROSA_REGISTRO = "gabarito:prosa-registro"
REGUA_PROSA_AMBIENTE = "gabarito:prosa-ambiente"
REGUA_CONFERIR_DIAGRAMAS = "gabarito:conferir-diagramas"
REGUA_CONFERIR_TELAS_BANCADA = "gabarito:conferir-telas-bancada"
REGUA_CONFERIR_TELAS_PRODUCAO = "gabarito:conferir-telas-producao"
REGUAS_VISUAL_TELAS = frozenset(
    {REGUA_CONFERIR_TELAS_BANCADA, REGUA_CONFERIR_TELAS_PRODUCAO}
)
LARGURAS_VISUAIS_TELA = frozenset({1440, 390})
TEMAS_VISUAIS_TELA = frozenset({"claro", "escuro"})
ESTADOS_VISUAIS_TELA = frozenset({"cheio", "vazio", "carregando", "erro", "velho"})
DIMENSOES_RECORTE_VISUAL = frozenset({"largura", "tema", "estado", "exemplo", "subvista"})
TETO_COMBINACOES_RECORTE_VISUAL = 8
SUBVISTAS_RASTREADOR = ("quadros", "card", "balde", "hierarquia", "hierarquia-sem-card")
ROTAS_SUBVISTA_CASA: Mapping[str, str] = MappingProxyType(
    {
        "inicio": "/",
        "catalogo": "/catalogo",
        "resultados": "/busca?frase=restri%C3%A7%C3%A3o+sem+base",
        "fichario": "/fichas",
        "desfechos": "/desfechos",
        "delegacoes": "/delegacoes",
        "painel-da-cadeirinha": "/delegacoes/operador-do-fichario",
        "situacao": "/ficha/situacao:falta-algo",
    }
)
SUBVISTAS_CASA = tuple(ROTAS_SUBVISTA_CASA)
ROTAS_SUBVISTA_LOUSA: Mapping[str, str] = MappingProxyType(
    {
        "cadeiras": "/lousa/",
        "persona": "/lousa/design?aba=persona",
        "chapeu": "/lousa/design?aba=chapeu",
        "cultura": "/lousa/design?aba=cultura",
        "cartas": "/lousa/design?aba=cartas",
        "diagramas": "/lousa/diagramas",
    }
)
SUBVISTAS_LOUSA = tuple(ROTAS_SUBVISTA_LOUSA)
SUBVISTAS_FIGURAS = ("figura", "diagrama")
SUBVISTAS_POR_TELA: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "tela:rastreador": SUBVISTAS_RASTREADOR,
        "tela:lousa": SUBVISTAS_LOUSA,
        "tela:casa": SUBVISTAS_CASA,
        "tela:figuras": SUBVISTAS_FIGURAS,
    }
)
TELAS_SUBVISTA_OBRIGATORIA = frozenset({"tela:rastreador"})
TELAS_COM_EXEMPLO = frozenset({"tela:hub"})
EXEMPLOS_FIXOS_HUB = frozenset({"layout", "index"})
TELAS_VISUAIS_COBERTAS = frozenset(
    {
        "tela:hub",
        "tela:lousa",
        "tela:figuras",
        "tela:rastreador",
        "tela:casa",
    }
)
ORDEM_ESTADOS_VISUAIS_TELA = ("cheio", "vazio", "carregando", "erro", "velho")
ESTADOS_POR_TELA: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "tela:hub": ("cheio", "erro"),
        "tela:lousa": ORDEM_ESTADOS_VISUAIS_TELA,
        "tela:casa": ORDEM_ESTADOS_VISUAIS_TELA,
        "tela:figuras": ("cheio", "carregando", "erro", "velho"),
        "tela:rastreador": ORDEM_ESTADOS_VISUAIS_TELA,
    }
)
ESTADOS_POR_EXEMPLO_HUB: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "pf-regiao": ORDEM_ESTADOS_VISUAIS_TELA,
    }
)
CLASSE_PROSA_INLINE = "prosa"
CHAVE_PROSA_INLINE = "prosa:inline"
CLASSE_FIGURA_INLINE = "figura"
CHAVE_FIGURA_INLINE = "figura:inline"
CLASSES_VISUAL = frozenset({"figura", "diagrama", "tela"})
INTENTOS_PROSA = frozenset({"entender", "conferir", "fazer", "escolher"})
DENSIDADES_PROSA = frozenset({"enxuta", "corrente", "desenvolvida", "exaustiva"})
LINGUAS_PROSA = frozenset({"leigo", "praticante", "especialista", "maquina"})
DENSIDADE_PADRAO_CASA = "corrente"
LINGUA_PADRAO_CASA = "praticante"
SLUGS_GABARITO_PROSA_NOMINAIS = frozenset(
    {
        "marcas-pt-br",
        "comportamento",
        "verbete-conceito",
        "redacao-normativa",
        "card",
    }
)
PREFIXO_GABARITO_CODIGO = "codigo-"
SLUGS_GABARITO_FAMILIA_CODIGO = frozenset(
    {
        "contrato-de-interface",
        "desenho-do-componente",
    }
)


FORMAS_ITENS = frozenset({"gabarito", "checklist"})
PREFIXOS_REGUA_ITENS: tuple[str, ...] = ("gabarito:", "checklist:")


def eh_chave_regua_codigo(chave: str) -> bool:
    """Reconhece réguas da família de código, contrato de interface ou desenho do componente."""
    if not chave.startswith(PREFIXOS_REGUA_ITENS):
        return False
    slug = chave.split(":", 1)[1].strip()
    return slug in SLUGS_GABARITO_FAMILIA_CODIGO or slug.startswith(PREFIXO_GABARITO_CODIGO)

FormaQuesito = Literal["gabarito", "checklist", "teste", "bateria", "regra-direta"]
PlanoVerificacao = Literal["construcao", "producao", "externo"]
SeveridadeApontamento = Literal["bloqueante", "aviso"]
ResultadoVeredito = Literal["sim", "nao", "nao-sei"]
ConstatacaoVeredito = Literal["conforme", "divergente", "inconclusivo"]
ModoVeredito = Literal["enquadrou", "ponderou"]
MetodoVeredito = Literal["deterministico", "probabilistico"]

FORMAS_QUESITO = frozenset({"gabarito", "checklist", "teste", "bateria", "regra-direta"})
FORMAS_VERIFICACAO = frozenset({"gabarito", "checklist", "teste", "bateria", "suite", "regra-direta"})
REGUAS_SUITE_CANONICAS = frozenset({"suite:regressivo", "suite:sincronizacao", "suite:subida"})
PLANOS_VERIFICACAO = frozenset({"construcao", "producao", "externo"})
SEVERIDADES_APONTAMENTO = frozenset({"bloqueante", "aviso"})
RESULTADOS_VEREDITO = frozenset({"sim", "nao", "nao-sei"})
CONSTATACOES_VEREDITO = frozenset({"conforme", "divergente", "inconclusivo"})
MODOS_VEREDITO = frozenset({"enquadrou", "ponderou"})
METODOS_VEREDITO = frozenset({"deterministico", "probabilistico"})

CLASSES_PRODUCAO_HOST = frozenset({"agenda", "units", "ambiente", "ingress", "rotina"})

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
        "armario",
        "tunel",
    }
)
CLASSES_PRODUCAO_SEG = CLASSES_PRODUCAO_COLECAO_SEG | frozenset({"alcance", "casco"})
CLASSES_PRODUCAO_SEG_DECLARADO = frozenset(
    {"politica", "identidade", "casco", "isolacao", "segredo", "armario", "tunel"}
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
        "armario": REGUA_DECLARADO,
        "tunel": REGUA_DECLARADO,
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
        "doc",
        "fenomeno",
        "ficha",
        "figura",
        "checklist",
        "fluxo-de-valor",
        "gabarito",
        "habilidade",
        "instrucao",
        "missao",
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
# Classes cujo conteúdo não é documento da casa: a prosa delas não se confere pela chave em `casa`.
CLASSES_SEM_DOCUMENTO_DA_CASA = frozenset(
    {"card", "repositorio", "release", "acervo", "copia", "obra"}
)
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


_RE_EXEMPLO_PF = re.compile(r"^pf-[a-z0-9][a-z0-9-]*$")
_TODAS_SUBVISTAS_TELA = frozenset(
    subvista for subvistas in SUBVISTAS_POR_TELA.values() for subvista in subvistas
)


def exemplo_visual_valido(valor: str) -> bool:
    """Informa se `valor` pertence ao vocabulário fechado de exemplos em `tela:hub`."""
    return valor in EXEMPLOS_FIXOS_HUB or bool(_RE_EXEMPLO_PF.fullmatch(valor))


def estados_aplicaveis_tela(alvo: str, exemplos: Sequence[str] = ()) -> tuple[str, ...]:
    """Devolve a tupla ordenada de estados habilitados para `alvo` e `exemplos`."""
    if alvo not in TELAS_VISUAIS_COBERTAS:
        return ()
    if alvo == "tela:hub" and exemplos:
        comuns: set[str] | None = None
        for ex in exemplos:
            permitidos = set(ESTADOS_POR_EXEMPLO_HUB.get(ex, ("cheio",)))
            comuns = permitidos if comuns is None else (comuns & permitidos)
        if not comuns:
            return ()
        return tuple(e for e in ORDEM_ESTADOS_VISUAIS_TELA if e in comuns)
    return ESTADOS_POR_TELA.get(alvo, ())


@dataclass(frozen=True, slots=True)
class RecorteVisual:
    """Recorte explícito e imutável dos gabaritos visuais de telas (card #5199)."""

    larguras: tuple[int, ...]
    temas: tuple[str, ...]
    estados: tuple[str, ...]
    exemplos: tuple[str, ...] = ()
    subvistas: tuple[str, ...] = ()
    combinacoes: int = 0

    def __post_init__(self) -> None:
        if not self.larguras:
            raise ValueError("RecorteVisual.larguras não pode ser vazio")
        if not self.temas:
            raise ValueError("RecorteVisual.temas não pode ser vazio")
        if not self.estados:
            raise ValueError("RecorteVisual.estados não pode ser vazio")
        for largura in self.larguras:
            if largura not in LARGURAS_VISUAIS_TELA:
                raise ValueError(f"RecorteVisual.largura inválida: {largura!r}")
        for tema in self.temas:
            if tema not in TEMAS_VISUAIS_TELA:
                raise ValueError(f"RecorteVisual.tema inválido: {tema!r}")
        for estado in self.estados:
            if estado not in ESTADOS_VISUAIS_TELA:
                raise ValueError(f"RecorteVisual.estado inválido: {estado!r}")
        for exemplo in self.exemplos:
            if not exemplo_visual_valido(exemplo):
                raise ValueError(f"RecorteVisual.exemplo inválido: {exemplo!r}")
        for subvista in self.subvistas:
            if subvista not in _TODAS_SUBVISTAS_TELA:
                raise ValueError(f"RecorteVisual.subvista inválida: {subvista!r}")
        calculado = self.contar_combinacoes(1)
        if self.combinacoes <= 0:
            object.__setattr__(self, "combinacoes", calculado)
        elif self.combinacoes < calculado:
            raise ValueError(
                "RecorteVisual.combinacoes não pode ser menor que o produto do recorte"
            )

    def contar_combinacoes(self, qtd_alvos: int = 1) -> int:
        alvos = max(1, int(qtd_alvos))
        fator_ex = max(1, len(self.exemplos))
        fator_sub = max(1, len(self.subvistas))
        return alvos * len(self.larguras) * len(self.temas) * len(self.estados) * fator_ex * fator_sub

    def assinatura(self) -> str:
        partes = [
            "largura=" + ",".join(str(x) for x in self.larguras),
            "tema=" + ",".join(self.temas),
            "estado=" + ",".join(self.estados),
        ]
        if self.exemplos:
            partes.append("exemplo=" + ",".join(self.exemplos))
        if self.subvistas:
            partes.append("subvista=" + ",".join(self.subvistas))
        return ";".join(partes)

    def como_dict(self) -> dict[str, Any]:
        dados: dict[str, Any] = {
            "larguras": list(self.larguras),
            "temas": list(self.temas),
            "estados": list(self.estados),
            "combinacoes": self.combinacoes,
        }
        if self.exemplos:
            dados["exemplos"] = list(self.exemplos)
        if self.subvistas:
            dados["subvistas"] = list(self.subvistas)
        return dados


@dataclass(frozen=True, slots=True)
class ContextoVerificacao:
    """Contexto imutável da chamada no processo do verificador (sem estado externo)."""

    verbo: str
    sujeito: str
    sujeito_jwt: bytes | None = None
    pedido_id: str = ""
    sessao_id: str | None = None
    prazo_restante_ms: int = PRAZO_PADRAO_MS

    def __post_init__(self) -> None:
        if not self.verbo or not self.verbo.strip():
            raise ValueError("ContextoVerificacao.verbo não pode ser vazio")
        if self.prazo_restante_ms <= 0:
            raise ValueError("ContextoVerificacao.prazo_restante_ms deve ser positivo")


@dataclass(frozen=True, slots=True)
class PedidoVerificacao:
    """Pedido imutável convertido na borda a partir de `<verbo> verificar …`."""

    verbo: str
    substrato: str | None = None
    alvos: tuple[str, ...] = ()
    reguas: tuple[str, ...] = ()
    como_json: bool = False
    prazo_s: float = PRAZO_PADRAO_S
    revisao: str | None = None
    sha: str | None = None
    card: str | None = None
    sha_main: str | None = None
    servido: str | None = None
    com_avisos: bool = False
    com_gabarito_movel: bool = False
    com_laudo: bool = False
    com_juiz: bool = False
    pedido_laudo: str | None = None
    com_verboso: bool = False
    quesito: str | None = None
    alvo: str = ""
    conteudo_ensaio: bytes | None = None
    orcamento_guarda_ms: int | None = None
    classe_prosa: str | None = None
    densidade: str | None = None
    intento: str | None = None
    lingua: str | None = None
    recorte: RecorteVisual | None = None
    contexto: ContextoVerificacao | None = None

    def __post_init__(self) -> None:
        if self.orcamento_guarda_ms is not None and self.orcamento_guarda_ms <= 0:
            raise ValueError("PedidoVerificacao.orcamento_guarda_ms deve ser positivo")
        if self.prazo_s <= 0:
            raise ValueError("PedidoVerificacao.prazo_s deve ser positivo")
        if self.alvo and not self.alvos:
            object.__setattr__(self, "alvos", (self.alvo,))
        elif self.alvos and not self.alvo:
            object.__setattr__(self, "alvo", self.alvos[0])
        if self.quesito and not self.reguas:
            object.__setattr__(self, "reguas", (self.quesito,))
        elif len(self.reguas) == 1 and self.quesito is None:
            object.__setattr__(self, "quesito", self.reguas[0])


@dataclass(frozen=True, slots=True)
class QuesitoResolvido:
    """Quesito resolvido da Olaria no vocabulário canônico (`trata-de`, `apoia-se-em`)."""

    chave: str
    versao: str
    forma: FormaQuesito
    trata_de: tuple[str, ...] = ()
    contra_o_que: PlanoVerificacao = "construcao"
    apoia_se_em: str | None = None
    verifica: tuple[str, ...] = ()
    marca_catraca: str | None = None
    itens: tuple[str, ...] = ()
    taxa_corte: float | None = None
    margem: float | None = None
    amostra_minima: int = 1

    def __post_init__(self) -> None:
        if not self.chave or not self.chave.strip():
            raise ValueError("QuesitoResolvido.chave não pode ser vazio")
        if not self.versao or not self.versao.strip():
            raise ValueError("QuesitoResolvido.versao não pode ser vazio")
        if self.forma not in FORMAS_QUESITO:
            raise ValueError(f"QuesitoResolvido.forma inválida: {self.forma!r}")
        if self.contra_o_que not in PLANOS_VERIFICACAO:
            raise ValueError(f"QuesitoResolvido.contra_o_que inválido: {self.contra_o_que!r}")
        if self.amostra_minima < 1:
            raise ValueError("QuesitoResolvido.amostra_minima deve ser >= 1")
        if self.margem is not None and self.margem < 0:
            raise ValueError("QuesitoResolvido.margem não pode ser negativa")


@dataclass(frozen=True, slots=True)
class AlvoColhido:
    """Retrato imutável do alvo colhido no passo 4, entregue ao julgador sem I/O."""

    chave_canonica: str
    classe: str
    plano: PlanoVerificacao
    retrato_colhido: str
    dados: object = None

    def __post_init__(self) -> None:
        if not self.chave_canonica or not self.chave_canonica.strip():
            raise ValueError("AlvoColhido.chave_canonica não pode ser vazio")
        if not self.classe or not self.classe.strip():
            raise ValueError("AlvoColhido.classe não pode ser vazio")
        if self.plano not in PLANOS_VERIFICACAO:
            raise ValueError(f"AlvoColhido.plano inválido: {self.plano!r}")
        if not self.retrato_colhido or not self.retrato_colhido.strip():
            raise ValueError("AlvoColhido.retrato_colhido não pode ser vazio")


@dataclass(frozen=True, slots=True)
class PacoteVisualColhido:
    """Pacote imutável colhido no passo 4 para conferência visual nos dois planos (card #5200)."""

    plano: PlanoVerificacao
    alvo: str
    retrato_base: str
    dir_taipa: Path
    cabecalhos_conf: Path | None = None
    dir_tela: Path | None = None
    dir_servidor_telas: Path | None = None
    dir_exemplo: Path | None = None
    arq_hub_html: Path | None = None
    exemplos_html: Mapping[str, Path] = field(default_factory=dict)
    digests: Mapping[str, str] = field(default_factory=dict)
    origem: str = ""
    card: str = ""
    sujeito: str = ""
    raiz_bancada: Path | None = None
    sondas_estado_cheio: Mapping[str, Any] = field(default_factory=dict)

    def retrato_com_recorte(self, recorte: RecorteVisual | None) -> str:
        """Combina `retrato_base` com a assinatura do recorte visual para chave canônica."""
        base = self.retrato_base.strip() or "vigente"
        if recorte is None:
            return base
        assinatura = recorte.assinatura()
        return base if assinatura in base else f"{base};{assinatura}"

    def como_dict(self) -> dict[str, Any]:
        return {
            "plano": self.plano,
            "alvo": self.alvo,
            "retrato_base": self.retrato_base,
            "origem": self.origem,
            "card": self.card or None,
            "digests": dict(self.digests),
            "cabecalhos_conf": str(self.cabecalhos_conf) if self.cabecalhos_conf else None,
            "arq_hub_html": str(self.arq_hub_html) if self.arq_hub_html else None,
            "sujeito": self.sujeito or None,
            "exemplos": sorted(self.exemplos_html.keys()),
            "sondas_estado_cheio": dict(self.sondas_estado_cheio),
        }


@dataclass(frozen=True, slots=True)
class AlvoVerificado:
    """Alvo resolvido no plano `construcao` pronto para o serviço que julga (legado em transição)."""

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
    fluxo: str = ""
    fluxo_versao: str = ""
    intento: str = ""
    densidade: str = ""
    lingua: str = ""
    recorte: RecorteVisual | None = None
    pacote_visual: PacoteVisualColhido | None = None


@dataclass(frozen=True, slots=True)
class ReguaFicha:
    """Metadados normativos de uma ficha de verificação (`gabarito`, `checklist`, `teste` ou `bateria`)."""

    chave: str
    forma: str
    sobre: tuple[str, ...] = ()
    contra_o_que: str = "construcao"
    garantido_por: str | None = None
    versao: str = "1"
    itens: tuple[str, ...] = ()
    verifica: str | None = None

    @property
    def trata_de(self) -> tuple[str, ...]:
        return self.sobre

    @property
    def apoia_se_em(self) -> str | None:
        return self.garantido_por

    def como_quesito_resolvido(self) -> QuesitoResolvido:
        forma_norm: FormaQuesito = (
            self.forma if self.forma in FORMAS_QUESITO else "gabarito"  # type: ignore[assignment]
        )
        plano_norm: PlanoVerificacao = (
            self.contra_o_que
            if self.contra_o_que in PLANOS_VERIFICACAO
            else "construcao"  # type: ignore[assignment]
        )
        verifica_tup = (self.verifica,) if self.verifica else ()
        return QuesitoResolvido(
            chave=self.chave,
            versao=self.versao or "1",
            forma=forma_norm,
            trata_de=self.sobre,
            contra_o_que=plano_norm,
            apoia_se_em=self.garantido_por,
            verifica=verifica_tup,
            itens=self.itens,
        )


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
    lugar: str
    exigencia: str
    severidade: SeveridadeApontamento
    cura: str
    alvo: str = ""
    bloco: str = ""

    def __post_init__(self) -> None:
        if self.severidade not in SEVERIDADES_APONTAMENTO:
            raise ValueError(f"Apontamento.severidade inválida: {self.severidade!r}")

    def como_dict(self) -> dict[str, str]:
        dados = {
            "item": self.item,
            "lugar": self.lugar,
            "exigencia": self.exigencia,
            "severidade": self.severidade,
            "cura": self.cura,
        }
        if self.alvo:
            dados["alvo"] = self.alvo
        if self.bloco:
            dados["bloco"] = self.bloco
        return dados


@dataclass(frozen=True, slots=True)
class NaoJulgado:
    """Item fora do alcance determinístico devolvido para persona ou juiz por modelo."""

    item: str
    motivo: str = "fora do alcance do julgador deterministico"

    def como_dict(self) -> dict[str, str]:
        return {"item": self.item, "motivo": self.motivo}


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
class ResultadoJulgamento:
    """Saída pura devolvida por um julgador (`JulgadorProtocol`) antes do passo 6 (Fecho)."""

    servico: str
    versao_servico: str
    apontamentos: tuple[Apontamento, ...] = ()
    nao_julgados: tuple[NaoJulgado, ...] = ()
    abstencoes_bloqueantes: tuple[str, ...] = ()
    casos_total: int = 0
    casos_passaram: int = 0
    casos_falharam: int = 0
    casos_quarentena: int = 0
    regra_permitiu: bool | None = None
    duracao_ms: int | None = None
    paciencia_esgotada: bool = False
    causa: str = ""
    medida: Mapping[str, Any] | None = None
    marca_catraca: MarcaCatraca | None = None
    modo: ModoVeredito = "enquadrou"
    metodo: MetodoVeredito = "deterministico"
    contexto: str = ""
    servido: Mapping[str, Any] | None = None


@runtime_checkable
class JulgadorProtocol(Protocol):
    """Protocolo único dos serviços julgadores despachados por `apoia-se-em` (cálculo puro)."""

    def julgar(self, quesito: QuesitoResolvido, alvo: AlvoColhido) -> ResultadoJulgamento: ...


@dataclass(frozen=True, slots=True)
class VereditoItem:
    """Veredito individual de um alvo ou ficha inspecionada."""

    alvo: str
    resultado: str
    constatacao: str | None
    apontamentos: tuple[Apontamento, ...] = ()
    modo: str = "enquadrou"
    quesito: str = ""
    chave: str = ""
    motor: str = ""
    versao_servico: str = ""
    versao_regua: str = ""
    nao_julgados: tuple[str | NaoJulgado, ...] = ()
    marca_catraca: MarcaCatraca | None = None
    contexto: str = ""
    metodo: str = "deterministico"
    reutilizavel: bool | None = None
    motivo_sem_reuso: str = ""
    servido: Mapping[str, Any] | None = None
    retrato_colhido: str = ""
    gabaritos_executados: tuple[str, ...] = ()
    avisos_antigos_fora: int = 0
    aviso_recorte: str = ""
    formato_blocos: bool = False
    lado: str = ""

    def __post_init__(self) -> None:
        if self.resultado not in RESULTADOS_VEREDITO:
            raise ValueError(f"VereditoItem.resultado inválido: {self.resultado!r}")
        if self.constatacao is not None and self.constatacao not in CONSTATACOES_VEREDITO:
            raise ValueError(f"VereditoItem.constatacao inválida: {self.constatacao!r}")

    def como_dict(self) -> dict[str, Any]:
        dados: dict[str, Any] = {
            "alvo": self.alvo,
            "resultado": self.resultado,
            "constatacao": self.constatacao,
            "apontamentos": [a.como_dict() for a in self.apontamentos],
        }
        if self.lado:
            dados["lado"] = self.lado
        if self.chave:
            dados["chave"] = self.chave
        if self.retrato_colhido:
            dados["retrato_colhido"] = self.retrato_colhido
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
    """Objeto contratual devolvido na saída 0 pelo verificador (ato:verificar)."""

    versao_contrato: int
    resultado: str
    constatacao: str | None
    modo: str
    quesito: str | tuple[str, ...]
    chave: str
    motor: str
    itens: tuple[VereditoItem, ...] = ()
    apontamentos: tuple[Apontamento, ...] = ()
    nao_julgados: tuple[str | NaoJulgado, ...] = ()
    marca_catraca: MarcaCatraca | None = None
    metodo: str = "deterministico"
    versao_quesito: str = ""
    servico: str = ""
    versao_servico: str = ""
    alvo: str = ""
    retrato_colhido: str = ""
    hora: str = ""
    causa: str = ""
    medida: Mapping[str, Any] | None = None
    evento_publicado: bool = False
    motivo_nao_publicacao: str | None = None
    pedido_id: str = ""
    sessao_id: str | None = None
    gabaritos_executados: tuple[str, ...] = ()
    avisos_antigos_fora: int = 0
    aviso_recorte: str = ""
    formato_blocos: bool = False

    def __post_init__(self) -> None:
        if self.resultado not in RESULTADOS_VEREDITO:
            raise ValueError(f"VereditoEmitido.resultado inválido: {self.resultado!r}")
        if self.constatacao is not None and self.constatacao not in CONSTATACOES_VEREDITO:
            raise ValueError(f"VereditoEmitido.constatacao inválida: {self.constatacao!r}")
        if self.modo not in MODOS_VEREDITO:
            raise ValueError(f"VereditoEmitido.modo inválido: {self.modo!r}")
        if self.metodo not in METODOS_VEREDITO:
            raise ValueError(f"VereditoEmitido.metodo inválido: {self.metodo!r}")
        if not self.servico and self.motor:
            object.__setattr__(self, "servico", self.motor)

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
            "metodo": self.metodo,
            "quesito": quesito_val,
            "versao_quesito": self.versao_quesito,
            "servico": self.servico or self.motor,
            "versao_servico": self.versao_servico,
            "alvo": self.alvo or (self.itens[0].alvo if self.itens else ""),
            "retrato_colhido": self.retrato_colhido,
            "chave": self.chave,
            "hora": self.hora,
            "causa": self.causa,
            "evento_publicado": self.evento_publicado,
            "motivo_nao_publicacao": self.motivo_nao_publicacao,
            "pedido_id": self.pedido_id,
            "sessao_id": self.sessao_id,
            "motor": self.motor or self.servico,
        }
        if self.marca_catraca is not None:
            veredito_obj["marca_catraca"] = self.marca_catraca.como_dict()
        if self.medida is not None:
            veredito_obj["medida"] = dict(self.medida)
        if self.formato_blocos:
            veredito_obj["gabaritos_executados"] = list(self.gabaritos_executados)
            veredito_obj["avisos_antigos_fora"] = self.avisos_antigos_fora
            if self.aviso_recorte:
                veredito_obj["aviso_recorte"] = self.aviso_recorte
        nao_julgados_list = [
            nj.como_dict() if isinstance(nj, NaoJulgado) else {"item": str(nj), "motivo": "nao-julgado"}
            for nj in self.nao_julgados
        ]
        dados: dict[str, Any] = {
            "versao_contrato": self.versao_contrato,
            "veredito": veredito_obj,
            "itens": [item.como_dict() for item in self.itens],
            "apontamentos": [a.como_dict() for a in self.apontamentos],
            "nao_julgados": nao_julgados_list,
        }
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

    def reguas_padrao(self, classe: str) -> tuple[str, ...]: ...

    def reguas_candidatas(self, classe: str) -> tuple[str, ...]: ...

    def classes_do_nivel_card(self, nivel: str) -> tuple[str, ...]: ...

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
    executor_motor_frases: Callable[..., Any] | None = None
    executor_isolado: Callable[[Path, list[str]], Mapping[str, Any]] | None = None
    delegador_suite: DelegadorSuite | None = None
    leitor_arvore: Callable[[str, str | None], AlvoVerificado | None] | None = None
    gravador_contexto: Any | None = None
    relogio: Callable[[], date] | None = None
    sujeito: str | None = None
    sessao: str | None = None
    prazo_s: float = PRAZO_PADRAO_S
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
    julgadores: Mapping[str, JulgadorProtocol] | None = None
    publicador_fila: Callable[[Mapping[str, Any], float], None] | None = None
    cliente_leitor: Any | None = None
    sondas_host: Any | None = None
    coletor_externo: Callable[[str, int], tuple[str, object]] | None = None

    @property
    def ambiente_chave(self) -> str:
        """Identificador `<host>/<stack>` usado na chave do julgamento."""
        return f"{self.host}/{self.stack}"
