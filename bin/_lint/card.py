"""card — confere um card do rastreador contra dois gabaritos.

- `forma-de-card`: os campos que o fluxo espera no estágio do card (FC1), a cadeira e o
  executor (FC2) e as capacidades (FC10). O que falta em cada estágio quem diz é o rastreador,
  em `campos_em_branco`: o detector não guarda lista de campo nem de estágio.
- `antipadroes-de-discovery`: a legibilidade do corpo de épico, solução e feature (T5, L2 e L3)
  e dos comentários do card (L2 e L3). Tudo sai com a severidade que a ficha declara.

O texto e a cura de cada critério vêm da ficha servida; aqui mora só o detector, por id. O
critério que a ficha traz e nenhum detector mede volta em `nao_medidos`, nunca em silêncio.
"""
from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import yaml

from busca.catalogo_db import ficha_da_chave
from cliente_io.nomes_casa import carregar_secao_das_cadeiras
from cliente_io.retrato import Retrato
from rastreador.cliente import ClienteRastreador, ErroAPI
from rastreador.estagio import STATUS_SEM_CARD

from .resultado import Apontamento

CHAVE_FORMA_DE_CARD = "forma-de-card"
CHAVE_DISCOVERY = "antipadroes-de-discovery"
TIMEOUT_BUSCA = 30
LIMITE_FRASE = 40
CODIGOS_NO_PARENTESES = 2
PAGINA_DE_COMENTARIOS = 100
_NIVEIS_COM_CADEIRA = frozenset({"solucao", "feature", "story"})
_NIVEIS_DE_DISCOVERY = frozenset({"epico", "solucao", "feature"})

Resultado = tuple[list[Apontamento], tuple[str, ...]]


class CardSemResposta(RuntimeError):
    """O rastreador ou a Olaria não respondeu: não há veredito."""


class CardInexistente(LookupError):
    """O rastreador não tem card com a chave pedida."""


# ------------------------------------------------------------------ fontes


def ler_card(cliente: ClienteRastreador, ref: str) -> Mapping[str, Any]:
    """O card inteiro, como `GET /api/itens/<chave>` o devolve."""
    try:
        dados = cliente.obter_item(ref).dados
    except ErroAPI as exc:
        if exc.status in STATUS_SEM_CARD:
            raise CardInexistente(f"o rastreador não tem card com a chave {ref}") from exc
        raise CardSemResposta(f"rastreador não devolveu o card {ref}: {exc}") from exc
    if not isinstance(dados, Mapping):
        raise CardSemResposta(f"rastreador devolveu o card {ref} sem dados")
    return dados


def _rotulos_dos_campos(cliente: ClienteRastreador, fluxo: str) -> dict[str, str]:
    try:
        dados = cliente.obter_fluxos().dados
    except ErroAPI as exc:
        raise CardSemResposta(f"rastreador não devolveu os fluxos: {exc}") from exc
    for item in (dados or {}).get("itens") or ():
        if item.get("fluxo") == fluxo:
            return {str(c.get("campo")): str(c.get("rotulo")) for c in item.get("campos") or ()}
    return {}


def _comentarios(cliente: ClienteRastreador, chave: str) -> Iterator[Mapping[str, Any]]:
    cursor: str | None = None
    while True:
        try:
            dados = cliente.listar_comentarios(
                chave, {"limite": PAGINA_DE_COMENTARIOS, "cursor": cursor}
            ).dados or {}
        except ErroAPI as exc:
            raise CardSemResposta(f"rastreador não devolveu os comentários de {chave}: {exc}") from exc
        yield from dados.get("itens") or ()
        cursor = dados.get("proximo")
        if not cursor:
            return


def _cadeiras_da_casa() -> frozenset[str]:
    try:
        secao = carregar_secao_das_cadeiras()
    except (OSError, RuntimeError, ValueError) as exc:
        raise CardSemResposta(f"fichas de cadeira ilegíveis ({type(exc).__name__})") from exc
    if not secao.cadeiras:
        raise CardSemResposta("nenhuma ficha de cadeira em vigor")
    return frozenset(secao.cadeiras)


def _minimo_de_capacidades() -> int:
    """Mínimo da ligação `toca` que `shape:card` declara na Olaria."""
    busca = Path(__file__).resolve().parent.parent / "busca"
    try:
        proc = subprocess.run(
            [str(busca), "ler", "shape:card"],
            capture_output=True, text=True, timeout=TIMEOUT_BUSCA, check=False,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        raise CardSemResposta(f"leitura de shape:card sem resposta ({type(exc).__name__})") from exc
    if proc.returncode != 0:
        raise CardSemResposta(f"leitura de shape:card saiu {proc.returncode}")
    linhas = proc.stdout.splitlines()[1:]
    fim = next((i for i, ln in enumerate(linhas) if ln.strip() == "--"), len(linhas))
    try:
        doc = yaml.safe_load("\n".join(linhas[:fim])) or {}
    except yaml.YAMLError as exc:
        raise CardSemResposta("shape:card veio em YAML ilegível") from exc
    for classe in doc.get("classes") or ():
        if classe.get("slug") != "card":
            continue
        for restricao in classe.get("restricoes") or ():
            if restricao.get("propriedade") == "toca" and restricao.get("tipo_de_valor") == "ligacao":
                return int(restricao.get("minimo") or 0)
        return 0
    raise CardSemResposta("shape:card ausente na resposta da Olaria")


def _capacidades_sem_ficha(capacidades: list[str]) -> list[str]:
    if not capacidades:
        return []
    try:
        with Retrato(prazo=float(TIMEOUT_BUSCA)) as retrato:
            return [c for c in capacidades if ficha_da_chave(retrato, c) is None]
    except Exception as exc:  # noqa: BLE001 -- toda falha do leitor da Olaria deixa a medida sem resposta
        raise CardSemResposta(f"fichas de capacidade ilegíveis ({type(exc).__name__})") from exc


# ------------------------------------------------------------------ forma de card


def _fc1_campos(card: Mapping[str, Any], cliente: ClienteRastreador) -> list[str]:
    em_branco = [str(c) for c in card.get("campos_em_branco") or ()]
    if not em_branco:
        return []
    rotulos = _rotulos_dos_campos(cliente, str(card.get("fluxo") or ""))
    return [
        f"campo «{rotulos.get(campo, campo)}» em branco, e o fluxo já o espera em {card.get('estado')}"
        for campo in em_branco
    ]


def _fc2_cadeiras(card: Mapping[str, Any], _cliente: ClienteRastreador) -> list[str]:
    nivel = str(card.get("nivel") or "")
    if nivel not in _NIVEIS_COM_CADEIRA:
        return []
    cadeiras = _cadeiras_da_casa()
    achados = []
    for campo in ("cadeira", "executor") if nivel == "story" else ("cadeira",):
        valor = str(card.get(campo) or "").strip()
        if not valor:
            achados.append(f"dado «{campo}» em branco")
        elif valor not in cadeiras:
            achados.append(f"dado «{campo}» traz «{valor}», que não é cadeira da casa")
    return achados


def _fc10_capacidades(card: Mapping[str, Any], _cliente: ClienteRastreador) -> list[str]:
    capacidades = [str(c) for c in card.get("capacidades") or ()]
    minimo = _minimo_de_capacidades()
    achados = [f"capacidade sem ficha no catálogo: {c}" for c in _capacidades_sem_ficha(capacidades)]
    if len(capacidades) < minimo:
        achados.append(f"card com {len(capacidades)} capacidade(s), e o mínimo é {minimo}")
    return achados


DETECTORES_DE_FORMA: Mapping[str, Callable[[Mapping[str, Any], ClienteRastreador], list[str]]] = {
    "FC1": _fc1_campos,
    "FC2": _fc2_cadeiras,
    "FC10": _fc10_capacidades,
}


def _itens(lista: Mapping[str, Any]) -> Iterator[tuple[str, str, str]]:
    """(id, severidade, cura) de cada critério da ficha."""
    for item in lista.get("itens") or ():
        cid = str(item.get("id") or "").strip()
        if cid:
            bloqueia = str(item.get("severidade") or "").strip().lower() == "bloqueante"
            yield cid, "bloqueante" if bloqueia else "aviso", str(item.get("cura") or "").strip()


def verificar_forma_de_card(
    card: Mapping[str, Any], lista: Mapping[str, Any], *, cliente: ClienteRastreador
) -> Resultado:
    """Aplica os critérios de `gabarito:forma-de-card` que têm detector."""
    apontamentos: list[Apontamento] = []
    nao_medidos: list[str] = []
    for cid, severidade, cura in _itens(lista):
        detector = DETECTORES_DE_FORMA.get(cid)
        if detector is None:
            nao_medidos.append(cid)
            continue
        apontamentos += [
            Apontamento(str(card.get("chave")), 1, f"{cid} {frase}", cura, severidade=severidade, id=cid)
            for frase in detector(card, cliente)
        ]
    return apontamentos, tuple(nao_medidos)


# ------------------------------------------------------------------ antipadrões de discovery

Trecho = tuple[str, int, str]  # (onde, linha, texto como se lê)

_RE_LINK_ALVO = re.compile(r"\]\([^)]*\)")
_RE_URL = re.compile(r"https?://\S+")
_RE_CODIGO = re.compile(r"#\d+|\b(?:arq|org|ont|dt):\d+")
_RE_ITEM_DE_LISTA = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
_INSTRUCAO_TECNICA = (
    (re.compile(r"\b[\w.-]+@[\w./-]+"), "repo@"),
    (re.compile(r"`[^`]+`"), "identificador entre crases"),
    (re.compile(r"(?<![\w/])(?:[\w.-]+/)+[\w.-]+\.\w{1,5}\b"), "caminho de arquivo"),
)


def _prosa(onde: str, texto: str) -> Iterator[Trecho]:
    """Linhas de prosa do texto: bloco de código e tabela têm forma própria e ficam de fora."""
    cerca = False
    for numero, linha in enumerate(texto.splitlines(), 1):
        limpa = linha.strip()
        if limpa.startswith("```"):
            cerca = not cerca
        elif limpa and not cerca and not limpa.startswith("|"):
            yield onde, numero, _RE_URL.sub("", _RE_LINK_ALVO.sub("]", linha))


def _t5(texto: str) -> str | None:
    for padrao, nome in _INSTRUCAO_TECNICA:
        achado = padrao.search(texto)
        if achado:
            return f"{nome} «{achado.group(0)}»"
    return None


def _l2(texto: str) -> str | None:
    maior = max((len(f.split()) for f in re.split(r"(?<=[.!?])\s+", texto.strip())), default=0)
    return f"frase de {maior} palavras" if maior > LIMITE_FRASE else None


def _l3(texto: str) -> str | None:
    for grupo in re.findall(r"\(([^()]*)\)", texto):
        if len(_RE_CODIGO.findall(grupo)) >= CODIGOS_NO_PARENTESES:
            return f"dois ou mais códigos no mesmo parêntese: «({grupo[:60]})»"
    corpo = _RE_ITEM_DE_LISTA.sub("", texto, count=1)
    if _RE_CODIGO.search(corpo) and not re.search(r"[A-Za-zÀ-ú]{3,}", _RE_CODIGO.sub("", corpo)):
        return "linha só com código, sem o nome do que ele aponta"
    return None


# id → (detector, vale também para comentário)
DETECTORES_DE_DISCOVERY: Mapping[str, tuple[Callable[[str], str | None], bool]] = {
    "T5": (_t5, False),
    "L2": (_l2, True),
    "L3": (_l3, True),
}


def verificar_discovery(
    card: Mapping[str, Any], lista: Mapping[str, Any], *, cliente: ClienteRastreador
) -> Resultado:
    """Aplica os critérios de `gabarito:antipadroes-de-discovery` que têm detector."""
    chave = str(card.get("chave"))
    corpo: list[Trecho] = []
    if card.get("nivel") in _NIVEIS_DE_DISCOVERY:
        for campo in card.get("campos") or ():
            corpo += _prosa(f"{chave}.{campo.get('campo')}", str(campo.get("texto") or ""))
    comentarios: list[Trecho] = []
    for c in _comentarios(cliente, chave):
        comentarios += _prosa(f"comentario:{c.get('numero')}", str(c.get("texto") or ""))

    apontamentos: list[Apontamento] = []
    nao_medidos: list[str] = []
    for cid, severidade, cura in _itens(lista):
        if cid not in DETECTORES_DE_DISCOVERY:
            nao_medidos.append(cid)
            continue
        detector, le_comentario = DETECTORES_DE_DISCOVERY[cid]
        for onde, linha, texto in (*corpo, *comentarios) if le_comentario else corpo:
            achado = detector(texto)
            if achado:
                apontamentos.append(
                    Apontamento(onde, linha, f"{cid} {achado}", cura, severidade=severidade, id=cid)
                )
    return apontamentos, tuple(nao_medidos)
