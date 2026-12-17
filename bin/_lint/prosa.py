"""prosa — detectores mecânicos e coleta de critérios de leitura para gabaritos de prosa.

Aplica detectores objetivos de `gabarito:marcas-pt-br` e `gabarito:verbete-conceito` e devolve
os itens de leitura da régua em `nao_julgados` sem acionar modelo local por padrão.
Aceita avaliador de leitura explícito via parâmetro `julgar_leitura` para chamadas internas.
Emite apenas apontamentos em severidade `aviso` (nunca bloqueante).
"""
from __future__ import annotations

import re
import subprocess
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .lista import resolver_lista
from .prosa_leitura import (
    _filtrar_itens_registro,
    _normalizar_registro,
    extrair_itens_leitura,
)
from .resultado import Apontamento

CHAVE_LISTA = "marcas-pt-br"
CHAVE_VERBETE_CONCEITO = "verbete-conceito"
ESPECIES_REGUA = ("gabarito",)
PRAZO_GIT_S = 30
MIN_PALAVRAS_CAIXA_TITULO = 3

CRITERIOS_SUBJETIVOS_PROSA: tuple[str, ...] = (
    "clareza",
    "voz",
    "intercalacao-longa",
    "trio-forcado",
    "sinonimo-ciclado",
    "falso-de-x-a-y",
    "passiva-sem-agente",
    "fonte-vaga",
)


@dataclass(frozen=True, slots=True)
class _RegraProsa:
    codigo: str
    nome: str
    padrao: re.Pattern[str]
    cura: str
    usa_linha_crua: bool = False


_RE_CERCA = re.compile(r"^\s*(?:```|~~~)")
_RE_CABECALHO_META = re.compile(r"^[A-ZÀ-Ú][\wÀ-ú -]{0,28}:\s")
_RE_CODIGO_INLINE = re.compile(r"`[^`]*`")
_RE_LINK_URL = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_RE_ITEM_LISTA = re.compile(r"^\s*(?:[-*+]|\d+[.)]|[a-z][.)])\s+")
_RE_TITULO_MD = re.compile(r"^(#{2,6})\s+(.+?)\s*$")
_RE_PALAVRA_TITULO = re.compile(r"^[A-ZÀ-Ú][a-zà-ú]{2,}$")
_RE_NEGRITO = re.compile(r"\*\*[^*\n]{2,80}\*\*")
_RE_ASPAS_RETAS = re.compile(r'(?<!\w)"([^"\n]{2,80})"(?!\w)')
_RE_ASPAS_CURVAS = re.compile(r"[“”‘’]")
_RE_TRAVESSAO_APOSTO = re.compile(r"\s—\s[^—\n]{2,120}\s—\s")
_RE_TRAVESSAO_SOLTO = re.compile(r"\s—\s")
_RE_EMOJI = re.compile(
    r"[\U0001F300-\U0001FAFF\u2600-\u26FF\u2700-\u27BF]",
)
_EMOJIS_CANONICOS = frozenset({"🔴", "🔵", "🟡", "🔑", "⚖", "🧭", "✅", "⚠", "▪", "▸", "►"})

_REGRAS_LINEARES: tuple[_RegraProsa, ...] = (
    _RegraProsa(
        codigo="M1",
        nome="importância inflada",
        padrao=re.compile(
            r"\b(?:ponto de virada|momento decisivo|papel crucial|papel fundamental|papel central|"
            r"testemunho de|reflete uma tendência maior|no cenário em evolução|deixa uma marca)\b",
            re.IGNORECASE,
        ),
        cura="Diga o fato concreto sem adjetivo de importância inflada.",
    ),
    _RegraProsa(
        codigo="M3",
        nome="gerúndio encadeado de vitrine",
        padrao=re.compile(
            r",\s*(?:destacando|evidenciando|refletindo|simbolizando|garantindo|"
            r"contribuindo para|promovendo|proporcionando|assegurando|possibilitando)\b",
            re.IGNORECASE,
        ),
        cura="Corte o gerúndio pendurado ou afirme a consequência em verbo direto.",
    ),
    _RegraProsa(
        codigo="M4",
        nome="linguagem de vitrine",
        padrao=re.compile(
            r"\b(?:aninhado no coração de|robust[oa]s?|de ponta|exuberantes?|deslumbrantes?|"
            r"renomad[oa]s?|comprometimento com|ostenta[mr]?)\b",
            re.IGNORECASE,
        ),
        cura="Troque o elogio genérico pelo fato medido ou comportamento concreto.",
    ),
    _RegraProsa(
        codigo="M6",
        nome="desafios e perspectivas genéricas",
        padrao=re.compile(
            r"\b(?:apesar dos desafios|desafios e legado|perspectivas futuras|"
            r"segue prosperando|futuro promissor|rumo à excelência)\b",
            re.IGNORECASE,
        ),
        cura="Nomeie o limite concreto atual ou termine no último fato.",
    ),
    _RegraProsa(
        codigo="M7",
        nome="palavra-tique de modelo",
        padrao=re.compile(
            r"\b(?:ademais|outrossim|adicionalmente|notadamente|crucial|cruciais|"
            r"fundamental|fundamentais|abrangentes?|aprimorar|potencializar|mergulhar|"
            r"desvendar|evidenciar|ressaltar|sublinhar|fomentar|tapeçaria|intrincad[oa]s?|"
            r"vale ressaltar|vale destacar|é importante notar|primordia(?:l|is)|panorama)\b",
            re.IGNORECASE,
        ),
        cura="Substitua por palavra comum e direta ou corte o enchimento.",
    ),
    _RegraProsa(
        codigo="M8",
        nome="decalque do inglês ou PT-PT",
        padrao=re.compile(
            r"\b(?:endereça(?:r|ndo|da|do)?|performa(?:r|ndo)?|aplicar para|"
            r"mandatóri[oa]s?|factos?|equipas?|utilizador(?:es|a|as)?|registos?|ecrãs?)\b",
            re.IGNORECASE,
        ),
        cura="Use o termo corrente em português do Brasil (resolver, rodar, obrigatório, equipe, usuário).",
    ),
    _RegraProsa(
        codigo="M9",
        nome="rodeio para fugir de é, são e tem",
        padrao=re.compile(
            r"\b(?:constitui-se em|configura-se como|dispõe de|destaca-se por|serve como)\b",
            re.IGNORECASE,
        ),
        cura="Use verbo direto (é, são, tem).",
    ),
    _RegraProsa(
        codigo="M10",
        nome="ação virada em substantivo",
        padrao=re.compile(
            r"\b(?:realizar a implementação|efetuar a verificação|proceder à análise|"
            r"promover a integração|fazer a validação|realizar a análise|efetuar a consulta)\b",
            re.IGNORECASE,
        ),
        cura="Troque o verbo fraco + substantivo pelo verbo direto (implementar, verificar, analisar, validar).",
    ),
    _RegraProsa(
        codigo="M13",
        nome="construção «não só X, mas Y»",
        padrao=re.compile(
            r"\b(?:não só\b.{1,80}\bmas também|não apenas\b.{1,80}\bmas também|"
            r"não é apenas\b.{1,80},\s*é|mais do que\b.{1,80},\s*é)\b",
            re.IGNORECASE,
        ),
        cura="Afirme direto o que a coisa é, sem contraste teatral.",
    ),
    _RegraProsa(
        codigo="M18",
        nome="frase se comentando ou fingindo revelar verdade",
        padrao=re.compile(
            r"\b(?:no fundo,|o que realmente importa|a questão de fato é|o cerne da questão|"
            r"declarado,\s*não medido|ao que tudo indica)\b",
            re.IGNORECASE,
        ),
        cura="Corte o comentário sobre a frase e diga o fato direto.",
    ),
    _RegraProsa(
        codigo="M19",
        nome="anunciar o que vem",
        padrao=re.compile(
            r"\b(?:vamos mergulhar|vamos explorar|sem mais delongas|"
            r"aqui está o que você precisa saber)\b",
            re.IGNORECASE,
        ),
        cura="Comece pela matéria.",
    ),
    _RegraProsa(
        codigo="M21",
        nome="resumo no fecho",
        padrao=re.compile(
            r"^\s*(?:Em resumo|Em suma|Como vimos|Dessa forma|Concluindo|Em conclusão),",
        ),
        cura="Remova o resumo repetitivo; termine no último fato ou decisão.",
    ),
    _RegraProsa(
        codigo="M29",
        nome="resto de conversa",
        padrao=re.compile(
            r"\b(?:segue abaixo|espero que ajude|como assistente de ia|como modelo de linguagem)\b",
            re.IGNORECASE,
        ),
        cura="Tire a moldura e deixe o conteúdo.",
    ),
    _RegraProsa(
        codigo="M30",
        nome="resto de máquina",
        padrao=re.compile(
            r"(?:\[(?:inserir|preencher|TODO|FIXME)[^\]]*\]|\b(?:TODO|FIXME):|utm_source=|<nome>)",
            re.IGNORECASE,
        ),
        cura="Preencha o lugar, ou tire o marcador e o parâmetro de rastreio.",
        usa_linha_crua=True,
    ),
    _RegraProsa(
        codigo="M33",
        nome="enchimento",
        padrao=re.compile(
            r"\b(?:com o intuito de|devido ao fato de que|faz-se necessário|"
            r"no que tange a|no âmbito de|em virtude de|tendo em vista que|"
            r"a nível de|diante do exposto|cumpre salientar|cabe destacar)\b",
            re.IGNORECASE,
        ),
        cura="Troque por preposição ou verbo curto (para, porque, precisa, sobre).",
    ),
)


def _limpar_linha_prosa(linha: str) -> str:
    sem_codigo = _RE_CODIGO_INLINE.sub(" ", linha)
    return _RE_LINK_URL.sub(r"\1", sem_codigo)


def _checar_caixa_titulo(arquivo: str, num: int, linha: str) -> list[Apontamento]:
    m = _RE_TITULO_MD.match(linha)
    if not m:
        return []
    palavras = m.group(2).split()
    if len(palavras) < MIN_PALAVRAS_CAIXA_TITULO:
        return []
    capitalizadas = [p for p in palavras[1:] if _RE_PALAVRA_TITULO.match(p)]
    if len(capitalizadas) < MIN_PALAVRAS_CAIXA_TITULO - 1:
        return []
    return [
        Apontamento(
            arquivo,
            num,
            f"M40 caixa de título em cabeçalho: «{m.group(2)}»",
            "Use maiúscula só na primeira palavra e em nomes próprios.",
            severidade="aviso",
            id="M40",
        )
    ]


def _checar_cosmeticas(arquivo: str, num: int, limpa: str) -> list[Apontamento]:
    achados: list[Apontamento] = []
    if _RE_ASPAS_CURVAS.search(limpa) or _RE_ASPAS_RETAS.search(limpa):
        achados.append(
            Apontamento(
                arquivo,
                num,
                "M42 aspas curvas ou aspas retas de ênfase em prosa",
                "Use aspas da casa em « » para citação ou menção e corte aspas de ênfase.",
                severidade="aviso",
                id="M42",
            )
        )
    if _RE_TRAVESSAO_APOSTO.search(limpa) or (
        _RE_TRAVESSAO_SOLTO.search(limpa)
        and not _RE_ITEM_LISTA.match(limpa)
        and "," not in limpa.split(" — ", 1)[1]
    ):
        achados.append(
            Apontamento(
                arquivo,
                num,
                "M37 travessão fora de enumeração",
                "Use vírgula ou parêntese fora de enumeração.",
                severidade="aviso",
                id="M37",
            )
        )
    sem_lista = _RE_ITEM_LISTA.sub("", limpa).lstrip()
    for match in _RE_NEGRITO.finditer(sem_lista):
        if match.start() > 0:
            achados.append(
                Apontamento(
                    arquivo,
                    num,
                    f"M38 negrito solto no meio da frase: {match.group(0)}",
                    "Reserve negrito para rótulo inicial de item ou frase-chave de abertura.",
                    severidade="aviso",
                    id="M38",
                )
            )
            break
    emojis = [e for e in _RE_EMOJI.findall(limpa) if e not in _EMOJIS_CANONICOS]
    if emojis:
        achados.append(
            Apontamento(
                arquivo,
                num,
                f"M41 emoji de enfeite em prosa: {''.join(dict.fromkeys(emojis))}",
                "Remova emojis de enfeite; mantenha apenas as marcas canônicas quando caberem.",
                severidade="aviso",
                id="M41",
            )
        )
    return achados


def _julgar_linha(arquivo: str, num: int, linha: str) -> list[Apontamento]:
    achados: list[Apontamento] = []
    limpa = _limpar_linha_prosa(linha)
    for regra in _REGRAS_LINEARES:
        alvo_txt = linha if regra.usa_linha_crua else limpa
        m = regra.padrao.search(alvo_txt)
        if m:
            achados.append(
                Apontamento(
                    arquivo,
                    num,
                    f"{regra.codigo} {regra.nome}: «{m.group(0).strip()}»",
                    regra.cura,
                    severidade="aviso",
                    id=regra.codigo,
                )
            )
    if _RE_TITULO_MD.match(limpa):
        achados.extend(_checar_caixa_titulo(arquivo, num, limpa))
        return achados
    achados.extend(_checar_cosmeticas(arquivo, num, limpa))
    return achados


def _linhas_corpo_prosa(texto: str) -> Iterator[tuple[int, str, str]]:
    """Itera `(num, linha, stripped)` do corpo útil, pulando frontmatter, cercas e cabeçalho."""
    em_cerca = False
    em_frontmatter = False
    no_cabecalho = True
    for num, linha in enumerate(texto.splitlines(), start=1):
        stripped = linha.strip()
        if num == 1 and stripped == "---":
            em_frontmatter = True
            continue
        if em_frontmatter:
            if stripped == "---":
                em_frontmatter = False
            continue
        if _RE_CERCA.match(linha):
            em_cerca = not em_cerca
            continue
        if em_cerca or not stripped:
            continue
        if no_cabecalho:
            if stripped.startswith("# ") or _RE_CABECALHO_META.match(stripped):
                continue
            no_cabecalho = False
        yield num, linha, stripped


def julgar_texto_prosa(texto: str, arquivo: str = "stdin") -> list[Apontamento]:
    """Aplica os detectores mecânicos de `gabarito:marcas-pt-br` sobre um texto em prosa."""
    achados: list[Apontamento] = []
    for num, linha, stripped in _linhas_corpo_prosa(texto):
        if stripped.startswith(("|", "[^", "<!--")):
            continue
        achados.extend(_julgar_linha(arquivo, num, linha))
    return achados


def _arquivos_markdown(raiz: Path, alvo: str | None) -> list[str]:
    proc = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=raiz,
        capture_output=True,
        text=True,
        timeout=PRAZO_GIT_S,
        check=False,
    )
    todos = [x for x in proc.stdout.split("\0") if x] if proc.returncode == 0 else []
    mds = [x for x in todos if x.lower().endswith(".md")]
    if not alvo:
        return mds
    norm = alvo.rstrip("/")
    return [x for x in mds if x == norm or x.startswith(norm + "/")]


_RE_VC2_TERMO_CASA = re.compile(
    r"\b(?:Olaria|PlataFirma|cadeira|lousa|fita|card|shape|verbo)\b",
    re.IGNORECASE,
)
_RE_VC2_CHAVE_CASA = re.compile(
    r"\b(?:shape|gabarito|procedimento|politica|capacidade|habilidade|cadeira|persona|"
    r"servico|componente|verbo|ato|card|turno|instancia|referencia|instrucao|missao|"
    r"laco|estrato|conceito|gatilho):[a-z0-9][a-z0-9:-]*\b",
    re.IGNORECASE,
)
_RE_VC4_CONTRASTE = re.compile(r"^##\s+O que parece .+? e não é\?\s*$", re.IGNORECASE)
_RE_VC5_CASO = re.compile(r"^##\s+Um caso\b", re.IGNORECASE)
_RE_VC6_CITACAO = re.compile(
    r"(?:\[\d+\]|\([A-ZÀ-Ú][^()\n]{1,40},\s*(?:19|20)\d{2}[a-z]?\)|"
    r"\b(?:segundo|conforme)\s+[A-ZÀ-Ú][\wÀ-ú.-]+(?:\s+[A-ZÀ-Ú][\wÀ-ú.-]+){0,3}\b)",
)


def _checar_linha_verbete(
    arquivo: str,
    num: int,
    linha: str,
    *,
    antes_secao: bool,
) -> list[Apontamento]:
    achados: list[Apontamento] = []
    limpa = _limpar_linha_prosa(linha)
    m_vc2 = _RE_VC2_CHAVE_CASA.search(linha) or _RE_VC2_TERMO_CASA.search(limpa)
    if m_vc2:
        achados.append(
            Apontamento(
                arquivo,
                num,
                f"VC2 menção a peça ou chave interna da casa: «{m_vc2.group(0)}»",
                "Reescreva o trecho para valer em qualquer organização que tenha as mesmas obras, sem citar a casa.",
                severidade="aviso",
                id="VC2",
            )
        )
    if antes_secao:
        m_vc6 = _RE_VC6_CITACAO.search(limpa)
        if m_vc6:
            achados.append(
                Apontamento(
                    arquivo,
                    num,
                    f"VC6 citação de obra ou lastro no meio da abertura: «{m_vc6.group(0)}»",
                    "Retire a citação da abertura; as obras que lastreiam o conceito ficam na ficha.",
                    severidade="aviso",
                    id="VC6",
                )
            )
    return achados


def julgar_texto_verbete(texto: str, arquivo: str = "stdin") -> list[Apontamento]:
    """Aplica os detectores literais VC2 a VC6 de `gabarito:verbete-conceito` em aviso."""
    achados: list[Apontamento] = []
    primeiro_visto = False
    antes_secao = True
    tem_contraste = False
    tem_caso = False

    for num, linha, stripped in _linhas_corpo_prosa(texto):
        if not primeiro_visto:
            primeiro_visto = True
            if stripped.startswith("## "):
                achados.append(
                    Apontamento(
                        arquivo,
                        num,
                        f"VC3 abertura precedida de título de seção: «{stripped}»",
                        "Remova o título da abertura para o texto começar direto pelo primeiro parágrafo.",
                        severidade="aviso",
                        id="VC3",
                    )
                )
        if stripped.startswith("## "):
            antes_secao = False
            tem_contraste = tem_contraste or bool(_RE_VC4_CONTRASTE.match(stripped))
            tem_caso = tem_caso or bool(_RE_VC5_CASO.match(stripped))
            continue
        if stripped.startswith(("|", "[^", "<!--")):
            continue
        achados.extend(_checar_linha_verbete(arquivo, num, linha, antes_secao=antes_secao))

    if not tem_contraste:
        achados.append(
            Apontamento(
                arquivo,
                1,
                "VC4 ausência da seção de contraste com o vizinho que se confunde",
                "Inclua a seção «O que parece <nome> e não é?» com o vizinho mais confuso e o que separa os dois.",
                severidade="aviso",
                id="VC4",
            )
        )
    if not tem_caso:
        achados.append(
            Apontamento(
                arquivo,
                1,
                "VC5 ausência da seção de caso concreto",
                "Inclua a seção «Um caso» com uma situação concreta do campo que mostre o conceito em ação.",
                severidade="aviso",
                id="VC5",
            )
        )
    return achados


@dataclass(frozen=True, slots=True)
class _PlanoProsa:
    slug: str
    regua: Mapping[str, Any] | None
    fn_leitura: Callable[..., tuple[list[Apontamento], tuple[str, ...]]] | None


def _detectores_mecanicos_prosa(slug: str, conteudo: str, arquivo: str) -> list[Apontamento]:
    if slug == CHAVE_LISTA:
        return julgar_texto_prosa(conteudo, arquivo=arquivo)
    if slug == CHAVE_VERBETE_CONCEITO:
        return julgar_texto_verbete(conteudo, arquivo=arquivo)
    return []


def _itens_leitura_nao_julgados(
    regua: Mapping[str, Any],
    registro: Mapping[str, str] | None,
) -> tuple[str, ...]:
    reg_norm = _normalizar_registro(registro)
    itens = _filtrar_itens_registro(extrair_itens_leitura(regua), regua, reg_norm)
    saida: list[str] = []
    for item in itens:
        if item.id not in saida:
            saida.append(item.id)
    return tuple(saida)


def _julgar_conteudo_prosa(
    conteudo: str,
    arquivo: str,
    plano: _PlanoProsa,
    *,
    prazo_s: float | None,
    registro: Mapping[str, str] | None = None,
) -> tuple[list[Apontamento], tuple[str, ...]]:
    apontamentos = _detectores_mecanicos_prosa(plano.slug, conteudo, arquivo)
    if plano.regua is None:
        nao_julgados = CRITERIOS_SUBJETIVOS_PROSA if plano.slug == CHAVE_LISTA else ()
    elif plano.fn_leitura is None:
        nao_julgados = _itens_leitura_nao_julgados(plano.regua, registro)
    else:
        kwargs_leitura: dict[str, Any] = {"arquivo": arquivo, "prazo_s": prazo_s}
        if registro:
            kwargs_leitura["registro"] = registro
        aps_leitura, nao_julgados = plano.fn_leitura(conteudo, plano.regua, **kwargs_leitura)
        apontamentos.extend(aps_leitura)
    garantidos = [
        Apontamento(a.arquivo, a.linha, a.o_que_fere, a.cura, severidade="aviso", id=a.id)
        if a.severidade != "aviso"
        else a
        for a in apontamentos
    ]
    return garantidos, nao_julgados


def verificar_prosa_regua(  # noqa: PLR0913 -- argumentos opcionais preservam compatibilidade de contrato
    raiz: Path | str,
    alvo: str | None = None,
    *,
    texto: str | None = None,
    lista: Mapping[str, Any] | None = None,
    nome_alvo: str | None = None,
    chave_regua: str | None = None,
    prazo_s: float | None = None,
    registro: Mapping[str, str] | None = None,
    julgar_leitura: Callable[..., tuple[list[Apontamento], tuple[str, ...]]] | None = None,
) -> tuple[list[Apontamento], str, int, tuple[str, ...]]:
    """Executa detectores objetivos e lista critérios de leitura de qualquer gabarito de prosa."""
    bruta = (chave_regua or (str(lista.get("id") or "") if isinstance(lista, Mapping) else "") or CHAVE_LISTA).strip()
    slug = bruta.removeprefix("gabarito:").strip() or CHAVE_LISTA
    regua = lista if lista is not None else resolver_lista(slug, especies=ESPECIES_REGUA)
    rev = int(regua.get("rev", 1)) if isinstance(regua, Mapping) else 1
    plano = _PlanoProsa(
        slug=slug,
        regua=regua,
        fn_leitura=julgar_leitura,
    )
    if texto is not None:
        aps, nao_julgados = _julgar_conteudo_prosa(
            texto, nome_alvo or alvo or "stdin", plano, prazo_s=prazo_s, registro=registro
        )
        return aps, slug, rev, nao_julgados
    raiz_path = Path(raiz)
    if alvo:
        try:
            conteudo = (raiz_path / alvo).read_text(encoding="utf-8", errors="replace")
        except OSError:
            conteudo = None
        if conteudo is not None:
            aps, nao_julgados = _julgar_conteudo_prosa(
                conteudo, nome_alvo or alvo, plano, prazo_s=prazo_s, registro=registro
            )
            return aps, slug, rev, nao_julgados
    fim = time.monotonic() + prazo_s if prazo_s is not None else None
    apontamentos: list[Apontamento] = []
    nao_julgados_acum: list[str] = []
    for rel in _arquivos_markdown(raiz_path, alvo):
        try:
            conteudo = (raiz_path / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        restante = max(0.0, fim - time.monotonic()) if fim is not None else None
        aps, njs = _julgar_conteudo_prosa(conteudo, rel, plano, prazo_s=restante, registro=registro)
        apontamentos.extend(aps)
        for nj in njs:
            if nj not in nao_julgados_acum:
                nao_julgados_acum.append(nj)
    return apontamentos, slug, rev, tuple(nao_julgados_acum)


def verificar_prosa(
    raiz: Path | str,
    alvo: str | None = None,
    *,
    texto: str | None = None,
    lista: Mapping[str, Any] | None = None,
    nome_alvo: str | None = None,
) -> tuple[list[Apontamento], str, int | None]:
    """Interface compatível com o executável `bin/lint`."""
    apontamentos, chave, rev, _ = verificar_prosa_regua(
        raiz,
        alvo,
        texto=texto,
        lista=lista,
        nome_alvo=nome_alvo,
    )
    return apontamentos, chave, rev
