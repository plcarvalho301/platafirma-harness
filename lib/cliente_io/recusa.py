"""recusa.py — envelope de seis campos de recusa ligado ao emissor único (stdlib pura)."""
from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from .desfecho import CLASSES_SAIDA, PedidoDesfecho, resolver_desfecho

CAMPOS = ("codigo", "onde", "recebido", "regra", "cura", "proximo")
SAIDAS = dict(CLASSES_SAIDA)
TETO_RECEBIDO = 200
_VERBOS_CONHECIDOS = frozenset(
    {"acervo", "busca", "casa", "dev", "expediente", "fila", "ops", "seg", "tarefas"}
)


def cortar(valor: object, teto: int = TETO_RECEBIDO) -> str:
    """Corta o valor recebido no teto seguro de caracteres."""
    texto = "" if valor is None else str(valor)
    return texto if len(texto) <= teto else texto[: teto - 1] + "…"


cortar_recebido = cortar


def _inferir_verbo_e_ato(recusa: Recusa, verbo: str, ato: str) -> tuple[str, str]:
    v = verbo.strip()
    a = ato.strip()
    partes = recusa.onde.strip().split()
    if not v and partes and partes[0] in _VERBOS_CONHECIDOS:
        v = partes[0]
        if not a and len(partes) > 1 and not partes[1].startswith(("<", "-")):
            a = partes[1]
    if not v and sys.argv:
        nome_bin = Path(sys.argv[0]).name
        if nome_bin in _VERBOS_CONHECIDOS:
            v = nome_bin
    return v, a


def _resolver_para_recusa(recusa: Recusa, *, verbo: str = "", ato: str = "") -> tuple[int, dict[str, object]]:
    v, a = _inferir_verbo_e_ato(recusa, verbo, ato)
    resolvido = resolver_desfecho(
        PedidoDesfecho(
            codigo=recusa.codigo,
            verbo=v,
            ato=a,
            saida_antiga=recusa.saida,
            onde=recusa.onde,
            recebido=recusa.recebido,
            regra_reserva=recusa.regra,
            cura_reserva=recusa.cura,
            proximo_reserva=recusa.proximo,
        )
    )
    return resolvido.saida, resolvido.envelope_erro()


@dataclass(eq=False)
class Recusa(Exception):
    """Recusa contratual imutável de saída (0..5) com seis campos fixos."""

    saida: int
    codigo: str
    onde: str = ""
    recebido: str = ""
    regra: str = ""
    cura: str = ""
    proximo: str = ""

    def __post_init__(self) -> None:
        if self.saida not in SAIDAS:
            raise ValueError(f"saída {self.saida!r} fora de 0 a 5")
        Exception.__init__(self, self.codigo)
        self.recebido = cortar(self.recebido)
        self.cura = "" if self.cura is None else str(self.cura)

    def _chave_igualdade(self) -> tuple[int, str, str, str, str, str, str]:
        return (
            self.saida,
            self.codigo,
            self.onde,
            self.recebido,
            self.regra,
            self.cura,
            self.proximo,
        )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Recusa):
            return NotImplemented
        return self._chave_igualdade() == other._chave_igualdade()

    def __hash__(self) -> int:
        return hash(self._chave_igualdade())

    def campos(self) -> dict[str, str]:
        """Devolve o mapa dos seis campos na ordem canônica."""
        return {c: str(getattr(self, c) or "") for c in CAMPOS}

    def linha(self) -> str:
        """Renderiza os seis campos numa linha legível."""
        return " · ".join(f"{c}: {v}" for c, v in self.campos().items())


class Recusas(Exception):
    """Lista não vazia de recusas do mesmo pedido."""

    def __init__(self, erros: Sequence[Recusa]) -> None:
        if not erros:
            raise ValueError("lista de recusas vazia")
        self.erros = list(erros)
        self.primeiro = self.erros[0]
        self.saida = self.primeiro.saida
        super().__init__(self.primeiro.codigo)


def formato_lista(
    recusas: Sequence[Recusa],
    *,
    verbo: str = "",
    ato: str = "",
) -> dict[str, object]:
    """Monta o envelope aditivo `{"desfecho": ..., "erro": ..., "erros": [...]}`."""
    if not recusas:
        raise ValueError("lista de recusas vazia")
    _, envelope = _resolver_para_recusa(recusas[0], verbo=verbo, ato=ato)
    extras = [r.campos() for r in recusas[1:]]
    if extras:
        erros_atual = list(envelope["erros"]) if isinstance(envelope.get("erros"), list) else []
        envelope["erros"] = [*erros_atual, *extras]
    return envelope


def escrever(
    recusa: Recusa,
    *,
    como_json: bool = False,
    fluxo: TextIO | None = None,
    verbo: str = "",
    ato: str = "",
) -> int:
    """Escreve uma recusa em stderr (ou `fluxo`) via emissor único e devolve a saída."""
    destino = sys.stderr if fluxo is None else fluxo
    saida, envelope = _resolver_para_recusa(recusa, verbo=verbo, ato=ato)
    linha_json = json.dumps(envelope, ensure_ascii=False)
    if not como_json:
        destino.write(recusa.linha() + "\n")
    destino.write(linha_json + "\n")
    destino.flush()
    return saida


def escrever_lista(
    recusas: Sequence[Recusa],
    *,
    fluxo: TextIO | None = None,
    verbo: str = "",
    ato: str = "",
) -> int:
    """Escreve `desfecho`, `erro` e `erros` numa linha JSON em stderr e devolve a saída."""
    if not recusas:
        raise ValueError("lista de recusas vazia")
    destino = sys.stderr if fluxo is None else fluxo
    saida, envelope = _resolver_para_recusa(recusas[0], verbo=verbo, ato=ato)
    extras = [r.campos() for r in recusas[1:]]
    if extras:
        erros_atual = list(envelope["erros"]) if isinstance(envelope.get("erros"), list) else []
        envelope["erros"] = [*erros_atual, *extras]
    destino.write(json.dumps(envelope, ensure_ascii=False) + "\n")
    destino.flush()
    return saida
