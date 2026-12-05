"""A consulta ao motor montada pelo verbo, não redigida pela cadeira.

A cadeira diz em uma frase que nomeia o assunto pelo termo do acervo o que precisa saber (a *necessidade*).
O verbo `motor <inst> buscar` monta a pergunta com a necessidade literal (`[necessidade]`) e, havendo
chapéu vestido (PF_CHAPEU), envia o chapéu com cadeira, chapéu e rótulos para eleição na API (#3368).

Se o chapéu estiver em fallback ou sem rótulos, a busca segue sem envio do bloco de chapéu.
O lint avisa com causa e jeito certo, e a busca segue (#4142). O verbo nunca reescreve:
não chama modelo, não traduz, não corrige. A cadeira pode reformular a chamada seguinte.

Só funções puras e leitura de arquivo; sem rede, sem banco. `bin/motor` chama; o teste mede.
"""
from __future__ import annotations

import json
import os
import re
import unicodedata
from pathlib import Path

MAX_ROTULOS = 8

# --- lint ---------------------------------------------------------------------------------------
MIN_PALAVRAS = 4       # abaixo disto não há proporção a medir: «o que é RRF?» passa
PISO_FUNCIONAIS = 0.15  # proporção mínima de palavras funcionais para ter forma de frase

CAUSA_ASSUNTOS = "assuntos em uma chamada"
CAUSA_FRASE = "sem forma de frase"

# Palavras funcionais (artigos, preposições, pronomes, conjunções, auxiliares comuns). Lista fixa,
# sem dependência: o lint mede forma de frase, não entende a língua. Saco de palavras-chave quase
# não as tem; frase tem uma a cada três ou quatro palavras.
FUNCIONAIS_PT = frozenset("""
a o as os um uma uns umas de do da dos das em no na nos nas num numa por pelo pela pelos pelas
para pra com sem sobre entre até ao aos à às e ou mas que se como qual quais quem quando onde
porque porquê é são foi era ser está estão estar tem têm ter há haver vai vão fazer faz pode
podem preciso deve devem não já mais menos muito também só isso isto esse essa esses essas este
esta estes estas aquele aquela nesse nessa neste nesta seu sua seus suas meu minha nosso nossa
eu ele ela nós você me te lhe então ainda depois antes cada todo toda todos todas outro outra
""".split())

FUNCIONAIS_EN = frozenset("""
the a an of in on at to for from by with without about between into and or but if how what which
who whom when where why is are was were be been being do does did has have had can could should
would will may might must not no it its this that these those there their they he she we you your
i my our as than then so also only more most less very each every all other another
""".split())

# O que só uma das línguas tem. «a», «as», «no», «me» existem nas duas e não decidem a língua.
_SO_PT = FUNCIONAIS_PT - FUNCIONAIS_EN
_SO_EN = FUNCIONAIS_EN - FUNCIONAIS_PT

_PALAVRA = re.compile(r"[\wÀ-ÿ]+(?:['’-][\wÀ-ÿ]+)*", re.UNICODE)
_SEPARADOR_ASSUNTOS = re.compile(r";|\s\|\s")

_NUMERAL = {2: "dois", 3: "três", 4: "quatro", 5: "cinco"}


def palavras(texto: str) -> list[str]:
    return _PALAVRA.findall((texto or "").lower())


def proporcao_funcionais(texto: str) -> float:
    """Fração das palavras do texto que são funcionais em pt ou en. Sem palavra, 0."""
    ps = palavras(texto)
    if not ps:
        return 0.0
    return sum(1 for p in ps if p in FUNCIONAIS_PT or p in FUNCIONAIS_EN) / len(ps)


def _lingua(texto: str) -> str | None:
    """«pt», «en» ou None (empate ou nenhuma palavra que decida): pelas funcionais exclusivas."""
    ps = palavras(texto)
    pt = sum(1 for p in ps if p in _SO_PT)
    en = sum(1 for p in ps if p in _SO_EN)
    if pt == en:
        return None
    return "pt" if pt > en else "en"


lingua = _lingua


def lint(texto: str, *args, **kwargs) -> tuple[str, str] | None:
    """None se a necessidade passa; senão `(causa, jeito_certo)`. Nunca reescreve (#3364, #1918).

    (a) vários assuntos separados por `;` ou ` | `;
    (b) quatro ou mais palavras e proporção de funcionais abaixo do piso.
    """
    partes = [p for p in _SEPARADOR_ASSUNTOS.split(texto or "") if p.strip()]
    if len(partes) > 1:
        n = len(partes)
        return (f"{_NUMERAL.get(n, str(n))} {CAUSA_ASSUNTOS}",
                f"uma necessidade por chamada; mande {n} chamadas no mesmo lote")
    ps = palavras(texto)
    if len(ps) >= MIN_PALAVRAS and proporcao_funcionais(texto) < PISO_FUNCIONAIS:
        return (CAUSA_FRASE,
                "escreva a necessidade em frase: o que você precisa saber para o próximo ato")
    return None


def mensagem_de_recusa(causa: str, jeito: str) -> str:
    return f"consulta recusada: {causa}\n  {jeito}"

def mensagem_de_aviso(causa: str, jeito: str) -> str:
    """O lint so avisa (incidente #4142): a busca segue, e a cadeira ve a causa e o jeito."""
    return f"aviso da consulta: {causa} (a busca seguiu)\n  {jeito}"


# --- montagem -----------------------------------------------------------------------------------

def montar(necessidade: str, rotulos=None, *args) -> list[str]:
    """A lista de perguntas (#3364, #3368): apenas a necessidade ([necessidade]).

    Sai a colagem dos oito primeiros rótulos (#3368): o chapéu agora vai como candidato à
    eleição na ontologia, e a lista tem apenas a necessidade literal.
    """
    nec = (necessidade or "").strip()
    return [nec] if nec else []


def montar_com_rotulos(necessidade: str, rotulos=None, *args) -> list[str]:
    """Montagem legada com colagem de rótulos (#3364), mantida para `par_consulta`."""
    if args:
        rotulos = args[0]
    nec = (necessidade or "").strip()
    if not nec:
        return []
    vistos: list[str] = []
    for r in (rotulos or ()):
        if isinstance(r, str) and r.strip() and r.strip() not in vistos:
            vistos.append(r.strip())
    rots = tuple(vistos[:MAX_ROTULOS])
    if not rots:
        return [nec]
    return [nec, f"{nec}. Buscar também: {', '.join(rots)}"]


def consulta(necessidade: str, chapeu: str | None = None, rotulos=None, *,
             lint_desligado: bool = False, **kwargs) -> dict:
    """O bloco `consulta` do corpo da busca: o que a API valida e grava no evento (#3364)."""
    nec = (necessidade or "").strip()
    vistos: list[str] = []
    for r in (rotulos or ()):
        if isinstance(r, str) and r.strip() and r.strip() not in vistos:
            vistos.append(r.strip())
    rots = vistos[:MAX_ROTULOS]
    bloco = {
        "necessidade": nec,
        "chapeu": chapeu or None,
        "rotulos": rots,
        "perguntas": montar(nec, rots),
    }
    if lint_desligado:
        bloco["lint"] = "desligado"
    return bloco


# --- chapéu -------------------------------------------------------------------------------------

def _normalizar_busca(texto: str) -> str:
    nfd = unicodedata.normalize("NFD", texto or "")
    limpo = "".join(c for c in nfd if unicodedata.category(c) != "Mn").casefold()
    return re.sub(r"\s+", " ", limpo).strip()


def _tokens_significativos(texto: str) -> set[str]:
    base = _normalizar_busca(texto)
    return {
        p for p in _PALAVRA.findall(base)
        if len(p) > 2 and p not in FUNCIONAIS_PT and p not in FUNCIONAIS_EN
    }


def _selecionar_rotulos(brutos, necessidade: str | None = None) -> tuple[str, ...]:
    vistos: list[str] = []
    for r in brutos if isinstance(brutos, (list, tuple)) else []:
        if isinstance(r, str) and r.strip() and r.strip() not in vistos:
            vistos.append(r.strip())
    if len(vistos) <= MAX_ROTULOS or not (necessidade or "").strip():
        return tuple(vistos[:MAX_ROTULOS])
    nec_norm = _normalizar_busca(necessidade or "")
    nec_tokens = _tokens_significativos(necessidade or "")

    def _chave(item: tuple[int, str]) -> tuple[int, int, int]:
        idx, rot = item
        rot_norm = _normalizar_busca(rot)
        exato = 0 if (rot_norm and rot_norm in nec_norm) else 1
        sobreposicao = len(_tokens_significativos(rot) & nec_tokens)
        return (exato, -sobreposicao, idx)

    ordenados = [rot for _, rot in sorted(enumerate(vistos), key=_chave)]
    return tuple(ordenados[:MAX_ROTULOS])


def _sessao_ativa(ambiente=None) -> str | None:
    env = ambiente if ambiente is not None else os.environ
    v = (env.get("PF_SESSAO") or env.get("PF_SESSAO_ID") or "").strip()
    return None if v in ("", "-") else v


def copia_chapeu_da_sessao(sessao_id: str | None = None, ambiente=None) -> dict | None:
    """Lê a cópia do chapéu vestido no estado da sessão (`sessao:{<id>}:chapeu`, regra 4596.r24)."""
    sid = (sessao_id or "").strip() or _sessao_ativa(ambiente)
    if not sid or sid == "-":
        return None
    env = ambiente if ambiente is not None else os.environ
    try:
        from cliente_io.lousa import LousaValkey

        host = env.get("MEM_REDIS_HOST")
        porta_raw = env.get("MEM_REDIS_PORT")
        porta = int(porta_raw) if porta_raw else None
        inst_raw = (env.get("PLATAFIRMA_INSTANCIA") or "").strip()
        inst_dir = Path(inst_raw) if inst_raw else None
        lousa = LousaValkey(host=host, porta=porta, instancia_dir=inst_dir)
        copia = lousa.ler_copia_chapeu(sid)
    except Exception:  # noqa: BLE001 — leitura degradada sem travar a busca
        return None
    if copia is None:
        return None
    if hasattr(copia, "como_dict"):
        return copia.como_dict()
    return copia if isinstance(copia, dict) else None


def chapeu_vestido(ambiente=None) -> str | None:
    """PF_CHAPEU ou cópia do chapéu no estado da sessão; None sem chapéu vestido."""
    env = ambiente if ambiente is not None else os.environ
    v = (env.get("PF_CHAPEU") or "").strip()
    if v not in ("", "-"):
        return v
    copia = copia_chapeu_da_sessao(ambiente=env)
    if copia:
        slug = str(copia.get("chapeu") or "").strip()
        if slug and slug != "-":
            return slug
    return None


def rotulos_do_chapeu(
    cadeira: str | None,
    chapeu: str | None,
    raiz=None,
    *,
    sessao_id: str | None = None,
    necessidade: str | None = None,
    ambiente=None,
) -> tuple[str, ...]:
    """Até MAX_ROTULOS rótulos do chapéu vestido: cópia no estado da sessão (4596.r24) ou legado."""
    if raiz is None:
        copia = copia_chapeu_da_sessao(sessao_id=sessao_id, ambiente=ambiente)
        if copia:
            slug_copia = str(copia.get("chapeu") or "").strip()
            if not chapeu or not slug_copia or slug_copia == chapeu:
                selecionados = _selecionar_rotulos(copia.get("conceitos"), necessidade)
                if selecionados:
                    return selecionados
    if not chapeu or not cadeira or cadeira == "-":
        return ()
    env = ambiente if ambiente is not None else os.environ
    if raiz:
        base = Path(raiz)
    else:
        morada = env.get("PF_ABERTURA_DIR")
        if not morada:
            return ()
        base = Path(morada) / "current" / "abertura"
    try:
        with open(base / "rotas-chapeu.json", encoding="utf-8") as f:
            tabela = json.load(f)
        brutos = tabela.get(cadeira, {}).get(chapeu, [])
    except (OSError, ValueError, AttributeError):
        return ()
    return _selecionar_rotulos(brutos, necessidade)
