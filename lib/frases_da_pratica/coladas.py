"""Carrega no balde `frases-da-pratica` as frases do dono recuperadas de falas com texto colado.

Lê as entregas das delegações da story 2026.5530 em `var/log/porta/delegacao-<execucao_id>.json`,
resolve as posições `inicio` e `fim` pelas âncoras na fala original no balde `falas-do-dono`, passa
cada trecho pelo recorte do meta-motor, translada as posições de cada oração para a fala original e
grava com `descricao_da_colagem` e `procedencia_da_colagem` marcados como texto de máquina.

Nada do texto literal das falas sai na saída padrão ou de erro: a saída leva só contagens e chaves.
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import raizes

from . import (
    ROTA_FALAS,
    Eventos,
    Leitura,
    SemBalde,
    frases_do_laudo,
    gravar,
    pedir_laudo,
)

_FUSO_SAO_PAULO = ZoneInfo("America/Sao_Paulo")
_TAMANHO_DA_DATA = len("AAAA-MM-DD")

# Ordem proposital: primeiro as cinco execuções da prova e depois as onze do resto, para que o
# resto substitua a prova nas falas 2026.19007.fala e 2026.9310.fala (trocadas na prova).
EXECUCOES_5530: tuple[str, ...] = (
    # prova
    "exec-01a2cc5c49e7-a90d53692541",
    "exec-01a2cc5d23bc-55f072a85dbb",
    "exec-01a2cc5d9283-0432f36c306f",
    "exec-01a2cc5db843-b9b99051641b",
    "exec-01a2cc5dc016-fced6ba83de4",
    # resto
    "exec-01a2cc6329c6-4a57adebb75a",
    "exec-01a2cc63be49-6d4240b30eae",
    "exec-01a2cc63c6c8-606811fe3724",
    "exec-01a2cc63d381-ae46bcbe498a",
    "exec-01a2cc6434cd-f859a7fd50e3",
    "exec-01a2cc645e38-9fc420a26bff",
    "exec-01a2cc6485cd-00e310797ff7",
    "exec-01a2cc64ae91-ebae6662359f",
    "exec-01a2cc64d7c3-bf03ce1dc4b9",
    "exec-01a2cc64ff12-97d72a0e6ace",
    "exec-01a2cc6526cb-c2ab915b39ce",
)

# Exceções fechadas pela conferência da story 2026.5530:
# - 2026.18391.fala: trecho da linha 1 descartado (âncora não casa por espaço duplo).
# - 2026.4229.fala: trecho da linha 35 começa no caractere 42 (1-indexado → índice 41 em Python),
#   porque o começo da linha é saída de script.
_TRECHOS_DESCARTADOS: frozenset[tuple[str, int]] = frozenset({
    ("2026.18391.fala", 1),
})
_INICIO_NA_LINHA_EXCECAO: dict[tuple[str, int], int] = {
    ("2026.4229.fala", 35): 41,
}
_CLASSES_FORA_DO_BALDE = frozenset({"so-colagem", "briefing-agente"})


@dataclass(frozen=True)
class _EntregaFala:
    chave: str
    classe: str
    trechos: list[dict[str, Any]]
    paragrafo: str
    total_linhas: int | None
    execucao_id: str
    modelo: str
    data_exec: str


def _data_da_execucao(execucao_id: str) -> str:
    partes = execucao_id.split("-")
    if len(partes) >= 2:
        try:
            ms = int(partes[1], 16)
            return datetime.fromtimestamp(ms / 1000, tz=_FUSO_SAO_PAULO).date().isoformat()
        except (ValueError, OverflowError):
            pass
    return datetime.now(_FUSO_SAO_PAULO).date().isoformat()


def _extrair_json_entrega(texto: str) -> dict[str, Any]:
    bruto = texto.strip()
    ini = bruto.find("{")
    fim = bruto.rfind("}")
    if ini < 0 or fim < ini:
        raise ValueError("entrega da delegação sem objeto JSON")
    obj = json.loads(bruto[ini : fim + 1])
    if not isinstance(obj, dict):
        raise ValueError("entrega da delegação não é objeto JSON")
    return obj


def _ler_execucoes(execucoes: tuple[str, ...]) -> dict[str, _EntregaFala]:
    pasta = raizes.instancia() / "var" / "log" / "porta"
    por_fala: dict[str, _EntregaFala] = {}
    for exec_id in execucoes:
        arq = pasta / f"delegacao-{exec_id}.json"
        if not arq.is_file():
            raise SemBalde(f"registro da delegação ausente: {arq.name}")
        doc = json.loads(arq.read_text(encoding="utf-8"))
        modelo = str(doc.get("modelo") or "").strip() or "desconhecido"
        material = doc.get("material") if isinstance(doc.get("material"), dict) else {}
        entrega_txt = str(material.get("entrega") or doc.get("conteudo") or "")
        entrega = _extrair_json_entrega(entrega_txt)
        data_exec = _data_da_execucao(exec_id)
        for item in entrega.get("falas") or []:
            if not isinstance(item, dict):
                continue
            chave = str(item.get("chave") or "").strip()
            if not chave:
                continue
            trechos = item.get("trechos_do_dono") or []
            total_linhas = item.get("total_linhas")
            por_fala[chave] = _EntregaFala(
                chave=chave,
                classe=str(item.get("classe") or "").strip(),
                trechos=[t for t in trechos if isinstance(t, dict)],
                paragrafo=str(item.get("paragrafo") or "").strip(),
                total_linhas=int(total_linhas) if isinstance(total_linhas, int) else None,
                execucao_id=exec_id,
                modelo=modelo,
                data_exec=data_exec,
            )
    return por_fala


def _medido_em(item: dict[str, Any], padrao: str) -> str:
    dados = item.get("dados") if isinstance(item.get("dados"), dict) else {}
    dita_em = str(dados.get("dita_em") or "")
    if len(dita_em) >= _TAMANHO_DA_DATA:
        return dita_em[:_TAMANHO_DA_DATA]
    med = str(item.get("medido_em") or "")
    if len(med) >= _TAMANHO_DA_DATA:
        return med[:_TAMANHO_DA_DATA]
    return padrao


def _resolver_trecho(
    chave: str,
    linhas: list[str],
    deslocs: list[int],
    trecho: dict[str, Any],
) -> tuple[int, int] | None:
    li = int(trecho["linha_ini"])
    lf = int(trecho["linha_fim"])
    if (chave, li) in _TRECHOS_DESCARTADOS:
        return None
    if li < 1 or lf < li or lf > len(linhas):
        raise ValueError(f"{chave}: faixa de linhas inválida {li}..{lf} (total {len(linhas)})")
    linha_ini_txt = linhas[li - 1]
    linha_fim_txt = linhas[lf - 1]
    anc_ini = str(trecho.get("ancora_ini") or "")
    anc_fim = str(trecho.get("ancora_fim") or "")
    if (chave, li) in _INICIO_NA_LINHA_EXCECAO:
        pos_ini = _INICIO_NA_LINHA_EXCECAO[(chave, li)]
        if pos_ini < 0 or pos_ini >= len(linha_ini_txt):
            raise ValueError(f"{chave}: deslocamento de exceção fora da linha {li}")
    else:
        pos_ini = linha_ini_txt.find(anc_ini)
        if pos_ini < 0:
            raise ValueError(f"{chave}: ancora_ini não encontrada na linha {li}")
    if li == lf:
        pos_fim = linha_fim_txt.find(anc_fim, pos_ini)
    else:
        pos_fim = linha_fim_txt.find(anc_fim)
    if pos_fim < 0:
        raise ValueError(f"{chave}: ancora_fim não encontrada na linha {lf}")
    inicio = deslocs[li - 1] + pos_ini
    fim = deslocs[lf - 1] + pos_fim + len(anc_fim)
    if fim <= inicio:
        raise ValueError(f"{chave}: intervalo vazio ({inicio}..{fim})")
    return inicio, fim


def carregar(
    eventos: Eventos,
    *,
    verificar: bool = False,
    execucoes: tuple[str, ...] = EXECUCOES_5530,
) -> dict[str, Any]:
    """Valida e (se `verificar=False`) grava as frases recuperadas das falas coladas."""
    agora = datetime.now(timezone.utc)
    dia = agora.date().isoformat()
    entregas = _ler_execucoes(execucoes)
    falas_por_chave = {
        str(item["chave"]): item
        for item in eventos.itens(ROTA_FALAS, parte="fala")
        if item.get("chave") and isinstance(item.get("texto"), str)
    }

    conta: dict[str, Any] = {
        "modo": "verificar" if verificar else "gravar",
        "execucoes": len(execucoes),
        "falas_avaliadas": len(entregas),
        "falas_com_frase": 0,
        "falas_so_colagem": 0,
        "falas_briefing_agente": 0,
        "trechos_resolvidos": 0,
        "trechos_descartados": 0,
        "oracoes_geradas": 0,
        "frases_novas": 0,
        "maior_paragrafo": 0,
        "erros": [],
    }

    for chave in sorted(entregas):
        ent = entregas[chave]
        conta["maior_paragrafo"] = max(conta["maior_paragrafo"], len(ent.paragrafo))
        if ent.classe == "so-colagem":
            conta["falas_so_colagem"] += 1
            continue
        if ent.classe == "briefing-agente":
            conta["falas_briefing_agente"] += 1
            continue
        if ent.classe in _CLASSES_FORA_DO_BALDE or not ent.trechos:
            conta["erros"].append(f"{chave}: classe {ent.classe!r} sem trechos")
            continue

        item_fala = falas_por_chave.get(chave)
        if item_fala is None:
            conta["erros"].append(f"{chave}: fala ausente em falas-do-dono")
            continue
        texto_fala = str(item_fala["texto"])
        linhas = texto_fala.split("\n")
        if ent.total_linhas is not None and len(linhas) != ent.total_linhas:
            conta["erros"].append(
                f"{chave}: total_linhas diverge (entrega={ent.total_linhas}, fala={len(linhas)})"
            )
            continue

        deslocs: list[int] = []
        acum = 0
        for ln in linhas:
            deslocs.append(acum)
            acum += len(ln) + 1

        intervalos: list[tuple[int, int]] = []
        falhou = False
        for trecho in ent.trechos:
            try:
                res = _resolver_trecho(chave, linhas, deslocs, trecho)
            except ValueError as exc:
                conta["erros"].append(str(exc))
                falhou = True
                continue
            if res is None:
                conta["trechos_descartados"] += 1
                continue
            intervalos.append(res)

        if falhou or not intervalos:
            continue

        conta["falas_com_frase"] += 1
        medido = _medido_em(item_fala, dia)
        procedencia_colagem = f"texto-de-maquina · {ent.modelo} · {ent.execucao_id} · {ent.data_exec}"

        for ini_t, fim_t in intervalos:
            trecho_txt = texto_fala[ini_t:fim_t]
            conta["trechos_resolvidos"] += 1
            frases, versao = frases_do_laudo(pedir_laudo(trecho_txt), dia)
            for fr in frases:
                fr.inicio += ini_t
                fr.fim += ini_t
                if texto_fala[fr.inicio : fr.fim] != fr.texto:
                    conta["erros"].append(
                        f"{chave}: oração não bate na fala em [{fr.inicio}:{fr.fim}]"
                    )
                    falhou = True
                    break
            if falhou:
                break
            conta["oracoes_geradas"] += len(frases)
            if not verificar and frases:
                leitura = Leitura(
                    fala=chave,
                    versao=versao,
                    medido_em=medido,
                    agora=agora,
                    origem="fala-do-dono",
                    uso="ensina",
                    descricao_da_colagem=ent.paragrafo or None,
                    procedencia_da_colagem=procedencia_colagem,
                )
                conta["frases_novas"] += gravar(eventos, frases, leitura)

    if conta["erros"]:
        for err in conta["erros"]:
            sys.stderr.write(f"frases-da-pratica: coladas: {err}\n")
    return conta
