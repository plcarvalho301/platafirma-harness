"""Comparador de frases: diz se uma frase ou um molde aparece num texto, onde e com que trecho.

É o único ponto que um verbo ou outra stack importa (biblioteca:comparador-de-frases). Todo
import interno fica no topo: quem carrega o pacote pela release o tira de `sys.modules` em
seguida, e o import feito na hora da chamada não acharia mais os módulos.
"""

from ._comparacao import Achado, Comparacao, Frase, Molde, Pedaco

VERSAO_CONTRATO = "1.1.0"
__all__ = ["VERSAO_CONTRATO", "Achado", "Comparacao", "Frase", "Molde", "Pedaco"]
