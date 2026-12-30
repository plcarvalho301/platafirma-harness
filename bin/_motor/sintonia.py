"""Leva entradas a uma sintonia e traz o laudo da comparação (contrato: api:sintonia)."""
from __future__ import annotations

from urllib.parse import quote

import laudo_por_soquete

_SOQUETE = "var/sintonia/sintonia.sock"
# O serviço desiste do pedido aos 2 s, com a fila; o resto é folga para a resposta chegar.
_PRAZO_S = 5.0


def pedir_laudo(sintonia: str, entrada: bytes) -> bytes:
    """Devolve o laudo como a API o deu; levanta `PedidoRecusado`, `AlvoInexistente` ou `SemLaudo`."""
    rota = f"/sintonias/{quote(sintonia, safe='')}/consulta"
    return laudo_por_soquete.pedir_laudo(_SOQUETE, rota, entrada, prazo_s=_PRAZO_S)
