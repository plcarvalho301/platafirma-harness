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
from collections.abc import Callable, Iterator
from pathlib import PurePosixPath

_PASTA = "NotebookLM"
# O arquivo do caderno fica em Takeout/NotebookLM/<caderno>/<parte>/<arquivo>.
_NIVEL_DO_CADERNO = 2
_NIVEL_DA_PARTE = 3
_FONTES, _ARTEFATOS, _HISTORICOS = "Sources", "Artifacts", "Chat History"
_PARTES = {
    _FONTES: "fontes", "Notes": "notas", _ARTEFATOS: "artefatos", _HISTORICOS: "históricos de conversa",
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


def _no_caderno(caminho: PurePosixPath) -> tuple[str, str | None] | None:
    """O nome do caderno e a parte dele em que o arquivo está, ou None no arquivo que não é de caderno."""
    partes = caminho.parts
    if len(partes) <= _NIVEL_DA_PARTE or partes[1] != _PASTA:
        return None
    parte = partes[_NIVEL_DA_PARTE] if len(partes) > _NIVEL_DA_PARTE + 1 else None
    return partes[_NIVEL_DO_CADERNO], parte if parte in _PARTES else None


def numerar_cadernos(caminhos: list[PurePosixPath]) -> dict[str, int]:
    """O número de ordem de cada caderno do pacote, pelo nome da pasta dele."""
    nomes = {achado[0] for caminho in caminhos if (achado := _no_caderno(caminho))}
    return {nome: n for n, nome in enumerate(sorted(nomes), 1)}


def pasta_do_caderno(caminho: PurePosixPath, cadernos: dict[str, int]) -> str | None:
    """A pasta do arquivo com o caderno pelo número, ou None no arquivo que não é de caderno."""
    achado = _no_caderno(caminho)
    if achado is None:
        return None
    nome, parte = achado
    pasta = f"{_PASTA}/caderno-{cadernos[nome]:02d}"
    return f"{pasta}/{parte}" if parte else pasta


def _rotulo(valor: object) -> str:
    return valor if isinstance(valor, str) and _RE_ROTULO.fullmatch(valor) else "outro"


def _dado(pacote: zipfile.ZipFile, membro: zipfile.ZipInfo, *campos: str) -> object:
    """O campo de vocabulário fechado do arquivo de dados, descendo pelos nomes; o que não se lê conta em `outro`."""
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


def _contar_fonte(pacote: zipfile.ZipFile, membro: zipfile.ZipInfo, conta: Counter[str]) -> None:
    if membro.filename.endswith(_DADOS):
        origem = _dado(pacote, membro, "metadata", "originalSourceContentType")
        conta[f"fontes de origem {_rotulo(origem)}"] += 1
    else:
        conta["fontes"] += 1
        conta[f"fontes de tamanho {_faixa(membro.file_size)}"] += 1


def _contar_artefato(pacote: zipfile.ZipFile, membro: zipfile.ZipInfo, conta: Counter[str]) -> None:
    # O arquivo de dados do artefato fica direto na pasta; o que ele gerou, numa pasta com o nome dele.
    direto = len(PurePosixPath(membro.filename).parts) == _NIVEL_DA_PARTE + 2
    if direto and membro.filename.endswith(_DADOS):
        conta["artefatos"] += 1
        conta[f"artefatos do tipo {_rotulo(_dado(pacote, membro, 'type'))}"] += 1
    else:
        conta["arquivos de artefato"] += 1


_CONTADORES: dict[str, Callable[[zipfile.ZipFile, zipfile.ZipInfo, Counter[str]], None]] = {
    _FONTES: _contar_fonte, _ARTEFATOS: _contar_artefato,
}


def _medir_caderno(pacote: zipfile.ZipFile, membros: list[zipfile.ZipInfo]) -> Iterator[str]:
    conta: Counter[str] = Counter()
    historicos: list[zipfile.ZipInfo] = []
    for membro in membros:
        achado = _no_caderno(PurePosixPath(membro.filename))
        parte = achado[1] if achado else None
        contador = _CONTADORES.get(parte or "")
        if contador is not None:
            contador(pacote, membro, conta)
        elif parte is not None:
            conta[_PARTES[parte]] += 1
        if parte == _HISTORICOS:
            historicos.append(membro)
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
        achado = _no_caderno(PurePosixPath(membro.filename))
        if achado is not None:
            por_caderno[cadernos[achado[0]]].append(membro)
    for numero, dele in sorted(por_caderno.items()):
        for linha in _medir_caderno(pacote, dele):
            yield f"caderno-{numero:02d}: {linha}"
