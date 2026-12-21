"""Reserva mínima: o que a biblioteca responde quando nenhuma tabela válida carregou.

A frase não diz se algo mudou, porque sem a tabela a biblioteca não sabe.
"""

_CLASSES_SAIDA = ("fez", "engano", "erro", "quebra", "bloqueio", "indeterminavel")

_CODIGO_RESERVA = "tabela-indisponivel"
_ENTRADA_RESERVA = {
    "codigo": _CODIGO_RESERVA,
    "escopo": "comum",
    "situacao": "parte-da-casa-falhou",
    "saida": 3,
    "dispara": "parada:anomalia",
    "frase": "A tabela que explica os retornos dos verbos não carregou, e o resultado desta chamada ficou sem explicação.",
    "cura": "Registre o defeito e leia o estado do alvo antes de repetir a chamada.",
    "regra": "",
    "proximo": "",
}


def _nome_do_resultado(saida):
    return f"{saida}-{_CLASSES_SAIDA[saida]}"
