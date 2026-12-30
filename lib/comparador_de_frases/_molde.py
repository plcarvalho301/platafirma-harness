"""Lê a escrita do molde e a traduz para uma expressão sobre o texto original.

O molde é uma sequência de palavras separadas por espaço. Cada item é um destes:

- palavra (`acervo`), que casa inteira, pela mesma equivalência da frase;
- raiz (`pesquis*`), que casa a palavra que começa assim;
- alternativas (`busca|busque|procur*`), em que uma basta;
- folga (`...3`), que aceita até três palavras no lugar, ou nenhuma; `...` sozinho aceita quatro;
- pedaço variável (`<alvo>`), que casa uma palavra ou chave qualquer. `<alvo:numero>` só casa
  algarismos, `<alvo:numero:4>` só quatro e `<alvo:numero:3-5>` de três a cinco. Aceita texto
  colado, como em `#<alvo:numero>`.
"""

import re

from ._equivalencia import _LETRA, _SEPARADOR, _cercar, _padrao_da_palavra

_FOLGA_PADRAO = 4
_FOLGA_MAXIMA = 20
_RE_FOLGA = re.compile(r"\.\.\.([0-9]+)?")
_RE_PEDACO = re.compile(r"<([a-z][a-z0-9_]*)(:numero(?::([0-9]+)(?:-([0-9]+))?)?)?>")
_MARCAS = "<>|*"

_PALAVRA_OU_CHAVE = f"{_LETRA}+(?:[-.:/]{_LETRA}+)*"
# O número que vem colado depois de outra palavra ou que segue em outro número (chave, data, hora)
# não vale sozinho: «2026.5450» não é 2026 nem 5450, e «5450.t2» é 5450.
_NUMERO_SOLTO_ANTES = f"(?<!{_LETRA}[-.:/])"
_NUMERO_SOLTO_DEPOIS = "(?![-.:/][0-9])"


def _compilar_molde(molde: str) -> re.Pattern[str]:
    """Expressão do molde, com um grupo nomeado por pedaço variável. ValueError se mal escrito."""
    itens = molde.split()
    if not itens:
        raise ValueError("molde vazio")
    if _RE_FOLGA.fullmatch(itens[0]) or _RE_FOLGA.fullmatch(itens[-1]):
        raise ValueError(f"molde não começa nem termina em folga: {molde!r}")
    partes: list[str] = []
    nomes: set[str] = set()
    depois_de_folga = True
    for item in itens:
        folga = _RE_FOLGA.fullmatch(item)
        if folga:
            if depois_de_folga:
                raise ValueError(f"molde com duas folgas seguidas: {molde!r}")
            partes.append(_padrao_da_folga(int(folga.group(1) or _FOLGA_PADRAO)))
        else:
            if not depois_de_folga:
                partes.append(r"\s++")
            partes.append(_padrao_do_item(item, nomes))
        depois_de_folga = folga is not None
    return re.compile("".join(partes))


def _padrao_da_folga(palavras: int) -> str:
    if palavras > _FOLGA_MAXIMA:
        raise ValueError(f"folga maior que {_FOLGA_MAXIMA} palavras no molde: {palavras}")
    return f"{_SEPARADOR}+(?:{_LETRA}++{_SEPARADOR}+){{0,{palavras}}}?"


def _padrao_do_item(item: str, nomes: set[str]) -> str:
    if "<" in item or ">" in item:
        return _padrao_com_pedacos(item, nomes)
    return "(?:" + "|".join(_padrao_da_alternativa(alternativa, item) for alternativa in item.split("|")) + ")"


def _padrao_da_alternativa(alternativa: str, item: str) -> str:
    corpo = alternativa.removesuffix("*")
    if not corpo or "*" in corpo:
        raise ValueError(f"palavra mal escrita no molde: {item!r}")
    padrao = _padrao_da_palavra(corpo)
    if corpo != alternativa:
        padrao += f"{_LETRA}*+"
    return _cercar(padrao, corpo[0], corpo[-1])


def _padrao_com_pedacos(item: str, nomes: set[str]) -> str:
    partes: list[str] = []
    fim_anterior = 0
    antes = depois = ""
    for pedaco in _RE_PEDACO.finditer(item):
        nome, numero, minimo, maximo = pedaco.groups()
        if nome in nomes:
            raise ValueError(f"pedaço variável repetido no molde: {nome!r}")
        nomes.add(nome)
        partes.append(_padrao_do_texto_colado(item[fim_anterior : pedaco.start()], item))
        partes.append(f"(?P<{nome}>{_padrao_do_numero(minimo, maximo, item) if numero else _PALAVRA_OU_CHAVE})")
        if numero and pedaco.start() == 0:
            antes = _NUMERO_SOLTO_ANTES
        if numero and pedaco.end() == len(item):
            depois = _NUMERO_SOLTO_DEPOIS
        fim_anterior = pedaco.end()
    partes.append(_padrao_do_texto_colado(item[fim_anterior:], item))
    # A ponta que é pedaço variável conta como letra na cerca.
    primeiro = "a" if item[0] == "<" else item[0]
    ultimo = "a" if item[-1] == ">" else item[-1]
    return antes + _cercar("".join(partes), primeiro, ultimo) + depois


def _padrao_do_texto_colado(texto: str, item: str) -> str:
    if any(marca in texto for marca in _MARCAS):
        raise ValueError(f"pedaço variável mal escrito no molde: {item!r}")
    return _padrao_da_palavra(texto)


def _padrao_do_numero(minimo: str | None, maximo: str | None, item: str) -> str:
    if minimo is None:
        return "[0-9]+"
    menor, maior = int(minimo), int(maximo or minimo)
    if not 1 <= menor <= maior:
        raise ValueError(f"quantidade de algarismos inválida no molde: {item!r}")
    return f"[0-9]{{{menor},{maior}}}"
