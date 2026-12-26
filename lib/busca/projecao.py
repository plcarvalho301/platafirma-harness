"""Leitura de projeção compilada em `busca ler projecao:<slug>`.

A vista `registro/vistas/projecao-<slug>.yaml` da própria release autoriza a leitura e
diz que arquivo ou pasta de `projecoes/current` se lê; o texto da chamada não escolhe caminho.
A pasta termina em barra no campo `lugar`, e a leitura dela junta `indice.json` com os arquivos
que ele lista, na chave `detalhes`.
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
    VERSAO_FORMATO,
    ErroProjecao,
    _digest_canonico,
    caminho_projecao,
    ler_projecao_json,
)

PREFIXO = "projecao:"
_LEITOR = "verbo:busca"
_OPCOES = frozenset({"--json", "--inteiro"})
_REGRA = "verbo:busca#leitura-de-projecoes-compiladas"
_RE_SLUG = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_RE_ARQUIVO_DA_PASTA = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*\.yaml$")
_PASTA_DAS_PROJECOES = ("projecoes", "current")
_INDICE = "indice.json"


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


def _lugar_declarado(arvore: Path, chave: str) -> tuple[str, bool]:
    """Devolve o lugar que a vista declara, relativo a `projecoes/current`, e se ele é uma pasta."""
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
            4,
            "projecao-nao-autorizada",
            onde="busca ler",
            recebido=chave,
            regra=_REGRA,
            cura="Leia uma projeção cuja vista liste verbo:busca entre os leitores.",
            proximo="busca consultar --classe vista",
        )
    lugar = str(vista.get("lugar") or "")
    partes = PurePosixPath(lugar).parts
    if partes[:2] != _PASTA_DAS_PROJECOES or len(partes) == len(_PASTA_DAS_PROJECOES) or ".." in partes:
        raise _indisponivel(chave, "a vista não declara arquivo nem pasta dentro de projecoes/current")
    return "/".join(partes[2:]), lugar.endswith("/")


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


def _ler_retrato(chave: str, arquivo: Path) -> dict[str, Any]:
    try:
        documento = ler_projecao_json(arquivo.name, caminho_explicito=arquivo)
    except (ErroProjecao, UnicodeDecodeError) as exc:
        raise _indisponivel(chave, exc) from exc
    procedencia = documento.get("procedencia")
    conteudo = {k: v for k, v in documento.items() if k not in ("versao_formato", "procedencia")}
    if not isinstance(procedencia, Mapping) or procedencia.get("digest") != _digest_canonico(conteudo):
        raise _indisponivel(chave, "o digest gravado não bate com o conteúdo")
    return documento


def _ler_detalhe(chave: str, pasta: Path, linha: Mapping[str, Any]) -> dict[str, Any]:
    """Abre o arquivo de uma linha do índice e confere o digest contra o conteúdo e contra a linha."""
    nome = str(linha["arquivo"])
    if not _RE_ARQUIVO_DA_PASTA.fullmatch(nome):
        raise _indisponivel(chave, f"o índice aponta {nome!r}, que não é arquivo da pasta da projeção")
    try:
        documento = yaml.safe_load((pasta / nome).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise _indisponivel(chave, f"{nome} ausente ou ilegível") from exc
    if not isinstance(documento, dict) or documento.get("versao_formato") != VERSAO_FORMATO:
        raise _indisponivel(chave, f"{nome} fora do formato versão {VERSAO_FORMATO}")
    procedencia = documento.get("procedencia")
    gravado = procedencia.get("digest") if isinstance(procedencia, Mapping) else None
    # Ao contrário do índice, a conta do arquivo cobre `versao_formato` e leva o prefixo do algoritmo.
    conferido = "sha256:" + _digest_canonico({k: v for k, v in documento.items() if k != "procedencia"})
    if gravado != conferido or linha.get("digest") != conferido:
        raise _indisponivel(chave, f"o digest de {nome} não bate com o conteúdo ou com o índice")
    return documento


def _ler_pasta(chave: str, pasta: Path) -> dict[str, Any]:
    """Devolve o índice inteiro mais `detalhes`, com o conteúdo de cada arquivo listado, pelo slug."""
    # O ponteiro `current` se resolve uma vez, para uma promoção no meio não misturar duas compilações.
    fixa = pasta.resolve()
    indice = _ler_retrato(chave, fixa / _INDICE)
    linhas = [
        linha
        for valor in indice.values()
        if isinstance(valor, list)
        for linha in valor
        if isinstance(linha, Mapping) and linha.get("arquivo")
    ]
    return {**indice, "detalhes": {str(linha.get("slug")): _ler_detalhe(chave, fixa, linha) for linha in linhas}}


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
        lugar, eh_pasta = _lugar_declarado(arvore, chaves[0])
        caminho = caminho_projecao(lugar, env=env)
        documento = _ler_pasta(chaves[0], caminho) if eh_pasta else _ler_retrato(chaves[0], caminho)
    except Recusa as rec:
        return escrever(rec, como_json=True, fluxo=erro, verbo="busca", ato="ler")
    if "--json" not in resto:
        proc = documento["procedencia"]
        saida.write(f"{chaves[0]} · digest {proc['digest']} · compilada em {proc.get('compilado_em')}\n")
    saida.write(json.dumps(documento, ensure_ascii=False) + "\n")
    saida.flush()
    return 0
