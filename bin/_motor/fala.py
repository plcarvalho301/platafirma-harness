"""Leva uma fala ao meta-motor e traz o laudo dela (contrato: api:meta-motor)."""
from __future__ import annotations

import laudo_por_soquete

_SOQUETE = "var/run/meta-motor/meta-motor.sock"
# O serviço desiste da leitura aos 3 s; o resto é folga para a resposta chegar.
_PRAZO_S = 5.0


def pedir_laudo(entrada: bytes) -> bytes:
    """Devolve o laudo como a API o deu; levanta `PedidoRecusado` ou `SemLaudo`."""
    return laudo_por_soquete.pedir_laudo(_SOQUETE, "/falas/consulta", entrada, prazo_s=_PRAZO_S)
