"""Monta a frase que liga cada capacidade aos fluxos de valor e ciclos.

A capacidade não age: quem age é a persona, que percebe o gatilho e dispara a instrução,
que chama o verbo, que concretiza a capacidade. Este módulo percorre só as ligações de ação
gravadas nas fichas e devolve, para cada capacidade, o caminho mais curto escrito como frase.
Parentesco (`faz-parte-de`, `herda-de`) fica fora, porque não diz quem faz o quê.

Há dois percursos:

- o de todo fluxo parte da persona, porque em qualquer fluxo quem trabalha é ela;
- o próprio de um caminho parte do processo que o habilita, guia ou implementa e para na
  capacidade que esse processo põe em prática ou que o verbo dele concretiza.
"""
from __future__ import annotations

import heapq
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

Fichas = Mapping[str, Sequence[Mapping[str, Any]]]

CLASSES_DE_PROCESSO: tuple[str, ...] = ("procedimento", "missao", "exploracao", "instrucao")
CLASSES_DA_FRASE: tuple[str, ...] = (
    "shape",
    "persona",
    "gatilho",
    "habilidade",
    "verbo",
    "recepcao",
    "motor",
    "pipeline",
    "guarda",
    "rotina",
    "cadeia-de-instrucoes",
    *CLASSES_DE_PROCESSO,
)

_NOMES: Mapping[str, str] = {
    "gatilho": "o gatilho",
    "habilidade": "a habilidade",
    "verbo": "o verbo",
    "recepcao": "a recepção",
    "motor": "o motor",
    "pipeline": "o pipeline",
    "guarda": "a guarda",
    "rotina": "a rotina",
    "cadeia-de-instrucoes": "a cadeia de instruções",
    "procedimento": "o procedimento",
    "missao": "a missão",
    "exploracao": "a exploração",
    "instrucao": "a instrução",
    "shape": "a classe",
}

# Ligação lida na direção gravada: classe de origem -> (ligação, como se lê).
_IDA: Mapping[str, tuple[tuple[str, str], ...]] = {
    "persona": (("percebe", "percebe"), ("dispara", "dispara")),
    "habilidade": (("usa", "usa"),),
    "motor": (("executa", "executa"),),
    "pipeline": (("executa", "executa"),),
    "rotina": (("chama", "chama"),),
    **{classe: (("chama", "chama"),) for classe in CLASSES_DE_PROCESSO},
}
# Ligação lida do destino para a origem: classe de origem -> (ligação, como se lê).
_VOLTA: Mapping[str, tuple[tuple[str, str], ...]] = {
    "motor": (("entra-por", "aciona"), ("veste", "é vestida por")),
    "pipeline": (("entra-por", "aciona"),),
    "guarda": (("julga-para", "chama"),),
    "recepcao": (("expoe", "é exposto por"),),
}
_CHEGADA: tuple[tuple[str, str], ...] = (
    ("concretiza", "concretiza"),
    ("implementa", "põe em prática"),
)
_LIGACOES_DO_CAMINHO: tuple[tuple[str, str], ...] = (
    ("habilita", "habilita"),
    ("guia", "guia"),
    ("implementa", "implementa"),
)
_CUSTO_PASSO = 1
# Com o mesmo número de passos, a instrução que a persona dispara vence o que o gatilho traz.
_CUSTO_GATILHO = 2
# Alcançar uma classe diz menos do que concretizar a capacidade: só vence na falta do outro.
_CUSTO_ALCANCE = 3
# A capacidade que só cuida da classe de quem participa é o último recurso.
_CUSTO_MATERIA = 6


@dataclass(frozen=True, slots=True, order=True)
class _Passo:
    leitura: str
    alvo: str
    custo: int = _CUSTO_PASSO


@dataclass(slots=True)
class _Grafo:
    passos: dict[str, list[_Passo]] = field(default_factory=dict)
    capacidade_da_classe: dict[str, str] = field(default_factory=dict)
    gatilho_do_verbo: dict[str, str] = field(default_factory=dict)

    def liga(self, origem: str, passo: _Passo) -> None:
        self.passos.setdefault(origem, []).append(passo)


def _alvos(ficha: Mapping[str, Any], ligacao: str) -> list[str]:
    ligacoes = ficha.get("ligacoes")
    if not isinstance(ligacoes, Mapping):
        return []
    bruto = ligacoes.get(ligacao)
    if bruto is None and isinstance(ligacoes.get("saida"), Mapping):
        bruto = ligacoes["saida"].get(ligacao)
    itens = bruto if isinstance(bruto, list) else [bruto]
    alvos: list[str] = []
    for item in itens:
        valor = (item.get("alvo") or item.get("chave")) if isinstance(item, Mapping) else item
        if isinstance(valor, str) and valor.strip():
            alvos.append(valor.strip())
    return alvos


def _chave(classe: str, ficha: Mapping[str, Any]) -> str:
    bruto = str(ficha.get("slug") or ficha.get("chave") or "").strip()
    slug = bruto.removeprefix(f"{classe}:")
    return f"{classe}:{slug}" if slug else ""


def _classe(chave: str) -> str:
    return chave.partition(":")[0]


def _nome(chave: str) -> str:
    classe, _, slug = chave.partition(":")
    return f"{_NOMES.get(classe, classe)} «{slug}»"


def _ligar_shapes(grafo: _Grafo, shapes: Iterable[Mapping[str, Any]]) -> None:
    for shape in shapes:
        chave = _chave("shape", shape)
        capacidade = str(shape.get("capacidade") or "").strip()
        if not chave or not capacidade:
            continue
        slug = capacidade.removeprefix("capacidade:")
        grafo.capacidade_da_classe[chave.removeprefix("shape:")] = slug
        restricoes = shape.get("restricoes")
        for restricao in restricoes if isinstance(restricoes, list) else ():
            if isinstance(restricao, Mapping) and restricao.get("propriedade") == "carrega":
                for destino in restricao.get("destinos") or ():
                    grafo.liga(chave, _Passo("carrega", f"shape:{destino}"))


def _ligar_gatilhos(grafo: _Grafo, gatilhos: Iterable[Mapping[str, Any]]) -> None:
    """Liga o gatilho à habilidade; o do verbo só se anota, porque quem chama o verbo é a instrução."""
    for ficha in gatilhos:
        chave = _chave("gatilho", ficha)
        for alvo in _alvos(ficha, "anuncia"):
            if _classe(alvo) == "verbo":
                grafo.gatilho_do_verbo[alvo] = chave
            else:
                grafo.liga(chave, _Passo("anuncia", alvo, _CUSTO_GATILHO))
        for alvo in _alvos(ficha, "engata"):
            grafo.liga(chave, _Passo("engata", alvo, _CUSTO_GATILHO))


def _ligar_alcance(grafo: _Grafo, fichas: Fichas) -> None:
    """Liga o verbo à classe que ele alcança; a rotina entra ficha a ficha, porque ela age."""
    rotinas = [_chave("rotina", ficha) for ficha in fichas.get("rotina", ())]
    for verbo in fichas.get("verbo", ()):
        origem = _chave("verbo", verbo)
        for alvo in _alvos(verbo, "alcanca"):
            classe = _classe(alvo.removeprefix("shape:"))
            grafo.liga(origem, _Passo("alcança", f"shape:{classe}", _CUSTO_ALCANCE))
            if classe == "rotina":
                for rotina in rotinas:
                    grafo.liga(origem, _Passo("alcança", rotina, _CUSTO_ALCANCE))


def _montar_grafo(fichas: Fichas) -> _Grafo:
    grafo = _Grafo()
    _ligar_shapes(grafo, fichas.get("shape", ()))
    for classe in CLASSES_DA_FRASE:
        if classe == "shape":
            continue
        for ficha in fichas.get(classe, ()):
            origem = _chave(classe, ficha)
            if not origem:
                continue
            for ligacao, leitura in _IDA.get(classe, ()):
                for alvo in _alvos(ficha, ligacao):
                    grafo.liga(origem, _Passo(leitura, alvo))
            for ligacao, leitura in _VOLTA.get(classe, ()):
                for alvo in _alvos(ficha, ligacao):
                    grafo.liga(alvo, _Passo(leitura, origem))
            for ligacao, leitura in _CHEGADA:
                for alvo in _alvos(ficha, ligacao):
                    if alvo.startswith("capacidade:"):
                        grafo.liga(origem, _Passo(leitura, alvo))
    _ligar_gatilhos(grafo, fichas.get("gatilho", ()))
    _ligar_alcance(grafo, fichas)
    return grafo


def _contrair(texto: str) -> str:
    for solto, junto in ((" de a ", " da "), (" por o ", " pelo "), (" por a ", " pela ")):
        texto = texto.replace(solto, junto)
    return texto


def _escrever(grafo: _Grafo, inicio: str, trilha: tuple[_Passo, ...]) -> str:
    partes: list[str] = []
    if len(trilha) > 1 and trilha[0].leitura == "dispara":
        gatilho = grafo.gatilho_do_verbo.get(trilha[1].alvo)
        if gatilho:
            inicio = f"{inicio} percebe {_nome(gatilho)} e"
    for passo in trilha:
        alvo = (
            f"a capacidade {passo.alvo.removeprefix('capacidade:')}"
            if passo.alvo.startswith("capacidade:")
            else _nome(passo.alvo)
        )
        partes.append(_contrair(f"{passo.leitura} {alvo}"))
    return f"{inicio} {', que '.join(partes)}."


def _percorrer(
    grafo: _Grafo,
    partidas: Iterable[tuple[str, str]],
    *,
    por_classe: bool,
) -> dict[str, str]:
    """Devolve a frase mais curta até cada capacidade, com desempate estável pela chave.

    Com `por_classe`, quem participa da frase também leva à capacidade que cuida da classe dele.
    Sem isso, o percurso não passa do verbo.
    """
    fila: list[tuple[int, tuple[str, ...], str, str, tuple[_Passo, ...]]] = [
        (0, (chave,), chave, inicio, ()) for chave, inicio in partidas
    ]
    heapq.heapify(fila)
    vistos: set[str] = set()
    frases: dict[str, str] = {}
    while fila:
        custo, rota, chave, inicio, trilha = heapq.heappop(fila)
        if chave in vistos:
            continue
        vistos.add(chave)
        if chave.startswith("capacidade:"):
            frases[chave.removeprefix("capacidade:")] = _escrever(grafo, inicio, trilha)
            continue
        passos = list(grafo.passos.get(chave, ()))
        if not por_classe and _classe(chave) == "verbo":
            passos = [p for p in passos if p.alvo.startswith("capacidade:")]
        if por_classe:
            classe = chave.removeprefix("shape:") if chave.startswith("shape:") else _classe(chave)
            dona = grafo.capacidade_da_classe.get(classe)
            if dona:
                passos.append(_Passo("é matéria de", f"capacidade:{dona}", _CUSTO_MATERIA))
        for passo in passos:
            if passo.alvo not in vistos:
                heapq.heappush(
                    fila,
                    (custo + passo.custo, (*rota, passo.alvo), passo.alvo, inicio, (*trilha, passo)),
                )
    return dict(sorted(frases.items()))


def _partidas_do_caminho(caminho: str, rotulo: str, fichas: Fichas) -> list[tuple[str, str]]:
    partidas: list[tuple[str, str]] = []
    for classe in (*CLASSES_DE_PROCESSO, "pipeline", "motor"):
        for ficha in fichas.get(classe, ()):
            chave = _chave(classe, ficha)
            for ligacao, leitura in _LIGACOES_DO_CAMINHO:
                if chave and caminho in _alvos(ficha, ligacao):
                    nome = _nome(chave)
                    partidas.append((chave, f"{nome[0].upper()}{nome[1:]} {leitura} {rotulo} e"))
                    break
    return partidas


def compilar_frases(
    fichas: Fichas,
    caminhos: Sequence[Mapping[str, Any]],
    matriz: Mapping[str, Mapping[str, Sequence[str]]],
) -> dict[str, Any]:
    """Escreve as frases de todo fluxo e as próprias de cada fluxo ou ciclo.

    A capacidade que a ficha do caminho aponta por `usa` e que nenhum processo alcança segue
    com a frase dessa ligação, para nada do que está gravado sumir da vista.
    """
    grafo = _montar_grafo(fichas)
    personas = [_chave("persona", ficha) for ficha in fichas.get("persona", ())]
    por_caminho: dict[str, dict[str, str]] = {}
    for caminho in caminhos:
        slug = str(caminho["slug"])
        rotulo = str(caminho["rotulo"])
        classe = "ciclo" if caminho.get("tipo") == "ciclo" else "fluxo-de-valor"
        partidas = _partidas_do_caminho(f"{classe}:{slug}", rotulo, fichas)
        frases = _percorrer(grafo, partidas, por_classe=False)
        for capacidade in matriz.get(slug, {}).get("usa", ()):
            frases.setdefault(capacidade, f"{rotulo[:1].upper()}{rotulo[1:]} usa a capacidade {capacidade}.")
        por_caminho[slug] = dict(sorted(frases.items()))
    return {
        "todo_fluxo": _percorrer(grafo, [(p, "A persona") for p in personas if p], por_classe=True),
        "por_caminho": por_caminho,
    }
