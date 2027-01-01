"""Modo de avaliação em triplas sujeito, verbo e objeto do rodador de bateria.

Lê baterias de tradução da fala em triplas sem exigir taxa de corte nem margem,
calibra limiar e folga exclusivamente na fatia `ajuste`, mede separadamente a taxa
de elementos omitidos e a taxa de elementos inventados ou trocados e fecha cada
critério por `fechar_bateria`.
"""
from __future__ import annotations

import json
import math
import re
import statistics
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from verificador.emissao import fechar_bateria
from verificador.tipos import QuesitoResolvido, ResultadoJulgamento

from . import (
    PAPEIS_TRIPLA,
    CasoTripla,
    CorteCriterio,
    DefinicaoBateriaTriplas,
    ErroEntrada,
    ExemploTripla,
    RegraTripla,
    TriplaEsperada,
)
from .armazenamento import raiz_bateria
from .fala import (
    dividir_oracoes_ativas,
    limpar_fala,
    normalizar_fala,
    vetorizar_textos_sombra,
)
from .fontes import ler_documento_casa

_SERVICO_MOTOR = "motor:harness:rodador-de-bateria"
_FATIAS_VALIDAS = frozenset({"ajuste", "avaliacao"})
_CRITERIOS_TRIPLAS: tuple[str, ...] = ("omissao", "invencao_ou_troca", "silencio")
_PAPEIS_TODOS: tuple[str, ...] = (*PAPEIS_TRIPLA, "negada")
_RE_BLOCO_YAML = re.compile(r"```(?:yaml|yml|json)\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
_RE_ID_RODADA = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,80}$")
_PASSOS_LIMIAR = tuple(round(p * 0.01, 2) for p in range(25, 96))
_PASSOS_FOLGA = tuple(round(p * 0.01, 2) for p in range(0, 21))
_SEM_NEGATIVO = -1.0


@dataclass(frozen=True, slots=True)
class _OracaoPontuada:
    score_pos: float
    triplas_pos: tuple[TriplaEsperada, ...]
    exemplo_pos: str
    score_neg: float
    exemplo_neg: str


def _ler_bloco_yaml(fonte: str) -> tuple[Mapping[str, Any], str]:
    origem = (fonte or "").strip()
    if not origem:
        raise ErroEntrada("fonte-ausente", "informe --fonte bateria:<slug> ou caminho de arquivo")
    if origem.startswith("bateria:"):
        texto = ler_documento_casa(origem)
    else:
        arq = Path(origem.removeprefix("arquivo:"))
        if not arq.is_file():
            raise ErroEntrada("arquivo-inexistente", f"arquivo de bateria não encontrado: {origem}")
        texto = arq.read_text(encoding="utf-8")
    blocos = _RE_BLOCO_YAML.findall(texto)
    corpo = blocos[-1] if blocos else texto
    try:
        dados = yaml.safe_load(corpo)
    except yaml.YAMLError as exc:
        raise ErroEntrada("yaml-invalido", f"YAML da bateria inválido: {exc}") from exc
    if not isinstance(dados, Mapping):
        raise ErroEntrada("bateria-invalida", "bloco da bateria deve ser um mapa YAML")
    return dados, origem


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
    dados, _ = _ler_bloco_yaml(fonte)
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


def _parsear_amostra(raw: Any) -> int:
    if raw is None:
        return 1
    if isinstance(raw, int) and not isinstance(raw, bool):
        if raw < 1:
            raise ErroEntrada("amostra-minima-invalida", f"amostra_minima deve ser >= 1 ({raw})")
        return raw
    match = re.match(r"^(\d+)", str(raw).strip())
    if not match or int(match.group(1)) < 1:
        raise ErroEntrada("amostra-minima-invalida", f"amostra_minima inválida: {raw!r}")
    return int(match.group(1))


def _parsear_cortes_triplas(raw: Any, *, amostra_padrao: int = 1) -> dict[str, CorteCriterio]:
    cortes = {
        nome: CorteCriterio(nome, taxa_corte=None, margem=None, amostra_minima=amostra_padrao)
        for nome in _CRITERIOS_TRIPLAS
    }
    if raw is None:
        return cortes
    if not isinstance(raw, Mapping):
        raise ErroEntrada("cortes-mal-formados", "'cortes' deve ser um objeto por critério")
    for nome, cfg in raw.items():
        chave = str(nome)
        if chave not in _CRITERIOS_TRIPLAS:
            raise ErroEntrada(
                "corte-desconhecido",
                f"critério desconhecido em cortes: {chave!r} (aceitos: {list(_CRITERIOS_TRIPLAS)})",
            )
        if not isinstance(cfg, Mapping):
            raise ErroEntrada("cortes-mal-formados", f"corte '{chave}' deve ser um objeto")
        try:
            taxa_raw = cfg.get("taxa_corte")
            margem_raw = cfg.get("margem")
            taxa = None if taxa_raw is None else float(taxa_raw)
            margem = None if margem_raw is None else float(margem_raw)
            amostra = _parsear_amostra(cfg.get("amostra_minima", amostra_padrao))
        except (TypeError, ValueError) as exc:
            raise ErroEntrada("cortes-mal-formados", f"corte '{chave}' inválido: {exc}") from exc
        if taxa is not None and not (0.0 <= taxa <= 1.0):
            raise ErroEntrada("cortes-mal-formados", f"taxa_corte fora de faixa em '{chave}'")
        if margem is not None and margem < 0.0:
            raise ErroEntrada("cortes-mal-formados", f"margem negativa em '{chave}'")
        cortes[chave] = CorteCriterio(chave, taxa_corte=taxa, margem=margem, amostra_minima=amostra)
    return cortes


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


def carregar_bateria_triplas(fonte: str) -> DefinicaoBateriaTriplas:
    """Carrega e valida uma bateria de tradução em triplas sujeito, verbo e objeto."""
    dados, origem = _ler_bloco_yaml(fonte)
    slug = str(dados.get("bateria") or origem.split(":")[-1]).strip()
    amostra = _parsear_amostra(dados.get("amostra_minima", dados.get("amostra-minima")))
    cortes = _parsear_cortes_triplas(dados.get("cortes"), amostra_padrao=amostra)
    literais = _parsear_regras(dados.get("frases_literais"), "frases_literais", "frase")
    moldes = _parsear_regras(dados.get("moldes"), "moldes", "padrao")
    exemplos = _parsear_exemplos(dados.get("exemplos_sentido"))

    casos_raw = dados.get("casos")
    if not isinstance(casos_raw, list) or not casos_raw:
        raise ErroEntrada("casos-vazios", "bateria de triplas sem lista de casos")
    vistos: set[str] = set()
    casos: list[CasoTripla] = []
    for idx, item in enumerate(casos_raw, start=1):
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
        casos.append(
            CasoTripla(
                id=cid,
                fatia=fatia,
                bloco=bloco,
                fala=fala,
                esperado=esperado,
                linha=int(item.get("linha") or 0),
                negacao=bool(item.get("negacao", False)),
                motivo=str(item.get("motivo") or ""),
            )
        )
    return DefinicaoBateriaTriplas(
        slug=slug,
        origem=origem,
        cortes=cortes,
        frases_literais=literais,
        moldes=moldes,
        exemplos_sentido=exemplos,
        casos=tuple(casos),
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


def avaliar_predicoes_triplas(
    casos: Sequence[CasoTripla],
    predicoes: Mapping[str, tuple[tuple[TriplaEsperada, ...], str, float, str]],
) -> dict[str, Any]:
    """Agrega taxas separadas de omissão e invenção/troca sobre um conjunto de casos."""
    esp_tot = emi_tot = ace_tot = omi_tot = inv_tot = 0
    casos_exatos = 0
    sem_tripla = silencio_certo = silencio_inventou = 0
    por_papel = {
        p: {"esperados": 0, "emitidos": 0, "acertos": 0, "omitidos": 0, "inventados_ou_trocados": 0}
        for p in _PAPEIS_TODOS
    }
    por_bloco: dict[str, dict[str, int]] = {}
    erros: list[dict[str, Any]] = []

    for caso in casos:
        prev, deg, score, exemplo = predicoes.get(caso.id, ((), "nenhum", -1.0, ""))
        comp = comparar_triplas(caso.esperado, prev)
        esp_tot += comp["elementos_esperados"]
        emi_tot += comp["elementos_emitidos"]
        ace_tot += comp["elementos_acertados"]
        omi_tot += comp["elementos_omitidos"]
        inv_tot += comp["elementos_inventados_ou_trocados"]

        exato = comp["elementos_omitidos"] == 0 and comp["elementos_inventados_ou_trocados"] == 0
        if exato:
            casos_exatos += 1
        if not caso.esperado:
            sem_tripla += 1
            if not prev:
                silencio_certo += 1
            else:
                silencio_inventou += 1

        bl = por_bloco.setdefault(
            caso.bloco,
            {"casos": 0, "exatos": 0, "omitidos": 0, "inventados_ou_trocados": 0},
        )
        bl["casos"] += 1
        if exato:
            bl["exatos"] += 1
        bl["omitidos"] += comp["elementos_omitidos"]
        bl["inventados_ou_trocados"] += comp["elementos_inventados_ou_trocados"]

        for papel, cont in comp["por_papel"].items():
            for chave, valor in cont.items():
                por_papel[papel][chave] += valor

        if not exato:
            erros.append(
                {
                    "id": caso.id,
                    "bloco": caso.bloco,
                    "degrau": deg,
                    "score": round(score, 4),
                    "exemplo_mais_proximo": exemplo,
                    "esperado": [t.como_dict() for t in caso.esperado],
                    "previsto": [t.como_dict() for t in prev],
                    "omitidos": comp["faltantes"],
                    "inventados_ou_trocados": comp["extras_ou_trocados"],
                    "fala": caso.fala[:160],
                }
            )

    por_papel_com_taxas: dict[str, dict[str, Any]] = {}
    for papel, cont in por_papel.items():
        esp_p, emi_p = cont["esperados"], cont["emitidos"]
        por_papel_com_taxas[papel] = {
            **cont,
            "taxa_omissao": round(cont["omitidos"] / esp_p, 4) if esp_p else None,
            "taxa_invencao_ou_troca": round(cont["inventados_ou_trocados"] / emi_p, 4) if emi_p else None,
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
        "por_papel": por_papel_com_taxas,
        "por_bloco": por_bloco,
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
        total = acertos + erros
        quesito = QuesitoResolvido(
            chave=f"bateria:{slug}:{nome}",
            versao="1",
            forma="bateria",
            taxa_corte=corte.taxa_corte,
            margem=corte.margem,
            amostra_minima=corte.amostra_minima,
        )
        res_julg = ResultadoJulgamento(
            servico=_SERVICO_MOTOR,
            versao_servico=versao_servico,
            casos_total=total,
            casos_passaram=acertos,
            casos_falharam=erros,
        )
        veredito, constatacao, causa = fechar_bateria(quesito, res_julg)
        bloco: dict[str, Any] = {
            "acertos": acertos,
            "erros": erros,
            "medidos": total,
            "taxa_acerto": round(acertos / total, 4) if total else None,
            "taxa_erro": round(erros / total, 4) if total else None,
            "taxa_corte": corte.taxa_corte,
            "margem": corte.margem,
            "amostra_minima": corte.amostra_minima,
            "resultado": veredito,
            "constatacao": constatacao,
            "causa": causa,
        }
        if nome == "omissao":
            bloco["taxa_omissao"] = metricas["taxa_omissao"]
        elif nome == "invencao_ou_troca":
            bloco["taxa_invencao_ou_troca"] = metricas["taxa_invencao_ou_troca"]
        saida[nome] = bloco
    return saida


def _casar_degraus_1_2(
    oracoes: Sequence[str],
    literais: Sequence[RegraTripla],
    moldes: Sequence[RegraTripla],
) -> tuple[tuple[TriplaEsperada, ...], str, str]:
    norm_oracoes = [normalizar_fala(o) for o in oracoes]
    triplas: list[TriplaEsperada] = []
    trechos: list[str] = []
    for regra in literais:
        alvo = normalizar_fala(regra.padrao)
        if alvo and any(alvo in o for o in norm_oracoes):
            trechos.append(regra.padrao)
            for t in regra.triplas:
                if t not in triplas:
                    triplas.append(t)
    if triplas:
        return tuple(triplas), "literal", "; ".join(trechos[:3])

    for regra in moldes:
        rx = re.compile(regra.padrao, re.IGNORECASE)
        for o in norm_oracoes:
            m = rx.search(o)
            if m:
                trechos.append(m.group(0))
                for t in regra.triplas:
                    if t not in triplas:
                        triplas.append(t)
                break
    if triplas:
        return tuple(triplas), "molde", "; ".join(trechos[:3])
    return (), "nenhum", ""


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
                )
            )
        saida[caso.id] = lista
    return saida


def _prever_caso_degrau3(
    oracoes: Sequence[_OracaoPontuada],
    limiar: float,
    folga: float | None,
) -> tuple[tuple[TriplaEsperada, ...], float, str]:
    triplas: list[TriplaEsperada] = []
    melhor_score = -1.0
    melhor_ex = ""
    for item in oracoes:
        if item.score_pos > melhor_score:
            melhor_score = item.score_pos
            melhor_ex = item.exemplo_pos
        passou_folga = folga is None or (item.score_pos - item.score_neg >= folga)
        if item.score_pos >= limiar and passou_folga:
            for t in item.triplas_pos:
                if t not in triplas:
                    triplas.append(t)
    return tuple(triplas), melhor_score, melhor_ex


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
            preds: dict[str, tuple[tuple[TriplaEsperada, ...], str, float, str]] = {}
            for c in ajuste:
                t12, d12, tr12 = deg12[c.id]
                if t12:
                    preds[c.id] = (t12, d12, 1.0, tr12)
                else:
                    t3, sc, ex = _prever_caso_degrau3(pontuadas[c.id], limiar, folga)
                    preds[c.id] = (t3, "sentido" if t3 else "nenhum", sc, ex)
            met = avaliar_predicoes_triplas(ajuste, preds)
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
    lo, hi = int(math.floor(pos)), int(math.ceil(pos))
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


def executar_bateria_triplas(
    *,
    fonte: str,
    embedder: str,
    rodada_id: str | None = None,
    variante: str = "",
    fatia: str = "avaliacao",
    limiar: float | None = None,
    folga: float | None = None,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Roda bateria em triplas em sombra: calibra só em `ajuste` e mede na fatia pedida."""
    fatia_alvo = (fatia or "avaliacao").strip().lower()
    if fatia_alvo not in _FATIAS_VALIDAS:
        raise ErroEntrada("fatia-invalida", f"--fatia deve ser 'ajuste' ou 'avaliacao' (recebido {fatia!r})")
    definicao = carregar_bateria_triplas(fonte)
    ajuste = [c for c in definicao.casos if c.fatia == "ajuste"]
    avaliacao = [c for c in definicao.casos if c.fatia == "avaliacao"]
    casos_alvo = ajuste if fatia_alvo == "ajuste" else avaliacao
    if not casos_alvo:
        raise ErroEntrada("fatia-vazia", f"nenhum caso encontrado na fatia '{fatia_alvo}'")
    if limiar is None and not ajuste:
        raise ErroEntrada("ajuste-vazio", "informe --limiar ou inclua casos na fatia 'ajuste'")

    positivos_ex = [ex for ex in definicao.exemplos_sentido if ex.triplas]
    if not positivos_ex:
        raise ErroEntrada("exemplos-vazios", "exemplos_sentido precisa ter exemplos com triplas")

    casos_usados = list(ajuste) if fatia_alvo == "ajuste" else list(definicao.casos)
    textos_unicos: list[str] = []
    indice_texto: dict[str, int] = {}

    def _reg(txt: str) -> int:
        if txt not in indice_texto:
            indice_texto[txt] = len(textos_unicos)
            textos_unicos.append(txt)
        return indice_texto[txt]

    mapa_oracoes: dict[str, list[int]] = {}
    deg12_por_caso: dict[str, tuple[tuple[TriplaEsperada, ...], str, str]] = {}
    for caso in casos_usados:
        limpo = limpar_fala(caso.fala)
        oracoes, _ = dividir_oracoes_ativas(limpo)
        deg12_por_caso[caso.id] = _casar_degraus_1_2(oracoes, definicao.frases_literais, definicao.moldes)
        mapa_oracoes[caso.id] = [_reg(o) for o in oracoes]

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
        if caso.esperado:
            continue
        for ui in mapa_oracoes[caso.id]:
            negativos.append((len(ancoras_flat), textos_unicos[ui], caso.id))
            ancoras_flat.append(textos_unicos[ui])

    bruto = vetorizar_textos_sombra(embedder, ancoras_flat, textos_unicos, variante=variante)
    nome_var, dados_var = next(iter(bruto["variantes"].items()))
    pontuadas = _pontuar_oracoes(casos_usados, mapa_oracoes, dados_var["similaridades"], positivos, negativos)

    if limiar is None:
        cal = _calibrar_ajuste(ajuste, pontuadas, deg12_por_caso, tem_negativos=bool(negativos))
        limiar_ef, folga_ef = float(cal["limiar"]), cal["folga"]
    else:
        limiar_ef, folga_ef = float(limiar), folga
        cal = {"limiar": limiar_ef, "folga": folga_ef, "pontos_no_plato": 1, "origem": "parametro"}

    preds_12: dict[str, tuple[tuple[TriplaEsperada, ...], str, float, str]] = {}
    preds_d3: dict[str, tuple[tuple[TriplaEsperada, ...], str, float, str]] = {}
    preds_3d: dict[str, tuple[tuple[TriplaEsperada, ...], str, float, str]] = {}
    for c in casos_alvo:
        t12, d12, tr12 = deg12_por_caso[c.id]
        t3, sc, ex = _prever_caso_degrau3(pontuadas[c.id], limiar_ef, folga_ef)
        preds_12[c.id] = (t12, d12, 1.0 if t12 else 0.0, tr12)
        preds_d3[c.id] = (t3, "sentido" if t3 else "nenhum", sc, ex)
        preds_3d[c.id] = preds_12[c.id] if t12 else preds_d3[c.id]

    versao_svc = f"{bruto['rotulo']}@{bruto.get('revisao') or 'sombra'}"
    met_12 = avaliar_predicoes_triplas(casos_alvo, preds_12)
    met_d3 = avaliar_predicoes_triplas(casos_alvo, preds_d3)
    met_3d = avaliar_predicoes_triplas(casos_alvo, preds_3d)
    latencias = bruto.get("latencias_ms") or []
    ts_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    slug_mod = re.sub(r"[^a-zA-Z0-9._-]+", "-", bruto["rotulo"]).strip("-").lower()[:40] or "embedder"
    rid = _validar_rodada(rodada_id) if rodada_id else f"{ts_id}-{slug_mod}-{fatia_alvo}"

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
        "medicao": {
            "degraus_1_2": {
                **met_12,
                "criterios": fechar_criterios_triplas(definicao.slug, definicao.cortes, met_12, "degraus-1-2"),
            },
            "degrau3_isolado": {
                **met_d3,
                "criterios": fechar_criterios_triplas(definicao.slug, definicao.cortes, met_d3, versao_svc),
            },
            "tres_degraus": {
                **met_3d,
                "criterios": fechar_criterios_triplas(definicao.slug, definicao.cortes, met_3d, versao_svc),
            },
        },
    }
    destino = _dir_triplas(definicao.slug, base_dir) / f"{rid}.json"
    destino.write_text(json.dumps(relatorio, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    relatorio["arquivo"] = str(destino)
    return relatorio


def listar_placar_triplas(*, fonte: str, base_dir: Path | None = None) -> dict[str, Any]:
    """Lista todas as rodadas gravadas de uma bateria em triplas."""
    slug = fonte.split(":")[-1].strip() if ":" in fonte else Path(fonte).stem
    pasta = _dir_triplas(slug, base_dir)
    rodadas: list[dict[str, Any]] = []
    for arq in sorted(pasta.glob("*.json")):
        try:
            rodadas.append(json.loads(arq.read_text(encoding="utf-8")))
        except ValueError:
            continue
    return {"bateria": slug, "modo": "triplas", "rodadas": rodadas}


def formatar_relatorio_triplas(rel: Mapping[str, Any]) -> str:
    """Formata o relatório de medição em triplas separando omissão e invenção/troca."""
    emb = rel["embedder"]
    cal = rel["calibracao_ajuste"]
    linhas = [
        f"bateria: {rel['bateria']} · rodada: {rel['rodada_id']} · modo: triplas · fatia: {rel['fatia_medida']}",
        f"embedder: {emb['modelo']} ({emb['rotulo']}) · dim={emb['dimensao']} · p50={emb['latencia_p50_ms']} ms",
        f"calibracao (ajuste): variante={cal['variante']} · limiar={cal['limiar']} · folga={cal['folga']}",
    ]
    for chave, rotulo in (
        ("degraus_1_2", "degraus 1+2 (sem embedder)"),
        ("degrau3_isolado", "degrau 3 isolado (sentido)"),
        ("tres_degraus", "motor completo (1+2+3)"),
    ):
        bl = rel["medicao"][chave]
        linhas.append(f"\n[{rotulo}]")
        linhas.append(
            f"  omissao: {bl['elementos_omitidos']}/{bl['elementos_esperados']} "
            f"(taxa {bl['taxa_omissao']}) · invencao/troca: {bl['elementos_inventados_ou_trocados']}/"
            f"{bl['elementos_emitidos']} (taxa {bl['taxa_invencao_ou_troca']}) · "
            f"silencio: {bl['casos_silencio_certo']}/{bl['casos_sem_tripla']}"
        )
        for cn in _CRITERIOS_TRIPLAS:
            c = bl["criterios"][cn]
            linhas.append(f"  {cn}: {c['resultado']} ({c['constatacao']}) · {c['causa']}")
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
