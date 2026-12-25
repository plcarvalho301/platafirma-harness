"""Regra única da casa sobre quais escritas de uma frase contam como a mesma.

Acento de letra latina, maiúscula e sequência de espaços não distinguem; todo o resto distingue.
Mudar esta regra é quebra de contrato, mesmo com a assinatura igual.
"""

import re
import unicodedata
from collections.abc import Mapping
from types import MappingProxyType

# Blocos do Unicode que guardam o acento escrito como sinal separado, depois da letra.
_SINAIS = r"[\u0300-\u036f\u1ab0-\u1aff\u1dc0-\u1dff\u20d0-\u20ff\ufe20-\ufe2f]"
_RE_SINAL = re.compile(_SINAIS)

# Blocos do Unicode com letra latina, mais os símbolos de kelvin e angstrom, que são K e Å.
_FAIXAS_LATINAS = (
    (0x0041, 0x005A),
    (0x0061, 0x007A),
    (0x00C0, 0x02AF),
    (0x1E00, 0x1EFF),
    (0x212A, 0x212B),
    (0x2C60, 0x2C7F),
    (0xA722, 0xA7FF),
)


def _letra_base(caractere: str) -> str:
    """Tira o acento embutido e a maiúscula; a letra que viraria duas fica como está."""
    base = unicodedata.normalize("NFD", caractere)[0]
    minuscula = base.lower()
    return minuscula if len(minuscula) == 1 else base


def _agrupar_letras_latinas() -> Mapping[str, str]:
    grupos: dict[str, str] = {}
    for inicio, fim in _FAIXAS_LATINAS:
        for letra in map(chr, range(inicio, fim + 1)):
            if letra.isalpha():
                base = _letra_base(letra)
                grupos[base] = grupos.get(base, "") + letra
    return MappingProxyType(grupos)


_LETRAS_LATINAS = _agrupar_letras_latinas()


def _escritas_do_caractere(caractere: str, base: str) -> str:
    caixas = {
        forma
        for forma in (caractere.lower(), caractere.upper())
        if len(forma) == 1 and _letra_base(forma) == base
    }
    escritas = {caractere, *caixas, *_LETRAS_LATINAS.get(base, "")}
    return "[" + "".join(re.escape(escrita) for escrita in sorted(escritas)) + "]"


def _padrao_da_palavra(palavra: str) -> str:
    partes: list[str] = []
    depois_de_latina = False
    for caractere in palavra:
        if depois_de_latina and _RE_SINAL.match(caractere):
            continue
        base = _letra_base(caractere)
        depois_de_latina = base in _LETRAS_LATINAS
        partes.append(_escritas_do_caractere(caractere, base))
        if depois_de_latina:
            partes.append(_SINAIS + "*+")
    return "".join(partes)


def _compilar_frase(frase: str) -> re.Pattern[str] | None:
    """Expressão que acha a frase no texto original, ou None quando a frase não tem palavra."""
    palavras = frase.split()
    if not palavras:
        return None
    return re.compile(r"\s++".join(map(_padrao_da_palavra, palavras)))
