"""Coleta avisos informativos de desfechos para o verificador (story #4629 / #4941).

Lê os avisos gravados no retrato compilado (`desfechos.json`) da árvore verificada
ou compila o registro da árvore do harness (restrito aos nove verbos de
`VERBOS_COM_GATILHO`) com as situações e as paradas lidas da Olaria, devolvendo
`Apontamento` com severidade `aviso` sem barrar a promoção. Quando a compilação falha
por esquema inválido ou o retrato da árvore está corrompido sem `registro/atos.yaml`
para recompilação, devolve `Apontamento` com severidade `bloqueante` apontando arquivo
e chave. Sem o leitor da Olaria, devolve um aviso só: a promoção confere as situações
de novo.
"""
from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from projecoes.compilador import (
    VERBOS_COM_GATILHO,
    ErroProjecao,
    _abrir_cliente_leitor,
    _coletar_classes_pelo_leitor,
)
from projecoes.desfechos import ErroCompilacaoDesfechos, compilar_desfechos

from .tipos import AlvoVerificado, Apontamento

_CLASSES_ARVORE_HARNESS = frozenset({"repositorio", "release", "arvore-da-release"})
_FAMILIAS_HARNESS = frozenset({"platafirma-harness", "harness"})


def alvo_eh_harness(alvo: AlvoVerificado) -> bool:
    """Indica se o alvo verificado é árvore ou release de `platafirma-harness`."""
    if alvo.classe not in _CLASSES_ARVORE_HARNESS:
        return False
    if alvo.familia in _FAMILIAS_HARNESS:
        return True
    slug_base = alvo.slug.split(":", 1)[0]
    if slug_base in _FAMILIAS_HARNESS:
        return True
    return alvo.chave.startswith(
        ("repositorio:platafirma-harness", "release:harness", "release:platafirma-harness")
    )


def _caminho_retrato_release(
    alvo: AlvoVerificado,
    env: Mapping[str, str] | None = None,
) -> Path | None:
    """Localiza `desfechos.json` da própria árvore verificada sem cair na produção em candidata."""
    if alvo.raiz is not None:
        candidato_local = alvo.raiz / "projecoes" / "current" / "desfechos.json"
        return candidato_local if candidato_local.is_file() else None
    amb = os.environ if env is None else env
    override = (amb.get("PF_PROJECOES_DIR") or "").strip()
    if override:
        arq = Path(override) / "current" / "desfechos.json"
        return arq if arq.is_file() else None
    prod_raiz = (
        amb.get("PROD_RAIZ")
        or amb.get("PF_RELEASE_RAIZ")
        or amb.get("PLATAFIRMA_RELEASE_RAIZ")
        or "/opt/platafirma"
    ).strip()
    arq_prod = Path(prod_raiz) / "projecoes" / "current" / "desfechos.json"
    return arq_prod if arq_prod.is_file() else None


def _ler_avisos_retrato(caminho: Path) -> list[dict[str, Any]] | None:
    try:
        dados = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [
            {
                "codigo": "retrato-ilegivel",
                "lugar": str(caminho),
                "detalhe": f"retrato de desfechos ilegível ({exc}); compilação local acionada",
                "_recompilar": True,
            }
        ]
    if not isinstance(dados, Mapping):
        return [
            {
                "codigo": "retrato-ilegivel",
                "lugar": str(caminho),
                "detalhe": "retrato de desfechos corrompido (raiz JSON não é objeto)",
                "_recompilar": True,
            }
        ]
    avisos = dados.get("avisos")
    if not isinstance(avisos, list):
        return None
    return [dict(a) for a in avisos if isinstance(a, Mapping)]


def _traduzir_aviso(alvo_chave: str, aviso: Mapping[str, Any]) -> Apontamento:
    codigo = str(aviso.get("codigo") or "desfecho-aviso")
    lugar = str(aviso.get("lugar") or "desfechos")
    detalhe = str(aviso.get("detalhe") or codigo)
    return Apontamento(
        item=f"desfechos:{codigo}",
        alvo=alvo_chave,
        lugar=lugar,
        exigencia=detalhe,
        severidade="aviso",
        cura="Revise o registro de desfechos do verbo quando pertinente; este aviso não barra a promoção.",
    )


def _traduzir_erro_bloqueante(alvo_chave: str, erro: str) -> Apontamento:
    lugar, sep, resto = erro.partition(": ")
    onde = lugar if sep else "registro/desfechos"
    detalhe = resto if sep else erro
    return Apontamento(
        item="desfechos:esquema-invalido",
        alvo=alvo_chave,
        lugar=onde,
        exigencia=detalhe,
        severidade="bloqueante",
        cura="Corrija o arquivo e a chave apontados para satisfazer o esquema de desfechos.",
    )


def _apontar_da_compilacao(alvo: AlvoVerificado, arvore: Path) -> tuple[Apontamento, ...]:
    """Compila a árvore verificada contra as situações e as paradas da Olaria."""
    try:
        _, fichas = _coletar_classes_pelo_leitor(_abrir_cliente_leitor(), ("situacao", "parada"))
    except (ErroProjecao, ImportError, OSError) as exc:
        aviso = {
            "codigo": "situacoes-nao-conferidas",
            "lugar": "registro/atos.yaml",
            "detalhe": f"as situações não foram conferidas, porque a Olaria não respondeu: {exc}",
        }
        return (_traduzir_aviso(alvo.chave, aviso),)

    try:
        compilado = compilar_desfechos(
            arvore,
            verbos_compilados=VERBOS_COM_GATILHO,
            fichas_situacao=fichas["situacao"],
            fichas_parada=fichas["parada"],
        )
    except ErroCompilacaoDesfechos as exc:
        return tuple(_traduzir_erro_bloqueante(alvo.chave, e) for e in exc.erros)

    avisos = compilado.get("avisos") or ()
    return tuple(_traduzir_aviso(alvo.chave, a) for a in avisos if isinstance(a, Mapping))


def coletar_apontamentos_desfechos(
    alvo: AlvoVerificado,
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[Apontamento, ...]:
    """Devolve apontamentos de desfechos (`aviso` ou `bloqueante`) para alvo do harness."""
    if not alvo_eh_harness(alvo):
        return ()

    arvore = alvo.raiz
    erro_retrato: list[dict[str, Any]] | None = None
    if alvo.classe == "release":
        caminho_ret = _caminho_retrato_release(alvo, env=env)
        if caminho_ret is not None:
            avisos_ret = _ler_avisos_retrato(caminho_ret)
            if avisos_ret is not None and not any(a.get("_recompilar") for a in avisos_ret):
                return tuple(_traduzir_aviso(alvo.chave, a) for a in avisos_ret)
            if avisos_ret is not None:
                erro_retrato = avisos_ret

    if arvore is None or not (arvore / "registro" / "atos.yaml").is_file():
        if erro_retrato:
            return tuple(
                Apontamento(
                    item="desfechos:retrato-ilegivel",
                    alvo=alvo.chave,
                    lugar=str(a.get("lugar") or "desfechos.json"),
                    exigencia=str(a.get("detalhe") or "retrato de desfechos corrompido"),
                    severidade="bloqueante",
                    cura="Regere o retrato desfechos.json da release ou forneça registro/atos.yaml íntegro.",
                )
                for a in erro_retrato
            )
        return ()

    return _apontar_da_compilacao(alvo, arvore)
