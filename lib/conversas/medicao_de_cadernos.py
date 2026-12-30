"""Medição dos cadernos do NotebookLM dentro de um pacote de exportação, sem gravar.

De cada caderno saem contagens: as fontes por tipo de origem e por tamanho, as notas, os artefatos, as buscas
de fontes e, em cada histórico de conversa, as marcas de quem fala e de hora. O caderno aparece pelo número
de ordem, porque o nome dele é do dono.
"""
from __future__ import annotations

import json
import re
import zipfile
from collections import Counter, defaultdict
from collections.abc import Iterator
from pathlib import PurePosixPath

_PASTA = "NotebookLM"
_PARTES = {
    "Sources": "fontes", "Notes": "notas", "Artifacts": "artefatos", "Chat History": "históricos de conversa",
    "Discovered Sources": "buscas de fontes",
}
_DADOS = " metadata.json"
_MIB = 1 << 20
# Várias fontes têm este tamanho, o que sugere corte na exportação.
_CORTE = 5 * _MIB // 2
_FAIXAS = (
    (100 * 1024, "até 100 KiB"), (_MIB, "até 1 MiB"), (_CORTE - 64 * 1024, "até 2,4 MiB"),
    (_CORTE + 64 * 1024, "perto de 2,5 MiB"),
)
_MARCAS_DE_QUEM_FALA = frozenset({"MODEL", "USER", "HUMAN", "ASSISTANT", "SYSTEM"})
_RE_ROTULO = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,40}")
_RE_MARCA = re.compile(r"\b([A-Z]{4,10})\s*:")
_RE_HORA = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}|\d{1,2}/\d{1,2}/\d{4},? \d{1,2}:\d{2}")
# O interior de cada etiqueta: o texto da conversa vem com os sinais de menor e maior escapados.
_RE_ETIQUETA = re.compile(r"<([A-Za-z][A-Za-z0-9]{0,15})((?:\s[^<>]*)?)/?>")
_RE_ATRIBUTO = re.compile(r"\s([a-z][a-z-]{1,30})=")
_RE_VALOR = re.compile(r'"[^"]*"')
_RE_CLASSE = re.compile(r'\sclass="([^"]{1,200})"')
_MOSTRADOS = 15


def numerar_cadernos(caminhos: list[PurePosixPath]) -> dict[str, int]:
    """O número de ordem de cada caderno do pacote, pelo nome da pasta dele."""
    nomes = {c.parts[2] for c in caminhos if len(c.parts) > 3 and c.parts[1] == _PASTA}
    return {nome: n for n, nome in enumerate(sorted(nomes), 1)}


def pasta_do_caderno(caminho: PurePosixPath, cadernos: dict[str, int]) -> str | None:
    """A pasta do arquivo com o caderno pelo número, ou None no arquivo que não é de caderno."""
    partes = caminho.parts
    if len(partes) < 4 or partes[1] != _PASTA:
        return None
    pasta = f"{_PASTA}/caderno-{cadernos[partes[2]]:02d}"
    return f"{pasta}/{partes[3]}" if len(partes) > 4 and partes[3] in _PARTES else pasta


def _rotulo(valor: object) -> str:
    return valor if isinstance(valor, str) and _RE_ROTULO.fullmatch(valor) else "outro"


def _dado(pacote: zipfile.ZipFile, membro: zipfile.ZipInfo, *campos: str) -> object:
    """O campo de vocabulário fechado que o arquivo de dados traz, descendo pelos nomes dados."""
    try:
        valor = json.loads(pacote.read(membro))
    except ValueError:
        return None
    for campo in campos:
        valor = valor.get(campo) if isinstance(valor, dict) else None
    return valor


def _faixa(tamanho: int) -> str:
    if tamanho == _CORTE:
        return "exatamente 2,5 MiB"
    return next((nome for teto, nome in _FAIXAS if tamanho <= teto), "acima de 2,5 MiB")


def _mais_comuns(nome: str, conta: Counter[str]) -> Iterator[str]:
    if conta:
        yield f"{nome}: " + " ".join(f"{item}={n}" for item, n in conta.most_common(_MOSTRADOS))


def _medir_historico(dados: bytes) -> Iterator[str]:
    """As marcas de quem fala e de hora de um histórico de conversa, e as etiquetas que o formam."""
    texto = dados.decode("utf-8", errors="replace")
    marcas = Counter(m if m in _MARCAS_DE_QUEM_FALA else "outra" for m in _RE_MARCA.findall(texto))
    yield f"bytes={len(dados)}"
    yield f"marcas de hora={len(_RE_HORA.findall(texto))}"
    yield from _mais_comuns("marcas de quem fala", marcas)
    etiquetas: Counter[str] = Counter()
    atributos: Counter[str] = Counter()
    classes: Counter[str] = Counter()
    for etiqueta, interior in _RE_ETIQUETA.findall(texto):
        etiquetas[etiqueta.lower()] += 1
        # Sem o valor entre aspas, que pode trazer texto do dono com um sinal de igual.
        atributos.update(_RE_ATRIBUTO.findall(_RE_VALOR.sub('""', interior)))
        classes.update(c for grupo in _RE_CLASSE.findall(interior) for c in grupo.split() if _RE_ROTULO.fullmatch(c))
    yield from _mais_comuns("etiquetas", etiquetas)
    yield from _mais_comuns("atributos", atributos)
    yield from _mais_comuns("classes", classes)


def _medir_caderno(pacote: zipfile.ZipFile, membros: list[zipfile.ZipInfo]) -> Iterator[str]:
    conta: Counter[str] = Counter()
    historicos: list[zipfile.ZipInfo] = []
    for membro in membros:
        partes = PurePosixPath(membro.filename).parts
        parte = _PARTES.get(partes[3]) if len(partes) > 4 else None
        de_dados = membro.filename.endswith(_DADOS)
        if parte == "fontes" and de_dados:
            origem = _dado(pacote, membro, "metadata", "originalSourceContentType")
            conta[f"fontes de origem {_rotulo(origem)}"] += 1
        elif parte == "fontes":
            conta["fontes"] += 1
            conta[f"fontes de tamanho {_faixa(membro.file_size)}"] += 1
        elif parte == "artefatos" and de_dados and len(partes) == 5:
            conta["artefatos"] += 1
            conta[f"artefatos do tipo {_rotulo(_dado(pacote, membro, 'type'))}"] += 1
        elif parte == "artefatos":
            conta["arquivos de artefato"] += 1
        elif parte == "históricos de conversa":
            conta[parte] += 1
            historicos.append(membro)
        elif parte is not None:
            conta[parte] += 1
    for nome, n in sorted(conta.items()):
        yield f"{nome}={n}"
    for ordem, membro in enumerate(historicos, 1):
        for linha in _medir_historico(pacote.read(membro)):
            yield f"histórico {ordem}: {linha}"


def medir_cadernos(
    pacote: zipfile.ZipFile, membros: list[zipfile.ZipInfo], cadernos: dict[str, int]
) -> Iterator[str]:
    """As contagens de cada caderno do pacote, na ordem dos números."""
    por_caderno: defaultdict[int, list[zipfile.ZipInfo]] = defaultdict(list)
    for membro in membros:
        partes = PurePosixPath(membro.filename).parts
        if len(partes) > 3 and partes[1] == _PASTA:
            por_caderno[cadernos[partes[2]]].append(membro)
    for numero, dele in sorted(por_caderno.items()):
        for linha in _medir_caderno(pacote, dele):
            yield f"caderno-{numero:02d}: {linha}"
