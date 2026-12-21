"""Leitura do retrato compilado `projecoes/current/desfechos.json`.

Guarda, por caminho, a última tabela válida. A troca é de uma referência só: a chamada
em curso termina com a tabela que pegou, e o arquivo recusado não tira a anterior do ar.
"""

import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

_VERSAO_FORMATO = 1
_SITUACOES_DE_RECUO = ("nao-cumpre-a-regra", "parte-da-casa-falhou", "resultado-incerto", "nao-rodou")
_TEXTOS_DA_ENTRADA = ("situacao", "escopo", "frase", "gatilho_de_retorno", "regra", "cura", "proximo")
_VAZIO = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class _Tabela:
    digest: str
    situacoes: Mapping
    escopos: Mapping
    operacoes: Mapping
    verbos_compilados: frozenset
    verbos_da_porta: frozenset


@dataclass(frozen=True, slots=True)
class _Estado:
    assinatura: tuple | None
    tabela: _Tabela | None
    recusa: str


class _TabelaRecusada(ValueError):
    """O arquivo lido não serve; o texto é o motivo gravado na sessão."""


# Só troca de referência por chave: quem lê vê o estado anterior inteiro ou o novo inteiro.
_ESTADOS: dict[str, _Estado] = {}


def _congelar(valor):
    if isinstance(valor, Mapping):
        return MappingProxyType({chave: _congelar(item) for chave, item in valor.items()})
    if isinstance(valor, (list, tuple)):
        return tuple(_congelar(item) for item in valor)
    return valor


def _caminho_padrao():
    """Mesma ordem de variáveis de `lib/projecoes/compilador.py`."""
    projecoes = (os.environ.get("PF_PROJECOES_DIR") or "").strip()
    if not projecoes:
        raiz = (
            os.environ.get("PROD_RAIZ")
            or os.environ.get("PF_RELEASE_RAIZ")
            or os.environ.get("PLATAFIRMA_RELEASE_RAIZ")
            or "/opt/platafirma"
        ).strip()
        projecoes = os.path.join(raiz, "projecoes")
    return os.path.join(projecoes, "current", "desfechos.json")


def _digest_canonico(dados):
    """A mesma conta do compilador, sem importá-lo: a biblioteca não depende de outro pacote."""
    conteudo = {chave: valor for chave, valor in dados.items() if chave not in ("versao_formato", "procedencia")}
    canonico = json.dumps(conteudo, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonico.encode("utf-8")).hexdigest()


def _entrada_serve(entrada):
    return (
        isinstance(entrada, dict)
        and entrada.get("saida") in range(6)
        and all(isinstance(entrada.get(campo), str) for campo in _TEXTOS_DA_ENTRADA)
    )


def _forma_serve(dados):
    situacoes, escopos = dados.get("situacoes"), dados.get("escopos")
    if not isinstance(situacoes, dict) or not isinstance(escopos, dict) or "comum" not in escopos:
        return False
    for slug in _SITUACOES_DE_RECUO:
        situacao = situacoes.get(slug)
        if not isinstance(situacao, dict) or not situacao.get("frase"):
            return False
    return all(
        isinstance(codigos, dict) and all(_entrada_serve(entrada) for entrada in codigos.values())
        for codigos in escopos.values()
    )


def _montar(bruto):
    try:
        dados = json.loads(bruto)
    except (ValueError, RecursionError) as exc:
        raise _TabelaRecusada("arquivo-ilegivel") from exc
    if not isinstance(dados, dict):
        raise _TabelaRecusada("arquivo-ilegivel")
    if dados.get("versao_formato") != _VERSAO_FORMATO:
        raise _TabelaRecusada("versao-desconhecida")
    procedencia = dados.get("procedencia")
    digest = procedencia.get("digest") if isinstance(procedencia, dict) else None
    if digest != _digest_canonico(dados):
        raise _TabelaRecusada("digest-divergente")
    if not _forma_serve(dados):
        raise _TabelaRecusada("forma-invalida")
    listas = dados.get("listas_fechadas") or {}
    return _Tabela(
        digest=digest,
        situacoes=_congelar(dados["situacoes"]),
        escopos=_congelar(dados["escopos"]),
        operacoes=_congelar(dados.get("operacoes") or {}),
        verbos_compilados=frozenset(dados.get("verbos_compilados") or ()),
        verbos_da_porta=frozenset(listas.get("verbos_da_porta") or ()),
    )


def _ler_tabela(caminho=None):
    """Devolve a tabela em vigor, ou nada, e o motivo da recarga recusada, vazio sem recusa."""
    chave = os.path.abspath(Path(caminho) if caminho is not None else _caminho_padrao())
    anterior = _ESTADOS.get(chave)
    tabela = anterior.tabela if anterior else None
    try:
        with open(chave, "rb") as arquivo:
            # Do arquivo já aberto: o retrato troca por atalho, e a assinatura lida antes
            # de abrir poderia ser de outro arquivo.
            info = os.fstat(arquivo.fileno())
            assinatura = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)
            if anterior is not None and anterior.assinatura == assinatura:
                return tabela, anterior.recusa
            bruto = arquivo.read()
    except FileNotFoundError:
        return tabela, "arquivo-ausente"
    except OSError:
        return tabela, "arquivo-ilegivel"
    recusa = ""
    try:
        tabela = _montar(bruto)
    except _TabelaRecusada as exc:
        recusa = str(exc)
    # A assinatura do recusado também fica, para não reler o mesmo arquivo a cada chamada.
    _ESTADOS[chave] = _Estado(assinatura, tabela, recusa)
    return tabela, recusa
