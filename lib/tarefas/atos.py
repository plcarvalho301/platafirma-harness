"""Execução dos doze atos do verbo `tarefas` contra a API v2 (`api:rastreador-v2`)."""
from __future__ import annotations

import os
import shlex
import subprocess
import sys
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cliente_io.fatiar import ler_conteudo_verbo
from cliente_io.recusa import Recusa
from rastreador import ClienteRastreador, ErroAPI

from .documento import (
    analisar_destinos_integracao,
    analisar_documento_despriorizada,
    analisar_trecho_json,
    montar_payload_criar,
    montar_payload_trocar_card,
    montar_payload_trocar_insumo,
    montar_payload_trocar_tarefa,
    normalizar_num_tarefa,
    validar_sem_h2_fora_de_codigo,
)
from .enderecos import (
    Endereco,
    analisar_endereco,
    normalizar_chave_com_classe,
    validar_chave_inteira,
)
from .formatacao import (
    envelope_json_escrita,
    envelope_json_ler,
    envelope_json_listar,
    formatar_card_texto,
    formatar_comentario_texto,
    formatar_espera_dono_texto,
    formatar_fluxo_texto,
    formatar_insumo_texto,
    formatar_lista_cards_texto,
    formatar_lista_comentarios_texto,
    formatar_lista_fluxos_texto,
    formatar_lista_insumos_texto,
    formatar_lista_tarefas_texto,
    formatar_lista_transicoes_texto,
    formatar_quadro_texto,
    formatar_tarefa_texto,
)

TIPOS_CRIAR_CARD: frozenset[str] = frozenset(
    {"epico", "solucao", "feature", "story", "incidente", "ideia", "lote"}
)
TIPOS_CRIAR_CANONICOS: frozenset[str] = TIPOS_CRIAR_CARD | frozenset({"tarefa", "insumo"})
TIPOS_CRIAR_TODOS: frozenset[str] = TIPOS_CRIAR_CANONICOS | frozenset({"task"})
CLASSES_LISTAR_CANONICAS: frozenset[str] = frozenset(
    {"card", "tarefa", "insumo", "comentario", "transicao", "fluxo"}
)
CLASSES_LISTAR: frozenset[str] = CLASSES_LISTAR_CANONICAS | frozenset({"task"})
VISOES_LISTAR: frozenset[str] = frozenset({"quadro", "espera-dono"})
SELOS_VALIDOS: frozenset[str] = frozenset({"incidente", "pequena-entrega"})
NIVEIS_FILTRO: frozenset[str] = frozenset({"epico", "solucao", "feature", "story", "ideia"})
ESTADOS_TAREFA_CRIAR: frozenset[str] = frozenset(
    {"recortada", "refinada", "executando", "concluida", "priorizada", "em-execucao"}
)
ESTADOS_TAREFA_FILTRO: frozenset[str] = ESTADOS_TAREFA_CRIAR | frozenset({"entregue", "cancelada"})
ESTADOS_INSUMO_FILTRO: frozenset[str] = frozenset({"em-escrita", "integrado", "descartado"})
LIMITE_MIN = 1
LIMITE_MAX = 200
LIMITE_PADRAO = 50


@dataclass
class ResultadoAto:
    """Saída pronta de um ato bem-sucedido (saída 0)."""

    texto: str
    json_payload: dict[str, Any] | None = None
    avisos: list[str] = field(default_factory=list)
    exit_code: int = 0
    raw_passthrough: bool = False


def _analisar_opcoes(
    ato: str,
    args: Sequence[str],
    com_valor: frozenset[str],
    sem_valor: frozenset[str],
    *,
    repetiveis: frozenset[str] = frozenset(),
) -> tuple[list[str], dict[str, list[str]], set[str]]:
    """Parser rigoroso de opções antes da rede; recusa flag desconhecida ou sem valor em saída 2."""
    pos: list[str] = []
    vals: dict[str, list[str]] = {}
    bools: set[str] = set()
    i = 0
    parar_opcoes = False
    while i < len(args):
        tok = args[i]
        if not parar_opcoes and tok == "--":
            parar_opcoes = True
            i += 1
            continue
        if not parar_opcoes and tok.startswith("-"):
            chave, sep, val_inline = tok.partition("=")
            if chave in com_valor:
                if sep:
                    valor = val_inline
                    i += 1
                else:
                    if i + 1 >= len(args):
                        raise Recusa(
                            2,
                            "argumento-ausente",
                            onde=f"tarefas {ato}",
                            recebido=chave,
                            regra=f"verbo:tarefas#{ato}",
                            cura=f"A opção '{chave}' exige um valor logo após ela.",
                            proximo=f"tarefas {ato} --help",
                            fatos={"opcao": chave, "esperado": f"{chave} <valor>"},
                        )
                    valor = args[i + 1]
                    i += 2
                if not valor.strip():
                    raise Recusa(
                        2,
                        "argumento-ausente",
                        onde=f"tarefas {ato}",
                        recebido=chave,
                        regra=f"verbo:tarefas#{ato}",
                        cura=f"A opção '{chave}' não aceita valor vazio.",
                        proximo=f"tarefas {ato} --help",
                        fatos={"opcao": chave, "esperado": f"{chave} <valor>"},
                    )
                if chave not in repetiveis and chave in vals:
                    raise Recusa(
                        2,
                        "combinacao-invalida",
                        onde=f"tarefas {ato}",
                        recebido=chave,
                        regra=f"verbo:tarefas#{ato}",
                        cura=f"A opção '{chave}' só pode ser informada uma vez.",
                        proximo=f"tarefas {ato} --help",
                        fatos={"opcoes": [chave], "motivo_conflito": f"'{chave}' só pode ser informada uma vez"},
                    )
                vals.setdefault(chave, []).append(valor)
                continue
            if chave in sem_valor:
                if sep:
                    raise Recusa(
                        2,
                        "argumento-excedente",
                        onde=f"tarefas {ato}",
                        recebido=tok,
                        regra=f"verbo:tarefas#{ato}",
                        cura=f"A opção '{chave}' não recebe valor.",
                        proximo=f"tarefas {ato} --help",
                        fatos={"excedente": tok},
                    )
                bools.add(chave)
                i += 1
                continue
            raise Recusa(
                2,
                "flag-desconhecida",
                onde=f"tarefas {ato}",
                recebido=tok,
                regra=f"verbo:tarefas#{ato}",
                cura=f"Opção '{chave}' desconhecida para 'tarefas {ato}'. Consulte 'tarefas {ato} --help'.",
                proximo=f"tarefas {ato} --help",
                fatos={"flag": chave, "verbo": "tarefas", "ato": ato},
            )
        pos.append(tok)
        i += 1
    return pos, vals, bools


def _garantir_posicionais(
    ato: str, pos: Sequence[str], minimo: int, maximo: int, sinopse: str
) -> None:
    if len(pos) < minimo:
        raise Recusa(
            2,
            "argumento-ausente",
            onde=f"tarefas {ato}",
            recebido=" ".join(pos),
            regra=f"verbo:tarefas#{ato}",
            cura=f"Faltam argumentos obrigatórios. Uso: {sinopse}",
            proximo=f"tarefas {ato} --help",
            fatos={"esperado": sinopse},
        )
    if len(pos) > maximo:
        raise Recusa(
            2,
            "argumento-excedente",
            onde=f"tarefas {ato}",
            recebido=" ".join(pos[maximo:]),
            regra=f"verbo:tarefas#{ato}",
            cura=f"Argumentos excedentes: {' '.join(pos[maximo:])}. Uso: {sinopse}",
            proximo=f"tarefas {ato} --help",
            fatos={"excedente": " ".join(pos[maximo:]), "aceitos": sinopse},
        )


def _resolver_pedido(vals: Mapping[str, list[str]], ato: str) -> str:
    bruto = (vals.get("--pedido") or [None])[0]
    if bruto is None:
        return str(uuid.uuid4())
    try:
        return str(uuid.UUID(bruto.strip()))
    except ValueError as exc:
        raise Recusa(
            2,
            "valor-fora-da-lista",
            onde=f"tarefas {ato}",
            recebido=bruto,
            regra="verbo:tarefas#o-que-volta",
            cura="'--pedido' deve ser um UUID válido (ex.: 550e8400-e29b-41d4-a716-446655440000).",
            proximo=f"tarefas {ato} --help",
            fatos={"campo": "--pedido", "valor": bruto, "validos": "UUID v4"},
        ) from exc


def _resolver_caminho_insumo(cliente: ClienteRastreador, numero: str) -> tuple[str, str]:
    """Resolve `insumo:<n>` em `/api/chaves/insumo:<n>` e devolve `(caminho_api, card)`."""
    resp = cliente.resolver_chave(f"insumo:{numero}")
    dado = resp.dados if isinstance(resp.dados, Mapping) else {}
    caminho = str(dado.get("caminho") or "").strip()
    if not caminho:
        raise ErroAPI(
            saida=1,
            codigo="insumo-inexistente",
            status=404,
            detail=f"Rascunho insumo:{numero} não encontrado.",
            fatos={"insumo": f"insumo:{numero}"},
            passo=f"resolver insumo:{numero}",
        )
    # Tenta extrair a chave do card do caminho `/itens/<card>/insumos/<n>`
    partes = [p for p in caminho.strip("/").split("/") if p]
    if partes and partes[0] == "api":
        partes = partes[1:]
    card = partes[1] if len(partes) >= 4 and partes[0] == "itens" else ""
    return caminho, card


def _parse_int_opcao(
    ato: str, flag: str, valor: str, *, minimo: int | None = None, maximo: int | None = None
) -> int:
    try:
        num = int(valor.strip())
    except ValueError as exc:
        raise Recusa(
            2,
            "valor-fora-da-lista",
            onde=f"tarefas {ato}",
            recebido=valor,
            regra=f"verbo:tarefas#{ato}",
            cura=f"'{flag}' exige um número inteiro.",
            proximo=f"tarefas {ato} --help",
            fatos={"campo": flag, "valor": valor, "validos": "inteiro"},
        ) from exc
    if (minimo is not None and num < minimo) or (maximo is not None and num > maximo):
        faixa = f"{minimo}..{maximo}" if minimo is not None and maximo is not None else f">= {minimo}"
        raise Recusa(
            2,
            "valor-fora-da-lista",
            onde=f"tarefas {ato}",
            recebido=valor,
            regra=f"verbo:tarefas#{ato}",
            cura=f"'{flag}' deve ficar entre {faixa}.",
            proximo=f"tarefas {ato} --help",
            fatos={"campo": flag, "valor": valor, "validos": faixa},
        )
    return num


# --- 1. criar ---------------------------------------------------------------


def executar_criar(
    cliente: ClienteRastreador,
    args: Sequence[str],
    stdin_texto: str,
    avisos: Sequence[str] = (),
) -> ResultadoAto:
    pos, vals, bools = _analisar_opcoes(
        "criar",
        args,
        com_valor=frozenset({"--pedido", "--estado", "--com-quem-esta", "--tarefa"}),
        sem_valor=frozenset({"--json"}),
    )
    _garantir_posicionais(
        "criar",
        pos,
        1,
        2,
        "tarefas criar epico|solucao|feature|story|incidente|ideia|lote | tarefa <card> | insumo <card>",
    )
    tipo = pos[0].strip().lower()
    if tipo not in TIPOS_CRIAR_TODOS:
        raise Recusa(
            2,
            "valor-fora-da-lista",
            onde="tarefas criar",
            recebido=pos[0],
            regra="verbo:tarefas#criar",
            cura=f"Tipo '{pos[0]}' desconhecido. Aceitos: {', '.join(sorted(TIPOS_CRIAR_CANONICOS))}.",
            proximo="tarefas criar --help",
            fatos={"campo": "tipo", "valor": pos[0], "validos": ", ".join(sorted(TIPOS_CRIAR_CANONICOS))},
        )

    eh_tarefa = tipo in ("tarefa", "task")
    if ("--estado" in vals or "--com-quem-esta" in vals) and not eh_tarefa:
        usadas_t = [f for f in ("--estado", "--com-quem-esta") if f in vals]
        raise Recusa(
            2,
            "combinacao-invalida",
            onde="tarefas criar",
            recebido=" ".join(usadas_t),
            regra="verbo:tarefas#criar",
            cura=f"As opções {', '.join(usadas_t)} só se aplicam em 'tarefas criar tarefa <card>'.",
            proximo="tarefas criar --help",
            fatos={"opcoes": [*usadas_t, tipo], "motivo_conflito": "só se aplicam em 'tarefas criar tarefa'"},
        )
    if "--tarefa" in vals and tipo != "insumo":
        raise Recusa(
            2,
            "combinacao-invalida",
            onde="tarefas criar",
            recebido="--tarefa",
            regra="verbo:tarefas#criar",
            cura="'--tarefa' só se aplica em 'tarefas criar insumo <card>'.",
            proximo="tarefas criar --help",
            fatos={"opcoes": ["--tarefa", tipo], "motivo_conflito": "'--tarefa' só se aplica em 'tarefas criar insumo'"},
        )

    alvo_extra = ""
    if eh_tarefa or tipo == "insumo":
        _garantir_posicionais("criar", pos, 2, 2, f"tarefas criar {tipo} <card>")
        alvo_extra = analisar_endereco(pos[1], aceitos=("card",), ato="criar").ref
    else:
        _garantir_posicionais("criar", pos, 1, 1, f"tarefas criar {tipo}")

    pedido = _resolver_pedido(vals, "criar")
    payload, ref_ideia = montar_payload_criar(tipo, stdin_texto, alvo_extra=alvo_extra)
    if eh_tarefa:
        if "--estado" in vals:
            est = vals["--estado"][0].strip().lower()
            if est not in ESTADOS_TAREFA_CRIAR:
                raise Recusa(
                    2,
                    "valor-fora-da-lista",
                    onde="tarefas criar tarefa",
                    recebido=est,
                    regra="verbo:tarefas#criar",
                    cura=f"Estado de tarefa '{est}' inválido. Aceitos: {', '.join(sorted(ESTADOS_TAREFA_CRIAR))}.",
                    proximo="tarefas criar --help",
                    fatos={"campo": "--estado", "valor": est, "validos": ", ".join(sorted(ESTADOS_TAREFA_CRIAR))},
                )
            payload["estado"] = est
        if "--com-quem-esta" in vals:
            com = vals["--com-quem-esta"][0].strip()
            payload["com_quem_esta"] = None if com.lower() == "null" else com
    elif tipo == "insumo" and "--tarefa" in vals:
        payload["tarefa"] = normalizar_num_tarefa(vals["--tarefa"][0], ato="criar", campo="--tarefa")

    if tipo == "lote":
        resp = cliente.despachar_lote(payload, pedido=pedido)
        classe = "card"
    elif tipo == "insumo":
        resp = cliente.criar_insumo(alvo_extra, payload, pedido=pedido)
        classe = "insumo"
    elif eh_tarefa:
        resp = cliente.criar_item(payload, pedido=pedido)
        classe = "tarefa"
    elif ref_ideia:
        resp = cliente.pedir_ideia(ref_ideia, payload, pedido=pedido)
        classe = "card"
    else:
        resp = cliente.criar_item(payload, pedido=pedido)
        classe = "card"

    dado = resp.dados if isinstance(resp.dados, Mapping) else {}
    if classe == "insumo":
        chave = f"insumo:{dado.get('numero', '')}"
        versao = str(dado.get("mudado_em") or dado.get("criado_em") or "") or None
        linhas = [f"{chave} · {dado.get('estado', 'em-escrita')} · {dado.get('titulo', '')}"]
        vira = dado.get("vira")
        if isinstance(vira, Mapping) and vira.get("a_nascer"):
            linhas.append(f"classe a nascer: {vira.get('chave')}")
        for g in dado.get("gera") or []:
            if isinstance(g, Mapping) and g.get("a_nascer"):
                linhas.append(f"gera a nascer: {g.get('chave')}")
    elif classe == "tarefa":
        chave = str(dado.get("chave") or "")
        versao = None
        linhas = [f"{chave} · tarefa · {dado.get('estado', 'refinada')} · {dado.get('titulo', '')}"]
        com_t = str(dado.get("com_quem_esta") or "").strip()
        if com_t:
            linhas.append(f"com quem está: {com_t}")
    else:
        chave = str(dado.get("chave") or "")
        versao = str(dado.get("mudado_em") or dado.get("criado_em") or "") or None
        est = str(dado.get("estado") or "")
        estagio = str(dado.get("estagio") or "")
        est_txt = f"{est} ({estagio})" if estagio and estagio != est else est
        linhas = [f"{chave} · {est_txt} · {dado.get('titulo', '')}".strip(" ·")]
        em_branco = dado.get("campos_em_branco")
        if isinstance(em_branco, list) and em_branco:
            linhas.append(f"em branco: {', '.join(str(c) for c in em_branco)}")
        lote_itens = dado.get("lote")
        if isinstance(lote_itens, list) and lote_itens:
            linhas.append("itens do lote:")
            for it in lote_itens:
                if isinstance(it, Mapping):
                    mot = f" ({it['motivo']})" if it.get("motivo") else ""
                    linhas.append(f"  {it.get('chave', '')} · {it.get('situacao', '')}{mot}")

    texto = "\n".join(linhas) + "\n"
    json_out = (
        envelope_json_escrita(
            chave=chave,
            classe=classe,
            forma="criar",
            versao=versao,
            pedido=pedido,
            alterou=resp.alterou,
            avisos=avisos,
            dado=dado,
        )
        if "--json" in bools
        else None
    )
    return ResultadoAto(texto=texto, json_payload=json_out, avisos=list(avisos))


# --- 2. ler -----------------------------------------------------------------


def executar_ler(
    cliente: ClienteRastreador,
    args: Sequence[str],
    avisos: Sequence[str] = (),
) -> ResultadoAto:
    pos, vals, bools = _analisar_opcoes(
        "ler",
        args,
        com_valor=frozenset({"--campos", "--linhas", "--offset", "--max-bytes"}),
        sem_valor=frozenset({"--inteiro", "--numerar", "-n", "--json"}),
    )
    _garantir_posicionais("ler", pos, 1, 1, "tarefas ler <endereco> [--campos <lista>] [--linhas <faixa>] [--json]")
    end = analisar_endereco(pos[0], ato="ler")

    campos_opt = (vals.get("--campos") or [None])[0]
    if campos_opt and end.tipo not in ("card", "tarefa"):
        raise Recusa(
            2,
            "combinacao-invalida",
            onde="tarefas ler",
            recebido="--campos",
            regra="verbo:tarefas#ler",
            cura="'--campos' só se aplica na leitura de card ou tarefa.",
            proximo="tarefas ler --help",
            fatos={"opcoes": [end.tipo, "--campos"], "motivo_conflito": "'--campos' só se aplica na leitura de card ou tarefa"},
        )

    if end.tipo == "card":
        resp = cliente.obter_item(end.ref, campos=campos_opt)
        dado = resp.dados if isinstance(resp.dados, Mapping) else {}
        chave = str(dado.get("chave") or end.chave_canonica)
        versao = str(dado.get("mudado_em") or dado.get("criado_em") or "") or None
        texto = formatar_card_texto(dado)
    elif end.tipo == "tarefa":
        resp = cliente.obter_item(end.ref, campos=campos_opt)
        dado = resp.dados if isinstance(resp.dados, Mapping) else {}
        chave = str(dado.get("chave") or end.chave_canonica)
        versao = None
        texto = formatar_tarefa_texto(dado)
    elif end.tipo == "campo":
        resp = cliente.obter_secao(end.card, end.campo)
        dado = resp.dados if isinstance(resp.dados, Mapping) else {}
        chave = end.chave_canonica
        versao = str(dado.get("gravado_em") or "") or None
        bruto = str(dado.get("texto") or "")
        texto = bruto if not bruto or bruto.endswith("\n") else bruto + "\n"
    elif end.tipo == "insumo":
        caminho, _ = _resolver_caminho_insumo(cliente, end.ref)
        resp = cliente.obter_por_caminho(caminho, passo=f"ler insumo:{end.ref}")
        dado = resp.dados if isinstance(resp.dados, Mapping) else {}
        chave = f"insumo:{dado.get('numero', end.ref)}"
        versao = str(dado.get("mudado_em") or dado.get("criado_em") or "") or None
        texto = formatar_insumo_texto(dado)
    elif end.tipo == "comentario":
        resp = cliente.obter_comentario(end.ref)
        dado = resp.dados if isinstance(resp.dados, Mapping) else {}
        chave = f"comentario:{dado.get('numero', end.ref)}"
        versao = str(dado.get("criado_em") or "") or None
        texto = formatar_comentario_texto(dado)
    else:  # fluxo
        resp = cliente.obter_fluxo(end.ref)
        dado = resp.dados if isinstance(resp.dados, Mapping) else {}
        chave = f"fluxo:{dado.get('fluxo', end.ref)}"
        versao = str(dado.get("versao") or "") or None
        texto = formatar_fluxo_texto(dado)

    # Fatiamento por --linhas / --offset / --max-bytes / --numerar
    linhas_opt = (vals.get("--linhas") or [None])[0]
    offset_opt = (vals.get("--offset") or [None])[0]
    max_bytes_opt = (vals.get("--max-bytes") or [None])[0]
    numerar = ("--numerar" in bools) or ("-n" in bools)
    inteiro = "--inteiro" in bools or (linhas_opt is None and offset_opt is None and max_bytes_opt is None)

    faixa_linhas: list[int] | None = None
    parcial = False
    proximo: str | None = None
    conteudo_final = texto

    if linhas_opt is not None or offset_opt is not None or max_bytes_opt is not None or numerar:
        off_int = _parse_int_opcao("ler", "--offset", offset_opt, minimo=0) if offset_opt is not None else None
        max_int = _parse_int_opcao("ler", "--max-bytes", max_bytes_opt, minimo=1) if max_bytes_opt is not None else None
        rc, out_b, err_s, meta = ler_conteudo_verbo(
            dados=texto.encode("utf-8"),
            linhas=linhas_opt,
            offset=off_int,
            max_bytes=max_int,
            inteiro=inteiro,
            numerar=numerar,
            rotulo_erro=f"tarefas ler {chave}",
        )
        if rc != 0:
            raise Recusa(
                2,
                "faixa-invalida",
                onde=f"tarefas ler {chave}",
                recebido=str(linhas_opt or offset_opt or max_bytes_opt or ""),
                regra="verbo:tarefas#ler",
                cura=err_s.strip() or "Faixa de leitura fora do conteúdo.",
                proximo=f"tarefas ler {chave}",
                fatos={"card": chave, "detalhe": err_s.strip()},
            )
        conteudo_final = out_b.decode("utf-8", "replace")
        if isinstance(meta.get("linhas"), list):
            faixa_linhas = [int(x) for x in meta["linhas"] if isinstance(x, int)]
        parcial = bool(linhas_opt is not None or offset_opt is not None or meta.get("truncado") or meta.get("parcial"))
        if meta.get("proxima_linha"):
            proximo = f"tarefas ler {chave} --linhas {meta['proxima_linha']}-"

    json_out = (
        envelope_json_ler(
            chave=chave,
            classe=end.classe,
            versao=versao,
            conteudo=conteudo_final,
            linhas=faixa_linhas,
            parcial=parcial,
            avisos=avisos,
            proximo=proximo,
            dado=dado,
        )
        if "--json" in bools
        else None
    )
    return ResultadoAto(texto=conteudo_final, json_payload=json_out, avisos=list(avisos))


# --- 3. listar --------------------------------------------------------------


def _montar_proxima_pagina(
    classe: str, args_originais: Sequence[str], cursor: str | None
) -> str | None:
    if not cursor:
        return None
    limpos: list[str] = []
    i = 0
    while i < len(args_originais):
        tok = args_originais[i]
        if tok == "--cursor":
            i += 2
            continue
        if tok.startswith("--cursor="):
            i += 1
            continue
        limpos.append(tok)
        i += 1
    limpos.extend(["--cursor", cursor])
    partes = ["tarefas", "listar", *(shlex.quote(a) for a in limpos)]
    return " ".join(partes)


def executar_listar(
    cliente: ClienteRastreador,
    args: Sequence[str],
    avisos: Sequence[str] = (),
) -> ResultadoAto:
    com_valor = frozenset(
        {
            "--visao",
            "--nivel",
            "--selo",
            "--estado",
            "--cadeira",
            "--executor",
            "--carteira",
            "--capacidade",
            "--produto",
            "--pai",
            "--fluxo",
            "--termo",
            "--chaves",
            "--campos",
            "--card",
            "--tarefa",
            "--alvo",
            "--posicao",
            "--com-quem-esta",
            "--limite",
            "--cursor",
        }
    )
    sem_valor = frozenset({"--incluir-ideias", "--todos", "--json"})
    pos, vals, bools = _analisar_opcoes(
        "listar",
        args,
        com_valor=com_valor,
        sem_valor=sem_valor,
        repetiveis=frozenset({"--capacidade", "--chaves"}),
    )
    _garantir_posicionais("listar", pos, 0, 1, "tarefas listar [card|tarefa|insumo|comentario|transicao|fluxo] [filtros]")

    classe = pos[0].strip().lower() if pos else "card"
    if classe not in CLASSES_LISTAR:
        raise Recusa(
            2,
            "valor-fora-da-lista",
            onde="tarefas listar",
            recebido=pos[0],
            regra="verbo:tarefas#listar",
            cura=f"Classe '{pos[0]}' desconhecida. Aceitas: {', '.join(sorted(CLASSES_LISTAR_CANONICAS))}.",
            proximo="tarefas listar --help",
            fatos={"campo": "classe", "valor": pos[0], "validos": ", ".join(sorted(CLASSES_LISTAR_CANONICAS))},
        )
    if classe == "task":
        classe = "tarefa"

    limite: int | None = None
    if "--limite" in vals:
        limite = _parse_int_opcao("listar", "--limite", vals["--limite"][0], minimo=LIMITE_MIN, maximo=LIMITE_MAX)
    cursor = (vals.get("--cursor") or [None])[0]
    visao = (vals.get("--visao") or [None])[0]

    if visao and classe != "card":
        raise Recusa(
            2,
            "combinacao-invalida",
            onde="tarefas listar",
            recebido=f"{classe} --visao {visao}",
            regra="verbo:tarefas#listar",
            cura="'--visao' só se aplica na listagem de cards.",
            proximo="tarefas listar --help",
            fatos={"opcoes": [classe, "--visao"], "motivo_conflito": "'--visao' só se aplica na listagem de cards"},
        )
    if visao and visao not in VISOES_LISTAR:
        raise Recusa(
            2,
            "valor-fora-da-lista",
            onde="tarefas listar",
            recebido=visao,
            regra="verbo:tarefas#listar",
            cura=f"Visão '{visao}' desconhecida. Aceitas: quadro, espera-dono.",
            proximo="tarefas listar --help",
            fatos={"campo": "--visao", "valor": visao, "validos": "quadro, espera-dono"},
        )

    # Validar opções compatíveis por classe/visão
    usadas = set(vals.keys()) | (bools - {"--json"})
    permitidas_por_modo: dict[str, frozenset[str]] = {
        "card": frozenset(
            {
                "--nivel",
                "--selo",
                "--estado",
                "--cadeira",
                "--executor",
                "--carteira",
                "--capacidade",
                "--produto",
                "--pai",
                "--fluxo",
                "--termo",
                "--chaves",
                "--incluir-ideias",
                "--campos",
                "--limite",
                "--cursor",
            }
        ),
        "quadro": frozenset(
            {"--visao", "--nivel", "--selo", "--cadeira", "--executor", "--carteira"}
        ),
        "espera-dono": frozenset({"--visao", "--limite", "--cursor"}),
        "tarefa": frozenset({"--card", "--estado", "--com-quem-esta", "--campos"}),
        "insumo": frozenset(
            {
                "--card",
                "--tarefa",
                "--alvo",
                "--estado",
                "--posicao",
                "--com-quem-esta",
                "--todos",
                "--limite",
                "--cursor",
            }
        ),
        "comentario": frozenset({"--card", "--limite", "--cursor"}),
        "transicao": frozenset({"--card", "--limite", "--cursor"}),
        "fluxo": frozenset(),
    }
    modo = visao if visao else classe
    proibidas = usadas - permitidas_por_modo[modo]
    if proibidas:
        lista_proibidas = sorted(proibidas)
        raise Recusa(
            2,
            "combinacao-invalida",
            onde="tarefas listar",
            recebido=" ".join(lista_proibidas),
            regra="verbo:tarefas#listar",
            cura=f"As opções {', '.join(lista_proibidas)} não combinam com 'tarefas listar' no modo '{modo}'.",
            proximo="tarefas listar --help",
            fatos={
                "opcoes": [*lista_proibidas, f"modo {modo}"],
                "motivo_conflito": f"não combinam com 'tarefas listar' no modo '{modo}'",
            },
        )

    if classe == "fluxo":
        resp = cliente.obter_fluxos()
        bruto = resp.dados
        itens = bruto.get("itens", []) if isinstance(bruto, Mapping) else (bruto if isinstance(bruto, list) else [])
        total = int(bruto.get("total", len(itens))) if isinstance(bruto, Mapping) else len(itens)
        texto = formatar_lista_fluxos_texto(itens)
        json_out = (
            envelope_json_listar(
                classe="fluxo",
                itens=itens,
                total=total,
                parcial=False,
                cursor=None,
                avisos=avisos,
                proximo=None,
            )
            if "--json" in bools
            else None
        )
        return ResultadoAto(texto=texto, json_payload=json_out, avisos=list(avisos))

    if classe in ("comentario", "transicao"):
        card_opt = (vals.get("--card") or [None])[0]
        if not card_opt:
            raise Recusa(
                2,
                "argumento-ausente",
                onde=f"tarefas listar {classe}",
                recebido="",
                regra="verbo:tarefas#listar",
                cura=f"'tarefas listar {classe}' exige '--card <chave>'.",
                proximo=f"tarefas listar {classe} --card <chave>",
                fatos={"esperado": "--card <chave>"},
            )
        card_ref = analisar_endereco(card_opt, aceitos=("card",), ato="listar").ref
        params: dict[str, Any] = {}
        if limite is not None:
            params["limite"] = limite
        if cursor:
            params["cursor"] = cursor
        resp = (
            cliente.listar_comentarios(card_ref, params)
            if classe == "comentario"
            else cliente.listar_transicoes(card_ref, params)
        )
        bruto = resp.dados if isinstance(resp.dados, Mapping) else {}
        itens = bruto.get("itens") if isinstance(bruto.get("itens"), list) else []
        total = int(bruto.get("total", len(itens)))
        prox_cur = bruto.get("proximo")
        prox_cmd = _montar_proxima_pagina(classe, args, str(prox_cur) if prox_cur else None)
        texto = (
            formatar_lista_comentarios_texto(itens, total=total, proxima_chamada=prox_cmd)
            if classe == "comentario"
            else formatar_lista_transicoes_texto(itens, total=total, proxima_chamada=prox_cmd)
        )
        json_out = (
            envelope_json_listar(
                classe=classe,
                itens=itens,
                total=total,
                parcial=bool(prox_cur),
                cursor=str(prox_cur) if prox_cur else None,
                avisos=avisos,
                proximo=prox_cmd,
            )
            if "--json" in bools
            else None
        )
        return ResultadoAto(texto=texto, json_payload=json_out, avisos=list(avisos))

    if classe == "tarefa":
        card_opt = (vals.get("--card") or [None])[0]
        if not card_opt:
            raise Recusa(
                2,
                "argumento-ausente",
                onde="tarefas listar tarefa",
                recebido="",
                regra="verbo:tarefas#listar",
                cura="'tarefas listar tarefa' exige '--card <chave>'.",
                proximo="tarefas listar tarefa --card <chave>",
                fatos={"esperado": "--card <chave>"},
            )
        card_ref = analisar_endereco(card_opt, aceitos=("card",), ato="listar").ref
        params = {}
        if "--estado" in vals:
            est = vals["--estado"][0].strip().lower()
            if est not in ESTADOS_TAREFA_FILTRO:
                raise Recusa(
                    2,
                    "valor-fora-da-lista",
                    onde="tarefas listar tarefa",
                    recebido=est,
                    regra="verbo:tarefas#listar",
                    cura=f"Estado de tarefa '{est}' inválido. Aceitos: {', '.join(sorted(ESTADOS_TAREFA_FILTRO))}.",
                    proximo="tarefas listar --help",
                    fatos={"campo": "--estado", "valor": est, "validos": ", ".join(sorted(ESTADOS_TAREFA_FILTRO))},
                )
            params["estado"] = est
        if "--com-quem-esta" in vals:
            params["com_quem_esta"] = vals["--com-quem-esta"][0].strip()
        if "--campos" in vals:
            params["campos"] = vals["--campos"][0].strip()
        resp = cliente.listar_tarefas_card(card_ref, params)
        bruto = resp.dados if isinstance(resp.dados, Mapping) else {}
        itens = bruto.get("itens") if isinstance(bruto.get("itens"), list) else []
        total = int(bruto.get("total", len(itens)))
        prox_cur = bruto.get("proximo")
        prox_cmd = _montar_proxima_pagina("tarefa", args, str(prox_cur) if prox_cur else None)
        texto = formatar_lista_tarefas_texto(itens, total=total, proxima_chamada=prox_cmd)
        json_out = (
            envelope_json_listar(
                classe="tarefa",
                itens=itens,
                total=total,
                parcial=bool(prox_cur),
                cursor=str(prox_cur) if prox_cur else None,
                avisos=avisos,
                proximo=prox_cmd,
            )
            if "--json" in bools
            else None
        )
        return ResultadoAto(texto=texto, json_payload=json_out, avisos=list(avisos))

    if classe == "insumo":
        params = {}
        card_opt = (vals.get("--card") or [None])[0]
        card_ref = analisar_endereco(card_opt, aceitos=("card",), ato="listar").ref if card_opt else None
        if "--estado" in vals:
            est = vals["--estado"][0].strip().lower()
            if est not in ESTADOS_INSUMO_FILTRO:
                raise Recusa(
                    2,
                    "valor-fora-da-lista",
                    onde="tarefas listar insumo",
                    recebido=est,
                    regra="verbo:tarefas#listar",
                    cura=f"Estado de insumo '{est}' inválido. Aceitos: {', '.join(sorted(ESTADOS_INSUMO_FILTRO))}.",
                    proximo="tarefas listar --help",
                    fatos={"campo": "--estado", "valor": est, "validos": ", ".join(sorted(ESTADOS_INSUMO_FILTRO))},
                )
            params["estado"] = est
        if "--tarefa" in vals:
            params["tarefa"] = normalizar_num_tarefa(vals["--tarefa"][0], ato="listar", campo="--tarefa")
        if "--posicao" in vals:
            params["posicao"] = vals["--posicao"][0].strip()
        if "--com-quem-esta" in vals:
            params["com_quem_esta"] = vals["--com-quem-esta"][0].strip()
        if "--alvo" in vals:
            params["alvo"] = validar_chave_inteira(vals["--alvo"][0], campo="--alvo", ato="listar")
        if "--todos" in bools:
            params["abertos"] = False
        if limite is not None:
            params["limite"] = limite
        if cursor:
            params["cursor"] = cursor

        if card_ref and "--alvo" not in vals and "--todos" not in bools:
            resp = cliente.listar_insumos_card(card_ref, params)
        else:
            if card_ref:
                params["card"] = card_ref
            resp = cliente.listar_insumos(params)
        bruto = resp.dados if isinstance(resp.dados, Mapping) else {}
        itens = bruto.get("itens") if isinstance(bruto.get("itens"), list) else []
        total = int(bruto.get("total", len(itens)))
        prox_cur = bruto.get("proximo")
        prox_cmd = _montar_proxima_pagina("insumo", args, str(prox_cur) if prox_cur else None)
        texto = formatar_lista_insumos_texto(itens, total=total, proxima_chamada=prox_cmd)
        json_out = (
            envelope_json_listar(
                classe="insumo",
                itens=itens,
                total=total,
                parcial=bool(prox_cur),
                cursor=str(prox_cur) if prox_cur else None,
                avisos=avisos,
                proximo=prox_cmd,
            )
            if "--json" in bools
            else None
        )
        return ResultadoAto(texto=texto, json_payload=json_out, avisos=list(avisos))

    # Cards: visão quadro, visão espera-dono ou lista padrão
    if visao == "quadro":
        params = {}
        if "--nivel" in vals:
            nv = vals["--nivel"][0].strip().lower()
            if nv not in NIVEIS_FILTRO:
                raise Recusa(
                    2,
                    "valor-fora-da-lista",
                    onde="tarefas listar",
                    recebido=nv,
                    regra="verbo:tarefas#listar",
                    cura=f"Nível '{nv}' inválido. Aceitos: {', '.join(sorted(NIVEIS_FILTRO))}.",
                    proximo="tarefas listar --help",
                    fatos={"campo": "--nivel", "valor": nv, "validos": ", ".join(sorted(NIVEIS_FILTRO))},
                )
            params["nivel"] = nv
        if "--selo" in vals:
            sl = vals["--selo"][0].strip().lower()
            if sl not in SELOS_VALIDOS:
                raise Recusa(
                    2,
                    "valor-fora-da-lista",
                    onde="tarefas listar",
                    recebido=sl,
                    regra="verbo:tarefas#listar",
                    cura=f"Selo '{sl}' inválido. Aceitos: {', '.join(sorted(SELOS_VALIDOS))}.",
                    proximo="tarefas listar --help",
                    fatos={"campo": "--selo", "valor": sl, "validos": ", ".join(sorted(SELOS_VALIDOS))},
                )
            params["selo"] = sl
        for f, k in (("--cadeira", "cadeira"), ("--executor", "executor"), ("--carteira", "carteira")):
            if f in vals:
                params[k] = vals[f][0].strip()
        resp = cliente.obter_quadro("todos", params)
        dado = resp.dados if isinstance(resp.dados, Mapping) else {}
        raias = dado.get("raias") if isinstance(dado.get("raias"), list) else []
        total = sum(
            int(col.get("contagem", len(col.get("cards") or [])))
            for r in raias
            if isinstance(r, Mapping)
            for col in (r.get("colunas") or [])
            if isinstance(col, Mapping)
        )
        texto = formatar_quadro_texto(dado)
        json_out = (
            envelope_json_listar(
                classe="quadro",
                itens=raias,
                total=total,
                parcial=False,
                cursor=None,
                avisos=avisos,
                proximo=None,
            )
            if "--json" in bools
            else None
        )
        return ResultadoAto(texto=texto, json_payload=json_out, avisos=list(avisos))

    if visao == "espera-dono":
        params = {}
        if limite is not None:
            params["limite"] = limite
        if cursor:
            params["cursor"] = cursor
        resp = cliente.obter_espera_dono(params)
        dado = resp.dados if isinstance(resp.dados, Mapping) else {}
        itens = dado.get("itens") if isinstance(dado.get("itens"), list) else []
        total = int(dado.get("total", len(itens)))
        prox_cur = dado.get("proximo")
        prox_cmd = _montar_proxima_pagina("card", args, str(prox_cur) if prox_cur else None)
        texto = formatar_espera_dono_texto(dado, proxima_chamada=prox_cmd)
        json_out = (
            {
                **envelope_json_listar(
                    classe="espera-dono",
                    itens=itens,
                    total=total,
                    parcial=bool(prox_cur),
                    cursor=str(prox_cur) if prox_cur else None,
                    avisos=avisos,
                    proximo=prox_cmd,
                ),
                "orfaos": int(dado.get("orfaos") or 0),
            }
            if "--json" in bools
            else None
        )
        return ResultadoAto(texto=texto, json_payload=json_out, avisos=list(avisos))

    # Lista padrão de cards
    params = {}
    if "--nivel" in vals:
        nv = vals["--nivel"][0].strip().lower()
        if nv not in NIVEIS_FILTRO:
            raise Recusa(
                2,
                "valor-fora-da-lista",
                onde="tarefas listar",
                recebido=nv,
                regra="verbo:tarefas#listar",
                cura=f"Nível '{nv}' inválido. Aceitos: {', '.join(sorted(NIVEIS_FILTRO))}.",
                proximo="tarefas listar --help",
                fatos={"campo": "--nivel", "valor": nv, "validos": ", ".join(sorted(NIVEIS_FILTRO))},
            )
        params["nivel"] = nv
    if "--selo" in vals:
        sl = vals["--selo"][0].strip().lower()
        if sl not in SELOS_VALIDOS:
            raise Recusa(
                2,
                "valor-fora-da-lista",
                onde="tarefas listar",
                recebido=sl,
                regra="verbo:tarefas#listar",
                cura=f"Selo '{sl}' inválido. Aceitos: {', '.join(sorted(SELOS_VALIDOS))}.",
                proximo="tarefas listar --help",
                fatos={"campo": "--selo", "valor": sl, "validos": ", ".join(sorted(SELOS_VALIDOS))},
            )
        params["selo"] = sl
    for f, k in (
        ("--estado", "estado"),
        ("--cadeira", "cadeira"),
        ("--executor", "executor"),
        ("--carteira", "carteira"),
        ("--fluxo", "fluxo"),
        ("--termo", "termo"),
        ("--campos", "campos"),
    ):
        if f in vals:
            params[k] = vals[f][0].strip()
    if "--pai" in vals:
        params["pai"] = analisar_endereco(vals["--pai"][0], aceitos=("card",), ato="listar").ref
    if "--capacidade" in vals:
        params["capacidade"] = [
            normalizar_chave_com_classe(c, "capacidade", campo="--capacidade", ato="listar")
            for c in vals["--capacidade"]
        ]
    if "--produto" in vals:
        params["produto"] = normalizar_chave_com_classe(
            vals["--produto"][0], "produto", campo="--produto", ato="listar"
        )
    if "--chaves" in vals:
        chaves_limpas: list[str] = []
        for bloco in vals["--chaves"]:
            for ped in bloco.split(","):
                if ped.strip():
                    chaves_limpas.append(
                        analisar_endereco(ped.strip(), aceitos=("card",), ato="listar").ref
                    )
        if chaves_limpas:
            params["chaves"] = ",".join(chaves_limpas)
    if "--incluir-ideias" in bools:
        params["incluir_ideias"] = True
    if limite is not None:
        params["limite"] = limite
    if cursor:
        params["cursor"] = cursor

    resp = cliente.listar_itens(params)
    bruto = resp.dados if isinstance(resp.dados, Mapping) else {}
    itens = bruto.get("itens") if isinstance(bruto.get("itens"), list) else []
    total = int(bruto.get("total", len(itens)))
    prox_cur = bruto.get("proximo")
    prox_cmd = _montar_proxima_pagina("card", args, str(prox_cur) if prox_cur else None)
    texto = formatar_lista_cards_texto(
        itens,
        total=total,
        proxima_chamada=prox_cmd,
        por_produto=params.get("nivel") == "ideia" or "produto" in params,
    )
    json_out = (
        envelope_json_listar(
            classe="card",
            itens=itens,
            total=total,
            parcial=bool(prox_cur),
            cursor=str(prox_cur) if prox_cur else None,
            avisos=avisos,
            proximo=prox_cmd,
        )
        if "--json" in bools
        else None
    )
    return ResultadoAto(texto=texto, json_payload=json_out, avisos=list(avisos))


# --- 4. verificar -----------------------------------------------------------


def executar_verificar(
    args: Sequence[str],
    avisos: Sequence[str] = (),
) -> ResultadoAto:
    pos, vals, bools = _analisar_opcoes(
        "verificar",
        args,
        com_valor=frozenset({"--regua", "--orcamento-ms"}),
        sem_valor=frozenset({"--json"}),
        repetiveis=frozenset({"--regua"}),
    )
    _garantir_posicionais("verificar", pos, 1, 1, "tarefas verificar <card> [--regua <quesito>...] [--json]")
    end = analisar_endereco(pos[0], aceitos=("card",), ato="verificar")

    raiz_harness = Path(os.environ.get("PF_HARNESS_DIR") or Path(__file__).resolve().parents[2]).resolve()
    cmd = [sys.executable, "-m", "verificador", "tarefas", "verificar", f"card:{end.ref}"]
    for r in vals.get("--regua") or ():
        cmd.extend(["--regua", r])
    if "--orcamento-ms" in vals:
        _parse_int_opcao("verificar", "--orcamento-ms", vals["--orcamento-ms"][0], minimo=1)
        cmd.extend(["--orcamento-ms", vals["--orcamento-ms"][0]])
    if "--json" in bools:
        cmd.append("--json")

    env = dict(os.environ)
    env.setdefault("PF_HARNESS_DIR", str(raiz_harness))
    env.setdefault("PF_LINT_TAREFAS", str(raiz_harness / "bin" / "tarefas"))
    lib_dir = str(raiz_harness / "lib")
    bin_dir = str(raiz_harness / "bin")
    py_path = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{lib_dir}:{bin_dir}" + (f":{py_path}" if py_path else "")

    proc = subprocess.run(
        cmd,
        cwd=str(raiz_harness),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.stderr:
        sys.stderr.write(proc.stderr)
        sys.stderr.flush()
    return ResultadoAto(
        texto=proc.stdout,
        json_payload=None,
        avisos=list(avisos),
        exit_code=int(proc.returncode),
        raw_passthrough=True,
    )


# --- 5. trocar --------------------------------------------------------------


def executar_trocar(
    cliente: ClienteRastreador,
    args: Sequence[str],
    stdin_texto: str,
    avisos: Sequence[str] = (),
) -> ResultadoAto:
    pos, vals, bools = _analisar_opcoes(
        "trocar",
        args,
        com_valor=frozenset({"--formato", "--pedido", "--com-quem-esta", "--tarefa"}),
        sem_valor=frozenset({"--json"}),
    )
    _garantir_posicionais("trocar", pos, 1, 1, "tarefas trocar <endereco> [--formato trecho] [--pedido <uuid>] [--json]")
    end = analisar_endereco(pos[0], aceitos=("card", "campo", "tarefa", "insumo"), ato="trocar")

    formato = (vals.get("--formato") or [None])[0]
    if formato is not None and formato != "trecho":
        raise Recusa(
            2,
            "valor-fora-da-lista",
            onde="tarefas trocar",
            recebido=formato,
            regra="verbo:tarefas#trocar",
            cura=f"Formato '{formato}' desconhecido. Aceito: trecho.",
            proximo="tarefas trocar --help",
            fatos={"campo": "--formato", "valor": formato, "validos": "trecho"},
        )
    if "--com-quem-esta" in vals and (end.tipo != "tarefa" or formato == "trecho"):
        raise Recusa(
            2,
            "combinacao-invalida",
            onde="tarefas trocar",
            recebido="--com-quem-esta",
            regra="verbo:tarefas#trocar",
            cura="'--com-quem-esta' só se aplica na edição direta de tarefa (sem '--formato trecho').",
            proximo="tarefas trocar --help",
            fatos={"opcoes": ["--com-quem-esta", end.tipo], "motivo_conflito": "só se aplica na edição direta de tarefa"},
        )
    if "--tarefa" in vals and (end.tipo != "insumo" or formato == "trecho"):
        raise Recusa(
            2,
            "combinacao-invalida",
            onde="tarefas trocar",
            recebido="--tarefa",
            regra="verbo:tarefas#trocar",
            cura="'--tarefa' só se aplica na edição direta de insumo (sem '--formato trecho').",
            proximo="tarefas trocar --help",
            fatos={"opcoes": ["--tarefa", end.tipo], "motivo_conflito": "só se aplica na edição direta de insumo"},
        )

    pedido = _resolver_pedido(vals, "trocar") if (formato == "trecho" or "--pedido" in vals) else None

    if formato == "trecho":
        antes, depois = analisar_trecho_json(stdin_texto, ato="trocar")
        pedido_ef = pedido or str(uuid.uuid4())
        if end.tipo == "campo":
            validar_sem_h2_fora_de_codigo(depois, ato="trocar", alvo=end.chave_canonica)
            resp = cliente.trocar_trecho_secao(end.card, end.campo, antes, depois, pedido=pedido_ef)
            chave = end.chave_canonica
        elif end.tipo == "insumo":
            caminho, _ = _resolver_caminho_insumo(cliente, end.ref)
            resp = cliente.patch_por_caminho(
                caminho,
                {"operacao": "trocar-trecho", "antes": antes, "depois": depois},
                pedido=pedido_ef,
                passo=f"trocar trecho em insumo:{end.ref}",
            )
            chave = f"insumo:{end.ref}"
        else:
            resp = cliente.patch_item(
                end.ref,
                {"operacao": "trocar-trecho", "antes": antes, "depois": depois},
                pedido=pedido_ef,
                passo=f"trocar trecho em {end.ref}",
            )
            chave = str((resp.dados or {}).get("chave") or end.chave_canonica) if isinstance(resp.dados, Mapping) else end.chave_canonica
        dado = resp.dados if isinstance(resp.dados, Mapping) else {}
        versao = str(dado.get("mudado_em") or dado.get("gravado_em") or "") or None
        texto = f"{chave} · trecho trocado\n"
        return ResultadoAto(
            texto=texto,
            json_payload=(
                envelope_json_escrita(
                    chave=chave,
                    classe=end.classe,
                    forma="trocar",
                    versao=versao,
                    pedido=pedido_ef,
                    alterou=resp.alterou,
                    avisos=avisos,
                    dado=dado,
                )
                if "--json" in bools
                else None
            ),
            avisos=list(avisos),
        )

    # Modo documento / texto de campo
    if end.tipo == "campo":
        if not stdin_texto or not stdin_texto.strip():
            raise Recusa(
                2,
                "argumento-ausente",
                onde=f"tarefas trocar {end.chave_canonica}",
                recebido="",
                regra="verbo:tarefas#trocar",
                cura="Entrada vazia recusada. Para esvaziar o campo, use 'tarefas trocar <card>' com '<campo>: null' nos dados YAML.",
                proximo="tarefas trocar --help",
                fatos={"campo": "stdin"},
            )
        validar_sem_h2_fora_de_codigo(stdin_texto, ato="trocar", alvo=end.chave_canonica)
        resp = cliente.gravar_secao(end.card, end.campo, stdin_texto.strip())
        dado = resp.dados if isinstance(resp.dados, Mapping) else {}
        versao = str(dado.get("gravado_em") or "") or None
        texto = f"{end.chave_canonica} · atualizado\n"
        return ResultadoAto(
            texto=texto,
            json_payload=(
                envelope_json_escrita(
                    chave=end.chave_canonica,
                    classe="card",
                    forma="trocar",
                    versao=versao,
                    pedido=pedido,
                    alterou=resp.alterou,
                    avisos=avisos,
                    dado=dado,
                )
                if "--json" in bools
                else None
            ),
            avisos=list(avisos),
        )

    if end.tipo == "tarefa":
        mudanca = montar_payload_trocar_tarefa(stdin_texto) if stdin_texto and stdin_texto.strip() else {}
        if "--com-quem-esta" in vals:
            com = vals["--com-quem-esta"][0].strip()
            mudanca["com_quem_esta"] = None if com.lower() == "null" else com
        if not mudanca:
            mudanca = montar_payload_trocar_tarefa(stdin_texto)
        resp = cliente.patch_item(
            end.ref, {"operacao": "editar", **mudanca}, pedido=pedido, passo=f"trocar {end.ref}"
        )
        dado = resp.dados if isinstance(resp.dados, Mapping) else {}
        chave = str(dado.get("chave") or end.chave_canonica)
        campos_trocados = ", ".join(mudanca.keys())
        texto = f"{chave} · atualizado ({campos_trocados})\n"
        return ResultadoAto(
            texto=texto,
            json_payload=(
                envelope_json_escrita(
                    chave=chave,
                    classe="tarefa",
                    forma="trocar",
                    versao=None,
                    pedido=pedido,
                    alterou=resp.alterou,
                    avisos=avisos,
                    dado=dado,
                )
                if "--json" in bools
                else None
            ),
            avisos=list(avisos),
        )

    if end.tipo == "insumo":
        mudanca = montar_payload_trocar_insumo(stdin_texto) if stdin_texto and stdin_texto.strip() else {}
        if "--tarefa" in vals:
            val_t = vals["--tarefa"][0].strip()
            mudanca["tarefa"] = (
                None if val_t.lower() == "null" else normalizar_num_tarefa(val_t, ato="trocar", campo="--tarefa")
            )
        if not mudanca:
            mudanca = montar_payload_trocar_insumo(stdin_texto)
        caminho, _ = _resolver_caminho_insumo(cliente, end.ref)
        resp = cliente.patch_por_caminho(
            caminho,
            {"operacao": "editar", **mudanca},
            pedido=pedido,
            passo=f"trocar insumo:{end.ref}",
        )
        dado = resp.dados if isinstance(resp.dados, Mapping) else {}
        chave = f"insumo:{dado.get('numero', end.ref)}"
        versao = str(dado.get("mudado_em") or "") or None
        campos_trocados = ", ".join(mudanca.keys())
        texto = f"{chave} · atualizado ({campos_trocados})\n"
        return ResultadoAto(
            texto=texto,
            json_payload=(
                envelope_json_escrita(
                    chave=chave,
                    classe="insumo",
                    forma="trocar",
                    versao=versao,
                    pedido=pedido,
                    alterou=resp.alterou,
                    avisos=avisos,
                    dado=dado,
                )
                if "--json" in bools
                else None
            ),
            avisos=list(avisos),
        )

    # Card: tenta parsear como card em fluxo; se o corpo tiver texto livre, confere se o card é ideia
    try:
        mudanca = montar_payload_trocar_card(stdin_texto, eh_ideia=False)
    except Recusa as rec:
        if rec.fatos.get("linha") is not None:
            info_ch = cliente.resolver_chave(end.ref).dados
            if isinstance(info_ch, Mapping) and str(info_ch.get("nivel") or "") == "ideia":
                mudanca = montar_payload_trocar_card(stdin_texto, eh_ideia=True)
            else:
                raise
        else:
            raise

    resp = cliente.patch_item(
        end.ref, {"operacao": "editar", **mudanca}, pedido=pedido, passo=f"trocar {end.ref}"
    )
    dado = resp.dados if isinstance(resp.dados, Mapping) else {}
    chave = str(dado.get("chave") or end.chave_canonica)
    versao = str(dado.get("mudado_em") or "") or None
    partes_m: list[str] = []
    for k, v in mudanca.items():
        if k == "campos" and isinstance(v, Mapping):
            partes_m.extend(v.keys())
        else:
            partes_m.append(k)
    texto = f"{chave} · atualizado ({', '.join(partes_m)})\n"
    return ResultadoAto(
        texto=texto,
        json_payload=(
            envelope_json_escrita(
                chave=chave,
                classe="card",
                forma="trocar",
                versao=versao,
                pedido=pedido,
                alterou=resp.alterou,
                avisos=avisos,
                dado=dado,
            )
            if "--json" in bools
            else None
        ),
        avisos=list(avisos),
    )


# --- 6. comentar ------------------------------------------------------------


def executar_comentar(
    cliente: ClienteRastreador,
    args: Sequence[str],
    stdin_texto: str,
    avisos: Sequence[str] = (),
) -> ResultadoAto:
    pos, vals, bools = _analisar_opcoes(
        "comentar",
        args,
        com_valor=frozenset({"--pedido"}),
        sem_valor=frozenset({"--json"}),
    )
    _garantir_posicionais("comentar", pos, 1, 1, "tarefas comentar <card> [--pedido <uuid>] [--json]")
    end = analisar_endereco(pos[0], aceitos=("card",), ato="comentar")
    if not stdin_texto or not stdin_texto.strip():
        raise Recusa(
            2,
            "argumento-ausente",
            onde=f"tarefas comentar {end.ref}",
            recebido="",
            regra="verbo:tarefas#comentar",
            cura="Envie o texto do comentário na entrada padrão.",
            proximo="tarefas comentar --help",
            fatos={"campo": "stdin"},
        )
    pedido = _resolver_pedido(vals, "comentar")
    resp = cliente.criar_comentario(end.ref, stdin_texto.strip(), pedido=pedido)
    dado = resp.dados if isinstance(resp.dados, Mapping) else {}
    chave = f"comentario:{dado.get('numero', '')}"
    versao = str(dado.get("criado_em") or "") or None
    card_ch = str(dado.get("card") or end.ref)
    texto = f"{chave} · gravado em {card_ch}\n"
    return ResultadoAto(
        texto=texto,
        json_payload=(
            envelope_json_escrita(
                chave=chave,
                classe="comentario",
                forma="comentar",
                versao=versao,
                pedido=pedido,
                alterou=resp.alterou,
                avisos=avisos,
                dado=dado,
            )
            if "--json" in bools
            else None
        ),
        avisos=list(avisos),
    )


# --- 7. mover ---------------------------------------------------------------


def _linha_chaves_movimento(rotulo: str, itens: Any) -> str | None:
    if not isinstance(itens, list) or not itens:
        return None
    chaves = [str(x.get("chave") if isinstance(x, Mapping) else x) for x in itens]
    return f"{rotulo}: {', '.join(chaves)}"


def _formatar_resultado_movimento(
    chave: str, dado: Mapping[str, Any], *, verbo_acao: str
) -> str:
    card = dado.get("card") if isinstance(dado.get("card"), Mapping) else dado
    chave_ef = str(card.get("chave") or chave)
    est = str(card.get("estado") or "")
    estagio = str(card.get("estagio") or "")
    est_txt = f"{est} ({estagio})" if estagio and estagio != est else est
    linhas = [f"{chave_ef} · {est_txt or verbo_acao}"]

    passagens = dado.get("passagens")
    if isinstance(passagens, list) and passagens:
        trilha = " -> ".join(str(p.get("para") or "") for p in passagens if isinstance(p, Mapping))
        if trilha:
            linhas.append(f"passagens: {trilha}")

    for rotulo, campo in (
        ("também andaram", "filhas_movidas"),
        ("ideias absorvidas", "ideias_absorvidas"),
    ):
        if linha := _linha_chaves_movimento(rotulo, dado.get(campo)):
            linhas.append(linha)

    com_apag = dado.get("comentarios_apagados")
    if isinstance(com_apag, int) and com_apag > 0:
        linhas.append(f"comentários apagados: {com_apag}")

    if linha := _linha_chaves_movimento("filhas abertas", dado.get("filhas_abertas")):
        linhas.append(linha)

    tarefas_ab = dado.get("tarefas_abertas")
    if tarefas_ab is None:
        tarefas_ab = dado.get("tasks_abertas")
    if linha := _linha_chaves_movimento("tarefas abertas", tarefas_ab):
        linhas.append(linha)

    rasc_esc = dado.get("rascunhos_em_escrita")
    if isinstance(rasc_esc, list) and rasc_esc:
        chaves_re = [
            f"insumo:{x.get('numero')}" if isinstance(x, Mapping) and x.get("numero") is not None else str(x)
            for x in rasc_esc
        ]
        linhas.append(f"rascunhos em escrita: {', '.join(chaves_re)}")

    tarefa_exec = dado.get("tarefa_em_execucao")
    if tarefa_exec is None:
        tarefa_exec = dado.get("task_em_execucao")
    if isinstance(tarefa_exec, Mapping) and tarefa_exec.get("chave"):
        linhas.append(f"próxima tarefa em execução: {tarefa_exec['chave']}")
    elif isinstance(tarefa_exec, str) and tarefa_exec:
        linhas.append(f"próxima tarefa em execução: {tarefa_exec}")

    com_q = str(card.get("com_quem_esta") or "").strip()
    if com_q and card.get("nivel") in ("tarefa", "task"):
        linhas.append(f"com quem está: {com_q}")

    pai = dado.get("pai")
    if isinstance(pai, Mapping) and pai.get("chave"):
        sit = str(pai.get("situacao") or "")
        if sit:
            linhas.append(f"pai {pai['chave']}: {sit}")

    return "\n".join(linhas) + "\n"


def executar_mover(
    cliente: ClienteRastreador,
    args: Sequence[str],
    stdin_texto: str,
    avisos: Sequence[str] = (),
) -> ResultadoAto:
    pos, vals, bools = _analisar_opcoes(
        "mover",
        args,
        com_valor=frozenset({"--pedido", "--com-quem-esta"}),
        sem_valor=frozenset({"--json"}),
    )
    _garantir_posicionais(
        "mover", pos, 2, 2, "tarefas mover <card|tarefa> <estado> [--com-quem-esta <quem>] [--pedido <uuid>] [--json]"
    )
    end = analisar_endereco(pos[0], aceitos=("card", "tarefa"), ato="mover")
    destino = pos[1].strip()
    pedido = _resolver_pedido(vals, "mover") if "--pedido" in vals else None

    if "--com-quem-esta" in vals and end.tipo != "tarefa":
        raise Recusa(
            2,
            "combinacao-invalida",
            onde="tarefas mover",
            recebido="--com-quem-esta",
            regra="verbo:tarefas#mover",
            cura="'--com-quem-esta' só se aplica ao mover tarefa.",
            proximo="tarefas mover --help",
            fatos={"opcoes": ["--com-quem-esta", end.tipo], "motivo_conflito": "'--com-quem-esta' só se aplica ao mover tarefa"},
        )

    corpo: dict[str, Any] = {"operacao": "mover", "estado": destino}
    if "--com-quem-esta" in vals:
        com = vals["--com-quem-esta"][0].strip()
        corpo["com_quem_esta"] = None if com.lower() == "null" else com
    if destino.lower() == "despriorizada":
        motivo_codigo, explicacao = analisar_documento_despriorizada(stdin_texto)
        if motivo_codigo:
            corpo["motivo_codigo"] = motivo_codigo
        if explicacao:
            corpo["motivo"] = explicacao
    elif stdin_texto and stdin_texto.strip():
        corpo["motivo"] = stdin_texto.strip()

    resp = cliente.patch_item(end.ref, corpo, pedido=pedido, passo=f"mover {end.ref} para {destino}")
    dado = resp.dados if isinstance(resp.dados, Mapping) else {}
    card = dado.get("card") if isinstance(dado.get("card"), Mapping) else dado
    chave = str(card.get("chave") or end.chave_canonica)
    versao = str(card.get("mudado_em") or "") or None
    texto = _formatar_resultado_movimento(chave, dado, verbo_acao="movido")
    return ResultadoAto(
        texto=texto,
        json_payload=(
            envelope_json_escrita(
                chave=chave,
                classe=end.classe,
                forma="mover",
                versao=versao,
                pedido=pedido,
                alterou=resp.alterou,
                avisos=avisos,
                dado=dado,
            )
            if "--json" in bools
            else None
        ),
        avisos=list(avisos),
    )


# --- 8. encerrar ------------------------------------------------------------


def executar_encerrar(
    cliente: ClienteRastreador,
    args: Sequence[str],
    stdin_texto: str,
    avisos: Sequence[str] = (),
) -> ResultadoAto:
    pos, vals, bools = _analisar_opcoes(
        "encerrar",
        args,
        com_valor=frozenset({"--pedido"}),
        sem_valor=frozenset({"--json"}),
    )
    _garantir_posicionais("encerrar", pos, 2, 2, "tarefas encerrar <card|tarefa|insumo> <estado> [--pedido <uuid>] [--json]")
    end = analisar_endereco(pos[0], aceitos=("card", "tarefa", "insumo"), ato="encerrar")
    destino = pos[1].strip().lower()

    if end.tipo == "insumo":
        if destino not in ("integrado", "descartado"):
            raise Recusa(
                2,
                "valor-fora-da-lista",
                onde=f"tarefas encerrar {end.chave_canonica}",
                recebido=destino,
                regra="verbo:tarefas#encerrar",
                cura=f"Estado '{destino}' inválido para rascunho. Aceitos: integrado, descartado.",
                proximo="tarefas encerrar --help",
                fatos={"campo": "estado", "valor": destino, "validos": "integrado, descartado"},
            )
        caminho, _ = _resolver_caminho_insumo(cliente, end.ref)
        if destino == "integrado":
            pedido = _resolver_pedido(vals, "encerrar")
            destinos = analisar_destinos_integracao(stdin_texto)
            resp = cliente.postar_por_caminho(
                f"{caminho}/integrar",
                {"destinos": destinos},
                pedido=pedido,
                passo=f"integrar insumo:{end.ref}",
            )
        else:
            pedido = _resolver_pedido(vals, "encerrar") if "--pedido" in vals else None
            motivo = stdin_texto.strip()
            resp = cliente.postar_por_caminho(
                f"{caminho}/descartar",
                {"motivo": motivo},
                pedido=pedido,
                passo=f"descartar insumo:{end.ref}",
            )
        dado = resp.dados if isinstance(resp.dados, Mapping) else {}
        chave = f"insumo:{dado.get('numero', end.ref)}"
        versao = str(dado.get("mudado_em") or "") or None
        linhas = [f"{chave} · {dado.get('estado', destino)}"]
        for d in dado.get("destinos") or []:
            if isinstance(d, Mapping) and d.get("a_nascer"):
                linhas.append(f"destino a nascer: {d.get('chave')}")
        texto = "\n".join(linhas) + "\n"
        return ResultadoAto(
            texto=texto,
            json_payload=(
                envelope_json_escrita(
                    chave=chave,
                    classe="insumo",
                    forma="encerrar",
                    versao=versao,
                    pedido=pedido,
                    alterou=resp.alterou,
                    avisos=avisos,
                    dado=dado,
                )
                if "--json" in bools
                else None
            ),
            avisos=list(avisos),
        )

    # Card ou tarefa
    pedido = _resolver_pedido(vals, "encerrar") if "--pedido" in vals else None
    corpo: dict[str, Any] = {"operacao": "encerrar", "estado": destino}
    if stdin_texto and stdin_texto.strip():
        corpo["motivo"] = stdin_texto.strip()
    resp = cliente.patch_item(end.ref, corpo, pedido=pedido, passo=f"encerrar {end.ref} em {destino}")
    dado = resp.dados if isinstance(resp.dados, Mapping) else {}
    card = dado.get("card") if isinstance(dado.get("card"), Mapping) else dado
    chave = str(card.get("chave") or end.chave_canonica)
    versao = str(card.get("mudado_em") or "") or None
    texto = _formatar_resultado_movimento(chave, dado, verbo_acao=destino)
    return ResultadoAto(
        texto=texto,
        json_payload=(
            envelope_json_escrita(
                chave=chave,
                classe=end.classe,
                forma="encerrar",
                versao=versao,
                pedido=pedido,
                alterou=resp.alterou,
                avisos=avisos,
                dado=dado,
            )
            if "--json" in bools
            else None
        ),
        avisos=list(avisos),
    )


# --- 9. apagar --------------------------------------------------------------


def executar_apagar(
    cliente: ClienteRastreador,
    args: Sequence[str],
    avisos: Sequence[str] = (),
) -> ResultadoAto:
    pos, vals, bools = _analisar_opcoes(
        "apagar",
        args,
        com_valor=frozenset({"--pedido"}),
        sem_valor=frozenset({"--json"}),
    )
    _garantir_posicionais("apagar", pos, 1, 1, "tarefas apagar insumo:<n> [--json]")
    end = analisar_endereco(pos[0], aceitos=("insumo",), ato="apagar")
    pedido = _resolver_pedido(vals, "apagar") if "--pedido" in vals else None

    caminho, _ = _resolver_caminho_insumo(cliente, end.ref)
    antes_resp = cliente.obter_por_caminho(caminho, passo=f"ler insumo:{end.ref} antes de apagar")
    antes = antes_resp.dados if isinstance(antes_resp.dados, Mapping) else {}
    resp_del = cliente.apagar_por_caminho(caminho, passo=f"apagar insumo:{end.ref}")

    chave = f"insumo:{antes.get('numero', end.ref)}"
    titulo = str(antes.get("titulo") or "")
    estado = str(antes.get("estado") or "")
    destinos_raw = antes.get("destinos") or []
    destinos_chaves = [
        str(d.get("chave") if isinstance(d, Mapping) else d)
        for d in destinos_raw
        if d
    ]

    linhas = [f"{chave} · apagado ({estado}) · {titulo}".strip(" ·")]
    if destinos_chaves:
        linhas.append(f"destinos que perderam o ponteiro: {', '.join(destinos_chaves)}")
    texto = "\n".join(linhas) + "\n"
    dado_resumo = {
        "chave": chave,
        "card": antes.get("card"),
        "titulo": titulo,
        "estado_anterior": estado,
        "destinos_afetados": destinos_chaves,
    }
    return ResultadoAto(
        texto=texto,
        json_payload=(
            envelope_json_escrita(
                chave=chave,
                classe="insumo",
                forma="apagar",
                versao=str(antes.get("mudado_em") or "") or None,
                pedido=pedido,
                alterou=resp_del.alterou,
                avisos=avisos,
                dado=dado_resumo,
            )
            if "--json" in bools
            else None
        ),
        avisos=list(avisos),
    )


# --- 10. bloquear -----------------------------------------------------------


def executar_bloquear(
    cliente: ClienteRastreador,
    args: Sequence[str],
    avisos: Sequence[str] = (),
) -> ResultadoAto:
    pos, vals, bools = _analisar_opcoes(
        "bloquear",
        args,
        com_valor=frozenset({"--pedido"}),
        sem_valor=frozenset({"--json"}),
    )
    _garantir_posicionais("bloquear", pos, 2, 2, "tarefas bloquear <bloqueador> <bloqueado> [--json]")
    bloq = analisar_endereco(pos[0], aceitos=("card",), ato="bloquear")
    alvo = analisar_endereco(pos[1], aceitos=("card",), ato="bloquear")
    pedido = _resolver_pedido(vals, "bloquear") if "--pedido" in vals else None

    resp = cliente.bloquear(bloq.ref, alvo.ref)
    dado = resp.dados if isinstance(resp.dados, Mapping) else {}
    ch_bloq = str((dado.get("bloqueador") or {}).get("chave") or bloq.ref) if isinstance(dado.get("bloqueador"), Mapping) else bloq.ref
    ch_alvo = str((dado.get("bloqueado") or {}).get("chave") or alvo.ref) if isinstance(dado.get("bloqueado"), Mapping) else alvo.ref
    linhas = [f"{ch_bloq} · bloqueia {ch_alvo}"]
    fila = dado.get("fila")
    if isinstance(fila, list) and fila:
        pares = [f"{f.get('card')} espera {f.get('espera_por')}" for f in fila if isinstance(f, Mapping)]
        if pares:
            linhas.append(f"fila: {'; '.join(pares)}")
    texto = "\n".join(linhas) + "\n"
    return ResultadoAto(
        texto=texto,
        json_payload=(
            envelope_json_escrita(
                chave=ch_alvo,
                classe="card",
                forma="bloquear",
                versao=None,
                pedido=pedido,
                alterou=resp.alterou,
                avisos=avisos,
                dado=dado,
            )
            if "--json" in bools
            else None
        ),
        avisos=list(avisos),
    )


# --- 11. desbloquear --------------------------------------------------------


def executar_desbloquear(
    cliente: ClienteRastreador,
    args: Sequence[str],
    avisos: Sequence[str] = (),
) -> ResultadoAto:
    pos, vals, bools = _analisar_opcoes(
        "desbloquear",
        args,
        com_valor=frozenset({"--pedido"}),
        sem_valor=frozenset({"--json"}),
    )
    _garantir_posicionais("desbloquear", pos, 2, 2, "tarefas desbloquear <bloqueador> <bloqueado> [--json]")
    bloq = analisar_endereco(pos[0], aceitos=("card",), ato="desbloquear")
    alvo = analisar_endereco(pos[1], aceitos=("card",), ato="desbloquear")
    pedido = _resolver_pedido(vals, "desbloquear") if "--pedido" in vals else None

    resp_del = cliente.desbloquear(bloq.ref, alvo.ref)
    avisos_out = list(avisos)
    dado_card: dict[str, Any] = {"chave": alvo.ref}
    restantes: list[str] | None = None

    try:
        resp_pos = cliente.obter_item(alvo.ref, campos="chave,titulo,bloqueado_por")
        if isinstance(resp_pos.dados, Mapping):
            dado_card = dict(resp_pos.dados)
            bp = dado_card.get("bloqueado_por")
            if isinstance(bp, list):
                restantes = [str(x.get("chave") if isinstance(x, Mapping) else x) for x in bp]
    except ErroAPI as exc:
        avisos_out.append(
            f"bloqueio retirado, mas não foi possível ler os bloqueios restantes de {alvo.ref} ({exc.codigo})"
        )

    chave_alvo = str(dado_card.get("chave") or alvo.ref)
    linhas = [f"{chave_alvo} · desbloqueado de {bloq.ref}"]
    if restantes is not None:
        if restantes:
            linhas.append(f"ainda espera por: {', '.join(restantes)}")
        else:
            linhas.append("sem outros bloqueios")
    texto = "\n".join(linhas) + "\n"
    return ResultadoAto(
        texto=texto,
        json_payload=(
            envelope_json_escrita(
                chave=chave_alvo,
                classe="card",
                forma="desbloquear",
                versao=None,
                pedido=pedido,
                alterou=resp_del.alterou,
                avisos=avisos_out,
                dado=dado_card,
            )
            if "--json" in bools
            else None
        ),
        avisos=avisos_out,
    )


# --- 12. ordenar ------------------------------------------------------------


def executar_ordenar(
    cliente: ClienteRastreador,
    args: Sequence[str],
    avisos: Sequence[str] = (),
) -> ResultadoAto:
    pos, vals, bools = _analisar_opcoes(
        "ordenar",
        args,
        com_valor=frozenset({"--pedido"}),
        sem_valor=frozenset({"--json"}),
    )
    _garantir_posicionais("ordenar", pos, 3, 3, "tarefas ordenar <card> antes|depois <outro> [--json]")
    card = analisar_endereco(pos[0], aceitos=("card",), ato="ordenar")
    direcao = pos[1].strip().lower()
    if direcao not in ("antes", "depois"):
        raise Recusa(
            2,
            "valor-fora-da-lista",
            onde="tarefas ordenar",
            recebido=pos[1],
            regra="verbo:tarefas#ordenar",
            cura="Use 'antes' ou 'depois' entre os dois cards (ex.: tarefas ordenar 5231 antes 5228).",
            proximo="tarefas ordenar --help",
            fatos={"campo": "posicao", "valor": pos[1], "validos": "antes, depois"},
        )
    outro = analisar_endereco(pos[2], aceitos=("card",), ato="ordenar")
    pedido = _resolver_pedido(vals, "ordenar") if "--pedido" in vals else None
    corpo = {"antes_de": outro.ref} if direcao == "antes" else {"depois_de": outro.ref}

    resp = cliente.ordenar(card.ref, corpo)
    dado = resp.dados if isinstance(resp.dados, Mapping) else {}
    card_dado = dado.get("card") if isinstance(dado.get("card"), Mapping) else {}
    chave = str(card_dado.get("chave") or card.ref)
    antes_v = dado.get("antes")
    depois_v = dado.get("depois")
    ch_antes = str(antes_v.get("chave")) if isinstance(antes_v, Mapping) and antes_v.get("chave") else "início"
    ch_depois = str(depois_v.get("chave")) if isinstance(depois_v, Mapping) and depois_v.get("chave") else "fim"

    linhas = [
        f"{chave} · ordenado {direcao} de {outro.ref}",
        f"vizinhos: antes={ch_antes}, depois={ch_depois}",
    ]
    texto = "\n".join(linhas) + "\n"
    return ResultadoAto(
        texto=texto,
        json_payload=(
            envelope_json_escrita(
                chave=chave,
                classe="card",
                forma="ordenar",
                versao=str(card_dado.get("mudado_em") or "") or None,
                pedido=pedido,
                alterou=resp.alterou,
                avisos=avisos,
                dado=dado,
            )
            if "--json" in bools
            else None
        ),
        avisos=list(avisos),
    )
