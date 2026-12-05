"""CSV canônica: ordem tipada total, nulo distinto de NaN e UTC."""

from __future__ import annotations

import csv
import hashlib
import io
from datetime import UTC, datetime
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from pathlib import Path
from typing import BinaryIO

from . import Falha, exigir


class _EscritorHash:
    def __init__(self, destino: BinaryIO | None) -> None:
        self._destino = destino
        self._hash = hashlib.sha256()
        self.bytes = 0

    def write(self, texto: str) -> int:
        dados = texto.encode("utf-8")
        self._hash.update(dados)
        self.bytes += len(dados)
        if self._destino is not None:
            self._destino.write(dados)
        return len(texto)

    def hexdigest(self) -> str:
        return self._hash.hexdigest()


def valor(texto: str, tipo: str, ser: dict) -> tuple[tuple, str]:
    if texto == str(ser["nulo"]):
        return (0, ""), str(ser["nulo"])
    if texto == str(ser["nan"]):
        exigir(tipo in {"real", "decimal"}, "nan-fora-de-numero", 4)
        return (2, ""), str(ser["nan"])
    try:
        if tipo == "uuid":
            import uuid

            v = str(uuid.UUID(texto))
            return (1, v), v
        if tipo == "inteiro":
            v = int(texto)
            return (1, v), str(v)
        if tipo in {"real", "decimal"}:
            v = Decimal(texto)
            exigir(v.is_finite(), "numero-nao-finito", 4)
            v = v.quantize(
                Decimal(1).scaleb(-ser["decimais"]), rounding=ROUND_HALF_EVEN
            )
            return (1, v), format(v, "f")
        if tipo == "instante":
            v = datetime.fromisoformat(texto.replace("Z", "+00:00"))
            exigir(v.tzinfo is not None, "instante-sem-fuso", 4)
            v = v.astimezone(UTC)
            return (1, v), v.isoformat(timespec="microseconds")
        if tipo == "data":
            from datetime import date

            v = date.fromisoformat(texto)
            return (1, v), v.isoformat()
        if tipo == "booleano":
            exigir(texto.lower() in {"true", "false"}, "booleano-invalido", 4)
            v = texto.lower()
            return (1, v), v
        return (1, texto), texto
    except (ValueError, InvalidOperation):
        raise Falha(4, "saida-tipo-invalido") from None


def _canonizar_para_stream(
    arquivo: Path, destino: BinaryIO | None, tabela: dict, ser: dict
) -> dict:
    colunas = tabela["colunas"]
    nomes = [c["nome"] for c in colunas]
    tipos = [c["tipo"] for c in colunas]
    ordem_idx = [nomes.index(n) for n in tabela["ordem"]]
    n_cols = len(nomes)
    desordenado = False
    linhas = 0
    escritor = _EscritorHash(destino)
    w = csv.writer(escritor, lineterminator="\n")
    w.writerow(nomes)
    prev_chave = None
    try:
        with open(arquivo, newline="", encoding="utf-8") as f:
            leitor = csv.reader(f)
            exigir(next(leitor, None) == nomes, "saida-colunas-nao-declaradas", 4)
            for row in leitor:
                exigir(len(row) == n_cols, "saida-linha-invalida", 4)
                pares = [valor(t, tp, ser) for t, tp in zip(row, tipos)]
                chave = tuple(pares[i][0] for i in ordem_idx)
                if prev_chave is not None:
                    if chave == prev_chave:
                        raise Falha(4, "ordem-sem-desempate")
                    if chave < prev_chave:
                        desordenado = True
                        break
                w.writerow([p[1] for p in pares])
                prev_chave = chave
                linhas += 1
    except (OSError, UnicodeError, csv.Error):
        raise Falha(4, "saida-csv-invalida") from None
    if not desordenado:
        return {
            "linhas": linhas,
            "bytes": escritor.bytes,
            "sha256": escritor.hexdigest(),
        }
    if destino is not None:
        destino.seek(0)
        destino.truncate()
    registros = []
    try:
        with open(arquivo, newline="", encoding="utf-8") as f:
            leitor = csv.reader(f)
            exigir(next(leitor, None) == nomes, "saida-colunas-nao-declaradas", 4)
            for row in leitor:
                exigir(len(row) == n_cols, "saida-linha-invalida", 4)
                pares = [valor(t, tp, ser) for t, tp in zip(row, tipos)]
                chave = tuple(pares[i][0] for i in ordem_idx)
                registros.append((chave, [p[1] for p in pares]))
    except (OSError, UnicodeError, csv.Error):
        raise Falha(4, "saida-csv-invalida") from None
    registros.sort(key=lambda p: p[0])
    exigir(
        all(a[0] != b[0] for a, b in zip(registros, registros[1:])),
        "ordem-sem-desempate",
        4,
    )
    escritor = _EscritorHash(destino)
    w = csv.writer(escritor, lineterminator="\n")
    w.writerow(nomes)
    for _, linha in registros:
        w.writerow(linha)
    linhas = len(registros)
    registros.clear()
    return {
        "linhas": linhas,
        "bytes": escritor.bytes,
        "sha256": escritor.hexdigest(),
    }


def canonizar_arquivo(arquivo: Path, destino: Path, tabela: dict, ser: dict) -> dict:
    with open(destino, "wb") as out:
        return _canonizar_para_stream(arquivo, out, tabela, ser)


def canonizar(arquivo: Path, tabela: dict, ser: dict) -> dict:
    buf = io.BytesIO()
    meta = _canonizar_para_stream(arquivo, buf, tabela, ser)
    return {"conteudo": buf.getvalue(), **meta}


def conferir_sha(conteudo: bytes, esperado: str) -> None:
    exigir(hashlib.sha256(conteudo).hexdigest() == esperado, "base-adulterada", 5)
