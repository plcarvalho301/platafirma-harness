"""Detecção de quase-duplicata por MinHash no mesmo trabalho (2026.4473.r17).

Calcula assinatura MinHash de 64 funções sobre telhas de 5 palavras normalizadas
(Introduction to Information Retrieval, §19.6). Textos com menos de 50 telhas não
recebem assinatura nem marca para evitar falso positivo em páginas curtas.

A comparação e o registro da assinatura rodam sob a trava do trabalho na memória
(`RegistroTrabalho.comparar_e_anotar_assinatura`) para evitar que leituras em
paralelo do mesmo trabalho se marquem mutuamente.
"""

from __future__ import annotations

import hashlib
import random
import re
import unicodedata
from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .memoria import RegistroTrabalho

NUM_FUNCOES = 64
TAMANHO_TELHA = 5
MIN_TELHAS = 50
LIMIAR_SEMELHANCA = 0.9

_PRIMO = (1 << 61) - 1
_RE_PALAVRA = re.compile(r"[a-z0-9]+")


def _gerar_coeficientes() -> tuple[tuple[int, int], ...]:
    rng = random.Random(4751)
    return tuple((rng.randrange(1, _PRIMO), rng.randrange(0, _PRIMO)) for _ in range(NUM_FUNCOES))


_COEFICIENTES = _gerar_coeficientes()


def _normalizar_palavras(texto: str) -> list[str]:
    sem_acento = "".join(
        ch for ch in unicodedata.normalize("NFKD", (texto or "").lower()) if not unicodedata.combining(ch)
    )
    return _RE_PALAVRA.findall(sem_acento)


def _telhas(palavras: Sequence[str], tamanho: int = TAMANHO_TELHA) -> set[str]:
    if len(palavras) < tamanho:
        return set()
    return {" ".join(palavras[i : i + tamanho]) for i in range(len(palavras) - tamanho + 1)}


def _hash_telha(telha: str) -> int:
    dig = hashlib.blake2b(telha.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(dig, "big") % _PRIMO


def calcular_assinatura(texto: str) -> tuple[int, ...] | None:
    """Devolve assinatura MinHash de 64 inteiros, ou None se houver menos de 50 telhas."""
    telhas = _telhas(_normalizar_palavras(texto))
    if len(telhas) < MIN_TELHAS:
        return None
    hashes = [_hash_telha(t) for t in telhas]
    return tuple(min((a * h + b) % _PRIMO for h in hashes) for a, b in _COEFICIENTES)


def semelhanca_minhash(a: Sequence[int], b: Sequence[int]) -> float:
    """Semelhança de Jaccard estimada pela fração de posições iguais."""
    if not a or len(a) != len(b):
        return 0.0
    iguais = sum(1 for x, y in zip(a, b, strict=True) if x == y)
    return iguais / len(a)


def verificar_quase_duplicata(
    texto: str,
    referencia: str,
    memoria: RegistroTrabalho | None,
    *,
    limiar: float = LIMIAR_SEMELHANCA,
) -> tuple[str | None, list[int] | None]:
    """Calcula a assinatura e, se houver memória do trabalho, compara e anota sob trava.

    Devolve `(quase_duplicata_de, assinatura_lista)`.
    """
    assinatura = calcular_assinatura(texto)
    if assinatura is None:
        return None, None
    ass_lista = list(assinatura)
    if memoria is None:
        return None, ass_lista
    dup = memoria.comparar_e_anotar_assinatura(
        referencia,
        assinatura,
        semelhanca=semelhanca_minhash,
        limiar=limiar,
    )
    return dup, ass_lista
