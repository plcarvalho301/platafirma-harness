"""Projeção da pauta da sessão em cinco blocos e roteamento do chapéu para `bin/expediente` (#pe-2099).

Espelha o contrato canônico de `platafirma-porta@lib/abertura/pauta.py` sobre os tipos locais
de `lib/cliente_io/lousa.py`, para que `expediente ler` (e o fallback de `expediente abrir`)
devolva os cinco blocos fixos (foco com processo do topo, estado vigente por substituição,
sinais de chão movido, ponteiros sob demanda e lembretes/periferia) ao lado do roteamento
do chapéu, sem depender de import cruzado com `platafirma-porta`.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any

from cliente_io.lousa import TETO_CORPO_TOKENS, ItemDeTrabalho
from tokenizador import medir_tokens

_RE_CARD = re.compile(r"(?:card\s+#?|#)(\d+)\b", re.IGNORECASE)
_RE_CRITERIO = re.compile(
    r"^(?:crit[eé]rio de fecho|fecha quando)\s*:\s*(.+)$",
    re.IGNORECASE | re.MULTILINE,
)
_RE_PONTEIRO_CHAVE = re.compile(
    r"\b(?:referencia|shape|distribuicao|missao|procedimento|exploracao|retorno):[a-z0-9_.:-]+\b",
    re.IGNORECASE,
)
_RE_PONTEIRO_INSUMO = re.compile(r"\binsumo\s+#?\d+\b", re.IGNORECASE)
_RELACOES_REVISAO = frozenset({"atualiza", "corrige", "retrata"})
_REF_TURNO = "turno do dono: por referência (já está na janela)"


def _sem_acento(texto: str) -> str:
    nfd = unicodedata.normalize("NFD", texto or "")
    return "".join(c for c in nfd if unicodedata.category(c) != "Mn").casefold().strip()


def montar_roteamento_chapeu(
    *,
    pedido: str | None,
    vestido: str | None,
) -> dict[str, Any] | None:
    """Monta o bloco `roteamento_chapeu` ao lado dos cinco blocos da pauta."""
    pedido_limpo = (pedido or "").strip() or None
    vestido_limpo = (vestido or "").strip() or None
    if pedido_limpo is None and vestido_limpo is None:
        return None
    roteamento: dict[str, Any] = {
        "pedido": pedido_limpo,
        "vestido": vestido_limpo,
        "casou": vestido_limpo is not None,
    }
    if vestido_limpo is None:
        roteamento["aviso"] = f"chapéu «{pedido_limpo}» não casou: sessão aberta sem chapéu"
    return roteamento


def _linha_roteamento_chapeu(roteamento: Mapping[str, Any] | None) -> str | None:
    if not isinstance(roteamento, Mapping):
        return None
    if roteamento.get("vestido"):
        return f"chapéu vestido: {roteamento['vestido']}"
    aviso = str(roteamento.get("aviso") or "").strip()
    return aviso or None


def _extrair_pilha(estado_sessao: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(estado_sessao, Mapping):
        return []
    bruta = estado_sessao.get("pilha_processos")
    if not isinstance(bruta, list) or not bruta:
        bruta = estado_sessao.get("pilha")
    if not isinstance(bruta, list):
        return []
    return [dict(n) for n in bruta if isinstance(n, Mapping)]


def _extrair_card_foco(
    estado_sessao: Mapping[str, Any] | None,
    pergunta: str,
    em_curso: Sequence[ItemDeTrabalho],
) -> tuple[str | None, str | None]:
    if isinstance(estado_sessao, Mapping):
        foco = estado_sessao.get("foco")
        if isinstance(foco, Mapping) and foco.get("card"):
            return str(foco["card"]).strip().lstrip("#"), str(foco.get("origem") or "sessao")
    casou = _RE_CARD.search(pergunta or "")
    if casou:
        return casou.group(1), "pergunta"
    for item in em_curso:
        if item.card:
            return str(item.card).strip().lstrip("#"), "lousa"
    return None, None


def _item_do_foco(
    card_foco: str | None,
    estado_sessao: Mapping[str, Any] | None,
    itens_trabalho: Sequence[ItemDeTrabalho],
) -> ItemDeTrabalho | None:
    if card_foco:
        for item in itens_trabalho:
            if item.card and str(item.card).strip().lstrip("#") == card_foco:
                return item
        return None
    if isinstance(estado_sessao, Mapping):
        foco = estado_sessao.get("foco")
        if isinstance(foco, Mapping):
            trab = str(foco.get("trabalho") or "").strip()
            if trab:
                for item in itens_trabalho:
                    if item.chave == trab:
                        return item
    for item in itens_trabalho:
        if item.situacao == "em_curso":
            return item
    return None


def _criterio_de_fecho(item: ItemDeTrabalho | None) -> str | None:
    if item is None:
        return None
    if item.criterio_fecho:
        return item.criterio_fecho.strip()
    if not item.corpo:
        return None
    achado = _RE_CRITERIO.search(item.corpo)
    return achado.group(1).strip() if achado else None


def _extrair_sangria(item_foco: ItemDeTrabalho | None) -> dict[str, Any] | None:
    if item_foco is None or item_foco.sangria is None:
        return None
    dado = item_foco.sangria.como_dict()
    foco_txt = str(dado.get("foco") or "").strip()
    proxima_txt = str(dado.get("proxima_jogada") or "").strip()
    decisoes = [str(d).strip() for d in (dado.get("decisoes_firmadas") or ()) if str(d).strip()]
    descartados = [
        {"caminho": str(c.get("caminho") or "").strip(), "motivo": str(c.get("motivo") or "").strip()}
        for c in (dado.get("caminhos_descartados") or ())
        if isinstance(c, Mapping) and str(c.get("caminho") or "").strip() and str(c.get("motivo") or "").strip()
    ]
    ponteiros = [str(p).strip() for p in (dado.get("ponteiros_ativos") or ()) if str(p).strip()]
    if not any((foco_txt, decisoes, descartados, ponteiros, proxima_txt)):
        return None
    saida: dict[str, Any] = {
        "foco": foco_txt,
        "decisoes_firmadas": decisoes,
        "caminhos_descartados": descartados,
        "ponteiros_ativos": ponteiros,
        "proxima_jogada": proxima_txt,
    }
    if dado.get("sessao_id"):
        saida["sessao_id"] = str(dado["sessao_id"]).strip()
    if dado.get("gravada_em"):
        saida["gravada_em"] = str(dado["gravada_em"]).strip()
    return saida


def _formatar_pilha_foco(
    pilha: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[str]]:
    if not pilha:
        return None, [], []
    topo = pilha[-1]
    proc_ativo: dict[str, Any] = {
        "chave": topo.get("chave"),
        "classe": topo.get("classe"),
        "estagio": topo.get("estagio"),
        "card": topo.get("card"),
        "entregue": bool(topo.get("entregue")),
    }
    if not topo.get("entregue") and topo.get("texto"):
        proc_ativo["texto"] = topo["texto"]
    linhas = [f"- processo ativo: {topo.get('chave')} ({topo.get('estagio') or 'em curso'})"]
    if proc_ativo.get("texto"):
        linhas.append(str(proc_ativo["texto"]))
    suspensos: list[dict[str, Any]] = []
    for nivel in pilha[:-1]:
        mold = {
            "chave": nivel.get("chave"),
            "estagio": nivel.get("estagio"),
            "card": nivel.get("card"),
            "suspenso": True,
        }
        suspensos.append(mold)
        linhas.append(f"- [suspenso] {mold['chave']} ({mold['estagio'] or 'suspenso'})")
    return proc_ativo, suspensos, linhas


def _linhas_sangria_foco(sangria: Mapping[str, Any], *, proxima_ja_exibida: str) -> list[str]:
    cab = "- retomada da fita anterior"
    if sangria.get("sessao_id"):
        cab = f"{cab} (sessão {sangria['sessao_id']})"
    linhas = [cab]
    if sangria.get("foco"):
        linhas.append(f"- ponto atual: {sangria['foco']}")
    decisoes = sangria.get("decisoes_firmadas") or ()
    if decisoes:
        linhas.append("- decisões firmadas: " + "; ".join(str(d) for d in decisoes))
    descartados = sangria.get("caminhos_descartados") or ()
    if descartados:
        itens_desc = "; ".join(
            f"{c['caminho']} ({c['motivo']})"
            for c in descartados
            if isinstance(c, Mapping) and c.get("caminho") and c.get("motivo")
        )
        if itens_desc:
            linhas.append(f"- caminhos descartados: {itens_desc}")
    proxima_sangria = str(sangria.get("proxima_jogada") or "").strip()
    if proxima_sangria and proxima_sangria != proxima_ja_exibida:
        linhas.append(f"- próxima jogada (sangria): {proxima_sangria}")
    return linhas


def _bloco_foco(
    *,
    card_foco: str | None,
    origem_foco: str | None,
    item_foco: ItemDeTrabalho | None,
    pilha: Sequence[Mapping[str, Any]],
    sangria: Mapping[str, Any] | None,
    lousa_erro: str | None,
) -> tuple[dict[str, Any], list[str]]:
    proxima_item = (item_foco.proxima_jogada or "").strip() if item_foco else ""
    proxima_ef = proxima_item or (str(sangria.get("proxima_jogada") or "").strip() if sangria else "")
    criterio = _criterio_de_fecho(item_foco)
    bloco: dict[str, Any] = {
        "card": card_foco,
        "origem": origem_foco,
        "trabalho": item_foco.chave if item_foco else (f"card:{card_foco}" if card_foco else None),
        "estagio": item_foco.estagio if item_foco else None,
        "proxima_jogada": proxima_ef or None,
        "criterio_fecho": criterio,
        "processo_ativo": None,
        "pilha_suspensa": [],
    }
    linhas = ["## 1. Foco e critério de fecho"]
    if card_foco:
        linhas.append(f"- foco: card #{card_foco} (origem: {origem_foco})")
    elif item_foco:
        linhas.append(f"- foco: {item_foco.chave}")
    if item_foco:
        if item_foco.estagio:
            linhas.append(f"- estágio: {item_foco.estagio}")
        if proxima_ef:
            linhas.append(f"- próxima jogada: {proxima_ef}")
        if criterio:
            linhas.append(f"- critério de fecho: {criterio}")
    if sangria:
        bloco["sangria"] = dict(sangria)
        linhas.extend(_linhas_sangria_foco(sangria, proxima_ja_exibida=proxima_ef))
    proc_ativo, suspensos, linhas_pilha = _formatar_pilha_foco(pilha)
    if proc_ativo is not None:
        bloco["processo_ativo"] = proc_ativo
        bloco["pilha_suspensa"] = suspensos
        linhas.extend(linhas_pilha)
    if len(linhas) == 1:
        motivo = lousa_erro or "sem foco nem processo ativo"
        bloco["motivo_vazio"] = motivo
        linhas.append(f"- vazio ({motivo})")
    return bloco, linhas


def _normalizar_afirmacao(af: Any) -> dict[str, str] | None:
    if isinstance(af, Mapping):
        dado: Mapping[str, Any] = af
    elif callable(getattr(af, "como_dict", None)):
        bruto = af.como_dict()
        if not isinstance(bruto, Mapping):
            return None
        dado = bruto
    else:
        return None
    return {
        "id": str(dado.get("id") or "").strip(),
        "assunto": str(dado.get("assunto") or "").strip(),
        "texto": str(dado.get("enunciado") or dado.get("texto") or dado.get("valor") or "").strip(),
        "responde_a": str(dado.get("responde_a") or "").strip(),
        "relacao": _sem_acento(str(dado.get("relacao") or "")),
    }


def _filtrar_afirmacoes_com_id(itens: Sequence[Mapping[str, str]]) -> list[str]:
    retratadas = {
        item["responde_a"]
        for item in itens
        if item["relacao"] == "retrata" and item["responde_a"]
    }
    superadas = {
        item["responde_a"]
        for item in itens
        if item["responde_a"]
        and item["relacao"] in _RELACOES_REVISAO
        and item["id"] not in retratadas
    }
    vigentes: list[str] = []
    for item in itens:
        if item["relacao"] == "retrata" or (item["id"] and item["id"] in superadas):
            continue
        if not item["texto"]:
            continue
        assunto = item["assunto"]
        vigentes.append(f"{assunto}: {item['texto']}" if assunto else item["texto"])
    return vigentes


def _resolver_afirmacoes_vigentes(
    item_foco: ItemDeTrabalho | None,
    estado_sessao: Mapping[str, Any] | None,
) -> list[str]:
    brutas: list[Any] = []
    if item_foco is not None:
        brutas.extend(item_foco.afirmacoes or ())
    if isinstance(estado_sessao, Mapping) and isinstance(estado_sessao.get("afirmacoes"), list):
        brutas.extend(estado_sessao["afirmacoes"])

    com_id: list[dict[str, str]] = []
    por_assunto: dict[str, str | None] = {}
    soltas: list[str] = []
    for af in brutas:
        if isinstance(af, str) and af.strip():
            soltas.append(af.strip())
            continue
        norm = _normalizar_afirmacao(af)
        if norm is None:
            continue
        if norm["id"] or norm["responde_a"]:
            com_id.append(norm)
            continue
        assunto = norm["assunto"]
        if assunto:
            if norm["relacao"] == "retrata":
                por_assunto[assunto] = None
            elif norm["texto"]:
                por_assunto[assunto] = f"{assunto}: {norm['texto']}"
        elif norm["texto"] and norm["relacao"] != "retrata":
            soltas.append(norm["texto"])

    vigentes = _filtrar_afirmacoes_com_id(com_id)
    vigentes.extend(v for v in por_assunto.values() if v)
    vigentes.extend(soltas)
    return vigentes


def _coletar_sinais(
    item_foco: ItemDeTrabalho | None,
    estado_sessao: Mapping[str, Any] | None,
) -> list[str]:
    sinais: list[str] = []
    if isinstance(estado_sessao, Mapping):
        for s in estado_sessao.get("sinais") or ():
            txt = str(s).strip()
            if txt and txt not in sinais:
                sinais.append(txt)
    if item_foco is not None:
        for s in item_foco.sinais_chao_movido or ():
            txt = str(s).strip()
            if txt and txt not in sinais:
                sinais.append(txt)
    return sinais


def _ponteiros_do_estado(estado_sessao: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(estado_sessao, Mapping):
        return []
    saida: list[str] = []
    alcas = estado_sessao.get("alcas")
    if isinstance(alcas, Mapping):
        for k, v in alcas.items():
            txt = f"{k}: {v}" if v else str(k)
            if txt.strip():
                saida.append(txt.strip())
    elif isinstance(alcas, (list, tuple)):
        saida.extend(str(item).strip() for item in alcas if str(item).strip())
    ponteiros = estado_sessao.get("ponteiros")
    if isinstance(ponteiros, (list, tuple)):
        saida.extend(str(item).strip() for item in ponteiros if str(item).strip())
    return saida


def _ponteiros_do_foco(
    item_foco: ItemDeTrabalho | None,
    sangria: Mapping[str, Any] | None,
) -> list[str]:
    if item_foco is None:
        return []
    itens: list[str] = []
    if item_foco.corpo:
        tokens = medir_tokens(item_foco.corpo).tokens
        itens.append(f"lousa:{item_foco.chave} (corpo: {tokens}/{TETO_CORPO_TOKENS} tokens)")
        itens.extend(_RE_PONTEIRO_CHAVE.findall(item_foco.corpo))
        itens.extend(_RE_PONTEIRO_INSUMO.findall(item_foco.corpo))
    itens.extend(str(p).strip() for p in (item_foco.ponteiros or ()) if str(p).strip())
    if isinstance(sangria, Mapping):
        itens.extend(str(p).strip() for p in (sangria.get("ponteiros_ativos") or ()) if str(p).strip())
    return itens


def _coletar_ponteiros(
    item_foco: ItemDeTrabalho | None,
    estado_sessao: Mapping[str, Any] | None,
    pilha: Sequence[Mapping[str, Any]],
    sangria: Mapping[str, Any] | None,
) -> list[str]:
    brutos: list[str] = []
    if pilha:
        topo = pilha[-1]
        if topo.get("entregue") and topo.get("chave"):
            brutos.append(f"processo: {topo['chave']}")
        if topo.get("documento"):
            brutos.append(str(topo["documento"]))
    brutos.extend(_ponteiros_do_estado(estado_sessao))
    brutos.extend(_ponteiros_do_foco(item_foco, sangria))
    ponteiros: list[str] = []
    for bruto in brutos:
        limpo = bruto.strip()
        if limpo and limpo not in ponteiros:
            ponteiros.append(limpo)
    return ponteiros


def _bloco_lista_simples(
    titulo: str,
    itens: Sequence[str],
    motivo_vazio: str,
) -> tuple[dict[str, Any], list[str]]:
    linhas = [titulo]
    if itens:
        linhas.extend(f"- {item}" for item in itens)
        return {"itens": list(itens)}, linhas
    linhas.append(f"- vazio ({motivo_vazio})")
    return {"itens": [], "motivo_vazio": motivo_vazio}, linhas


def _guardado_como_dict(item: ItemDeTrabalho) -> dict[str, Any]:
    d: dict[str, Any] = {
        "trabalho": item.proxima_jogada or item.chave,
        "chave": item.chave,
    }
    if item.card:
        d["card"] = item.card
    if item.chapeu:
        d["chapeu"] = item.chapeu
    if item.estagio:
        d["estagio"] = item.estagio
    if item.proxima_jogada:
        d["proxima_jogada"] = item.proxima_jogada
    if item.ocasiao is not None:
        if item.ocasiao.card:
            d["ocasiao_card"] = item.ocasiao.card
        if item.ocasiao.pedido:
            d["ocasiao_pedido"] = item.ocasiao.pedido
        if item.ocasiao.chapeu:
            d["ocasiao_chapeu"] = item.ocasiao.chapeu
    return d


def _linha_guardado(item: ItemDeTrabalho) -> str:
    resumo = item.proxima_jogada or item.estagio or item.chave
    return f"{item.chave}: {resumo}" if resumo != item.chave else item.chave


def _guardado_na_ocasiao(item: ItemDeTrabalho, chapeu: str | None) -> bool:
    chapeu_item = (item.ocasiao.chapeu if item.ocasiao else None) or item.chapeu
    return bool(chapeu and chapeu_item and _sem_acento(chapeu) == _sem_acento(chapeu_item))


def _bloco_lembretes(
    *,
    guardados: Sequence[ItemDeTrabalho],
    em_curso: Sequence[ItemDeTrabalho],
    item_foco: ItemDeTrabalho | None,
    chapeu: str | None,
    lousa_erro: str | None,
) -> tuple[dict[str, Any], list[str], list[dict[str, Any]], int, int]:
    linhas = ["## 5. Lembretes e periferia"]
    if lousa_erro:
        resumo = f"lousa: não foi possível ler ({lousa_erro})"
        linhas.append(f"- {resumo}")
        bloco_err: dict[str, Any] = {
            "disparados": [],
            "total_guardados": 0,
            "fora_da_ocasiao": 0,
            "resumo": resumo,
        }
        return bloco_err, linhas, [], 0, 0

    visiveis = [g for g in guardados if _guardado_na_ocasiao(g, chapeu)]
    total = len(guardados)
    fora = total - len(visiveis)
    if total == 0:
        resumo = "lousa: 0 guardados"
    elif fora > 0 and visiveis:
        resumo = f"lousa: {total} guardado(s) ({len(visiveis)} na ocasião, {fora} fora da ocasião)"
    elif fora > 0:
        resumo = f"lousa: {total} guardado(s) ({fora} fora da ocasião)"
    else:
        resumo = f"lousa: {total} guardado(s)"
    linhas.append(f"- {resumo}")
    for g in visiveis:
        linhas.append(f"- {_linha_guardado(g)}")

    disparados_fmt = [_guardado_como_dict(g) for g in visiveis]
    bloco: dict[str, Any] = {
        "disparados": disparados_fmt,
        "total_guardados": total,
        "fora_da_ocasiao": fora,
        "resumo": resumo,
    }
    fora_do_foco = [i.chave for i in em_curso if item_foco is None or i.chave != item_foco.chave]
    if fora_do_foco:
        bloco["em_curso_fora_do_foco"] = fora_do_foco
        linhas.append("- em curso fora do foco (fila ler lousa <chave>): " + ", ".join(fora_do_foco))
    return bloco, linhas, disparados_fmt, total, fora


def projetar_pauta_sessao(
    trabalhos: Sequence[ItemDeTrabalho],
    *,
    estado_sessao: Mapping[str, Any] | None = None,
    chapeu: str | None = None,
    chapeu_pedido: str | None = None,
    pergunta: str = "",
    lousa_erro: str | None = None,
) -> dict[str, Any]:
    """Projeta a pauta nos cinco blocos fixos ao lado do roteamento do chapéu."""
    em_curso = [i for i in trabalhos if i.situacao == "em_curso"]
    guardados = [i for i in trabalhos if i.situacao == "guardado"]
    pilha = _extrair_pilha(estado_sessao)

    card_foco, origem_foco = _extrair_card_foco(estado_sessao, pergunta, em_curso)
    item_foco = _item_do_foco(card_foco, estado_sessao, trabalhos)
    sangria = _extrair_sangria(item_foco)

    bloco_foco, linhas_foco = _bloco_foco(
        card_foco=card_foco,
        origem_foco=origem_foco,
        item_foco=item_foco,
        pilha=pilha,
        sangria=sangria,
        lousa_erro=lousa_erro,
    )
    afirmacoes = _resolver_afirmacoes_vigentes(item_foco, estado_sessao)
    bloco_estado, linhas_estado = _bloco_lista_simples(
        "## 2. Estado vigente",
        afirmacoes,
        lousa_erro or "sem afirmações vigentes para o foco",
    )
    sinais = _coletar_sinais(item_foco, estado_sessao)
    bloco_sinais, linhas_sinais = _bloco_lista_simples(
        "## 3. Sinais de chão movido",
        sinais,
        "nenhum sinal de chão movido",
    )
    ponteiros = _coletar_ponteiros(item_foco, estado_sessao, pilha, sangria)
    bloco_ponteiros, linhas_ponteiros = _bloco_lista_simples(
        "## 4. Ponteiros sob demanda",
        ponteiros,
        lousa_erro or "sem ponteiros sob demanda",
    )
    bloco_lembretes, linhas_lembretes, disparados_fmt, total_guardados, fora_ocasiao = _bloco_lembretes(
        guardados=guardados,
        em_curso=em_curso,
        item_foco=item_foco,
        chapeu=chapeu,
        lousa_erro=lousa_erro,
    )

    roteamento = montar_roteamento_chapeu(pedido=chapeu_pedido or chapeu, vestido=chapeu)
    linha_chapeu = _linha_roteamento_chapeu(roteamento)
    linhas = [
        _REF_TURNO,
        *([linha_chapeu] if linha_chapeu else []),
        *linhas_foco,
        *linhas_estado,
        *linhas_sinais,
        *linhas_ponteiros,
        *linhas_lembretes,
    ]
    saida: dict[str, Any] = {
        "turno": _REF_TURNO,
        "guardados": disparados_fmt,
        "total_guardados": total_guardados,
        "fora_da_ocasiao": fora_ocasiao,
        "blocos": {
            "foco": bloco_foco,
            "estado_vigente": bloco_estado,
            "sinais_chao_movido": bloco_sinais,
            "ponteiros": bloco_ponteiros,
            "lembretes": bloco_lembretes,
        },
        "conteudo": "\n".join(linhas),
    }
    if lousa_erro:
        saida["lousa_erro"] = lousa_erro
    if roteamento:
        saida["roteamento_chapeu"] = roteamento
    return saida
