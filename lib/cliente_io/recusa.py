"""recusa.py — emissor comum de recusa integrado à biblioteca pública do desfechante (stdlib pura)."""
from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

try:
    from desfechante import VERSAO_CONTRATO, Desfecho, Fatos, resolver
except ModuleNotFoundError:  # pragma: no cover
    from lib.desfechante import VERSAO_CONTRATO, Desfecho, Fatos, resolver

CAMPOS = ("codigo", "onde", "recebido", "regra", "cura", "proximo")
SAIDAS: dict[int, str] = {
    0: "fez",
    1: "engano",
    2: "erro",
    3: "quebra",
    4: "bloqueio",
    5: "indeterminavel",
}
TETO_RECEBIDO = 200
_SAIDA_FALHA_DESFECHANTE = 3
_EFEITOS_VALIDOS = frozenset({"nenhum", "parcial", "completo", "desconhecido"})
_RE_VERBO = re.compile(r"^[a-z][a-z0-9_-]*$")
_VERBOS_CONHECIDOS = frozenset(
    {"acervo", "busca", "casa", "dev", "expediente", "fila", "ops", "seg", "tarefas"}
)

if not VERSAO_CONTRATO.startswith("1."):  # pragma: no cover
    raise RuntimeError(f"versão incompatível de biblioteca:desfechante ({VERSAO_CONTRATO})")


def cortar(valor: object, teto: int = TETO_RECEBIDO) -> str:
    """Corta o valor recebido no teto seguro de caracteres."""
    texto = "" if valor is None else str(valor)
    return texto if len(texto) <= teto else texto[: teto - 1] + "…"


cortar_recebido = cortar


def _inferir_verbo_e_ato(recusa: Recusa, verbo: str, ato: str) -> tuple[str, str]:
    v = verbo.strip().lower()
    a = ato.strip().lower()
    partes = recusa.onde.strip().split()
    if not v and partes and partes[0] in _VERBOS_CONHECIDOS:
        v = partes[0]
    if not a and len(partes) > 1 and partes[0] == v and not partes[1].startswith(("<", "-")):
        a = partes[1].split("/", 1)[0]
    if not v and sys.argv:
        nome_bin = Path(sys.argv[0]).name.strip().lower()
        if nome_bin in _VERBOS_CONHECIDOS or _RE_VERBO.fullmatch(nome_bin):
            v = nome_bin
    if not v or not _RE_VERBO.fullmatch(v):
        v = "porta"
    return v, a


def _ocorrencia_de(recusa: Recusa) -> dict[str, Any]:
    item: dict[str, Any] = {}
    if recusa.codigo:
        item["codigo"] = recusa.codigo
    if recusa.falha_crua:
        item["falha_crua"] = dict(recusa.falha_crua)
    if not item:
        item["codigo"] = "nao-declarado"
    if recusa.onde:
        item["onde"] = recusa.onde
    if recusa.recebido:
        item["recebido"] = recusa.recebido
    if recusa.fatos:
        item["fatos"] = dict(recusa.fatos)
    return item


def _montar_fatos(
    recusas: Sequence[Recusa],
    *,
    verbo: str = "",
    ato: str = "",
) -> Fatos:
    principal = recusas[0]
    v, a = _inferir_verbo_e_ato(principal, verbo, ato)
    efeito = principal.efeito if principal.efeito in _EFEITOS_VALIDOS else "nenhum"
    extras = tuple(_ocorrencia_de(r) for r in recusas[1:])
    return Fatos(
        v,
        a,
        efeito,  # type: ignore[arg-type]
        codigo=principal.codigo or None,
        onde=principal.onde,
        recebido=principal.recebido,
        fatos=dict(principal.fatos) if principal.fatos else {},
        falha_crua=dict(principal.falha_crua) if principal.falha_crua else None,
        ocorrencias=extras,
        args=tuple(principal.args),
        tem_stdin=bool(principal.tem_stdin),
        pedido=principal.pedido,
    )


def _linha_curta_terminal(desfecho: Desfecho) -> str:
    aviso = str(desfecho.fita.get("aviso") or "").strip()
    if aviso:
        return aviso
    falha = desfecho.fita.get("falha") or {}
    frase = str(falha.get("frase") or "").strip()
    cura = str(falha.get("cura") or "").strip()
    proximo = str(falha.get("proximo") or "").strip()
    partes = [p for p in (frase, cura, f"Próxima chamada: {proximo}" if proximo else "") if p]
    if partes:
        return " ".join(partes)
    return f"{desfecho.resultado or '3-quebra'}: {desfecho.codigo}"


def _envelope_compat(desfecho: Desfecho) -> dict[str, object]:
    dados = desfecho.como_dict()
    fita = dados.get("fita") or {}
    sessao = dados.get("sessao") or {}
    falha = fita.get("falha") or {}
    bloco_desf = sessao.get("desfecho") or {}
    erro = {
        "codigo": str(bloco_desf.get("codigo") or desfecho.codigo),
        "onde": str(falha.get("onde") or ""),
        "recebido": str((sessao.get("desfechante") or {}).get("recebido") or ""),
        "regra": str(falha.get("regra") or ""),
        "cura": str(falha.get("cura") or ""),
        "proximo": str(falha.get("proximo") or ""),
    }
    envelope: dict[str, object] = {
        "desfecho": bloco_desf,
        "erro": erro,
    }
    outras = falha.get("outras")
    if isinstance(outras, list) and outras:
        envelope["erros"] = [erro, *outras]
    return envelope


def _emitir_desfecho(
    recusas: Sequence[Recusa],
    *,
    fluxo: TextIO | None = None,
    verbo: str = "",
    ato: str = "",
) -> int:
    destino = sys.stderr if fluxo is None else fluxo
    try:
        pacote = _montar_fatos(recusas, verbo=verbo, ato=ato)
        desfecho = resolver(pacote)
        caminho = os.environ.get("PF_DESFECHO_ARQUIVO", "").strip()
        if caminho:
            desfecho.gravar(caminho)
    except (OSError, TypeError, ValueError) as exc:
        destino.write(f"desfechante: {' '.join(str(exc).split())}\n")
        destino.flush()
        return _SAIDA_FALHA_DESFECHANTE
    destino.write(_linha_curta_terminal(desfecho) + "\n")
    destino.flush()
    return desfecho.saida if desfecho.saida is not None else _SAIDA_FALHA_DESFECHANTE


@dataclass(eq=False)
class Recusa(Exception):
    """Recusa contratual de saída (0..5) integrada ao desfechante."""

    saida: int
    codigo: str
    onde: str = ""
    recebido: str = ""
    regra: str = ""
    cura: str = ""
    proximo: str = ""
    fatos: Mapping[str, Any] = field(default_factory=dict)
    efeito: str = "nenhum"
    falha_crua: Mapping[str, Any] | None = None
    args: tuple[str, ...] = ()
    tem_stdin: bool = False
    pedido: str | None = None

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
    """Monta o envelope aditivo `{"desfecho": ..., "erro": ...}` a partir do desfechante."""
    if not recusas:
        raise ValueError("lista de recusas vazia")
    desfecho = resolver(_montar_fatos(recusas, verbo=verbo, ato=ato))
    return _envelope_compat(desfecho)


def escrever(
    recusa: Recusa,
    *,
    como_json: bool = False,
    fluxo: TextIO | None = None,
    verbo: str = "",
    ato: str = "",
) -> int:
    """Resolve uma recusa pelo desfechante, grava em PF_DESFECHO_ARQUIVO e imprime linha curta."""
    _ = como_json
    return _emitir_desfecho([recusa], fluxo=fluxo, verbo=verbo, ato=ato)


def escrever_lista(
    recusas: Sequence[Recusa],
    *,
    fluxo: TextIO | None = None,
    verbo: str = "",
    ato: str = "",
) -> int:
    """Resolve uma lista de recusas pelo desfechante, grava em PF_DESFECHO_ARQUIVO e imprime linha curta."""
    if not recusas:
        raise ValueError("lista de recusas vazia")
    return _emitir_desfecho(recusas, fluxo=fluxo, verbo=verbo, ato=ato)
