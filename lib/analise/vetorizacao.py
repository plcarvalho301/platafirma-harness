"""Vetorização de colunas materializadas antes do cálculo isolado (#4392).

Roda na fase confiável do trabalhador (fora do bwrap sem rede), chamando a rota
`POST /motor/embeds/textos` do motor da casa (`motor:rag`), gravando os vetores
float32 normalizados e o índice em `/entrada` com hash registrado no manifesto.
"""

from __future__ import annotations

import array
import csv
import json
import math
import sys
import urllib.error
import urllib.request
from pathlib import Path

from . import Falha, exigir, hash_arquivo, json_canonico

csv.field_size_limit(sys.maxsize)

LOTE_TEXTOS = 128
TIMEOUT_HTTP_S = 180


def _instancia_motor(nome: str = "rag") -> tuple[str, str]:
    """Resolve URL base e token de escrita da instância do motor via leitor único."""
    import fichas_operacionais
    import raizes

    try:
        reg = fichas_operacionais.registro_instancias()
    except fichas_operacionais.LeitorIndisponivel:
        raise Falha(3, "leitor-operacional-indisponivel") from None
    inst = reg.get(nome)
    exigir(isinstance(inst, dict), "motor-nao-declarado:" + nome, 3)

    enderecos = inst.get("enderecos") or {}
    base_url = (enderecos.get("busca") or "").rstrip("/")
    if not base_url:
        ep = inst.get("endpoint") or ""
        if ep.endswith("/search"):
            base_url = ep[: -len("/search")].rstrip("/")
    exigir(bool(base_url), "motor-sem-endereco:" + nome, 3)

    token_path = inst.get("escrita_token_em") or inst.get("token_em") or ""
    exigir(bool(token_path), "motor-sem-token:" + nome, 3)
    p = Path(token_path)
    if not p.is_absolute():
        p = raizes.instancia() / "segredos" / p
    try:
        token = p.read_text(encoding="utf-8").strip()
    except OSError:
        raise Falha(3, "motor-token-ilegivel:" + nome) from None
    exigir(bool(token), "motor-token-vazio:" + nome, 3)
    return base_url, token


def _embed_lote(url: str, token: str, textos: list[str]) -> tuple[list[list[float]], int]:
    req = urllib.request.Request(
        url,
        data=json.dumps({"textos": textos}, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_HTTP_S) as resp:
            dados = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise Falha(3, f"motor-embeds-http:{exc.code}") from None
    except (urllib.error.URLError, OSError, ValueError):
        raise Falha(3, "motor-embeds-indisponivel") from None
    vetores = dados.get("vetores")
    dim = dados.get("dimensao")
    exigir(
        isinstance(vetores, list) and len(vetores) == len(textos) and isinstance(dim, int) and dim > 0,
        "motor-embeds-resposta-invalida",
        5,
    )
    return vetores, dim


def _normalizar_l2(v: list[float]) -> list[float]:
    norma = math.sqrt(sum(x * x for x in v))
    if norma <= 0.0:
        return v
    inv = 1.0 / norma
    return [x * inv for x in v]


def vetorizar(receita: dict, entrada: Path) -> dict:
    """Gera `<nome>.f32` e `<nome>.json` em `entrada` para cada bloco de `vetorizar`."""
    itens = receita.get("vetorizar") or []
    if not itens:
        return {}
    base_url, token = _instancia_motor("rag")
    url = base_url + "/motor/embeds/textos"

    metadados: dict[str, dict] = {}
    for spec in itens:
        nome = spec["nome"]
        tabela = spec["tabela"]
        coluna = spec["coluna"]
        arq_csv = entrada / (tabela + ".csv")
        exigir(arq_csv.is_file(), "tabela-vetorizar-ausente:" + tabela, 4)

        unicos: set[str] = set()
        with arq_csv.open(newline="", encoding="utf-8") as f:
            leitor = csv.DictReader(f)
            exigir(
                leitor.fieldnames is not None and coluna in leitor.fieldnames,
                "coluna-vetorizar-ausente:" + coluna,
                2,
            )
            for row in leitor:
                val = (row.get(coluna) or "").strip()
                if val:
                    unicos.add(val)

        textos = sorted(unicos)
        exigir(bool(textos), "textos-vetorizar-vazios:" + nome, 1)

        dimensao = 0
        buf = array.array("f")
        for i in range(0, len(textos), LOTE_TEXTOS):
            lote = textos[i : i + LOTE_TEXTOS]
            vetores, dim = _embed_lote(url, token, lote)
            if dimensao == 0:
                dimensao = dim
            else:
                exigir(dim == dimensao, "motor-embeds-dimensao-divergente", 5)
            for v in vetores:
                buf.extend(_normalizar_l2(v))
        if sys.byteorder != "little":
            buf.byteswap()

        arq_f32 = entrada / (nome + ".f32")
        arq_f32.write_bytes(buf.tobytes())
        arq_f32.chmod(0o400)

        meta_json = {
            "nome": nome,
            "tabela": tabela,
            "coluna": coluna,
            "n": len(textos),
            "dimensao": dimensao,
            "dtype": "float32",
            "normalizado_l2": True,
            "motor": "rag",
            "rota": "/motor/embeds/textos",
            "textos": textos,
        }
        arq_json = entrada / (nome + ".json")
        arq_json.write_text(json_canonico(meta_json), encoding="utf-8")
        arq_json.chmod(0o400)

        metadados[nome] = {
            "sha256": hash_arquivo(arq_f32),
            "indice_sha256": hash_arquivo(arq_json),
            "bytes": arq_f32.stat().st_size + arq_json.stat().st_size,
            "linhas": len(textos),
            "dimensao": dimensao,
            "motor": "rag",
        }
    return metadados
