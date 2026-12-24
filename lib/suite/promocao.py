"""promocao — seleção de testes e protocolo de cobertura da guarda da promoção (#4512)."""
from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

from suite.executor import ApontamentoTeste, ErroExecutorTestes, VereditoTeste
from suite.selecao import descobrir_arquivos_teste
from suite.vinculo import VinculoArquivo, ler_vinculo

EXIGE_CLASSES_PROMOCAO = frozenset({"host", "servico", "modelo", "llm", "embedder", "reranker", "extrator"})
_PREFIXOS_CONFIG = ("configuracao:", "configuracao-")
_RE_COMENTARIO_CAB = re.compile(r"^\s*(?:#|//)\s*(.*?)\s*$")
_RE_LADO_CAB = re.compile(r"^lado\s*:\s*(.+?)\s*$", re.IGNORECASE)


class JuradoCobertura(Protocol):
    """Protocolo do jurado de cobertura (`gabarito:cobertura`) acionado pela suíte."""

    def julgar_cobertura(self, alvo: str, arvore: Path, *, prazo_s: float) -> VereditoTeste: ...


def converter_veredito_lint_em_teste(vl: Any, *, quesito: str = "gabarito:cobertura") -> VereditoTeste:
    """Converte um `VereditoLint` do serviço de lint num `VereditoTeste` preservando `marca_catraca`."""
    aponts = tuple(
        ApontamentoTeste(
            item=a.item,
            alvo=a.alvo,
            lugar=a.lugar,
            exigencia=a.exigencia,
            severidade=a.severidade,
            cura=a.cura,
        )
        for a in vl.apontamentos
    )
    return VereditoTeste(
        alvo=vl.alvo,
        quesito=quesito,
        resultado=vl.resultado,
        constatacao=vl.constatacao,
        modo=vl.modo,
        apontamentos=aponts,
        motor=vl.motor,
        versao_servico=vl.versao_servico,
        chave=getattr(vl, "chave", ""),
        contexto=getattr(vl, "contexto", ""),
        marca_catraca=getattr(vl, "marca_catraca", None),
    )


def _normalizar_alvo(valor: str, prefixo: str) -> str:
    limpo = valor.strip()
    if not limpo:
        return ""
    if ":" in limpo:
        return limpo
    return f"{prefixo}:{limpo}"


def _lado_no_cabecalho(texto: str) -> str:
    iniciou = False
    for idx, linha_crua in enumerate(texto.splitlines()):
        linha = linha_crua.lstrip("\ufeff").strip()
        if idx == 0 and linha.startswith("#!"):
            continue
        if not linha:
            if iniciou:
                break
            continue
        m_com = _RE_COMENTARIO_CAB.match(linha)
        if not m_com:
            break
        iniciou = True
        m_lado = _RE_LADO_CAB.match(m_com.group(1).strip())
        if m_lado:
            return m_lado.group(1).strip().lower()
    return ""


def _eh_lado_consumidor(
    texto: str,
    chave_ficha: str,
    lados_por_ficha: Mapping[str, str] | None,
) -> bool:
    if lados_por_ficha is not None:
        lado_ficha = str(lados_por_ficha.get(chave_ficha) or "").strip().lower()
        if lado_ficha == "consumidor":
            return True
    return _lado_no_cabecalho(texto) == "consumidor"


def _tem_exige_promocao(vinculo: VinculoArquivo) -> bool:
    for item in vinculo.exige:
        classe, sep, _ = item.strip().lower().partition(":")
        if sep and classe in EXIGE_CLASSES_PROMOCAO:
            return True
    return False


def _pertence_a_promocao(
    vinculo: VinculoArquivo,
    texto: str,
    *,
    stack_chave: str,
    servicos_chaves: frozenset[str],
    lados_por_ficha: Mapping[str, str] | None,
) -> bool:
    if vinculo.chave_ficha is None or vinculo.componente is None:
        return False

    papel = vinculo.papel
    comp = vinculo.componente.strip()
    if papel == "teste-de-composicao" and (comp == stack_chave or comp in servicos_chaves):
        return True

    if (
        papel == "teste-de-fronteira"
        and (comp in servicos_chaves or comp == stack_chave)
        and not _eh_lado_consumidor(texto, vinculo.chave_ficha, lados_por_ficha)
    ):
        return True

    verifica_norm = (vinculo.verifica or "").strip().lower()
    if papel == "teste-de-regra" and verifica_norm.startswith(_PREFIXOS_CONFIG):
        return True

    return _tem_exige_promocao(vinculo)


def selecionar_testes_promocao(
    arvore: str | Path,
    stack: str,
    servicos: Sequence[str] = (),
    *,
    lados_por_ficha: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """Seleciona as chaves `teste:<slug>` da guarda da promoção numa árvore de release."""
    raiz = Path(arvore)
    try:
        if not raiz.is_dir() or not os.access(raiz, os.R_OK | os.X_OK):
            raise ErroExecutorTestes(
                3,
                "ambiente-nao-construiu",
                f"árvore da release inexistente ou ilegível para selecionar testes da promoção: '{raiz}'",
            )
        arquivos = descobrir_arquivos_teste(raiz)
    except ErroExecutorTestes:
        raise
    except OSError as exc:
        raise ErroExecutorTestes(
            3,
            "ambiente-nao-construiu",
            f"falha ao percorrer árvore da release '{raiz}': {exc}",
        ) from exc

    stack_chave = _normalizar_alvo(stack, "stack")
    servicos_chaves = frozenset(
        norm for s in servicos for norm in (_normalizar_alvo(s, "servico"),) if norm
    )

    chaves: list[str] = []
    for arq in arquivos:
        try:
            texto = arq.read_text(encoding="utf-8", errors="replace")
            vinculo = ler_vinculo(arq)
        except OSError as exc:
            raise ErroExecutorTestes(
                3,
                "ambiente-nao-construiu",
                f"falha ao ler arquivo de teste '{arq}' na árvore '{raiz}': {exc}",
            ) from exc

        if vinculo.chave_ficha is None:
            continue
        if _pertence_a_promocao(
            vinculo,
            texto,
            stack_chave=stack_chave,
            servicos_chaves=servicos_chaves,
            lados_por_ficha=lados_por_ficha,
        ):
            chaves.append(vinculo.chave_ficha)

    return tuple(dict.fromkeys(chaves))
