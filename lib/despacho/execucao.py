"""execucao — leitura de `<verbo> ler execucao <chave>` pelo evento `execucao` (card #4455, t6).

Lê o bruto exclusivamente por `oplog` (`dias_no_disco` e `ler`), devolve o estado mais recente
da execução com cada fase, o código de saída e a primeira linha do retorno, carrega o corpo
completo quando há log publicado em `log:porta/<arquivo>.json` e recusa chave inexistente com
saída `1`.
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import oplog
from cliente_io.recusa import Recusa

SAIDA_INEXISTENTE = 1

SAIDA_NEGADA = 4
REGRA_LEITURA_EXECUCAO = "ato:despachar §Acompanhamento assíncrono por ler execucao"
_RE_LOG_PORTA = re.compile(r"^log:porta/([A-Za-z0-9][A-Za-z0-9._@-]*\.json)$")
ESTADO_EM_ANDAMENTO = "em_andamento"
# O que a execução delegada guarda além do comum; evento antigo não traz e a leitura omite.
CAMPOS_DELEGACAO = (
    "encargo",
    "papel",
    "senioridade",
    "modelo",
    "conta_pagadora",
    "em_nome_de",
    "gasto",
    "parada",
    "feita_na_hora",
    "instrucao_dita",
    "instrucao_digest",
    "limites",
)
# O laudo comum da casa, que o motor de delegação põe no topo do resultado guardado.
CAMPOS_DO_LAUDO = (
    "versao_contrato",
    "laudo",
    "vereditos",
    "nao_julgados",
    "material",
    "ajustes",
    "execucao",
)
PAPEIS = ("ler", "escrever", "julgar")
SENIORIDADE_SENIOR = "senior"
SENIORIDADES = ("junior", "pleno", SENIORIDADE_SENIOR)
# O registro guardado antes de a sênior entrar na escala a diz só pela forma.
FORMA_ANTIGA_DA_SENIOR = "cadeira"
VEZES_PARA_CANDIDATA = 2
DESFECHO_AUSENTE = "sem-desfecho-declarado"
_CONTAGEM_POR_DESFECHO = {
    "faltou-informacao": "faltou_informacao",
    DESFECHO_AUSENTE: "sem_desfecho_declarado",
    "concluiu": "concluiu",
    "parou-no-teto": "parou_no_teto",
}


def _normalizar_fase(bruta: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(bruta.get("id") or ""),
        "indice": int(bruta.get("indice") or 0),
        "verbo": str(bruta.get("verbo") or ""),
        "ato": str(bruta.get("ato") or ""),
        "estado": str(bruta.get("estado") or ""),
        "exit_code": bruta.get("exit_code"),
        "linha": str(bruta.get("linha") or ""),
        "harness_sha": str(bruta.get("harness_sha") or ""),
        "dur_ms": int(bruta.get("dur_ms") or 0),
    }


def _resolver_diretorio_resultados_porta(
    instancia_raiz: Path | None = None,
    resultado_dir: Path | None = None,
) -> Path:
    if resultado_dir is not None:
        return Path(resultado_dir)
    env_res = (os.environ.get("PF_PORTA_RESULTADOS_DIR") or "").strip()
    if env_res:
        return Path(env_res)
    if instancia_raiz is not None:
        base = Path(instancia_raiz)
    else:
        env_i = (os.environ.get("PLATAFIRMA_INSTANCIA") or "").strip()
        base = Path(env_i) if env_i else Path("/srv/platafirma/casa")
    return base / "var" / "log" / "porta"


def _carregar_resultado_publicado(
    log_resultado: str,
    *,
    instancia_raiz: Path | None = None,
    resultado_dir: Path | None = None,
) -> dict[str, Any] | None:
    m = _RE_LOG_PORTA.fullmatch(log_resultado.strip())
    if not m:
        return None
    try:
        base = _resolver_diretorio_resultados_porta(instancia_raiz, resultado_dir).resolve()
        alvo = (base / m.group(1)).resolve()
        if not alvo.is_relative_to(base) or not alvo.is_file():
            return None
        dados = json.loads(alvo.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None
    return dados if isinstance(dados, dict) else None


def _buscar_ultimo_evento_execucao(
    chave_execucao: str,
    diretorio_oplog: Path | None,
) -> dict[str, Any] | None:
    """Último evento que encerra a execução; sem ele, o último «em andamento».

    O aviso de andamento pode ser gravado depois do evento final, até no dia seguinte: achado só o
    aviso, a procura confere mais um dia para trás.
    """
    dias = list(oplog.dias_no_disco(diretorio_oplog))
    andamento: dict[str, Any] | None = None
    for dia in reversed(dias):
        final: dict[str, Any] | None = None
        conferindo_vespera = andamento is not None
        for reg in oplog.ler(dia, diretorio_=diretorio_oplog):
            if reg.get("evento") == "execucao" and reg.get("execucao_id") == chave_execucao:
                if reg.get("estado") != ESTADO_EM_ANDAMENTO:
                    final = reg
                elif not conferindo_vespera:
                    andamento = reg
        if final is not None:
            return final
        if conferindo_vespera:
            break
    return andamento


def ler_execucao(
    verbo_entrada: str,
    chave_execucao: str,
    *,
    sujeito: str,
    diretorio_oplog: Path | None = None,
    instancia_raiz: Path | None = None,
    resultado_dir: Path | None = None,
) -> dict[str, Any]:
    """Lê o estado consolidado de `chave_execucao` para `verbo_entrada` e valida `sujeito`."""
    chave = chave_execucao.strip()
    verbo = verbo_entrada.strip()
    onde = f"{verbo} ler execucao" if verbo else "ler execucao"

    proximo_ajuda = f"{verbo} ler --help" if verbo else "ops ler --help"
    if not chave:
        raise Recusa(
            2,
            "argumento-ausente",
            onde=onde,
            recebido=chave_execucao,
            regra=REGRA_LEITURA_EXECUCAO,
            cura="informe a chave da execução devolvida pelo ato despachar",
            proximo=proximo_ajuda,
            fatos={"argumento": "<chave>"},
        )

    reg = _buscar_ultimo_evento_execucao(chave, diretorio_oplog)
    verbo_evento = str(reg.get("verbo_entrada") or "") if reg is not None else ""
    if reg is None or (verbo and verbo_evento and verbo_evento != verbo):
        raise Recusa(
            SAIDA_INEXISTENTE,
            "execucao-inexistente",
            onde=onde,
            recebido=chave,
            regra=REGRA_LEITURA_EXECUCAO,
            cura="Confira a chave da execução devolvida no despacho.",
            proximo=proximo_ajuda,
            fatos={"execucao": chave},
        )

    del sujeito

    fases_brutas = reg.get("fases")
    fases = (
        [_normalizar_fase(f) for f in fases_brutas if isinstance(f, Mapping)]
        if isinstance(fases_brutas, list)
        else []
    )
    resultado: dict[str, Any] = {
        "execucao_id": chave,
        "alvo_classe": str(reg.get("alvo_classe") or ""),
        "alvo_chave": str(reg.get("alvo_chave") or ""),
        "verbo_entrada": verbo_evento,
        "estado": str(reg.get("estado") or ""),
        "exit_code": reg.get("exit_code"),
        "artefato_digest": reg.get("artefato_digest"),
        "dur_ms": reg.get("dur_ms"),
        "ts": str(reg.get("ts") or ""),
        "fases": fases,
    }
    if reg.get("release"):
        resultado["release"] = str(reg["release"])
    if reg.get("desfecho"):
        resultado["desfecho"] = str(reg["desfecho"])
    if resultado["alvo_classe"] == "delegacao":
        resultado.update({campo: reg[campo] for campo in CAMPOS_DELEGACAO if reg.get(campo)})
    elif isinstance(reg.get("parada"), Mapping):
        # Pipeline parado: código, regra, cura, passo, guarda e apontamentos, como a porta gravou.
        resultado["parada"] = dict(reg["parada"])
    _anexar_conteudo_publicado(
        resultado,
        reg,
        instancia_raiz=instancia_raiz,
        resultado_dir=resultado_dir,
    )
    return resultado


def ler_feitas_na_hora(
    verbo_entrada: str,
    *,
    papel: str = "",
    senioridade: str = "",
    diretorio_oplog: Path | None = None,
) -> list[dict[str, Any]]:
    """Cadeirinhas feitas na hora que o registro ainda guarda, juntas pela instrução.

    O andamento e o final da mesma execução contam uma vez só. A instrução repetida no mesmo papel
    e senioridade é candidata a cadeirinha pronta.
    """
    grupos: dict[tuple[str, str, str], dict[str, Any]] = {}
    vistas: set[str] = set()
    for dia in reversed(list(oplog.dias_no_disco(diretorio_oplog))):
        for reg in reversed(list(oplog.ler(dia, diretorio_=diretorio_oplog))):
            chave = str(reg.get("execucao_id") or "")
            if reg.get("evento") != "execucao" or not reg.get("feita_na_hora") or chave in vistas:
                continue
            if verbo_entrada and reg.get("verbo_entrada") not in (None, "", verbo_entrada):
                continue
            par = (str(reg.get("papel") or ""), str(reg.get("senioridade") or ""))
            if (papel and par[0] != papel) or (senioridade and par[1] != senioridade):
                continue
            vistas.add(chave)
            # Do mais novo ao mais velho: o primeiro do grupo é a última execução.
            grupo = grupos.setdefault(
                (*par, str(reg.get("instrucao_digest") or chave)),
                {
                    "papel": par[0],
                    "senioridade": par[1],
                    "vezes": 0,
                    "ultima_execucao": chave,
                    "ultima_em": str(reg.get("ts") or ""),
                    "instrucao": str(reg.get("instrucao_dita") or ""),
                },
            )
            grupo["vezes"] += 1
    for grupo in grupos.values():
        grupo["candidata_a_pronta"] = grupo["vezes"] >= VEZES_PARA_CANDIDATA
    return sorted(grupos.values(), key=lambda g: -g["vezes"])


def _delegacoes_encerradas(
    dias: Sequence[str],
    verbo_entrada: str,
    diretorio_oplog: Path | None,
) -> Iterator[dict[str, Any]]:
    """O último evento de cada delegação encerrada nos dias dados, da mais nova à mais velha.

    O aviso de andamento pode ser gravado depois do evento final, e por isso não conta.
    """
    vistas: set[str] = set()
    for dia in reversed(dias):
        for reg in reversed(list(oplog.ler(dia, diretorio_=diretorio_oplog))):
            if reg.get("evento") != "execucao" or reg.get("alvo_classe") != "delegacao":
                continue
            if verbo_entrada and reg.get("verbo_entrada") not in (None, "", verbo_entrada):
                continue
            chave = str(reg.get("execucao_id") or "")
            if not chave or chave in vistas or reg.get("estado") == ESTADO_EM_ANDAMENTO:
                continue
            vistas.add(chave)
            yield reg


def _somar_desfechos(desfechos: Sequence[str]) -> dict[str, Any]:
    contagem = Counter(_CONTAGEM_POR_DESFECHO.get(d, "outros") for d in desfechos)
    total = len(desfechos)
    faltou, ausente = contagem["faltou_informacao"], contagem["sem_desfecho_declarado"]
    return {
        "total": total,
        "faltou_informacao": faltou,
        "parcela_faltou_informacao": round(faltou / total, 4) if total else 0.0,
        "sem_desfecho_declarado": ausente,
        "parcela_sem_desfecho_declarado": round(ausente / total, 4) if total else 0.0,
        "concluiu": contagem["concluiu"],
        "parou_no_teto": contagem["parou_no_teto"],
        "outros": contagem["outros"],
    }


def _ordem_do_par(par: tuple[str, str]) -> tuple[int, int, str, str]:
    papel, senioridade = par
    return (
        PAPEIS.index(papel) if papel in PAPEIS else len(PAPEIS),
        SENIORIDADES.index(senioridade) if senioridade in SENIORIDADES else len(SENIORIDADES),
        papel,
        senioridade,
    )


def _par_da_execucao(reg: Mapping[str, Any]) -> tuple[str, str]:
    """Papel e senioridade de quem rodou; a sênior não veste papel, e o dela sai vazio."""
    senioridade = str(reg.get("senioridade") or "")
    if not senioridade and reg.get("forma") == FORMA_ANTIGA_DA_SENIOR:
        senioridade = SENIORIDADE_SENIOR
    return str(reg.get("papel") or ""), senioridade


def ler_desfechos_delegacao(
    verbo_entrada: str,
    *,
    papel: str = "",
    senioridade: str = "",
    desde: str = "",
    ate: str = "",
    diretorio_oplog: Path | None = None,
) -> dict[str, Any]:
    """Parcelas de cada desfecho das cadeirinhas encerradas na janela, por papel e senioridade.

    A júnior ou a pleno sem papel e o registro antigo sem senioridade ficam fora da conta e aparecem
    à parte, para não distorcer a comparação entre os degraus.
    """
    dias = [
        dia
        for dia in oplog.dias_no_disco(diretorio_oplog)
        if (not desde or dia >= desde) and (not ate or dia <= ate)
    ]
    por_par: dict[tuple[str, str], list[str]] = {}
    ignoradas = 0
    for reg in _delegacoes_encerradas(dias, verbo_entrada, diretorio_oplog):
        par = _par_da_execucao(reg)
        if not all(par) and par[1] != SENIORIDADE_SENIOR:
            ignoradas += 1
        elif (not papel or par[0] == papel) and (not senioridade or par[1] == senioridade):
            por_par.setdefault(par, []).append(str(reg.get("desfecho") or DESFECHO_AUSENTE))
    return {
        "janela": {
            "dias_lidos": len(dias),
            "primeiro_dia": dias[0] if dias else "",
            "ultimo_dia": dias[-1] if dias else "",
            "ignoradas_sem_papel_senioridade": ignoradas,
        },
        "grupos": [
            {"papel": par[0], "senioridade": par[1], **_somar_desfechos(por_par[par])}
            for par in sorted(por_par, key=_ordem_do_par)
        ],
        "totais": _somar_desfechos([d for desfechos in por_par.values() for d in desfechos]),
    }


def _laudo_publicado(publicado: Mapping[str, Any]) -> dict[str, Any]:
    """O laudo comum que a delegação guardou, ou só o material da execução anterior a ele.

    A execução antiga não tem vereditos, e a leitura não os inventa. Erro e execução interrompida
    não têm laudo nem material.
    """
    if isinstance(publicado.get("laudo"), Mapping):
        return {campo: publicado[campo] for campo in CAMPOS_DO_LAUDO if campo in publicado}
    if publicado.get("exit_code") == 0 and publicado.get("desfecho"):
        return {
            "material": {
                "desfecho": str(publicado["desfecho"]),
                "entrega": str(publicado.get("conteudo") or ""),
            }
        }
    return {}


def _anexar_conteudo_publicado(
    resultado: dict[str, Any],
    reg: Mapping[str, Any],
    *,
    instancia_raiz: Path | None = None,
    resultado_dir: Path | None = None,
) -> None:
    log_resultado = str(reg.get("log_resultado") or "").strip()
    if log_resultado:
        resultado["log_resultado"] = log_resultado
        publicado = _carregar_resultado_publicado(
            log_resultado,
            instancia_raiz=instancia_raiz,
            resultado_dir=resultado_dir,
        )
        if isinstance(publicado, Mapping):
            if resultado["alvo_classe"] == "delegacao":
                resultado.update(_laudo_publicado(publicado))
            for campo in ("conteudo", "erro"):
                if publicado.get(campo):
                    resultado[campo] = str(publicado[campo])
    for campo in ("conteudo", "erro"):
        if campo not in resultado and reg.get(campo):
            resultado[campo] = str(reg[campo])
    if "material" in resultado:
        # A entrega já está no material: repetida, quem lê num modelo paga por ela duas vezes.
        resultado.pop("conteudo", None)
