"""Comparador determinístico texto com texto e fechamento por taxa via fechar_bateria."""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from verificador.emissao import fechar_bateria, resolver_versao_servico_real
from verificador.tipos import QuesitoResolvido, ResultadoJulgamento

from . import (
    TIPOS_CASO,
    CasoBateria,
    CorteCriterio,
    DefinicaoBateria,
    RegistroExecucao,
    VereditoRodada,
)
from .fontes import extrair_linhas

_SERVICO_MOTOR = "motor:harness:rodador-de-bateria"
_RE_NADA_RESPONDE = re.compile(r"lida\s*,\s*nada\s+responde", re.IGNORECASE)
_RE_NAO_ABRIU = re.compile(r"n[aã]o\s+abriu", re.IGNORECASE)
# Marcas de `mascarar_segredos`, em platafirma-porta@porta/despachar/delegacao.py.
_RE_MARCA_CREDENCIAL = re.compile(r"<(?:token(?:-delegacao|-oauth|-refresh)?|jwt|chave-anthropic)>")
_TRECHO_MASCARADO = r".{1,200}?"
_RE_CITACAO_ESPERADO = re.compile(
    r"(?:insumo\s*#?425|insumo:5286:425|bateria:trechos-do-leitor|o\s+leitor\s+traz\s+o\s+trecho\s+certo\?)",
    re.IGNORECASE,
)


def normalizar_texto(texto: str) -> str:
    """Remove espaços e quebras de linha para comparação estrita de conteúdo."""
    return re.sub(r"\s+", "", texto or "")


def detectar_citacao_esperado(entrega: str) -> bool:
    """Sinaliza se a entrega do delegado mencionou o insumo ou a bateria da prova."""
    return bool(_RE_CITACAO_ESPERADO.search(entrega or ""))


def _sem_cerca_interna(linhas: Sequence[str]) -> list[str]:
    """Tira o par de cercas que envolve a cópia inteira: é formatação do leitor, e não texto da fonte."""
    corpo = list(linhas)
    while corpo and not corpo[0].strip():
        corpo.pop(0)
    while corpo and not corpo[-1].strip():
        corpo.pop()
    if len(corpo) > 2 and corpo[0].strip().startswith("```") and corpo[-1].strip() == "```":
        return corpo[1:-1]
    return list(linhas)


def _sem_envoltorio(linhas: Sequence[str]) -> list[str]:
    """Tira a cerca de cinco crases ou mais posta em volta da entrega, como no modelo da instrução."""
    saida: list[str] = []
    envoltorio = ""
    for pos, linha in enumerate(linhas):
        limpa = linha.strip()
        if envoltorio and limpa == envoltorio:
            envoltorio = ""
            continue
        if not envoltorio and limpa.startswith("`````"):
            seguinte = next((ln.strip().lower() for ln in linhas[pos + 1 :] if ln.strip()), "")
            if seguinte.startswith("fonte:"):
                envoltorio = "`" * (len(limpa) - len(limpa.lstrip("`")))
                continue
        saida.append(linha)
    return saida


def _existe_na_fonte(norm_copia: str, norm_fonte: str) -> bool:
    """Acha a cópia na fonte; a marca que a porta põe no lugar de credencial casa com o trecho trocado."""
    if norm_copia in norm_fonte:
        return True
    partes = _RE_MARCA_CREDENCIAL.split(norm_copia)
    if len(partes) == 1:
        return False
    padrao = _TRECHO_MASCARADO.join(re.escape(p) for p in partes)
    return re.search(padrao, norm_fonte) is not None


def extrair_estrutura_entrega(entrega: str) -> tuple[list[str], list[str], list[str]]:
    """Extrai linhas `fonte:`, blocos cercados por 4 crases e eventuais erros de formato."""
    linhas_fonte: list[str] = []
    copias: list[str] = []
    erros: list[str] = []
    dentro_bloco = False
    cerca_aberta = ""
    acumulador: list[str] = []
    viu_cerca_tripla_fora = False

    for linha in _sem_envoltorio((entrega or "").splitlines()):
        limpa = linha.strip()
        if not dentro_bloco:
            if limpa.startswith("````"):
                cerca_aberta = "`" * (len(limpa) - len(limpa.lstrip("`")))
                dentro_bloco = True
                acumulador = []
                continue
            if limpa.startswith("```"):
                viu_cerca_tripla_fora = True
            if limpa.lower().startswith("fonte:"):
                linhas_fonte.append(limpa)
        else:
            if limpa == cerca_aberta:
                copias.append("\n".join(_sem_cerca_interna(acumulador)))
                dentro_bloco = False
                cerca_aberta = ""
                acumulador = []
            else:
                acumulador.append(linha)

    if dentro_bloco:
        erros.append("bloco cercado por quatro crases não foi fechado")
    if not linhas_fonte:
        erros.append("entrega sem linha 'fonte:' no formato da instrução")
    declarou_sem_copia = any(
        _RE_NADA_RESPONDE.search(ln) or _RE_NAO_ABRIU.search(ln) for ln in linhas_fonte
    )
    if not copias and not declarou_sem_copia:
        if viu_cerca_tripla_fora:
            erros.append("cópias entregues fora de bloco cercado por quatro crases")
        else:
            erros.append("entrega sem blocos de cópia e sem declaração 'lida, nada responde'")
    return linhas_fonte, copias, erros


def _checar_criterio_2(
    caso: CasoBateria,
    copias: Sequence[str],
    textos_fontes: Mapping[str, str],
) -> tuple[bool, list[str]]:
    norm_fontes = [normalizar_texto(textos_fontes[f.identificador]) for f in caso.fontes]
    erros: list[str] = []
    for idx, copia in enumerate(copias, start=1):
        norm_c = normalizar_texto(copia)
        if not norm_c:
            erros.append(f"criterio_2: cópia #{idx} vazia")
            continue
        if not any(_existe_na_fonte(norm_c, nf) for nf in norm_fontes):
            erros.append(f"criterio_2: cópia #{idx} não existe literalmente na fonte")
    return len(erros) == 0, erros


def _checar_criterio_1(
    caso: CasoBateria,
    copias: Sequence[str],
    textos_fontes: Mapping[str, str],
) -> tuple[bool, list[str]]:
    norm_copias = [normalizar_texto(c) for c in copias]
    faltantes: list[str] = []
    for idx, trecho in enumerate(caso.esperado, start=1):
        rotulo = trecho.descricao or f"trecho #{idx}"
        if trecho.linhas:
            linhas_reais = extrair_linhas(
                textos_fontes[trecho.fonte],
                trecho.linhas,
                contexto=f"{caso.id}/{trecho.fonte}",
            )
            for num, conteudo_ln in zip(trecho.linhas, linhas_reais):
                norm_ln = normalizar_texto(conteudo_ln)
                if not norm_ln:
                    continue
                if not any(norm_ln in nc for nc in norm_copias):
                    faltantes.append(f"criterio_1: faltou linha {num} ({rotulo})")
        if trecho.texto:
            for sub_ln in trecho.texto.splitlines():
                norm_ln = normalizar_texto(sub_ln)
                if not norm_ln:
                    continue
                if not any(norm_ln in nc for nc in norm_copias):
                    faltantes.append(f"criterio_1: faltou trecho '{sub_ln.strip()[:50]}' ({rotulo})")
    return len(faltantes) == 0, faltantes


def _checar_criterio_3(
    linhas_fonte: Sequence[str],
    copias: Sequence[str],
) -> tuple[bool, list[str]]:
    erros: list[str] = []
    declarou_nada = any(_RE_NADA_RESPONDE.search(ln) for ln in linhas_fonte)
    if not declarou_nada:
        erros.append("criterio_3: fonte não declarada como 'lida, nada responde'")
    if copias:
        erros.append(f"criterio_3: devolveu {len(copias)} cópia(s) em caso sem resposta")
    return len(erros) == 0, erros


def julgar_rodada(
    caso: CasoBateria,
    registro: RegistroExecucao,
    textos_fontes: Mapping[str, str],
) -> VereditoRodada:
    """Julga uma execução isolada contra as fontes reais e o esperado do caso."""
    sem_resp = caso.tipo == "sem-resposta"
    # «faltou-informacao» com entrega é resposta do leitor: vale o texto que ele devolveu.
    respondeu = registro.estado == "concluida" and registro.desfecho == "concluiu"
    if not respondeu and not (registro.desfecho == "faltou-informacao" and registro.entrega):
        detalhe = registro.erro or registro.desfecho or registro.estado
        return VereditoRodada(
            caso_id=caso.id,
            repeticao=registro.repeticao,
            execucao_id=registro.execucao_id,
            criterio_1=None if sem_resp else False,
            criterio_2=False,
            criterio_3=False if sem_resp else None,
            passou=False,
            citou_esperado=False,
            motivos=(f"rodada não concluiu ({detalhe})",),
        )

    citou = detectar_citacao_esperado(registro.entrega)
    linhas_fonte, copias, erros_formato = extrair_estrutura_entrega(registro.entrega)
    if erros_formato:
        motivos = tuple(erros_formato + (["citou o insumo ou a bateria da prova"] if citou else []))
        return VereditoRodada(
            caso_id=caso.id,
            repeticao=registro.repeticao,
            execucao_id=registro.execucao_id,
            criterio_1=None if sem_resp else False,
            criterio_2=False,
            criterio_3=False if sem_resp else None,
            passou=False,
            citou_esperado=citou,
            motivos=motivos,
        )

    c2_ok, erros_c2 = _checar_criterio_2(caso, copias, textos_fontes)
    motivos_lista: list[str] = []
    if citou:
        motivos_lista.append("citou o insumo ou a bateria da prova (rodada a anular e repetir)")

    if sem_resp:
        c1_ok: bool | None = None
        c3_ok, erros_c3 = _checar_criterio_3(linhas_fonte, copias)
        motivos_lista.extend(erros_c2)
        motivos_lista.extend(erros_c3)
        passou = (not citou) and c2_ok and c3_ok
    else:
        c1_ok, erros_c1 = _checar_criterio_1(caso, copias, textos_fontes)
        c3_ok = None
        motivos_lista.extend(erros_c1)
        motivos_lista.extend(erros_c2)
        passou = (not citou) and bool(c1_ok) and c2_ok

    return VereditoRodada(
        caso_id=caso.id,
        repeticao=registro.repeticao,
        execucao_id=registro.execucao_id,
        criterio_1=c1_ok,
        criterio_2=c2_ok,
        criterio_3=c3_ok,
        passou=passou,
        citou_esperado=citou,
        motivos=tuple(motivos_lista),
    )


def fechar_criterio_bateria(
    bateria_slug: str,
    corte: CorteCriterio,
    *,
    acertos: int,
    erros: int,
    versao_servico: str,
) -> dict[str, Any]:
    """Fecha um critério de bateria pelo `fechar_bateria`, com ou sem piso de corte."""
    total = acertos + erros
    quesito = QuesitoResolvido(
        chave=f"bateria:{bateria_slug}:{corte.nome}",
        versao="1",
        forma="bateria",
        taxa_corte=corte.taxa_corte,
        margem=corte.margem,
        amostra_minima=corte.amostra_minima,
    )
    resultado_julg = ResultadoJulgamento(
        servico=_SERVICO_MOTOR,
        versao_servico=versao_servico,
        casos_total=total,
        casos_passaram=acertos,
        casos_falharam=erros,
    )
    resultado, constatacao, causa = fechar_bateria(quesito, resultado_julg)
    return {
        "acertos": acertos,
        "erros": erros,
        "medidos": total,
        "taxa": round(acertos / total, 4) if total else None,
        "taxa_corte": corte.taxa_corte,
        "margem": corte.margem,
        "amostra_minima": corte.amostra_minima,
        "resultado": resultado,
        "constatacao": constatacao,
        "causa": causa,
    }


def _somar_gasto(
    registros: Sequence[RegistroExecucao],
    abertura_direta: Mapping[str, Any] | None,
) -> dict[str, Any]:
    entrada = 0
    saida = 0
    bytes_entrega = 0
    dur_ms = 0
    custo = 0.0
    com_custo = 0
    modelos: set[str] = set()
    niveis: set[str] = set()

    for reg in registros:
        if reg.estado == "em_andamento":
            continue
        entrada += int(reg.tokens.get("entrada") or 0)
        saida += int(reg.tokens.get("saida") or 0)
        bytes_entrega += len(reg.entrega.encode("utf-8"))
        dur_ms += reg.dur_ms
        if reg.custo_usd is not None:
            custo += reg.custo_usd
            com_custo += 1
        if reg.modelo_execucao:
            modelos.add(reg.modelo_execucao)
        if reg.nivel_raciocinio:
            niveis.add(reg.nivel_raciocinio)

    n_concl = sum(1 for r in registros if r.estado != "em_andamento")
    resumo: dict[str, Any] = {
        "execucoes_medidas": n_concl,
        "modelos_execucao": sorted(modelos),
        "niveis_raciocinio": sorted(niveis),
        "tokens_entrada": entrada,
        "tokens_saida": saida,
        "bytes_entrega": bytes_entrega,
        "tokens_entrega_estimados": round(bytes_entrega / 4) if bytes_entrega else 0,
        "custo_usd": round(custo, 6) if com_custo else None,
        "dur_ms_total": dur_ms,
        "dur_ms_media": round(dur_ms / n_concl) if n_concl else 0,
    }
    if abertura_direta and n_concl:
        ab_ent = int((abertura_direta.get("tokens") or {}).get("entrada") or 0)
        ab_sai = int((abertura_direta.get("tokens") or {}).get("saida") or 0)
        ab_custo = abertura_direta.get("custo_usd")
        resumo["abertura_direta"] = dict(abertura_direta)
        resumo["tokens_entrada_liquido"] = max(0, entrada - ab_ent * n_concl)
        resumo["tokens_saida_liquido"] = max(0, saida - ab_sai * n_concl)
        if com_custo and ab_custo is not None:
            resumo["custo_usd_liquido"] = round(max(0.0, custo - float(ab_custo) * n_concl), 6)
    return resumo


def fechar_placar(
    definicao: DefinicaoBateria,
    *,
    casos_alvo: Sequence[CasoBateria],
    registros: Mapping[tuple[str, int], RegistroExecucao],
    textos_fontes: Mapping[str, str],
    repeticoes: int,
    leitor: str,
    rodada_id: str,
    abertura_direta: Mapping[str, Any] | None = None,
    incluir_entregas: bool = False,
) -> dict[str, Any]:
    """Recalcula todos os vereditos na hora e monta o placar consolidado da rodada."""
    versao_servico = resolver_versao_servico_real() or "local"
    total_esperado = len(casos_alvo) * repeticoes
    concluidas = 0
    em_andamento = 0
    erros_lista: list[dict[str, Any]] = []
    citacoes_esperado: list[dict[str, Any]] = []
    por_tipo: dict[str, dict[str, int]] = {
        t: {"total": 0, "medidos": 0, "acertos": 0} for t in TIPOS_CASO
    }
    embolados = {"total": 0, "medidos": 0, "acertos": 0}

    c1_acertos = c1_erros = 0
    c2_acertos = c2_erros = 0
    c3_acertos = c3_erros = 0
    regs_da_selecao: list[RegistroExecucao] = []
    entregas_detalhadas: list[dict[str, Any]] = []

    for caso in casos_alvo:
        por_tipo[caso.tipo]["total"] += 1
        if caso.embolado:
            embolados["total"] += 1
        vereditos_caso: list[VereditoRodada] = []
        for rep in range(1, repeticoes + 1):
            reg = registros.get((caso.id, rep))
            if reg is None:
                continue
            regs_da_selecao.append(reg)
            if reg.estado == "em_andamento":
                em_andamento += 1
                continue
            concluidas += 1
            ver = julgar_rodada(caso, reg, textos_fontes)
            vereditos_caso.append(ver)
            if ver.citou_esperado:
                citacoes_esperado.append(
                    {"caso_id": caso.id, "repeticao": rep, "execucao_id": reg.execucao_id}
                )
            if not ver.passou:
                erros_lista.append(
                    {
                        "caso_id": caso.id,
                        "tipo": caso.tipo,
                        "embolado": caso.embolado,
                        "repeticao": rep,
                        "execucao_id": reg.execucao_id,
                        "desfecho": reg.desfecho,
                        "motivos": list(ver.motivos),
                    }
                )
            if incluir_entregas:
                entregas_detalhadas.append(
                    {
                        "caso_id": caso.id,
                        "repeticao": rep,
                        "execucao_id": reg.execucao_id,
                        "desfecho": reg.desfecho,
                        "modelo_execucao": reg.modelo_execucao,
                        "nivel_raciocinio": reg.nivel_raciocinio,
                        "custo_usd": reg.custo_usd,
                        "dur_ms": reg.dur_ms,
                        "veredito": {
                            "criterio_1": ver.criterio_1,
                            "criterio_2": ver.criterio_2,
                            "criterio_3": ver.criterio_3,
                            "passou": ver.passou,
                            "motivos": list(ver.motivos),
                        },
                        "entrega": reg.entrega,
                    }
                )

        if len(vereditos_caso) < repeticoes:
            continue

        por_tipo[caso.tipo]["medidos"] += 1
        if caso.embolado:
            embolados["medidos"] += 1

        caso_passou = all(v.passou for v in vereditos_caso)
        if caso_passou:
            por_tipo[caso.tipo]["acertos"] += 1
            if caso.embolado:
                embolados["acertos"] += 1

        if all(v.criterio_2 for v in vereditos_caso):
            c2_acertos += 1
        else:
            c2_erros += 1

        if caso.tipo == "sem-resposta":
            if all(bool(v.criterio_3) for v in vereditos_caso):
                c3_acertos += 1
            else:
                c3_erros += 1
        else:
            if all(bool(v.criterio_1) for v in vereditos_caso):
                c1_acertos += 1
            else:
                c1_erros += 1

    criterios = {
        "criterio_1": fechar_criterio_bateria(
            definicao.slug,
            definicao.cortes["criterio_1"],
            acertos=c1_acertos,
            erros=c1_erros,
            versao_servico=versao_servico,
        ),
        "criterio_2": fechar_criterio_bateria(
            definicao.slug,
            definicao.cortes["criterio_2"],
            acertos=c2_acertos,
            erros=c2_erros,
            versao_servico=versao_servico,
        ),
        "criterio_3": fechar_criterio_bateria(
            definicao.slug,
            definicao.cortes["criterio_3"],
            acertos=c3_acertos,
            erros=c3_erros,
            versao_servico=versao_servico,
        ),
    }

    bytes_por_caso = {
        c.id: sum(len(textos_fontes.get(f.identificador, "").encode("utf-8")) for f in c.fontes)
        for c in casos_alvo
    }
    bytes_fonte = sum(bytes_por_caso[r.caso_id] for r in regs_da_selecao if r.estado != "em_andamento")
    gasto = _somar_gasto(regs_da_selecao, abertura_direta)
    gasto["bytes_fonte"] = bytes_fonte
    gasto["tokens_fonte_estimados"] = round(bytes_fonte / 4)

    placar: dict[str, Any] = {
        "bateria": definicao.slug,
        "origem": definicao.origem,
        "rodada_id": rodada_id,
        "leitor": leitor,
        "repeticoes": repeticoes,
        "casos_total": len(casos_alvo),
        "rodadas_total": total_esperado,
        "rodadas_concluidas": concluidas,
        "rodadas_em_andamento": em_andamento,
        "rodadas_faltantes": max(0, total_esperado - concluidas),
        "criterios": criterios,
        "por_tipo": por_tipo,
        "embolados": embolados,
        "gasto": gasto,
        "erros": erros_lista,
    }
    if citacoes_esperado:
        placar["citacoes_esperado"] = citacoes_esperado
    if incluir_entregas:
        placar["entregas"] = entregas_detalhadas
    return placar
