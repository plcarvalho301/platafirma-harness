"""Carrega `biblioteca:meta-motor` em memória e devolve o laudo em JSON."""
from __future__ import annotations

import json
from typing import Any

import laudo_por_soquete
import meta_motor_loader
import raizes

_PRAZO_S = 1.0
_CHAVES_PEDIDO = frozenset({
    "fala",
    "remetente",
    "alvo",
    "fatos",
    "respostas",
    "traceparent",
    "execucao",
    "limiar",
    "folga",
    "modo_saida",
})


def _recusar_constante(nome: str) -> None:
    raise ValueError(f"{nome} não é JSON")


def _decodificar_corpo(entrada: bytes) -> dict[str, Any]:
    try:
        corpo = json.loads(entrada.decode("utf-8"), parse_constant=_recusar_constante)
    except (UnicodeDecodeError, ValueError, RecursionError) as erro:
        raise laudo_por_soquete.PedidoRecusado(
            "O corpo não é JSON em UTF-8.", [("", "O corpo não é JSON em UTF-8.")]
        ) from erro
    if not isinstance(corpo, dict):
        raise laudo_por_soquete.PedidoRecusado(
            "O corpo é JSON e não é um objeto.", [("", "Tem de ser um objeto.")]
        )
    desconhecidas = sorted(set(corpo) - _CHAVES_PEDIDO)
    if desconhecidas:
        erros = [(f"/{nome}", "Chave desconhecida.") for nome in desconhecidas]
        raise laudo_por_soquete.PedidoRecusado("A entrada tem campo fora do contrato.", erros)
    return corpo


def pedir_laudo(entrada: bytes) -> bytes:
    """Lê a fala via `biblioteca:meta-motor` em memória e devolve o laudo em JSON."""
    corpo = _decodificar_corpo(entrada)
    try:
        bib = meta_motor_loader.carregar_meta_motor()
    except (FileNotFoundError, RuntimeError, OSError) as erro:
        raise laudo_por_soquete.SemLaudo(f"biblioteca:meta-motor indisponível: {erro}") from erro

    if "fala" not in corpo or "remetente" not in corpo:
        erros = [
            (f"/{campo}", "Campo obrigatório ausente.")
            for campo in ("fala", "remetente")
            if campo not in corpo
        ]
        raise laudo_por_soquete.PedidoRecusado("A entrada tem campo fora do contrato.", erros)

    opcionais = {k: v for k, v in corpo.items() if k not in ("fala", "remetente")}
    try:
        pedido = bib.Pedido(fala=corpo["fala"], remetente=corpo["remetente"], **opcionais)
    except (TypeError, ValueError) as erro:
        raise laudo_por_soquete.PedidoRecusado(str(erro), [("", str(erro))]) from erro

    socket_sintonia = raizes.instancia() / "var" / "sintonia" / "sintonia.sock"
    resultado = bib.ler_fala(
        pedido,
        prazo_s=_PRAZO_S,
        caminho_socket_sintonia=socket_sintonia,
    )
    if not resultado.ok or resultado.laudo is None:
        motivo = resultado.causa or resultado.codigo or "sem-laudo"
        raise laudo_por_soquete.SemLaudo(motivo)
    laudo = resultado.como_dict()["laudo"]
    return json.dumps(laudo, ensure_ascii=False).encode("utf-8")
