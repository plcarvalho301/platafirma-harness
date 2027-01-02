"""Modo de avaliação em triplas sujeito, verbo e objeto do rodador de bateria.

Lê baterias de tradução da fala em triplas sem exigir taxa de corte nem margem,
calibra limiar e folga exclusivamente na fatia `ajuste`, mede separadamente a taxa
de elementos omitidos e a taxa de elementos inventados ou trocados e fecha cada
critério por `fechar_bateria`.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import statistics
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import meta_motor_loader
import raizes

from . import (
    PAPEIS_TRIPLA,
    CasoTripla,
    CorteCriterio,
    DefinicaoBateriaTriplas,
    ErroDependencia,
    ErroEntrada,
    ExemploTripla,
    RegraTripla,
    TriplaEsperada,
)
from .armazenamento import raiz_bateria
from .casos import parsear_amostra_minima, parsear_cortes_bateria
from .comparador import fechar_criterio_bateria
from .fala import (
    dividir_oracoes_ativas,
    ler_bloco_yaml_bateria,
    limpar_fala,
    normalizar_fala,
    vetorizar_textos_sombra,
)

_FATIAS_VALIDAS = frozenset({"ajuste", "avaliacao"})
_CRITERIOS_TRIPLAS: tuple[str, ...] = ("omissao", "invencao_ou_troca", "silencio")
_PAPEIS_TODOS: tuple[str, ...] = (*PAPEIS_TRIPLA, "negada")
_RE_ID_RODADA = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,80}$")
_PASSOS_LIMIAR = tuple(round(p * 0.01, 2) for p in range(25, 96))
_PASSOS_FOLGA = tuple(round(p * 0.01, 2) for p in range(21))
_SEM_NEGATIVO = -1.0


_CLASSIFICACOES: tuple[str, ...] = (
    "acerto",
    "omissao",
    "troca",
    "invencao",
    "disparo-em-negativo",
)
_PRAZO_META_MOTOR_S = 2.0
_TAM_TUPLA_PREDICAO = 4
_MAX_CANDIDATOS_CASO = 6
_FORA_DO_CONTEUDO_LISTA = frozenset({"versao_formato", "procedencia"})
_DEGRAUS_ISOLADOS: tuple[tuple[str, bool], ...] = (
    ("frase", False),
    ("molde", False),
    ("sentido", True),
)


@dataclass(frozen=True, slots=True)
class OpcoesBateriaTriplas:
    """Parâmetros de execução de uma rodada de bateria em triplas."""

    rodada_id: str | None = None
    variante: str = ""
    fatia: str = "avaliacao"
    limiar: float | None = None
    folga: float | None = None
    base_dir: Path | None = None
    meta_motor: bool = False
    motor_dir: Path | None = None
    modo_saida: str | None = None


@dataclass(frozen=True, slots=True)
class PredicaoTripla:
    """Saída medida de um caso individual da bateria em triplas."""

    triplas: tuple[TriplaEsperada, ...]
    degrau: str
    score: float
    exemplo_mais_proximo: str = ""
    candidatos: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class _OracaoPontuada:
    score_pos: float
    triplas_pos: tuple[TriplaEsperada, ...]
    exemplo_pos: str
    score_neg: float
    exemplo_neg: str
    candidatos: tuple[dict[str, Any], ...] = ()


def eh_bateria_triplas(dados: Mapping[str, Any]) -> bool:
    """Informa se o bloco YAML descreve uma bateria de tradução em triplas."""
    if str(dados.get("modo") or "").strip().lower() == "triplas":
        return True
    casos = dados.get("casos")
    if isinstance(casos, list) and casos and isinstance(casos[0], Mapping):
        return isinstance(casos[0].get("esperado"), list)
    return False


def eh_fonte_triplas(fonte: str) -> bool:
    """Verifica na origem declarada se a bateria está no modo de triplas."""
    dados, _ = ler_bloco_yaml_bateria(fonte)
    return eh_bateria_triplas(dados)


def _parsear_tripla(raw: Any, contexto: str) -> TriplaEsperada:
    if not isinstance(raw, Mapping):
        raise ErroEntrada("tripla-invalida", f"{contexto}: tripla deve ser um objeto")
    sujeito = str(raw.get("sujeito") or "").strip() or None
    verbo = str(raw.get("verbo") or "").strip() or None
    objeto = str(raw.get("objeto") or "").strip() or None
    negada = bool(raw.get("negada", False))
    if not any((sujeito, verbo, objeto)):
        raise ErroEntrada(
            "tripla-vazia",
            f"{contexto}: tripla precisa preencher ao menos sujeito, verbo ou objeto",
        )
    return TriplaEsperada(sujeito=sujeito, verbo=verbo, objeto=objeto, negada=negada)


def _parsear_lista_triplas(raw: Any, contexto: str) -> tuple[TriplaEsperada, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ErroEntrada("triplas-invalidas", f"{contexto}: esperado lista de triplas")
    return tuple(_parsear_tripla(item, f"{contexto}[{i}]") for i, item in enumerate(raw, start=1))


def _parsear_regras(raw: Any, campo: str, chave_texto: str) -> tuple[RegraTripla, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ErroEntrada(f"{campo}-invalido", f"'{campo}' deve ser lista de objetos")
    regras: list[RegraTripla] = []
    for idx, item in enumerate(raw, start=1):
        if not isinstance(item, Mapping):
            raise ErroEntrada(f"{campo}-invalido", f"{campo}[{idx}] deve ser objeto")
        padrao = str(item.get(chave_texto) or "").strip()
        if not padrao:
            raise ErroEntrada(f"{campo}-invalido", f"{campo}[{idx}] sem '{chave_texto}'")
        triplas = _parsear_lista_triplas(item.get("triplas"), f"{campo}[{idx}].triplas")
        if not triplas:
            raise ErroEntrada(f"{campo}-invalido", f"{campo}[{idx}] exige ao menos uma tripla")
        regras.append(RegraTripla(padrao=padrao, triplas=triplas))
    return tuple(regras)


def _parsear_exemplos(raw: Any) -> tuple[ExemploTripla, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ErroEntrada("exemplos-invalidos", "'exemplos_sentido' deve ser lista de objetos")
    exemplos: list[ExemploTripla] = []
    for idx, item in enumerate(raw, start=1):
        if not isinstance(item, Mapping):
            raise ErroEntrada("exemplos-invalidos", f"exemplos_sentido[{idx}] deve ser objeto")
        texto = str(item.get("texto") or "").strip()
        if not texto:
            raise ErroEntrada("exemplos-invalidos", f"exemplos_sentido[{idx}] com texto vazio")
        triplas = _parsear_lista_triplas(item.get("triplas"), f"exemplos_sentido[{idx}].triplas")
        exemplos.append(ExemploTripla(texto=texto, triplas=triplas))
    return tuple(exemplos)


def _parsear_caso_tripla(item: Any, idx: int, vistos: set[str]) -> CasoTripla:
    if not isinstance(item, Mapping):
        raise ErroEntrada("caso-invalido", f"caso #{idx} deve ser objeto")
    cid = str(item.get("id") or "").strip()
    if not cid or cid in vistos:
        raise ErroEntrada("caso-id-invalido", f"caso #{idx} com id ausente ou duplicado: {cid!r}")
    vistos.add(cid)
    fatia = str(item.get("fatia") or "").strip().lower()
    if fatia not in _FATIAS_VALIDAS:
        raise ErroEntrada("fatia-invalida", f"caso {cid}: fatia inválida {fatia!r}")
    bloco = str(item.get("bloco") or "geral").strip().lower() or "geral"
    fala = str(item.get("fala") or "").strip()
    if not fala:
        raise ErroEntrada("fala-vazia", f"caso {cid}: fala vazia")
    esperado = _parsear_lista_triplas(item.get("esperado"), f"caso {cid}.esperado")
    return CasoTripla(
        id=cid,
        fatia=fatia,
        bloco=bloco,
        fala=fala,
        esperado=esperado,
        linha=int(item.get("linha") or 0),
        negacao=bool(item.get("negacao", False)),
        motivo=str(item.get("motivo") or ""),
    )


def carregar_bateria_triplas(fonte: str) -> DefinicaoBateriaTriplas:
    """Carrega e valida uma bateria de tradução em triplas sujeito, verbo e objeto."""
    dados, origem = ler_bloco_yaml_bateria(fonte)
    slug = str(dados.get("bateria") or origem.split(":")[-1]).strip()
    amostra = parsear_amostra_minima(dados.get("amostra_minima", dados.get("amostra-minima")))
    cortes = parsear_cortes_bateria(dados.get("cortes"), _CRITERIOS_TRIPLAS, amostra_padrao=amostra)
    literais = _parsear_regras(dados.get("frases_literais"), "frases_literais", "frase")
    moldes = _parsear_regras(dados.get("moldes"), "moldes", "padrao")
    exemplos = _parsear_exemplos(dados.get("exemplos_sentido"))
    casos_raw = dados.get("casos")
    if not isinstance(casos_raw, list) or not casos_raw:
        raise ErroEntrada("casos-vazios", "bateria de triplas sem lista de casos")
    vistos: set[str] = set()
    casos = tuple(_parsear_caso_tripla(item, idx, vistos) for idx, item in enumerate(casos_raw, start=1))
    return DefinicaoBateriaTriplas(
        slug=slug,
        origem=origem,
        cortes=cortes,
        frases_literais=literais,
        moldes=moldes,
        exemplos_sentido=exemplos,
        casos=casos,
    )


def comparar_triplas(
    esperado: Sequence[TriplaEsperada],
    previsto: Sequence[TriplaEsperada],
) -> dict[str, Any]:
    """Compara triplas esperadas e previstas por elemento, separando omissão de invenção ou troca."""
    c_esp: Counter[tuple[str, str]] = Counter()
    for tripla in esperado:
        c_esp.update(tripla.elementos())
    c_prev: Counter[tuple[str, str]] = Counter()
    for tripla in previsto:
        c_prev.update(tripla.elementos())

    acertos = c_esp & c_prev
    omitidos = c_esp - c_prev
    extras = c_prev - c_esp

    por_papel: dict[str, dict[str, int]] = {}
    for papel in _PAPEIS_TODOS:
        esp_p = sum(n for (p, _), n in c_esp.items() if p == papel)
        emi_p = sum(n for (p, _), n in c_prev.items() if p == papel)
        ace_p = sum(n for (p, _), n in acertos.items() if p == papel)
        por_papel[papel] = {
            "esperados": esp_p,
            "emitidos": emi_p,
            "acertos": ace_p,
            "omitidos": esp_p - ace_p,
            "inventados_ou_trocados": emi_p - ace_p,
        }

    return {
        "elementos_esperados": sum(c_esp.values()),
        "elementos_emitidos": sum(c_prev.values()),
        "elementos_acertados": sum(acertos.values()),
        "elementos_omitidos": sum(omitidos.values()),
        "elementos_inventados_ou_trocados": sum(extras.values()),
        "faltantes": [{"papel": p, "valor": v} for p, v in sorted(omitidos.elements())],
        "extras_ou_trocados": [{"papel": p, "valor": v} for p, v in sorted(extras.elements())],
        "por_papel": por_papel,
    }


def _classificar_caso(esperado: Sequence[TriplaEsperada], comp: Mapping[str, Any]) -> str:
    omitidos = comp["elementos_omitidos"]
    extras = comp["elementos_inventados_ou_trocados"]
    if omitidos == 0 and extras == 0:
        return "acerto"
    if not esperado:
        return "disparo-em-negativo"
    if omitidos > 0 and extras == 0:
        return "omissao"
    if omitidos == 0 and extras > 0:
        return "invencao"
    return "troca"


def _normalizar_predicao(bruto: Any) -> PredicaoTripla:
    if isinstance(bruto, PredicaoTripla):
        return bruto
    if isinstance(bruto, tuple) and len(bruto) == _TAM_TUPLA_PREDICAO:
        return PredicaoTripla(triplas=bruto[0], degrau=bruto[1], score=bruto[2], exemplo_mais_proximo=bruto[3])
    return PredicaoTripla(triplas=(), degrau="nenhum", score=-1.0)


def _montar_registro_caso(
    caso: CasoTripla,
    pred: PredicaoTripla,
    comp: Mapping[str, Any],
    classificacao: str,
) -> dict[str, Any]:
    devolvido = [t.como_dict() for t in pred.triplas]
    return {
        "id": caso.id,
        "bloco": caso.bloco,
        "classificacao": classificacao,
        "fala": caso.fala,
        "esperado": [t.como_dict() for t in caso.esperado],
        "devolvido": devolvido,
        "previsto": devolvido,
        "degrau": pred.degrau,
        "score": round(pred.score, 4),
        "exemplo_mais_proximo": pred.exemplo_mais_proximo,
        "candidatos": list(pred.candidatos),
        "omitidos": comp["faltantes"],
        "inventados_ou_trocados": comp["extras_ou_trocados"],
    }


def avaliar_predicoes_triplas(
    casos: Sequence[CasoTripla],
    predicoes: Mapping[str, Any],
    *,
    detalhar: bool = True,
) -> dict[str, Any]:
    """Agrega taxas e classifica todos os casos avaliados com fala inteira e candidatos."""
    esp_tot = emi_tot = ace_tot = omi_tot = inv_tot = 0
    casos_exatos = sem_tripla = silencio_certo = silencio_inventou = 0
    por_papel = {
        p: {"esperados": 0, "emitidos": 0, "acertos": 0, "omitidos": 0, "inventados_ou_trocados": 0}
        for p in _PAPEIS_TODOS
    }
    por_bloco: dict[str, dict[str, int]] = {}
    por_classificacao: dict[str, int] = {nome: 0 for nome in _CLASSIFICACOES}
    casos_avaliados: list[dict[str, Any]] = []
    erros: list[dict[str, Any]] = []

    for caso in casos:
        pred = _normalizar_predicao(predicoes.get(caso.id))
        comp = comparar_triplas(caso.esperado, pred.triplas)
        esp_tot += comp["elementos_esperados"]
        emi_tot += comp["elementos_emitidos"]
        ace_tot += comp["elementos_acertados"]
        omi_tot += comp["elementos_omitidos"]
        inv_tot += comp["elementos_inventados_ou_trocados"]

        classificacao = _classificar_caso(caso.esperado, comp)
        por_classificacao[classificacao] += 1
        exato = classificacao == "acerto"
        casos_exatos += int(exato)
        if not caso.esperado:
            sem_tripla += 1
            silencio_certo += int(not pred.triplas)
            silencio_inventou += int(bool(pred.triplas))

        bl = por_bloco.setdefault(
            caso.bloco,
            {"casos": 0, "exatos": 0, "omitidos": 0, "inventados_ou_trocados": 0},
        )
        bl["casos"] += 1
        bl["exatos"] += int(exato)
        bl["omitidos"] += comp["elementos_omitidos"]
        bl["inventados_ou_trocados"] += comp["elementos_inventados_ou_trocados"]

        for papel, cont in comp["por_papel"].items():
            for chave, valor in cont.items():
                por_papel[papel][chave] += valor

        if detalhar:
            registro = _montar_registro_caso(caso, pred, comp, classificacao)
            casos_avaliados.append(registro)
            if not exato:
                erros.append(registro)

    por_papel_com_taxas = {
        papel: {
            **cont,
            "taxa_omissao": round(cont["omitidos"] / cont["esperados"], 4) if cont["esperados"] else None,
            "taxa_invencao_ou_troca": (
                round(cont["inventados_ou_trocados"] / cont["emitidos"], 4) if cont["emitidos"] else None
            ),
        }
        for papel, cont in por_papel.items()
    }
    return {
        "casos_total": len(casos),
        "casos_exatos": casos_exatos,
        "casos_sem_tripla": sem_tripla,
        "casos_silencio_certo": silencio_certo,
        "casos_silencio_inventou": silencio_inventou,
        "taxa_silencio": round(silencio_certo / sem_tripla, 4) if sem_tripla else None,
        "elementos_esperados": esp_tot,
        "elementos_emitidos": emi_tot,
        "elementos_acertados": ace_tot,
        "elementos_omitidos": omi_tot,
        "elementos_inventados_ou_trocados": inv_tot,
        "taxa_omissao": round(omi_tot / esp_tot, 4) if esp_tot else 0.0,
        "taxa_cobertura": round(ace_tot / esp_tot, 4) if esp_tot else 1.0,
        "taxa_invencao_ou_troca": round(inv_tot / emi_tot, 4) if emi_tot else 0.0,
        "taxa_precisao": round(ace_tot / emi_tot, 4) if emi_tot else 1.0,
        "por_classificacao": por_classificacao,
        "por_papel": por_papel_com_taxas,
        "por_bloco": por_bloco,
        "casos": casos_avaliados,
        "erros": erros,
    }


def fechar_criterios_triplas(
    slug: str,
    cortes: Mapping[str, CorteCriterio],
    metricas: Mapping[str, Any],
    versao_servico: str,
) -> dict[str, dict[str, Any]]:
    """Fecha os critérios de omissão, invenção/troca e silêncio usando `fechar_bateria`."""
    mapa = {
        "omissao": (metricas["elementos_acertados"], metricas["elementos_omitidos"]),
        "invencao_ou_troca": (
            metricas["elementos_acertados"],
            metricas["elementos_inventados_ou_trocados"],
        ),
        "silencio": (metricas["casos_silencio_certo"], metricas["casos_silencio_inventou"]),
    }
    saida: dict[str, dict[str, Any]] = {}
    for nome, (acertos, erros) in mapa.items():
        corte = cortes.get(nome) or CorteCriterio(nome)
        bloco = fechar_criterio_bateria(slug, corte, acertos=acertos, erros=erros, versao_servico=versao_servico)
        total = acertos + erros
        bloco["taxa_erro"] = round(erros / total, 4) if total else None
        if nome == "omissao":
            bloco["taxa_omissao"] = metricas["taxa_omissao"]
        elif nome == "invencao_ou_troca":
            bloco["taxa_invencao_ou_troca"] = metricas["taxa_invencao_ou_troca"]
        saida[nome] = bloco
    return saida


def _acumular_triplas(destino: list[TriplaEsperada], novas: Sequence[TriplaEsperada]) -> None:
    for tripla in novas:
        if tripla not in destino:
            destino.append(tripla)


def _casar_literais(
    norm_oracoes: Sequence[str],
    literais: Sequence[RegraTripla],
) -> tuple[tuple[TriplaEsperada, ...], str]:
    triplas: list[TriplaEsperada] = []
    trechos: list[str] = []
    for regra in literais:
        alvo = normalizar_fala(regra.padrao)
        if alvo and any(alvo in o for o in norm_oracoes):
            trechos.append(regra.padrao)
            _acumular_triplas(triplas, regra.triplas)
    return tuple(triplas), "; ".join(trechos[:3])


def _casar_moldes(
    norm_oracoes: Sequence[str],
    moldes: Sequence[RegraTripla],
) -> tuple[tuple[TriplaEsperada, ...], str]:
    triplas: list[TriplaEsperada] = []
    trechos: list[str] = []
    for regra in moldes:
        rx = re.compile(regra.padrao, re.IGNORECASE)
        casado = next((m.group(0) for o in norm_oracoes if (m := rx.search(o))), None)
        if casado:
            trechos.append(casado)
            _acumular_triplas(triplas, regra.triplas)
    return tuple(triplas), "; ".join(trechos[:3])


def _casar_degraus_1_2(
    oracoes: Sequence[str],
    literais: Sequence[RegraTripla],
    moldes: Sequence[RegraTripla],
) -> tuple[tuple[TriplaEsperada, ...], str, str]:
    norm_oracoes = [normalizar_fala(o) for o in oracoes]
    t_lit, tr_lit = _casar_literais(norm_oracoes, literais)
    if t_lit:
        return t_lit, "literal", tr_lit
    t_mol, tr_mol = _casar_moldes(norm_oracoes, moldes)
    if t_mol:
        return t_mol, "molde", tr_mol
    return (), "nenhum", ""


def _top_candidatos_sombra(
    linha: Sequence[float],
    positivos: Sequence[tuple[int, ExemploTripla]],
    cols_neg: Sequence[tuple[int, str]],
    limite: int = 3,
) -> tuple[dict[str, Any], ...]:
    itens: list[tuple[float, dict[str, Any]]] = [
        (
            linha[col],
            {
                "indice": "exemplos_sentido",
                "tipo": "positivo",
                "texto": ex.texto,
                "medida": round(linha[col], 4),
            },
        )
        for col, ex in positivos
    ]
    itens.extend(
        (
            linha[col],
            {
                "indice": "exemplos_sentido",
                "tipo": "negativo",
                "texto": txt,
                "medida": round(linha[col], 4),
            },
        )
        for col, txt in cols_neg
    )
    itens.sort(key=lambda par: par[0], reverse=True)
    return tuple(item for _, item in itens[:limite])


def _pontuar_oracoes(
    casos: Sequence[CasoTripla],
    mapa_oracoes: Mapping[str, list[int]],
    sims: Sequence[Sequence[float]],
    positivos: Sequence[tuple[int, ExemploTripla]],
    negativos: Sequence[tuple[int, str, str]],
) -> dict[str, list[_OracaoPontuada]]:
    saida: dict[str, list[_OracaoPontuada]] = {}
    for caso in casos:
        cols_neg = [(col, txt) for col, txt, orig in negativos if orig != caso.id]
        lista: list[_OracaoPontuada] = []
        for ui in mapa_oracoes[caso.id]:
            linha = sims[ui]
            melhor_pos = max(
                ((linha[col], ex) for col, ex in positivos),
                key=lambda par: par[0],
                default=(-1.0, None),
            )
            sc_neg, txt_neg = max(
                ((linha[col], txt) for col, txt in cols_neg),
                key=lambda par: par[0],
                default=(_SEM_NEGATIVO, ""),
            )
            ex_pos = melhor_pos[1]
            lista.append(
                _OracaoPontuada(
                    score_pos=melhor_pos[0],
                    triplas_pos=ex_pos.triplas if ex_pos is not None else (),
                    exemplo_pos=ex_pos.texto if ex_pos is not None else "",
                    score_neg=sc_neg,
                    exemplo_neg=txt_neg,
                    candidatos=_top_candidatos_sombra(linha, positivos, cols_neg),
                )
            )
        saida[caso.id] = lista
    return saida


def _prever_caso_degrau3(
    oracoes: Sequence[_OracaoPontuada],
    limiar: float,
    folga: float | None,
) -> PredicaoTripla:
    triplas: list[TriplaEsperada] = []
    melhor_score = -1.0
    melhor_ex = ""
    melhores_cands: tuple[dict[str, Any], ...] = ()
    for item in oracoes:
        if item.score_pos > melhor_score:
            melhor_score = item.score_pos
            melhor_ex = item.exemplo_pos
            melhores_cands = item.candidatos
        passou_folga = folga is None or (item.score_pos - item.score_neg >= folga)
        if item.score_pos >= limiar and passou_folga:
            _acumular_triplas(triplas, item.triplas_pos)
    return PredicaoTripla(
        triplas=tuple(triplas),
        degrau="sentido" if triplas else "nenhum",
        score=melhor_score,
        exemplo_mais_proximo=melhor_ex,
        candidatos=melhores_cands,
    )


def _calibrar_ajuste(
    ajuste: Sequence[CasoTripla],
    pontuadas: Mapping[str, list[_OracaoPontuada]],
    deg12: Mapping[str, tuple[tuple[TriplaEsperada, ...], str, str]],
    *,
    tem_negativos: bool,
) -> dict[str, Any]:
    folgas: tuple[float | None, ...] = _PASSOS_FOLGA if tem_negativos else (None,)
    melhor_chave: tuple[int, int, int] | None = None
    plato: list[tuple[float, float | None]] = []
    for folga in folgas:
        for limiar in _PASSOS_LIMIAR:
            preds: dict[str, PredicaoTripla] = {}
            for c in ajuste:
                t12, d12, tr12 = deg12[c.id]
                if t12:
                    preds[c.id] = PredicaoTripla(triplas=t12, degrau=d12, score=1.0, exemplo_mais_proximo=tr12)
                else:
                    preds[c.id] = _prever_caso_degrau3(pontuadas[c.id], limiar, folga)
            met = avaliar_predicoes_triplas(ajuste, preds, detalhar=False)
            erros_tot = met["elementos_omitidos"] + met["elementos_inventados_ou_trocados"]
            chave = (-erros_tot, -met["elementos_inventados_ou_trocados"], met["casos_silencio_certo"])
            if melhor_chave is None or chave > melhor_chave:
                melhor_chave, plato = chave, [(limiar, folga)]
            elif chave == melhor_chave:
                plato.append((limiar, folga))
    centro_l = statistics.mean(lim for lim, _ in plato)
    centro_f = statistics.mean(fol or 0.0 for _, fol in plato)
    limiar, folga = min(
        plato,
        key=lambda p: (abs(p[0] - centro_l) + abs((p[1] or 0.0) - centro_f), -p[0]),
    )
    return {"limiar": limiar, "folga": folga, "pontos_no_plato": len(plato)}


def _percentil(valores: Sequence[float], q: float) -> float | None:
    if not valores:
        return None
    ord_v = sorted(valores)
    pos = (len(ord_v) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    if lo == hi:
        return round(ord_v[lo], 2)
    return round(ord_v[lo] + (ord_v[hi] - ord_v[lo]) * (pos - lo), 2)


def _dir_triplas(slug: str, base_dir: Path | None = None) -> Path:
    pasta = raiz_bateria(base_dir) / "triplas" / slug
    pasta.mkdir(parents=True, exist_ok=True)
    return pasta


def _validar_rodada(rodada_id: str) -> str:
    limpo = rodada_id.strip()
    if not _RE_ID_RODADA.fullmatch(limpo):
        raise ErroEntrada("rodada-invalida", f"identificador de rodada inválido: {rodada_id!r}")
    return limpo


def _preparar_ancoras_triplas(
    definicao: DefinicaoBateriaTriplas,
    casos_usados: Sequence[CasoTripla],
    ajuste: Sequence[CasoTripla],
) -> tuple[
    list[str],
    dict[str, list[int]],
    dict[str, tuple[tuple[TriplaEsperada, ...], str, str]],
    list[str],
    list[tuple[int, ExemploTripla]],
    list[tuple[int, str, str]],
]:
    textos_unicos: list[str] = []
    indice_texto: dict[str, int] = {}
    mapa_oracoes: dict[str, list[int]] = {}
    deg12_por_caso: dict[str, tuple[tuple[TriplaEsperada, ...], str, str]] = {}
    for caso in casos_usados:
        oracoes, _ = dividir_oracoes_ativas(limpar_fala(caso.fala))
        deg12_por_caso[caso.id] = _casar_degraus_1_2(oracoes, definicao.frases_literais, definicao.moldes)
        for o in oracoes:
            if o not in indice_texto:
                indice_texto[o] = len(textos_unicos)
                textos_unicos.append(o)
        mapa_oracoes[caso.id] = [indice_texto[o] for o in oracoes]

    ancoras_flat: list[str] = []
    positivos: list[tuple[int, ExemploTripla]] = []
    negativos: list[tuple[int, str, str]] = []
    for ex in definicao.exemplos_sentido:
        col = len(ancoras_flat)
        ancoras_flat.append(ex.texto)
        if ex.triplas:
            positivos.append((col, ex))
        else:
            negativos.append((col, ex.texto, ""))
    for caso in ajuste:
        if not caso.esperado:
            for ui in mapa_oracoes[caso.id]:
                negativos.append((len(ancoras_flat), textos_unicos[ui], caso.id))
                ancoras_flat.append(textos_unicos[ui])
    return textos_unicos, mapa_oracoes, deg12_por_caso, ancoras_flat, positivos, negativos


def _medir_modos_triplas(
    definicao: DefinicaoBateriaTriplas,
    casos_alvo: Sequence[CasoTripla],
    deg12: Mapping[str, tuple[tuple[TriplaEsperada, ...], str, str]],
    pontuadas: Mapping[str, list[_OracaoPontuada]],
    ajuste: tuple[float, float | None, str],
) -> dict[str, dict[str, Any]]:
    limiar, folga, versao_svc = ajuste
    preds_12: dict[str, PredicaoTripla] = {}
    preds_d3: dict[str, PredicaoTripla] = {}
    preds_3d: dict[str, PredicaoTripla] = {}
    for c in casos_alvo:
        t12, d12, tr12 = deg12[c.id]
        p3 = _prever_caso_degrau3(pontuadas[c.id], limiar, folga)
        p12 = PredicaoTripla(triplas=t12, degrau=d12, score=1.0 if t12 else 0.0, exemplo_mais_proximo=tr12)
        preds_12[c.id] = p12
        preds_d3[c.id] = p3
        preds_3d[c.id] = p12 if t12 else p3

    saida: dict[str, dict[str, Any]] = {}
    for chave, preds, versao in (
        ("degraus_1_2", preds_12, "degraus-1-2"),
        ("degrau3_isolado", preds_d3, versao_svc),
        ("tres_degraus", preds_3d, versao_svc),
    ):
        met = avaliar_predicoes_triplas(casos_alvo, preds)
        saida[chave] = {
            **met,
            "criterios": fechar_criterios_triplas(definicao.slug, definicao.cortes, met, versao),
        }
    return saida


def executar_bateria_triplas(
    fonte: str,
    embedder: str,
    opcoes: OpcoesBateriaTriplas | None = None,
) -> dict[str, Any]:
    """Roda bateria em triplas em sombra: calibra só em `ajuste` e mede na fatia pedida."""
    opts = opcoes or OpcoesBateriaTriplas()
    fatia_alvo = (opts.fatia or "avaliacao").strip().lower()
    if fatia_alvo not in _FATIAS_VALIDAS:
        raise ErroEntrada("fatia-invalida", f"--fatia deve ser 'ajuste' ou 'avaliacao' (recebido {opts.fatia!r})")
    definicao = carregar_bateria_triplas(fonte)
    ajuste = [c for c in definicao.casos if c.fatia == "ajuste"]
    casos_alvo = ajuste if fatia_alvo == "ajuste" else [c for c in definicao.casos if c.fatia == "avaliacao"]
    if not casos_alvo:
        raise ErroEntrada("fatia-vazia", f"nenhum caso encontrado na fatia '{fatia_alvo}'")
    if opts.limiar is None and not ajuste:
        raise ErroEntrada("ajuste-vazio", "informe --limiar ou inclua casos na fatia 'ajuste'")
    if not any(ex.triplas for ex in definicao.exemplos_sentido):
        raise ErroEntrada("exemplos-vazios", "exemplos_sentido precisa ter exemplos com triplas")

    casos_usados = list(ajuste) if fatia_alvo == "ajuste" else list(definicao.casos)
    textos_unicos, mapa_oracoes, deg12, ancoras_flat, positivos, negativos = _preparar_ancoras_triplas(
        definicao, casos_usados, ajuste
    )
    bruto = vetorizar_textos_sombra(embedder, ancoras_flat, textos_unicos, variante=opts.variante)
    nome_var, dados_var = next(iter(bruto["variantes"].items()))
    pontuadas = _pontuar_oracoes(casos_usados, mapa_oracoes, dados_var["similaridades"], positivos, negativos)

    if opts.limiar is None:
        cal = _calibrar_ajuste(ajuste, pontuadas, deg12, tem_negativos=bool(negativos))
        limiar_ef, folga_ef = float(cal["limiar"]), cal["folga"]
    else:
        limiar_ef, folga_ef = float(opts.limiar), opts.folga
        cal = {"limiar": limiar_ef, "folga": folga_ef, "pontos_no_plato": 1, "origem": "parametro"}

    versao_svc = f"{bruto['rotulo']}@{bruto.get('revisao') or 'sombra'}"
    medicao = _medir_modos_triplas(
        definicao, casos_alvo, deg12, pontuadas, (limiar_ef, folga_ef, versao_svc)
    )
    latencias = bruto.get("latencias_ms") or []
    ts_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    slug_mod = re.sub(r"[^a-zA-Z0-9._-]+", "-", bruto["rotulo"]).strip("-").lower()[:40] or "embedder"
    rid = _validar_rodada(opts.rodada_id) if opts.rodada_id else f"{ts_id}-{slug_mod}-{fatia_alvo}"

    relatorio: dict[str, Any] = {
        "bateria": definicao.slug,
        "modo": "triplas",
        "fatia_medida": fatia_alvo,
        "rodada_id": rid,
        "executada_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "embedder": {
            "modelo": bruto["modelo"],
            "rotulo": bruto["rotulo"],
            "revisao": bruto.get("revisao") or "",
            "device": bruto.get("device") or "",
            "dtype": bruto.get("dtype") or "",
            "dimensao": dados_var["dimensao"],
            "carga_ms": bruto.get("carga_ms"),
            "latencia_p50_ms": _percentil(latencias, 0.50),
            "latencia_p95_ms": _percentil(latencias, 0.95),
        },
        "calibracao_ajuste": {"variante": nome_var, **cal},
        "medicao": medicao,
    }
    destino = _dir_triplas(definicao.slug, opts.base_dir) / f"{rid}.json"
    destino.write_text(json.dumps(relatorio, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    relatorio["arquivo"] = str(destino)
    return relatorio


def _ler_rodada_json(arq: Path) -> dict[str, Any] | None:
    try:
        dados = json.loads(arq.read_text(encoding="utf-8"))
    except ValueError:
        return None
    return dados if isinstance(dados, dict) else None


def listar_placar_triplas(*, fonte: str, base_dir: Path | None = None) -> dict[str, Any]:
    """Lista todas as rodadas gravadas de uma bateria em triplas."""
    slug = fonte.split(":")[-1].strip() if ":" in fonte else Path(fonte).stem
    pasta = _dir_triplas(slug, base_dir)
    rodadas = [item for arq in sorted(pasta.glob("*.json")) if (item := _ler_rodada_json(arq)) is not None]
    return {"bateria": slug, "modo": "triplas", "rodadas": rodadas}


def _coletar_candidatos_bloco_laudo(
    laudo_sintonia: Mapping[str, Any],
    indice_padrao: str,
    saida: list[dict[str, Any]],
) -> None:
    mat = laudo_sintonia.get("material")
    if not isinstance(mat, Mapping):
        return
    indice_info = mat.get("indice")
    nome_indice = (
        str(indice_info.get("ficha") or indice_padrao)
        if isinstance(indice_info, Mapping)
        else indice_padrao
    )
    for entrada in mat.get("entradas") or ():
        if not isinstance(entrada, Mapping):
            continue
        for cand in (entrada.get("candidatos") or ())[:3]:
            if not isinstance(cand, Mapping):
                continue
            saida.append(
                {
                    "indice": nome_indice,
                    "chave": str(cand.get("chave") or ""),
                    "texto": str(cand.get("texto") or ""),
                    "medida": round(float(cand.get("medida") or 0.0), 4),
                    "rotulos": cand.get("rotulos"),
                }
            )


def _coletar_candidatos_mapa(bloco: Any, saida: list[dict[str, Any]]) -> None:
    if not isinstance(bloco, Mapping):
        return
    for nome, item in bloco.items():
        if not isinstance(item, Mapping):
            continue
        laudo_item = item.get("laudo") if isinstance(item.get("laudo"), Mapping) else item
        if isinstance(laudo_item, Mapping):
            _coletar_candidatos_bloco_laudo(laudo_item, str(nome), saida)


def _deduplicar_candidatos(coletados: list[dict[str, Any]]) -> tuple[dict[str, Any], ...]:
    coletados.sort(key=lambda item: float(item.get("medida") or 0.0), reverse=True)
    vistos: set[tuple[str, str, str]] = set()
    unicos: list[dict[str, Any]] = []
    for item in coletados:
        chave_dedup = (str(item.get("indice")), str(item.get("chave")), str(item.get("texto")))
        if chave_dedup in vistos:
            continue
        vistos.add(chave_dedup)
        unicos.append(item)
        if len(unicos) >= _MAX_CANDIDATOS_CASO:
            break
    return tuple(unicos)


def _extrair_candidatos_laudo(material: Mapping[str, Any]) -> tuple[dict[str, Any], ...]:
    sentido = material.get("sentido")
    if not isinstance(sentido, Mapping):
        return ()
    coletados: list[dict[str, Any]] = []
    if isinstance(sentido.get("laudo"), Mapping):
        _coletar_candidatos_bloco_laudo(
            sentido["laudo"], str(sentido.get("sintonia") or "sentido"), coletados
        )
    for chave_mapa in ("indices", "laudos"):
        _coletar_candidatos_mapa(sentido.get(chave_mapa), coletados)
    return _deduplicar_candidatos(coletados)


def _extrair_triplas_laudo(material: Mapping[str, Any]) -> tuple[tuple[TriplaEsperada, ...], str, float, str]:
    triplas: list[TriplaEsperada] = []
    degraus: list[str] = []
    melhor_score = -1.0
    melhor_ex = ""
    for frase in material.get("frases") or ():
        if not isinstance(frase, Mapping):
            continue
        sujeito = str(frase.get("sujeito") or "").strip() or None
        verbo = str(frase.get("verbo") or "").strip() or None
        objeto = str(frase.get("objeto") or "").strip() or None
        negada = bool(frase.get("negada", False))
        if any((sujeito, verbo, objeto)):
            tripla = TriplaEsperada(sujeito=sujeito, verbo=verbo, objeto=objeto, negada=negada)
            if tripla not in triplas:
                triplas.append(tripla)
        deg = str(frase.get("degrau") or "").strip()
        if deg and deg not in degraus:
            degraus.append(deg)
        ex = frase.get("exemplo_mais_proximo")
        if isinstance(ex, Mapping):
            med = float(ex.get("medida") or -1.0)
            if med > melhor_score:
                melhor_score = med
                melhor_ex = str(ex.get("texto") or ex.get("chave") or "")
    if not degraus:
        degraus = _degraus_de_silencio(material)
    degrau_txt = "+".join(degraus) if degraus else "nenhum"
    return tuple(triplas), degrau_txt, melhor_score, melhor_ex


def _degraus_de_silencio(material: Mapping[str, Any]) -> list[str]:
    degraus: list[str] = []
    for parte in material.get("partes") or ():
        if not isinstance(parte, Mapping):
            continue
        if parte.get("parte") == "tripla" and parte.get("valor") == "nenhuma":
            deg = str(parte.get("degrau") or "").strip()
            if deg and deg not in degraus:
                degraus.append(deg)
    return degraus


@dataclass(frozen=True, slots=True)
class _PassadaMetaMotor:
    socket_sintonia: Path
    caminho_lista: Path | None = None
    usar_sintonia: bool = True


def _caminho_lista_em_vigor() -> Path:
    env_lista = (os.environ.get("META_MOTOR_LISTA") or "").strip()
    if env_lista:
        return Path(env_lista)
    env_proj = (os.environ.get("PF_PROJECOES_DIR") or "").strip()
    if env_proj:
        base = Path(env_proj)
        if (base / "frases-da-fala.json").is_file():
            return base / "frases-da-fala.json"
        return base / "current" / "frases-da-fala.json"
    return raizes.release_raiz() / "projecoes" / "current" / "frases-da-fala.json"


def carregar_projecao_lista() -> tuple[Path, dict[str, Any]]:
    """Lê e valida a projeção `frases-da-fala.json` vigente no ambiente ou na release."""
    caminho = _caminho_lista_em_vigor()
    try:
        dados = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ErroDependencia(
            "lista-de-frases-indisponivel",
            f"lista de frases em vigor ausente ou ilegível em {caminho}: {exc}",
        ) from exc
    if not isinstance(dados, dict) or not isinstance(dados.get("entradas"), list):
        raise ErroDependencia(
            "lista-de-frases-indisponivel",
            f"lista de frases em vigor fora do formato esperado em {caminho}",
        )
    return caminho, dados


def _filtrar_entrada_para_degrau(entrada: Mapping[str, Any], modo: str) -> dict[str, Any] | None:
    if entrada.get("parte") != "tripla":
        return dict(entrada)
    if modo == "sentido":
        return None
    if modo == "frase":
        return {**entrada, "moldes": []} if entrada.get("frases") else None
    if modo == "molde":
        return {**entrada, "frases": []} if entrada.get("moldes") else None
    return dict(entrada)


def _gravar_lista_filtrada(projecao: Mapping[str, Any], modo: str, destino: Path) -> Path:
    filtradas = [
        item
        for entrada in projecao.get("entradas") or ()
        if isinstance(entrada, Mapping)
        and (item := _filtrar_entrada_para_degrau(entrada, modo)) is not None
    ]
    copia: dict[str, Any] = dict(projecao)
    copia["entradas"] = filtradas
    conteudo = {k: v for k, v in copia.items() if k not in _FORA_DO_CONTEUDO_LISTA}
    canonico = json.dumps(conteudo, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    resumo = hashlib.sha256(canonico.encode("utf-8")).hexdigest()
    proc = copia.get("procedencia")
    procedencia = dict(proc) if isinstance(proc, Mapping) else {}
    procedencia["digest"] = resumo
    copia["procedencia"] = procedencia
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(json.dumps(copia, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return destino


def _executar_caso_meta_motor(
    bib: meta_motor_loader.MetaMotorCarregado,
    caso: CasoTripla,
    opts: OpcoesBateriaTriplas,
    passada: _PassadaMetaMotor,
) -> tuple[PredicaoTripla, float]:
    kwargs: dict[str, Any] = {}
    if opts.limiar is not None:
        kwargs["limiar"] = float(opts.limiar)
    if opts.folga is not None:
        kwargs["folga"] = float(opts.folga)
    if opts.modo_saida:
        kwargs["modo_saida"] = opts.modo_saida
    try:
        pedido = bib.Pedido(fala=caso.fala, remetente="ente:dono", **kwargs)
    except (TypeError, ValueError) as exc:
        raise ErroEntrada("pedido-meta-motor-invalido", str(exc)) from exc

    inicio = time.perf_counter()
    resultado = bib.ler_fala(
        pedido,
        prazo_s=_PRAZO_META_MOTOR_S,
        caminho_lista=passada.caminho_lista,
        caminho_socket_sintonia=passada.socket_sintonia,
        usar_sintonia=passada.usar_sintonia,
    )
    dur_ms = round((time.perf_counter() - inicio) * 1000.0, 2)
    if not resultado.ok or resultado.laudo is None:
        motivo = str(resultado.causa or resultado.codigo or "sem-laudo")
        return PredicaoTripla(triplas=(), degrau="erro", score=-1.0, exemplo_mais_proximo=motivo), dur_ms

    dados = resultado.como_dict()["laudo"]
    material = dados.get("material") if isinstance(dados, Mapping) else {}
    if not isinstance(material, Mapping):
        return PredicaoTripla(triplas=(), degrau="nenhum", score=-1.0), dur_ms
    triplas, degrau, score, exemplo = _extrair_triplas_laudo(material)
    candidatos = _extrair_candidatos_laudo(material)
    if score < 0.0 and candidatos:
        score = float(candidatos[0].get("medida") or -1.0)
        exemplo = str(candidatos[0].get("texto") or candidatos[0].get("chave") or "")
    return (
        PredicaoTripla(
            triplas=triplas,
            degrau=degrau,
            score=score,
            exemplo_mais_proximo=exemplo,
            candidatos=candidatos,
        ),
        dur_ms,
    )


def _rodar_passada_meta_motor(
    bib: meta_motor_loader.MetaMotorCarregado,
    casos: Sequence[CasoTripla],
    opts: OpcoesBateriaTriplas,
    passada: _PassadaMetaMotor,
) -> tuple[dict[str, PredicaoTripla], list[float]]:
    predicoes: dict[str, PredicaoTripla] = {}
    latencias: list[float] = []
    for caso in casos:
        pred, dur_ms = _executar_caso_meta_motor(bib, caso, opts, passada)
        predicoes[caso.id] = pred
        latencias.append(dur_ms)
    return predicoes, latencias


def executar_bateria_meta_motor(
    fonte: str,
    opcoes: OpcoesBateriaTriplas | None = None,
) -> dict[str, Any]:
    """Executa a bateria de tradução em triplas diretamente contra `biblioteca:meta-motor`."""
    opts = opcoes or OpcoesBateriaTriplas(meta_motor=True)
    fatia_alvo = (opts.fatia or "avaliacao").strip().lower()
    if fatia_alvo not in _FATIAS_VALIDAS:
        raise ErroEntrada("fatia-invalida", f"--fatia deve ser 'ajuste' ou 'avaliacao' (recebido {opts.fatia!r})")
    definicao = carregar_bateria_triplas(fonte)
    casos_alvo = [c for c in definicao.casos if c.fatia == fatia_alvo]
    if not casos_alvo:
        raise ErroEntrada("fatia-vazia", f"nenhum caso encontrado na fatia '{fatia_alvo}'")
    try:
        bib = meta_motor_loader.carregar_meta_motor(opts.motor_dir)
    except (FileNotFoundError, RuntimeError, OSError) as exc:
        raise ErroDependencia("meta-motor-indisponivel", str(exc)) from exc
    caminho_lista, projecao_lista = carregar_projecao_lista()

    ts_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    rid = _validar_rodada(opts.rodada_id) if opts.rodada_id else f"{ts_id}-meta-motor-{fatia_alvo}"
    socket_sintonia = raizes.instancia() / "var" / "sintonia" / "sintonia.sock"
    predicoes, latencias = _rodar_passada_meta_motor(
        bib,
        casos_alvo,
        opts,
        _PassadaMetaMotor(socket_sintonia=socket_sintonia, caminho_lista=caminho_lista, usar_sintonia=True),
    )
    pasta_listas = _dir_triplas(definicao.slug, opts.base_dir) / "_listas"
    por_degrau_sozinho: dict[str, Any] = {}
    for nome_degrau, usa_sintonia in _DEGRAUS_ISOLADOS:
        lista_degrau = _gravar_lista_filtrada(
            projecao_lista, nome_degrau, pasta_listas / f"{rid}-{nome_degrau}.json"
        )
        preds_degrau, _ = _rodar_passada_meta_motor(
            bib,
            casos_alvo,
            opts,
            _PassadaMetaMotor(
                socket_sintonia=socket_sintonia,
                caminho_lista=lista_degrau,
                usar_sintonia=usa_sintonia,
            ),
        )
        por_degrau_sozinho[nome_degrau] = avaliar_predicoes_triplas(casos_alvo, preds_degrau, detalhar=False)

    versao_svc = f"meta-motor@{bib.revisao[:12]}"
    met = avaliar_predicoes_triplas(casos_alvo, predicoes)
    medicao = {
        "tres_degraus": {
            **met,
            "criterios": fechar_criterios_triplas(definicao.slug, definicao.cortes, met, versao_svc),
        },
        "por_degrau_sozinho": por_degrau_sozinho,
    }
    relatorio: dict[str, Any] = {
        "bateria": definicao.slug,
        "modo": "triplas",
        "executor": "biblioteca:meta-motor",
        "fatia_medida": fatia_alvo,
        "rodada_id": rid,
        "executada_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "embedder": {
            "modelo": "biblioteca:meta-motor",
            "rotulo": versao_svc,
            "revisao": bib.revisao,
            "device": "sintonia",
            "dtype": "-",
            "dimensao": None,
            "carga_ms": None,
            "latencia_p50_ms": _percentil(latencias, 0.50),
            "latencia_p95_ms": _percentil(latencias, 0.95),
        },
        "calibracao_ajuste": {
            "variante": opts.variante or "meta-motor",
            "limiar": opts.limiar,
            "folga": opts.folga,
            "modo_saida": opts.modo_saida,
        },
        "medicao": medicao,
    }
    destino = _dir_triplas(definicao.slug, opts.base_dir) / f"{rid}.json"
    destino.write_text(json.dumps(relatorio, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    relatorio["arquivo"] = str(destino)
    return relatorio


def _formatar_triplas_linha(triplas: Sequence[Mapping[str, Any]]) -> str:
    if not triplas:
        return "(vazio)"
    partes: list[str] = []
    for item in triplas:
        campos = [f"{p}={item[p]}" for p in PAPEIS_TRIPLA if item.get(p)]
        if item.get("negada"):
            campos.append("negada=sim")
        partes.append("("+ ", ".join(campos) + ")")
    return " ; ".join(partes)


def _formatar_pares_erro(itens: Sequence[Mapping[str, Any]]) -> str:
    return ", ".join(f"{it.get('papel')}={it.get('valor')}" for it in itens)


def _formatar_candidatos_linha(candidatos: Sequence[Mapping[str, Any]]) -> str:
    trechos: list[str] = []
    for cand in candidatos[:4]:
        ind = str(cand.get("indice") or "").removeprefix("indice:")
        chave = str(cand.get("chave") or "")
        texto = str(cand.get("texto") or "")
        medida = cand.get("medida")
        prefixo = f"{ind}:{chave}" if chave else ind
        rotulo = f"{prefixo} «{texto}»" if texto else prefixo
        trechos.append(f"{rotulo} ({medida})")
    return " | ".join(trechos)


def _formatar_bloco_caso(item: Mapping[str, Any], *, mostrar_detalhes: bool) -> list[str]:
    cls = str(item.get("classificacao") or ("erro" if item.get("omitidos") or item.get("inventados_ou_trocados") else "acerto"))
    devolvido = item.get("devolvido") if "devolvido" in item else item.get("previsto", [])
    linhas = [
        f"[{cls}] {item['id']} ({item['bloco']}) · degrau={item['degrau']} · score={item['score']}",
        f"  fala: {item['fala']}",
        f"  esperado: {_formatar_triplas_linha(item.get('esperado') or ())}",
        f"  devolvido: {_formatar_triplas_linha(devolvido or ())}",
    ]
    if mostrar_detalhes:
        if item.get("omitidos"):
            linhas.append(f"  omitidos: {_formatar_pares_erro(item['omitidos'])}")
        if item.get("inventados_ou_trocados"):
            linhas.append(f"  extras/trocados: {_formatar_pares_erro(item['inventados_ou_trocados'])}")
    candidatos = item.get("candidatos") or ()
    if candidatos and mostrar_detalhes:
        linhas.append(f"  candidatos: {_formatar_candidatos_linha(candidatos)}")
    elif mostrar_detalhes and item.get("exemplo_mais_proximo"):
        linhas.append(f"  proximo: {item['exemplo_mais_proximo']}")
    return linhas


def _linhas_por_degrau_sozinho(por_degrau: Any) -> list[str]:
    if not isinstance(por_degrau, Mapping):
        return []
    linhas: list[str] = []
    for nome_degrau, _ in _DEGRAUS_ISOLADOS:
        met_deg = por_degrau.get(nome_degrau)
        if not isinstance(met_deg, Mapping):
            continue
        linhas.append(
            f"degrau {nome_degrau}: lidos={met_deg['elementos_emitidos']} "
            f"(acertos={met_deg['elementos_acertados']}/{met_deg['elementos_esperados']}) · "
            f"omitidos={met_deg['elementos_omitidos']}/{met_deg['elementos_esperados']} "
            f"({met_deg['taxa_omissao']}) · "
            f"invencao/troca={met_deg['elementos_inventados_ou_trocados']}/{met_deg['elementos_emitidos']} "
            f"({met_deg['taxa_invencao_ou_troca']}) · "
            f"silencio={met_deg['casos_silencio_certo']}/{met_deg['casos_sem_tripla']}"
        )
    return linhas


def formatar_relatorio_triplas(rel: Mapping[str, Any]) -> str:
    """Formata o relatório caso a caso com resumo compacto no topo, erros primeiro e acertos depois."""
    emb = rel["embedder"]
    cal = rel["calibracao_ajuste"]
    principal = rel["medicao"]["tres_degraus"]
    cont = principal.get("por_classificacao") or {}
    resumo_cls = " · ".join(f"{nome}={cont.get(nome, 0)}" for nome in _CLASSIFICACOES)
    linhas = [
        (
            f"bateria: {rel['bateria']} · rodada: {rel['rodada_id']} · fatia: {rel['fatia_medida']} "
            f"· executor: {emb['rotulo']} (p50={emb['latencia_p50_ms']} ms)"
        ),
        f"resumo: {principal['casos_exatos']}/{principal['casos_total']} exatos · {resumo_cls}",
        (
            f"taxas: omissao={principal['elementos_omitidos']}/{principal['elementos_esperados']} "
            f"({principal['taxa_omissao']}) · invencao/troca={principal['elementos_inventados_ou_trocados']}/"
            f"{principal['elementos_emitidos']} ({principal['taxa_invencao_ou_troca']}) · "
            f"silencio={principal['casos_silencio_certo']}/{principal['casos_sem_tripla']}"
        ),
        f"calibracao: variante={cal.get('variante')} · limiar={cal.get('limiar')} · folga={cal.get('folga')}",
    ]
    linhas.extend(_linhas_por_degrau_sozinho(rel["medicao"].get("por_degrau_sozinho")))
    if "degraus_1_2" in rel["medicao"] and "degrau3_isolado" in rel["medicao"]:
        d12 = rel["medicao"]["degraus_1_2"]
        d3 = rel["medicao"]["degrau3_isolado"]
        linhas.append(
            f"referencia: 1+2={d12['casos_exatos']}/{d12['casos_total']} exatos · "
            f"degrau3={d3['casos_exatos']}/{d3['casos_total']} exatos"
        )

    casos = principal.get("casos")
    if isinstance(casos, list) and casos:
        erros = [c for c in casos if c.get("classificacao") != "acerto"]
        acertos = [c for c in casos if c.get("classificacao") == "acerto"]
    else:
        erros = list(principal.get("erros") or ())
        acertos = []

    linhas.append(f"\n== ERROS ({len(erros)}) ==")
    if not erros:
        linhas.append("(nenhum erro)")
    for item in erros:
        linhas.extend(_formatar_bloco_caso(item, mostrar_detalhes=True))

    linhas.append(f"\n== ACERTOS ({len(acertos)}) ==")
    if not acertos:
        linhas.append("(nenhum acerto registrado)")
    for item in acertos:
        linhas.extend(_formatar_bloco_caso(item, mostrar_detalhes=False))
    return "\n".join(linhas)


def formatar_comparativo_triplas(dados: Mapping[str, Any]) -> str:
    """Formata tabela comparativa de rodadas gravadas em modo triplas."""
    rodadas = dados.get("rodadas") or []
    if not rodadas:
        return f"bateria: {dados['bateria']} · nenhuma rodada em triplas gravada"
    linhas = [
        f"bateria: {dados['bateria']} · {len(rodadas)} rodada(s) em triplas",
        "RODADA\tFATIA\tEMBEDDER\tLIMIAR\tFOLGA\tOMISSAO_3D\tINVENCAO_3D\tSILENCIO_3D",
    ]
    for r in rodadas:
        t3 = r["medicao"]["tres_degraus"]
        cal = r["calibracao_ajuste"]
        linhas.append(
            "\t".join(
                [
                    str(r["rodada_id"]),
                    str(r["fatia_medida"]),
                    str(r["embedder"]["rotulo"]),
                    str(cal["limiar"]),
                    str(cal.get("folga", "-")),
                    f"{t3['elementos_omitidos']}/{t3['elementos_esperados']}({t3['taxa_omissao']})",
                    f"{t3['elementos_inventados_ou_trocados']}/{t3['elementos_emitidos']}({t3['taxa_invencao_ou_troca']})",
                    f"{t3['casos_silencio_certo']}/{t3['casos_sem_tripla']}",
                ]
            )
        )
    return "\n".join(linhas)
