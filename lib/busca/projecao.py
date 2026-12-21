"""Leitura de projeção compilada em `busca ler projecao:<slug>`.

A vista `registro/vistas/projecao-<slug>.yaml` da própria release autoriza a leitura e
diz que arquivo de `projecoes/current` se lê; o texto da chamada não escolhe caminho.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, TextIO

import yaml
from cliente_io.recusa import Recusa, escrever
from projecoes.compilador import (
    ErroProjecao,
    _digest_canonico,
    ler_projecao_json,
    raiz_projecoes,
)

PREFIXO = "projecao:"
_LEITOR = "verbo:busca"
_OPCOES = frozenset({"--json", "--inteiro"})
_REGRA = "verbo:busca#leitura-de-projecoes-compiladas"
_RE_SLUG = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_PASTA_DAS_PROJECOES = ("projecoes", "current")


def pede_projecao(resto: Sequence[str]) -> bool:
    """Diz se a chamada traz chave `projecao:` (e não um `--termo` com esse texto)."""
    return any(t.startswith(PREFIXO) and (i == 0 or resto[i - 1] != "--termo") for i, t in enumerate(resto))


def _abrir_vista(arvore: Path, slug: str) -> Mapping[str, Any]:
    try:
        texto = (arvore / "registro" / "vistas" / f"projecao-{slug}.yaml").read_text(encoding="utf-8")
        vista = yaml.safe_load(texto)
    except (OSError, yaml.YAMLError):
        return {}
    return vista if isinstance(vista, Mapping) else {}


def _nome_do_arquivo(arvore: Path, chave: str) -> str:
    """Devolve o arquivo que a vista declara, relativo a `projecoes/current`."""
    slug = chave.removeprefix(PREFIXO)
    if not _RE_SLUG.fullmatch(slug):
        raise Recusa(
            2,
            "chave-mal-formada",
            onde="busca ler",
            recebido=chave,
            regra=_REGRA,
            cura="Informe uma projeção na forma projecao:<slug> em kebab-case.",
            proximo="busca consultar --classe vista",
        )
    caminho_vista = arvore / "registro" / "vistas" / f"projecao-{slug}.yaml"
    if not caminho_vista.is_file():
        raise Recusa(
            1,
            "projecao-inexistente",
            onde="busca ler",
            recebido=chave,
            regra=_REGRA,
            cura="Consulte as vistas declaradas para conferir o slug da projeção.",
            proximo="busca consultar --classe vista",
            fatos={"projecao": slug},
        )
    vista = _abrir_vista(arvore, slug)
    if _LEITOR not in (vista.get("leitor") or ()):
        raise Recusa(
            3,
            "projecao-nao-autorizada",
            onde="busca ler",
            recebido=chave,
            regra=_REGRA,
            cura="Leia uma projeção cuja vista liste verbo:busca entre os leitores.",
            proximo="busca consultar --classe vista",
        )
    partes = PurePosixPath(str(vista.get("lugar") or "")).parts
    if partes[:2] != _PASTA_DAS_PROJECOES or len(partes) == len(_PASTA_DAS_PROJECOES) or ".." in partes:
        raise _indisponivel(chave, "a vista não declara arquivo dentro de projecoes/current")
    return "/".join(partes[2:])


def _indisponivel(chave: str, detalhe: object) -> Recusa:
    return Recusa(
        3,
        "projecao-indisponivel",
        onde="busca ler",
        recebido=chave,
        regra=_REGRA,
        cura=f"Registre o defeito e confira a última promoção do harness: {detalhe}.",
        proximo="ops verificar instancia release:harness --regua declarado",
    )


def _ler_retrato(chave: str, nome: str, env: Mapping[str, str] | None) -> dict[str, Any]:
    try:
        documento = ler_projecao_json(nome, raiz_projecoes(env=env))
    except (ErroProjecao, UnicodeDecodeError) as exc:
        raise _indisponivel(chave, exc) from exc
    procedencia = documento.get("procedencia")
    conteudo = {k: v for k, v in documento.items() if k not in ("versao_formato", "procedencia")}
    if not isinstance(procedencia, Mapping) or procedencia.get("digest") != _digest_canonico(conteudo):
        raise _indisponivel(chave, "o digest gravado não bate com o conteúdo")
    return documento


def executar_ler_projecao(
    resto: Sequence[str],
    *,
    arvore: Path,
    saida: TextIO,
    erro: TextIO,
    env: Mapping[str, str] | None = None,
) -> int:
    """Escreve em `saida` o documento JSON raiz da projeção, ou recusa sem conteúdo parcial."""
    chaves = [t for t in resto if t not in _OPCOES]
    try:
        if len(chaves) != 1:
            raise Recusa(
                2,
                "combinacao-invalida",
                onde="busca ler",
                recebido=" ".join(resto),
                regra=_REGRA,
                cura="Peça uma projeção por chamada, só com --json ou --inteiro.",
                proximo="busca ler projecao:<slug> --json",
            )
        documento = _ler_retrato(chaves[0], _nome_do_arquivo(arvore, chaves[0]), env)
    except Recusa as rec:
        return escrever(rec, como_json=True, fluxo=erro, verbo="busca", ato="ler")
    if "--json" not in resto:
        proc = documento["procedencia"]
        saida.write(f"{chaves[0]} · digest {proc['digest']} · compilada em {proc.get('compilado_em')}\n")
    saida.write(json.dumps(documento, ensure_ascii=False) + "\n")
    saida.flush()
    return 0
