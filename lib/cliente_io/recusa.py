"""recusa.py — envelope de seis campos de recusa (stdlib pura, card #4515)."""
from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TextIO

CAMPOS = ("codigo", "onde", "recebido", "regra", "cura", "proximo")
SAIDAS = {
    0: "fez",
    1: "negativo",
    2: "uso",
    3: "dependencia",
    4: "recusa",
    5: "indeterminavel",
}
TETO_RECEBIDO = 200
# A recusa 1 e 2 é gatilho: o erro é de quem chamou e se conserta no giro seguinte, e a frase
# diz isso a quem lê. A 3 e a 4 são parada, e a 5 se repete igual: nelas a cura sai como veio.
FRASE_GATILHO = "corrija e tente novamente"
SAIDAS_GATILHO = frozenset({1, 2})


def fechar_cura(saida: int, cura: object) -> str:
    """Fecha a cura da recusa 1 e 2 com a frase de gatilho, sem repeti-la."""
    texto = "" if cura is None else str(cura)
    if saida not in SAIDAS_GATILHO or FRASE_GATILHO in texto.lower():
        return texto
    base = texto.strip().rstrip(".;: ")
    return f"{base} — {FRASE_GATILHO}" if base else FRASE_GATILHO


def cortar(valor: object, teto: int = TETO_RECEBIDO) -> str:
    """Corta o valor recebido no teto seguro de caracteres."""
    texto = "" if valor is None else str(valor)
    return texto if len(texto) <= teto else texto[: teto - 1] + "…"


cortar_recebido = cortar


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
        self.cura = fechar_cura(self.saida, self.cura)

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


def formato_lista(recusas: Sequence[Recusa]) -> dict[str, object]:
    """Monta o envelope `{"erro": ..., "erros": [...]}` de seis campos."""
    if not recusas:
        raise ValueError("lista de recusas vazia")
    itens = [r.campos() for r in recusas]
    return {"erro": itens[0], "erros": itens}


def escrever(recusa: Recusa, *, como_json: bool = False, fluxo: TextIO | None = None) -> int:
    """Escreve uma recusa em stderr (ou `fluxo`) e devolve o código de saída."""
    destino = sys.stderr if fluxo is None else fluxo
    texto = json.dumps(recusa.campos(), ensure_ascii=False) if como_json else recusa.linha()
    destino.write(texto + "\n")
    destino.flush()
    return recusa.saida


def escrever_lista(recusas: Sequence[Recusa], *, fluxo: TextIO | None = None) -> int:
    """Escreve `erro` e `erros` numa linha JSON em stderr e devolve a saída."""
    destino = sys.stderr if fluxo is None else fluxo
    corpo = formato_lista(recusas)
    destino.write(json.dumps(corpo, ensure_ascii=False) + "\n")
    destino.flush()
    return recusas[0].saida
