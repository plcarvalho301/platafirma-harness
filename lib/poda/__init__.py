"""Poda: limpa o retorno de um verbo e decide se a cadeira recebe o conteúdo ou a linha de igualdade.

É o único ponto que outra stack importa (biblioteca:poda). Todo import interno fica no topo:
quem carrega o pacote pela release o tira de `sys.modules` em seguida, e o import feito na
hora da chamada não acharia mais os módulos.
"""

import sys

# `python -m poda` abre um processo por chamada e não usa estes nomes: carregá-los ali dobra o
# tempo que a porta espera. O Python põe "-m" em argv[0] só enquanto acha o módulo a executar.
if sys.argv[:1] != ["-m"]:
    from ._decisao import Poda, RegistroDeEntregas, Retorno, Servido, podar

VERSAO_CONTRATO = "1.0.0"
__all__ = ["VERSAO_CONTRATO", "Poda", "RegistroDeEntregas", "Retorno", "Servido", "podar"]
