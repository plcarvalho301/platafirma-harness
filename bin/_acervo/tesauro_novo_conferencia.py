"""Conferência integrada do tesauro novo: doze vistas internas (acervo) e seis cruzadas (acervo x rag)."""
from __future__ import annotations

import sys
from collections import defaultdict, deque
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

_RAIZ = Path(__file__).resolve().parents[2]
_LIB = _RAIZ / "lib"
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

from cliente_io.recusa import Recusa

from tesauro_novo_conceito import REGRA_TESAURO, analisar_args
from tesauro_novo_db import SAIDA_FORMA, OpcoesExecucao, executar_json

VISTAS_INTERNAS: tuple[str, ...] = (
    "conf_ciclo",
    "conf_cadeia_rascunho",
    "conf_pai_redundante",
    "conf_orfao",
    "conf_degrau",
    "conf_ligacao",
    "conf_nome",
    "conf_ativo",
    "conf_sem_obra",
    "conf_propria_sem_obra",
    "conf_codigo",
    "conf_candidato",
)

CONFERENCIAS_CRUZADAS: tuple[str, ...] = (
    "conf_lastro_orfao",
    "conf_lastro_em_reparo",
    "conf_garantia_dependente",
    "conf_lastro_sem_norma",
    "conf_obra_sem_conceito",
    "ponto_cego",
)

TODAS_CONFERENCIAS: frozenset[str] = frozenset((*VISTAS_INTERNAS, *CONFERENCIAS_CRUZADAS))
# Conceito sem obra, conceito de garantia própria sem a obra da casa, obra sem conceito ou conceito sem pai
# em escada aberta (ex.: ligado só por travessia) é aviso, não bloqueio.
CONFERENCIAS_AVISO: frozenset[str] = frozenset(
    {
        "conf_lastro_sem_norma",
        "conf_candidato",
        "conf_sem_obra",
        "conf_propria_sem_obra",
        "conf_obra_sem_conceito",
        "conf_orfao",
    }
)

# A coleção pessoal fica fora da classificação e não deve conceito a ninguém.
COLECAO_CLASSIFICADA = "firma"

FAMILIAS_NORMATIVAS: frozenset[str] = frozenset({"ato-normativo", "ato-decisorio"})
ESPECIES_NORMATIVAS: frozenset[str] = frozenset(
    {"norma-tecnica", "padrao", "spec", "guia", "framework", "vocabulario"}
)
TIPOS_LASTRO_NORMATIVOS: frozenset[str] = frozenset({"padroniza", "institui"})

_SQL_DADOS_ACERVO = """
SELECT jsonb_build_object(
    'vistas', jsonb_build_object(
        'conf_ciclo', COALESCE((SELECT jsonb_agg(to_jsonb(t)) FROM tesauro.conf_ciclo t), '[]'::jsonb),
        'conf_cadeia_rascunho', COALESCE((SELECT jsonb_agg(to_jsonb(t)) FROM tesauro.conf_cadeia_rascunho t), '[]'::jsonb),
        'conf_pai_redundante', COALESCE((SELECT jsonb_agg(to_jsonb(t)) FROM tesauro.conf_pai_redundante t), '[]'::jsonb),
        'conf_orfao', COALESCE((SELECT jsonb_agg(to_jsonb(t)) FROM tesauro.conf_orfao t), '[]'::jsonb),
        'conf_degrau', COALESCE((SELECT jsonb_agg(to_jsonb(t)) FROM tesauro.conf_degrau t), '[]'::jsonb),
        'conf_ligacao', COALESCE((SELECT jsonb_agg(to_jsonb(t)) FROM tesauro.conf_ligacao t), '[]'::jsonb),
        'conf_nome', COALESCE((SELECT jsonb_agg(to_jsonb(t)) FROM tesauro.conf_nome t), '[]'::jsonb),
        'conf_ativo', COALESCE((SELECT jsonb_agg(to_jsonb(t)) FROM tesauro.conf_ativo t), '[]'::jsonb),
        'conf_sem_obra', COALESCE((SELECT jsonb_agg(to_jsonb(t)) FROM tesauro.conf_sem_obra t), '[]'::jsonb),
        'conf_propria_sem_obra', COALESCE((SELECT jsonb_agg(to_jsonb(t)) FROM tesauro.conf_propria_sem_obra t), '[]'::jsonb),
        'conf_codigo', COALESCE((SELECT jsonb_agg(to_jsonb(t)) FROM tesauro.conf_codigo t), '[]'::jsonb),
        'conf_candidato', COALESCE((SELECT jsonb_agg(to_jsonb(t)) FROM tesauro.conf_candidato t), '[]'::jsonb)
    ),
    'conceitos', COALESCE((
        SELECT jsonb_agg(jsonb_build_object(
            'codigo', c.codigo,
            'familia', c.familia,
            'estado', ce.estado,
            'nome_preferido', ce.nome_preferido
        ) ORDER BY c.codigo)
          FROM tesauro.conceito c
          JOIN tesauro.conceito_estado ce ON ce.codigo = c.codigo
    ), '[]'::jsonb),
    'lastros', COALESCE((
        SELECT jsonb_agg(jsonb_build_object(
            'conceito', l.conceito,
            'obra', l.obra,
            'tipo', l.tipo,
            'eh_origem', l.eh_origem
        ) ORDER BY l.conceito, l.obra, l.tipo)
          FROM tesauro.lastro l
    ), '[]'::jsonb),
    'evidencias', COALESCE((
        SELECT jsonb_agg(jsonb_build_object(
            'id', ev.id,
            'conceito', ev.conceito,
            'garantia', ev.garantia,
            'obra', ev.obra
        ) ORDER BY ev.id)
          FROM tesauro.evidencia ev
    ), '[]'::jsonb),
    'candidatos_ponto_cego', COALESCE((
        SELECT jsonb_agg(jsonb_build_object(
            'id', ca.id,
            'termo', ca.termo,
            'origem', ca.origem,
            'evento', ca.evento,
            'necessidade', ca.necessidade,
            'sessao_id', ca.sessao_id,
            'ordem_id', ca.ordem_id
        ) ORDER BY ca.id)
          FROM tesauro.candidato ca
         WHERE ca.destino = 'aberto'
           AND ca.origem IN ('busca', 'chapeu')
    ), '[]'::jsonb)
)::text;
"""

_SQL_DADOS_RAG = """
SELECT jsonb_build_object(
    'obras', COALESCE((
        SELECT jsonb_agg(jsonb_build_object(
            'id', o.id::text,
            'titulo', o.titulo,
            'colecao', c.slug,
            'dominio', d.slug,
            'especie', e.slug,
            'familia_especie', f.slug,
            'reparo_ate', o.reparo_ate,
            'reparo_motivo', o.reparo_motivo
        ) ORDER BY o.id)
          FROM acervo.obra o
          LEFT JOIN acervo.colecao c ON c.id = o.colecao_id
          LEFT JOIN acervo.dominio d ON d.id = o.dominio_id
          LEFT JOIN acervo.especie_tipo e ON e.id = o.especie_id
          LEFT JOIN acervo.familia_tipo f ON f.id = e.familia_id
    ), '[]'::jsonb),
    'derivacoes', COALESCE((
        SELECT jsonb_agg(jsonb_build_object(
            'obra_id', od.obra_id::text,
            'origem_id', od.origem_id::text,
            'motivo', od.motivo
        ))
          FROM acervo.obra_deriva_de od
    ), '[]'::jsonb)
)::text;
"""


def _parse_lista_csv(bruto: str | None) -> list[str]:
    if not bruto:
        return []
    return [parte.strip() for parte in bruto.split(",") if parte.strip()]


def _encontrar_caminho_derivacao(
    grafo: Mapping[str, set[str]],
    inicio: str,
    alvo: str,
) -> list[str] | None:
    if inicio == alvo:
        return [inicio]
    fila: deque[tuple[str, list[str]]] = deque([(inicio, [inicio])])
    visitados = {inicio}
    while fila:
        atual, caminho = fila.popleft()
        for vizinho in grafo.get(atual, ()):
            if vizinho == alvo:
                return [*caminho, vizinho]
            if vizinho not in visitados:
                visitados.add(vizinho)
                fila.append((vizinho, [*caminho, vizinho]))
    return None


def _apurar_lastro_e_reparo(
    lastros: Sequence[Mapping[str, Any]],
    evidencias: Sequence[Mapping[str, Any]],
    obras_por_id: Mapping[str, Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    orfaos: list[dict[str, Any]] = []
    em_reparo: list[dict[str, Any]] = []

    for las in lastros:
        obra_id = str(las["obra"])
        obra = obras_por_id.get(obra_id)
        if obra is None:
            orfaos.append({"fonte": "lastro", "conceito": las["conceito"], "obra": obra_id, "tipo": las["tipo"]})
        elif obra.get("reparo_ate") is not None:
            em_reparo.append(
                {
                    "fonte": "lastro",
                    "conceito": las["conceito"],
                    "obra": obra_id,
                    "titulo": obra.get("titulo"),
                    "tipo": las["tipo"],
                    "reparo_ate": obra.get("reparo_ate"),
                }
            )

    for ev in evidencias:
        obra_id = ev.get("obra")
        if not obra_id:
            continue
        obra = obras_por_id.get(str(obra_id))
        if obra is None:
            orfaos.append(
                {"fonte": "evidencia", "conceito": ev["conceito"], "obra": str(obra_id), "garantia": ev["garantia"]}
            )
        elif obra.get("reparo_ate") is not None:
            em_reparo.append(
                {
                    "fonte": "evidencia",
                    "conceito": ev["conceito"],
                    "obra": str(obra_id),
                    "titulo": obra.get("titulo"),
                    "garantia": ev["garantia"],
                    "reparo_ate": obra.get("reparo_ate"),
                }
            )

    return orfaos, em_reparo


def _apurar_garantia_dependente(
    lastros: Sequence[Mapping[str, Any]],
    evidencias: Sequence[Mapping[str, Any]],
    derivacoes: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    origem_por_conceito = {str(l["conceito"]): str(l["obra"]) for l in lastros if l.get("eh_origem")}
    if not origem_por_conceito:
        return []

    grafo: dict[str, set[str]] = defaultdict(set)
    for der in derivacoes:
        o_id = str(der.get("obra_id") or "")
        orig_id = str(der.get("origem_id") or "")
        if o_id and orig_id:
            grafo[o_id].add(orig_id)

    achados: list[dict[str, Any]] = []
    for ev in evidencias:
        if ev.get("garantia") != "literaria" or not ev.get("obra"):
            continue
        cod = str(ev["conceito"])
        obra_origem = origem_por_conceito.get(cod)
        if not obra_origem:
            continue
        obra_ev = str(ev["obra"])
        caminho = _encontrar_caminho_derivacao(grafo, obra_ev, obra_origem) or _encontrar_caminho_derivacao(
            grafo, obra_origem, obra_ev
        )
        if caminho is not None:
            motivo = "mesma_obra_de_origem" if obra_ev == obra_origem else "derivada_da_obra_de_origem"
            achados.append(
                {
                    "conceito": cod,
                    "evidencia_id": ev.get("id"),
                    "obra_evidencia": obra_ev,
                    "obra_origem": obra_origem,
                    "motivo": motivo,
                    "caminho": caminho,
                }
            )
    return achados


def _eh_especie_normativa(obra: Mapping[str, Any]) -> bool:
    fam = str(obra.get("familia_especie") or "")
    esp = str(obra.get("especie") or "")
    return fam in FAMILIAS_NORMATIVAS or esp in ESPECIES_NORMATIVAS


def _apurar_lastro_sem_norma(
    lastros: Sequence[Mapping[str, Any]],
    obras_por_id: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Aponta lastro que padroniza ou institui um conceito a partir de obra que não é norma nem ato."""
    achados: list[dict[str, Any]] = []
    for las in lastros:
        if las.get("tipo") not in TIPOS_LASTRO_NORMATIVOS:
            continue
        obra = obras_por_id.get(str(las["obra"]))
        if obra is not None and not _eh_especie_normativa(obra):
            achados.append(
                {
                    "conceito": str(las["conceito"]),
                    "obra": str(las["obra"]),
                    "tipo": las.get("tipo"),
                    "titulo": obra.get("titulo"),
                    "especie": obra.get("especie"),
                }
            )
    return achados


def _apurar_obra_sem_conceito(
    lastros: Sequence[Mapping[str, Any]],
    obras: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Aponta obra da coleção firma que não aparece no lastro de nenhum conceito."""
    com_conceito = {str(las["obra"]) for las in lastros}
    return [
        {
            "obra": str(obra["id"]),
            "titulo": obra.get("titulo"),
            "dominio": obra.get("dominio"),
            "especie": obra.get("especie"),
        }
        for obra in obras
        if obra.get("colecao") == COLECAO_CLASSIFICADA and str(obra["id"]) not in com_conceito
    ]


def _montar_conferencias(
    dados_acervo: Mapping[str, Any],
    dados_rag: Mapping[str, Any] | None,
    selecionadas: Sequence[str],
) -> dict[str, list[dict[str, Any]]]:
    vistas = dados_acervo.get("vistas") or {}
    resultados: dict[str, list[dict[str, Any]]] = {}
    for nome in VISTAS_INTERNAS:
        if nome in selecionadas:
            resultados[nome] = list(vistas.get(nome) or [])

    if "ponto_cego" in selecionadas:
        resultados["ponto_cego"] = list(dados_acervo.get("candidatos_ponto_cego") or [])

    if dados_rag is None:
        return resultados

    obras = list(dados_rag.get("obras") or [])
    obras_por_id = {str(o["id"]): o for o in obras}
    lastros = list(dados_acervo.get("lastros") or [])
    evidencias = list(dados_acervo.get("evidencias") or [])
    derivacoes = list(dados_rag.get("derivacoes") or [])

    orfaos, em_reparo = _apurar_lastro_e_reparo(lastros, evidencias, obras_por_id)
    if "conf_lastro_orfao" in selecionadas:
        resultados["conf_lastro_orfao"] = orfaos
    if "conf_lastro_em_reparo" in selecionadas:
        resultados["conf_lastro_em_reparo"] = em_reparo
    if "conf_garantia_dependente" in selecionadas:
        resultados["conf_garantia_dependente"] = _apurar_garantia_dependente(lastros, evidencias, derivacoes)
    if "conf_lastro_sem_norma" in selecionadas:
        resultados["conf_lastro_sem_norma"] = _apurar_lastro_sem_norma(lastros, obras_por_id)
    if "conf_obra_sem_conceito" in selecionadas:
        resultados["conf_obra_sem_conceito"] = _apurar_obra_sem_conceito(lastros, obras)
    return resultados


def executar_conferencia(
    args: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Executa as conferências internas e cruzadas do tesauro novo e devolve o relatório.

    A divergência vai no campo `conforme` do relatório, e não no código de saída: achar divergência é
    conferência cumprida (`ato:verificar`).
    """
    onde = "acervo verificar tesauro"
    fl = analisar_args(args, flags_bool=frozenset({"--json"}), onde=onde)

    apenas_raw = _parse_lista_csv(fl.valores.get("--apenas"))
    if apenas_raw:
        desconhecidas = [nome for nome in apenas_raw if nome not in TODAS_CONFERENCIAS]
        if desconhecidas:
            raise Recusa(
                saida=SAIDA_FORMA,
                codigo="forma-invalida",
                onde=onde,
                recebido=",".join(desconhecidas),
                regra=REGRA_TESAURO,
                cura=f"conferência desconhecida em --apenas: {', '.join(desconhecidas)}; válidas: {', '.join(sorted(TODAS_CONFERENCIAS))}",
                proximo=f"{onde} --help",
            )
        selecionadas = tuple(apenas_raw)
    else:
        selecionadas = (*VISTAS_INTERNAS, *CONFERENCIAS_CRUZADAS)

    dados_acervo = executar_json(
        "acervo",
        _SQL_DADOS_ACERVO,
        {},
        opcoes=OpcoesExecucao(escrita=False, onde=onde, recebido="banco:acervo"),
        env=env,
    )

    precisa_rag = any(
        nome in selecionadas
        for nome in (
            "conf_lastro_orfao",
            "conf_lastro_em_reparo",
            "conf_garantia_dependente",
            "conf_lastro_sem_norma",
            "conf_obra_sem_conceito",
        )
    )
    dados_rag = (
        executar_json(
            "rag",
            _SQL_DADOS_RAG,
            {},
            opcoes=OpcoesExecucao(escrita=False, onde=onde, recebido="banco:rag"),
            env=env,
        )
        if precisa_rag
        else None
    )

    resultados = _montar_conferencias(dados_acervo or {}, dados_rag, selecionadas)

    itens_relatorio: dict[str, dict[str, Any]] = {}
    total_bloqueantes = 0
    total_avisos = 0
    for nome in selecionadas:
        achados = resultados.get(nome, [])
        severidade = "aviso" if nome in CONFERENCIAS_AVISO else "bloqueante"
        if severidade == "bloqueante":
            total_bloqueantes += len(achados)
        else:
            total_avisos += len(achados)
        itens_relatorio[nome] = {
            "severidade": severidade,
            "total": len(achados),
            "achados": achados,
        }

    return {
        "conforme": total_bloqueantes == 0,
        "total_bloqueantes": total_bloqueantes,
        "total_avisos": total_avisos,
        "conferencias": itens_relatorio,
    }
