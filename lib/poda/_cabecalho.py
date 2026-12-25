"""O que o cabeçalho do verbo declara: que atos escrevem, a forma do retorno e o perfil de limpeza.

Guarda, por caminho, o último cabeçalho lido. A promoção do harness troca o arquivo, e com ele
a identidade no disco, que é o que faz reler.
"""

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import islice
from pathlib import Path

FORMA_PADRAO = "listagem"
_FORMAS = frozenset({"json", FORMA_PADRAO, "relatorio", "log"})
_LINHAS_DO_CABECALHO = 80
_SO_LE = ("sim — só lê", "sim — so le")
_RE_CHAVE = re.compile(r"^#\s*(forma|poda|instancia)\s*:\s*(\S+)")
_RE_VOLTA = re.compile(r"^#\s*volta\s*:\s*([\w-]+)\s*=\s*(.*?)\s*$")
_RE_ATO_E_ACAO = re.compile(r"([\w-]+)\s*\(([^,)]*),")
# O motor recebe a instância antes do ato e não a declara no cabeçalho nem no registro.
_INSTANCIAS_SEM_DECLARACAO = (("motor", "rag"),)


@dataclass(frozen=True, slots=True)
class Cabecalho:
    """As declarações de um verbo e a identidade do arquivo de onde saíram."""

    identidade: tuple[int, ...]
    forma: str
    cosmetica: bool
    atos_da_cosmetica: frozenset[str]
    instancias: frozenset[str]
    escrevem: frozenset[str]

    def perfil(self, ato: str) -> str:
        """Perfil de limpeza declarado para o ato, ou vazio."""
        vale = self.cosmetica and (not self.atos_da_cosmetica or ato in self.atos_da_cosmetica)
        return "cosmetica" if vale else ""


# Só troca de referência por chave: quem lê vê o cabeçalho anterior inteiro ou o novo inteiro.
_LIDOS: dict[str, Cabecalho] = {}


def _identidade(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)


def _separar(valor: str) -> frozenset[str]:
    return frozenset(item for item in valor.split(",") if item)


def _atos_que_escrevem(linha: str) -> set[str]:
    volta = _RE_VOLTA.match(linha)
    escrevem = {volta[1]} if volta and volta[2] and volta[2] not in _SO_LE else set()
    if linha.lstrip().startswith("#") and "atos:" in linha:
        escrevem.update(
            ato for ato, acao in _RE_ATO_E_ACAO.findall(linha) if "escrita" in acao.lower()
        )
    return escrevem


def _montar(linhas: Sequence[str], identidade: tuple[int, ...]) -> Cabecalho:
    forma, cosmetica, atos_da_cosmetica = FORMA_PADRAO, False, frozenset()
    instancias: set[str] = set()
    escrevem: set[str] = set()
    for linha in linhas:
        escrevem |= _atos_que_escrevem(linha)
        declaracao = _RE_CHAVE.match(linha)
        if not declaracao:
            continue
        chave, valor = declaracao.groups()
        if chave == "instancia":
            instancias |= _separar(valor)
        elif chave == "forma" and valor in _FORMAS:
            forma = valor
        elif chave == "poda":
            regime, _, atos = valor.partition("@")
            cosmetica, atos_da_cosmetica = regime.lower() == "cosmetica", _separar(atos)
    return Cabecalho(
        identidade, forma, cosmetica, atos_da_cosmetica, frozenset(instancias), frozenset(escrevem)
    )


def ler_cabecalho(binario: str) -> Cabecalho | None:
    """Devolve o cabeçalho em vigor no arquivo, ou `None` quando ele não pode ser lido."""
    guardado = _LIDOS.get(binario)
    try:
        if guardado is not None and _identidade(os.stat(binario)) == guardado.identidade:
            return guardado
        with open(binario, encoding="utf-8", errors="replace") as arquivo:
            # Do arquivo já aberto: a release troca por atalho, e a identidade lida pelo
            # caminho poderia ser de outro arquivo.
            identidade = _identidade(os.fstat(arquivo.fileno()))
            linhas = list(islice(arquivo, _LINHAS_DO_CABECALHO))
    except (OSError, ValueError):
        return None
    cabecalho = _montar(linhas, identidade)
    _LIDOS[binario] = cabecalho
    return cabecalho


def _instancias_das_faces(faces: Mapping | None) -> tuple[set[str], set[str]]:
    instancias: set[str] = set()
    sem_instancia: set[str] = set()
    for face in (faces or {}).values():
        if isinstance(face, Mapping):
            instancias.add(str(face.get("instancia") or "").strip())
            sem_instancia.update(str(ato).strip() for ato in face.get("sem_instancia") or ())
    return instancias - {""}, sem_instancia


def resolver_ato(
    ato: str, argv: Sequence[str], faces: Mapping | None, cabecalho: Cabecalho | None
) -> str:
    """Diz que ato a chamada rodou: o que vem depois da instância, quando o verbo tem instância."""
    posicionais = [item for item in argv[1:] if item and not item.startswith("-")]
    if not posicionais:
        return ato
    primeiro = posicionais[0]
    if len(posicionais) == 1:
        return primeiro
    instancias, sem_instancia = _instancias_das_faces(faces)
    if cabecalho is not None:
        instancias |= cabecalho.instancias
    if primeiro in sem_instancia:
        return primeiro
    sem_declaracao = (Path(argv[0]).name, primeiro) in _INSTANCIAS_SEM_DECLARACAO
    return posicionais[1] if primeiro in instancias or sem_declaracao else primeiro
