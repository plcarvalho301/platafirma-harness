"""titulo_do_documento.py — o título de cada ficha, lido no primeiro cabeçalho do documento publicado dela.

O rótulo gravado na ficha não serve de título, porque é único na classe e dois documentos podem ter
o mesmo título. Nada fica guardado entre chamadas: o título sai do arquivo que está na release.

Contrato: platafirma-casa@referencias/instancias/verbo/busca.md, «O título do documento».
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from itertools import islice
from pathlib import Path
from typing import Any

from cliente_io.vedacao import eh_segredo

from .catalogo_db import CLASSE_DAS_CLASSES, casa_na_release

_CLASSE_SEGREDO = "segredo"
_LINHAS_DO_COMECO = 200                  # o título abre o documento; o resto do arquivo não se lê
_CERCAS_DE_CODIGO = ("```", "~~~")
_LIMITE_DOS_METADADOS = "---"
_RE_SEGMENTO = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_RE_CABECALHO = re.compile(r"#{1,6}\s+(.+?)\s*#*")
_RE_MARCACAO = re.compile(
    r"`([^`]+)`|\[([^\]]+)\]\([^)\s]+\)|\*\*(.+?)\*\*|(?<!\*)\*(?!\s)([^*]+?)(?<!\s)\*(?!\*)"
)
_RE_CHAVE_NO_CONJUNTO = re.compile(r"^- (?:chave|slug): (\S+)$", re.MULTILINE)


def chaves_do_conjunto(corpo: str) -> list[str]:
    """As chaves do conjunto de uma classe, na linha que abre cada ficha do YAML.

    Só essa linha interessa aqui, e abrir o YAML inteiro da classe grande custaria mais que ler os títulos.
    """
    return _RE_CHAVE_NO_CONJUNTO.findall(corpo)


def _linhas_de_texto(linhas: Iterable[str]) -> Iterator[str]:
    """As linhas fora dos metadados do começo e dos blocos de código."""
    fecho = ""
    for n, bruta in enumerate(linhas):
        linha = bruta.strip()
        if fecho:
            if linha.startswith(fecho):
                fecho = ""
        elif n == 0 and linha == _LIMITE_DOS_METADADOS:
            fecho = _LIMITE_DOS_METADADOS
        elif linha.startswith(_CERCAS_DE_CODIGO):
            fecho = linha[:3]
        else:
            yield linha


def _sem_marcacao(texto: str) -> str:
    return _RE_MARCACAO.sub(lambda m: next(g for g in m.groups() if g is not None), texto)


def _titulo_escrito(documento: Path) -> str:
    """O primeiro cabeçalho do arquivo, sem marcação; vazio quando não há um ou o arquivo não se lê."""
    try:
        with documento.open(encoding="utf-8-sig") as arquivo:
            for linha in _linhas_de_texto(islice(arquivo, _LINHAS_DO_COMECO)):
                cabecalho = _RE_CABECALHO.fullmatch(linha)
                if cabecalho:
                    return _sem_marcacao(cabecalho[1])
    except (OSError, UnicodeDecodeError):
        return ""
    return ""


def _pastas_da_classe(classe: str, casa: Path) -> list[Path]:
    """Onde moram os documentos da classe: o que vale antes do que explica."""
    if classe == CLASSE_DAS_CLASSES:
        pastas = [casa / "referencias" / "classes"]
    else:
        pastas = [casa / "instancias" / classe, casa / "referencias" / "instancias" / classe]
    return [pasta for pasta in pastas if pasta.is_dir()]


def _achar_documento(pastas: Sequence[Path], slug: str) -> Path | None:
    """O arquivo do slug; o que é só número acha o arquivo que começa por ele, como nas políticas."""
    partes = slug.split(":")
    if not all(_RE_SEGMENTO.fullmatch(parte) for parte in partes):
        return None
    *subpastas, nome = partes
    for pasta in pastas:
        base = pasta.joinpath(*subpastas)
        exato = base / f"{nome}.md"
        if exato.is_file():
            return exato
        numerados = sorted(base.glob(f"{nome}-*.md")) if nome.isdecimal() else []
        if numerados:
            return numerados[0]
    return None


def titulos_dos_documentos(classe: str, chaves: Iterable[str], release: Path) -> dict[str, str]:
    """O título de cada chave da classe; a chave sem documento ou sem título fica fora do mapa.

    Quem chama já autorizou a leitura da classe. A classe segredo e a referência dela não se leem.
    """
    casa = casa_na_release(release)
    pastas = _pastas_da_classe(classe, casa)
    titulos: dict[str, str] = {}
    if not pastas:
        return titulos
    for chave in chaves:
        slug = chave.partition(":")[2] or chave
        dona = slug if classe == CLASSE_DAS_CLASSES else classe
        if dona == _CLASSE_SEGREDO:
            continue
        documento = _achar_documento(pastas, slug)
        if documento is None or eh_segredo(documento.relative_to(casa)):
            continue
        titulo = _titulo_escrito(documento)
        if titulo:
            titulos[chave] = titulo
    return titulos


def fichas_com_titulo(fichas: Sequence[Mapping[str, Any]], release: Path) -> list[dict[str, Any]]:
    """As mesmas fichas, cada uma com `titulo`, nulo quando não há documento."""
    por_classe: dict[str, list[str]] = {}
    for ficha in fichas:
        por_classe.setdefault(str(ficha["classe"]), []).append(str(ficha["chave"]))
    titulos = {
        (classe, chave): titulo
        for classe, chaves in por_classe.items()
        for chave, titulo in titulos_dos_documentos(classe, chaves, release).items()
    }
    return [
        {**ficha, "titulo": titulos.get((str(ficha["classe"]), str(ficha["chave"])))} for ficha in fichas
    ]
