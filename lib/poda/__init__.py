"""Poda: limpa o retorno de um verbo e decide se a cadeira recebe o conteúdo ou a linha de igualdade.

É o único ponto que outra stack importa (biblioteca:poda). Todo import interno fica no topo:
quem carrega o pacote pela release o tira de `sys.modules` em seguida, e o import feito na
hora da chamada não acharia mais os módulos.
"""

from ._decisao import Poda, RegistroDeEntregas, Retorno, Servido, podar

VERSAO_CONTRATO = "1.0.0"
__all__ = ["VERSAO_CONTRATO", "Poda", "RegistroDeEntregas", "Retorno", "Servido", "podar"]
