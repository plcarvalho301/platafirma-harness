"""prosa — detectores mecânicos objetivos de estilo e marcas de máquina (`gabarito:marcas-pt-br`).

Julga apenas os critérios objetivos e determinísticos de `gabarito:marcas-pt-br` em severidade
`aviso` (nunca bloqueante). Critérios subjetivos (clareza, voz, intercalação longa, trio forçado,
sinônimo ciclado, falso «de X a Y», passiva sem agente e fonte vaga) ficam para leitura na skill
`prosa` e voltam declarados em `nao_julgados`.
"""
from __future__ import annotations

import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .lista import resolver_lista
from .resultado import Apontamento

CHAVE_LISTA = "marcas-pt-br"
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
_EMOJIS_CANONICOS = frozenset({"🔵", "🟡", "🔑", "⚖", "✅", "⚠", "▪", "▸", "►"})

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
        nome="anúncio do que vem ou resto de conversa",
        padrao=re.compile(
            r"\b(?:vamos mergulhar|vamos explorar|sem mais delongas|"
            r"aqui está o que você precisa saber|segue abaixo|espero que ajude|"
            r"como assistente de ia|como modelo de linguagem)\b",
            re.IGNORECASE,
        ),
        cura="Comece direto pela matéria, sem anúncio nem resto de conversa.",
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
    _RegraProsa(
        codigo="M44",
        nome="resto de máquina",
        padrao=re.compile(
            r"(?:\[(?:inserir|preencher|TODO|FIXME)[^\]]*\]|\b(?:TODO|FIXME):|utm_source=|<nome>)",
            re.IGNORECASE,
        ),
        cura="Remova o marcador de rascunho ou parâmetro de rastreamento antes de gravar.",
        usa_linha_crua=True,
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


def julgar_texto_prosa(texto: str, arquivo: str = "stdin") -> list[Apontamento]:
    """Aplica os detectores mecânicos de `gabarito:marcas-pt-br` sobre um texto em prosa."""
    achados: list[Apontamento] = []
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
        if stripped.startswith(("|", "[^", "<!--")):
            continue
        achados.extend(_julgar_linha(arquivo, num, linha))
    return achados


def _arquivos_markdown(raiz: Path, alvo: Optional[str]) -> list[str]:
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


def verificar_prosa_regua(
    raiz: Path | str,
    alvo: Optional[str] = None,
    *,
    texto: Optional[str] = None,
    lista: Optional[Mapping[str, Any]] = None,
    nome_alvo: Optional[str] = None,
) -> tuple[list[Apontamento], str, int, tuple[str, ...]]:
    """Executa detectores objetivos de `gabarito:marcas-pt-br` sobre texto inline ou `.md`."""
    regua = lista if lista is not None else resolver_lista(CHAVE_LISTA, especies=ESPECIES_REGUA)
    rev = int(regua.get("rev", 1)) if isinstance(regua, Mapping) else 1
    if texto is not None:
        return (
            julgar_texto_prosa(texto, arquivo=nome_alvo or alvo or "stdin"),
            CHAVE_LISTA,
            rev,
            CRITERIOS_SUBJETIVOS_PROSA,
        )
    raiz_path = Path(raiz)
    if alvo and (raiz_path / alvo).is_file():
        conteudo = (raiz_path / alvo).read_text(encoding="utf-8", errors="replace")
        return (
            julgar_texto_prosa(conteudo, arquivo=nome_alvo or alvo),
            CHAVE_LISTA,
            rev,
            CRITERIOS_SUBJETIVOS_PROSA,
        )
    apontamentos: list[Apontamento] = []
    for rel in _arquivos_markdown(raiz_path, alvo):
        try:
            conteudo = (raiz_path / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        apontamentos.extend(julgar_texto_prosa(conteudo, arquivo=rel))
    return apontamentos, CHAVE_LISTA, rev, CRITERIOS_SUBJETIVOS_PROSA


def verificar_prosa(
    raiz: Path | str,
    alvo: Optional[str] = None,
    *,
    texto: Optional[str] = None,
    lista: Optional[Mapping[str, Any]] = None,
    nome_alvo: Optional[str] = None,
) -> tuple[list[Apontamento], str, Optional[int]]:
    """Interface compatível com o executável `bin/lint`."""
    apontamentos, chave, rev, _ = verificar_prosa_regua(
        raiz,
        alvo,
        texto=texto,
        lista=lista,
        nome_alvo=nome_alvo,
    )
    return apontamentos, chave, rev
