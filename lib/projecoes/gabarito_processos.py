"""Gabarito determinístico de catorze casos para validação estrita de `processos.json`.

Executa a eleição em duas fases sobre o retrato candidato de `processos.json` antes da
ativação de `current` quando a validação estrita está ativa.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

_ESTADOS_TAREFA_ABERTA = frozenset({"recortada", "refinada", "executando"})
_ESTADOS_TAREFA_FEITA = frozenset({"concluida", "entregue"})
_MINIMO_EMPATE = 2


def _estado_tarefas(tarefas: Sequence[Mapping[str, Any]]) -> tuple[str, dict[str, Any] | None]:
    if not tarefas:
        return "nenhuma", None
    abertas = [t for t in tarefas if str(t.get("estado") or "") in _ESTADOS_TAREFA_ABERTA]
    if abertas:
        em_exec = [t for t in abertas if str(t.get("estado") or "") == "executando"]
        escolhida = em_exec[0] if em_exec else min(abertas, key=lambda t: int(t.get("numero") or 0))
        return "aberta", dict(escolhida)
    if any(str(t.get("estado") or "") in _ESTADOS_TAREFA_FEITA for t in tarefas):
        return "todas-concluidas", None
    return "nenhuma", None


def _compasso_descobrir(fase: str, estado_t: str) -> tuple[str | None, bool, str | None]:
    if fase == "pedido":
        return ("tarefa" if estado_t == "aberta" else "turno"), False, None
    if fase == "prometido":
        if estado_t == "aberta":
            return "tarefa", False, None
        if estado_t == "todas-concluidas":
            return "turno", True, "aposta"
        return "turno", False, None
    if fase == "executando":
        return "tarefa", False, None
    if fase == "apresentado":
        return "turno", True, "homologacao"
    return None, False, None


def _derivar_compasso(
    tipo_trabalho: str | None,
    fase: str | None,
    selos: Sequence[str],
    tarefas: Sequence[Mapping[str, Any]],
) -> tuple[str | None, bool, str | None]:
    if not fase:
        return None, False, None
    estado_t, _ = _estado_tarefas(tarefas)
    if tipo_trabalho == "descobrir":
        return _compasso_descobrir(fase, estado_t)
    if tipo_trabalho == "entregar":
        if fase == "apresentado" and "incidente" not in selos:
            return "tarefa", True, "homologacao"
        return "tarefa", False, None
    if tipo_trabalho == "governar":
        return ("turno", True, "homologacao") if fase == "apresentado" else ("tarefa", False, None)
    return None, False, None


def _eleger_missao_porta_fala(
    missoes: Mapping[str, Mapping[str, Any]],
    fala: Mapping[str, Any],
) -> list[str]:
    ditas = [str(x).strip() for x in (fala.get("ditas") or ()) if str(x).strip()]
    if not ditas:
        return []
    achadas: list[str] = []
    for chave, m in missoes.items():
        pecas_m = set(m.get("pecas_das_manobras") or ())
        tipo_m = str(m.get("tipo_de_trabalho") or "")
        if any(d == chave or d == tipo_m or d in pecas_m for d in ditas):
            achadas.append(chave)
    return sorted(achadas)


def _eleger_missao_porta_selo(
    missoes: Mapping[str, Mapping[str, Any]],
    alvo: Mapping[str, Any],
) -> list[str]:
    selos = [str(s) for s in (alvo.get("selos") or ())]
    fluxo = str(alvo.get("fluxo") or "")
    if "incidente" in selos or fluxo == "fluxo-de-valor:restabelecer-producao":
        return sorted(
            k for k, m in missoes.items() if "incidente" in (m.get("entrada_missao", {}).get("selos") or ())
        )
    if "pequena-entrega" in selos:
        return sorted(
            k for k, m in missoes.items() if "pequena-entrega" in (m.get("entrada_missao", {}).get("selos") or ())
        )
    patrimonio = str(alvo.get("alvo_patrimonio") or "").strip()
    if patrimonio:
        achadas = sorted(
            k
            for k, m in missoes.items()
            if m.get("tipo_de_trabalho") == "governar"
            and patrimonio in (m.get("entrada_missao", {}).get("patrimonios") or ())
        )
        if achadas:
            return achadas
    caps = [str(c) for c in (alvo.get("capacidades") or ())]
    if (
        str(alvo.get("nivel") or "") == "story"
        and not selos
        and caps == ["capacidade:ontologia"]
        and "missao:curar-a-ontologia" in missoes
    ):
        return ["missao:curar-a-ontologia"]
    return []


def _eleger_missao_porta_nivel(
    missoes: Mapping[str, Mapping[str, Any]],
    alvo: Mapping[str, Any],
) -> list[str]:
    if not bool(alvo.get("aberto", True)):
        return []
    nivel = str(alvo.get("nivel") or "")
    if not nivel or nivel == "ideia":
        return []
    return sorted(k for k, m in missoes.items() if nivel in (m.get("entrada_missao", {}).get("niveis") or ()))


def _quando_casa(quando: Mapping[str, Any], alvo: Mapping[str, Any], estado_t: str) -> bool:
    selos = set(alvo.get("selos") or ())
    if quando.get("niveis") and str(alvo.get("nivel") or "") not in quando["niveis"]:
        return False
    if quando.get("estagios") and str(alvo.get("estado") or "") not in quando["estagios"]:
        return False
    if quando.get("fases") and str(alvo.get("fase") or "") not in quando["fases"]:
        return False
    if quando.get("selos") and not (selos & set(quando["selos"])):
        return False
    if quando.get("sem_selos") and (selos & set(quando["sem_selos"])):
        return False
    reqs_t = quando.get("tarefas") or []
    return not (reqs_t and "qualquer" not in reqs_t and estado_t not in reqs_t)


def _escolher_procedimento(
    missao: Mapping[str, Any],
    alvo: Mapping[str, Any],
    fala: Mapping[str, Any],
    estado_t: str,
) -> str | None:
    manobras = missao.get("manobras") or ()
    selos = set(alvo.get("selos") or ())
    ditas = {str(x).strip() for x in (fala.get("ditas") or ()) if str(x).strip()}
    for man in manobras:
        q = man.get("quando") or {}
        if selos and q.get("selos") and _quando_casa(q, alvo, estado_t):
            return man.get("engata_procedimento")
    for man in manobras:
        proc = man.get("engata_procedimento")
        if proc and proc in ditas:
            return proc
    for man in manobras:
        q = man.get("quando") or {}
        if any(q.values()) and _quando_casa(q, alvo, estado_t):
            return man.get("engata_procedimento")
    return None


def julgar_retrato_processos(retrato: Mapping[str, Any], entrada: Mapping[str, Any]) -> dict[str, Any]:
    """Avalia uma entrada determinística sobre o retrato candidato de `processos.json`."""
    fala = entrada.get("fala") if isinstance(entrada.get("fala"), Mapping) else {}
    if bool(fala.get("atendimento_direto")):
        return {"resultado": "nao", "fechou_por": "resolveu", "motivo_nao": "atender"}
    alvo = entrada.get("alvo") if isinstance(entrada.get("alvo"), Mapping) else {}
    missoes = retrato.get("missoes") if isinstance(retrato.get("missoes"), Mapping) else {}

    candidatas = _eleger_missao_porta_fala(missoes, fala)
    if not candidatas:
        candidatas = _eleger_missao_porta_selo(missoes, alvo)
    if not candidatas:
        candidatas = _eleger_missao_porta_nivel(missoes, alvo)
    if not candidatas:
        return {"resultado": "nao", "fechou_por": "resolveu", "motivo_nao": "estagio-sem-missao"}
    if len(candidatas) > 1:
        return {"resultado": "nao-sei", "fechou_por": "empatou", "candidatos": candidatas}

    chave_m = candidatas[0]
    missao = missoes[chave_m]
    tarefas = alvo.get("tarefas") or ()
    estado_t, prox = _estado_tarefas(tarefas)
    sub = _escolher_procedimento(missao, alvo, fala, estado_t)
    compasso, devolver, motivo_dev = _derivar_compasso(
        missao.get("tipo_de_trabalho"), alvo.get("fase"), alvo.get("selos") or (), tarefas
    )
    origem = "topo" if entrada.get("topo") == chave_m else "eleito"
    return {
        "resultado": "sim",
        "fechou_por": "resolveu",
        "processo_de_cima": chave_m,
        "origem": origem,
        "subprocesso": sub,
        "compasso": compasso,
        "devolver_ao_dono": devolver,
        "motivo_devolucao": motivo_dev,
        "proxima_tarefa": prox,
    }


def _casos_gabarito(retrato: Mapping[str, Any]) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    missoes_chaves = sorted((retrato.get("missoes") or {}).keys())
    duas_missoes = missoes_chaves[:_MINIMO_EMPATE] if len(missoes_chaves) >= _MINIMO_EMPATE else missoes_chaves
    return [
        (
            "caso-01-story-capturando",
            {"alvo": {"nivel": "story", "estado": "capturando", "fase": "executando", "aberto": True}},
            {
                "resultado": "sim",
                "processo_de_cima": "missao:construir-solucao",
                "subprocesso": "procedimento:construir-mudanca",
                "compasso": "tarefa",
                "devolver_ao_dono": False,
            },
        ),
        (
            "caso-02-story-proposto",
            {"alvo": {"nivel": "story", "estado": "proposto", "fase": "pedido", "aberto": True}},
            {
                "resultado": "sim",
                "processo_de_cima": "missao:construir-solucao",
                "subprocesso": None,
                "compasso": "tarefa",
                "devolver_ao_dono": False,
            },
        ),
        (
            "caso-03-story-lapidado",
            {"alvo": {"nivel": "story", "estado": "lapidado", "fase": "prometido", "aberto": True}},
            {
                "resultado": "sim",
                "processo_de_cima": "missao:construir-solucao",
                "subprocesso": "procedimento:refinar-mudanca",
                "compasso": "tarefa",
                "devolver_ao_dono": False,
            },
        ),
        (
            "caso-04-story-homologacao",
            {"alvo": {"nivel": "story", "estado": "em-homologacao", "fase": "apresentado", "aberto": True}},
            {
                "resultado": "sim",
                "processo_de_cima": "missao:construir-solucao",
                "subprocesso": "procedimento:revisar-mudanca",
                "compasso": "tarefa",
                "devolver_ao_dono": True,
                "motivo_devolucao": "homologacao",
            },
        ),
        (
            "caso-05-descoberta-sem-tarefa",
            {"alvo": {"nivel": "feature", "estado": "proposto", "fase": "pedido", "aberto": True, "tarefas": []}},
            {
                "resultado": "sim",
                "processo_de_cima": "missao:descobrir-solucao",
                "subprocesso": None,
                "compasso": "turno",
                "devolver_ao_dono": False,
            },
        ),
        (
            "caso-06-descoberta-com-tarefa",
            {
                "alvo": {
                    "nivel": "feature",
                    "estado": "proposto",
                    "fase": "pedido",
                    "aberto": True,
                    "tarefas": [{"chave": "2027.0001.t1", "numero": 1, "titulo": "T1", "estado": "refinada"}],
                }
            },
            {
                "resultado": "sim",
                "processo_de_cima": "missao:descobrir-solucao",
                "subprocesso": None,
                "compasso": "tarefa",
                "devolver_ao_dono": False,
            },
        ),
        (
            "caso-07-descoberta-virada-com-proxima",
            {
                "topo": "missao:descobrir-solucao",
                "alvo": {
                    "nivel": "feature",
                    "estado": "lapidado",
                    "fase": "prometido",
                    "aberto": True,
                    "tarefas": [
                        {"chave": "2027.0001.t1", "numero": 1, "titulo": "T1", "estado": "concluida"},
                        {"chave": "2027.0001.t2", "numero": 2, "titulo": "T2", "estado": "refinada"},
                    ],
                },
            },
            {
                "resultado": "sim",
                "processo_de_cima": "missao:descobrir-solucao",
                "origem": "topo",
                "subprocesso": None,
                "compasso": "tarefa",
                "devolver_ao_dono": False,
            },
        ),
        (
            "caso-08-descoberta-ultima-tarefa-aposta",
            {
                "alvo": {
                    "nivel": "feature",
                    "estado": "lapidado",
                    "fase": "prometido",
                    "aberto": True,
                    "tarefas": [{"chave": "2027.0001.t1", "numero": 1, "titulo": "T1", "estado": "concluida"}],
                }
            },
            {
                "resultado": "sim",
                "processo_de_cima": "missao:descobrir-solucao",
                "subprocesso": "procedimento:apostar-entrega",
                "compasso": "turno",
                "devolver_ao_dono": True,
                "motivo_devolucao": "aposta",
            },
        ),
        (
            "caso-09-descoberta-homologacao",
            {"alvo": {"nivel": "feature", "estado": "em-homologacao", "fase": "apresentado", "aberto": True}},
            {
                "resultado": "sim",
                "processo_de_cima": "missao:descobrir-solucao",
                "subprocesso": "procedimento:homologar-solucao",
                "compasso": "turno",
                "devolver_ao_dono": True,
                "motivo_devolucao": "homologacao",
            },
        ),
        (
            "caso-10-lote-pequena-entrega",
            {
                "alvo": {
                    "nivel": "story",
                    "estado": "capturando",
                    "fase": "executando",
                    "aberto": True,
                    "selos": ["pequena-entrega"],
                },
                "fala": {"ditas": ["procedimento:pagar-lote"]},
            },
            {
                "resultado": "sim",
                "processo_de_cima": "missao:curar-os-baldes",
                "subprocesso": "procedimento:pagar-lote",
                "compasso": "tarefa",
                "devolver_ao_dono": False,
            },
        ),
        (
            "caso-11-incidente-mitigado",
            {
                "alvo": {
                    "nivel": "story",
                    "estado": "mitigado",
                    "fase": "apresentado",
                    "aberto": True,
                    "selos": ["incidente"],
                }
            },
            {
                "resultado": "sim",
                "processo_de_cima": "missao:construir-solucao",
                "subprocesso": "procedimento:tratar-incidente",
                "compasso": "tarefa",
                "devolver_ao_dono": False,
            },
        ),
        (
            "caso-12-empate-duas-missoes",
            {
                "alvo": {"nivel": "story", "estado": "capturando", "fase": "executando", "aberto": True},
                "fala": {"ditas": list(duas_missoes)},
            },
            {"resultado": "nao-sei", "fechou_por": "empatou"},
        ),
        (
            "caso-13-atendimento-direto",
            {
                "alvo": {"nivel": "story", "estado": "capturando", "fase": "executando", "aberto": True},
                "fala": {"atendimento_direto": True},
            },
            {"resultado": "nao", "fechou_por": "resolveu", "motivo_nao": "atender"},
        ),
        (
            "caso-14-ideia-captada",
            {"alvo": {"nivel": "ideia", "estado": "captada", "fase": None, "aberto": True}},
            {"resultado": "nao", "fechou_por": "resolveu", "motivo_nao": "estagio-sem-missao"},
        ),
    ]


def validar_gabarito_catorze_casos(retrato: Mapping[str, Any]) -> list[str]:
    """Executa os catorze casos do gabarito sobre o retrato candidato e devolve desvios."""
    erros: list[str] = []
    for nome, entrada, esperado in _casos_gabarito(retrato):
        obtido = julgar_retrato_processos(retrato, entrada)
        for campo, val_esp in esperado.items():
            if obtido.get(campo) != val_esp:
                erros.append(f"gabarito[{nome}]: campo '{campo}' devolveu {obtido.get(campo)!r}, esperado {val_esp!r}")
    return erros
