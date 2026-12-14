"""Projeção da pauta da sessão nas quatro partes declaradas para `bin/expediente` (shape:pauta; #5024).

Espelha o contrato canônico de `platafirma-porta@lib/abertura/pauta.py` sobre os tipos locais
de `lib/cliente_io/lousa.py`, para que `expediente ler` (e o fallback de `expediente abrir`)
devolva apenas foco do turno, processo engatado, nome do chapéu e ponteiros e notas do item
em foco, sem depender de import cruzado com `platafirma-porta`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from cliente_io.lousa import ItemDeTrabalho

_RE_CARD = re.compile(r"(?:card\s+#?|#)(\d+)\b", re.IGNORECASE)
_RE_PONTEIRO_CHAVE = re.compile(
    r"\b(?:referencia|shape|distribuicao|missao|procedimento|exploracao|retorno):[a-z0-9_.:-]+\b",
    re.IGNORECASE,
)
_RE_PONTEIRO_INSUMO = re.compile(r"\binsumo\s+#?\d+\b", re.IGNORECASE)
_REF_TURNO = "turno do dono: por referência (já está na janela)"


def _dedup(itens: Sequence[str]) -> list[str]:
    vistos: list[str] = []
    for item in itens:
        limpo = str(item).strip()
        if limpo and limpo not in vistos:
            vistos.append(limpo)
    return vistos


def montar_roteamento_chapeu(
    *,
    pedido: str | None,
    vestido: str | None,
) -> dict[str, Any] | None:
    """Monta o bloco `roteamento_chapeu` ao lado dos blocos da pauta."""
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
) -> tuple[str | None, str | None]:
    if isinstance(estado_sessao, Mapping):
        foco = estado_sessao.get("foco")
        if isinstance(foco, Mapping) and foco.get("card"):
            return str(foco["card"]).strip().lstrip("#"), str(foco.get("origem") or "sessao")
    casou = _RE_CARD.search(pergunta or "")
    if casou:
        return casou.group(1), "pergunta"
    return None, None


def _item_do_foco(
    card_foco: str | None,
    itens_trabalho: Sequence[ItemDeTrabalho],
) -> ItemDeTrabalho | None:
    if not card_foco:
        return None
    alvo = str(card_foco).strip().lstrip("#")
    for item in itens_trabalho:
        if item.card and str(item.card).strip().lstrip("#") == alvo:
            return item
        if item.chave == f"card:{alvo}":
            return item
    return None


def _formatar_pilha_foco(
    pilha: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    if not pilha:
        return None, []
    topo = pilha[-1]
    proc_ativo: dict[str, Any] = {
        "chave": topo.get("chave"),
        "classe": topo.get("classe"),
        "card": topo.get("card"),
    }
    if not topo.get("entregue") and topo.get("texto"):
        proc_ativo["texto"] = topo["texto"]
    suspensos = [
        {
            "chave": nivel.get("chave"),
            "card": nivel.get("card"),
            "suspenso": True,
        }
        for nivel in pilha[:-1]
    ]
    return proc_ativo, suspensos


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


def _ponteiros_da_pilha(pilha: Sequence[Mapping[str, Any]]) -> list[str]:
    itens: list[str] = []
    for nivel in reversed(pilha):
        chave = str(nivel.get("chave") or "").strip()
        if chave:
            itens.append(f"processo: {chave}")
        doc = str(nivel.get("documento") or "").strip()
        if doc:
            itens.append(doc)
    return itens


def _ponteiros_do_item(item_foco: ItemDeTrabalho | None) -> list[str]:
    if item_foco is None:
        return []
    itens: list[str] = [str(p).strip() for p in (item_foco.ponteiros or ()) if str(p).strip()]
    if item_foco.corpo:
        itens.extend(_RE_PONTEIRO_CHAVE.findall(item_foco.corpo))
        itens.extend(_RE_PONTEIRO_INSUMO.findall(item_foco.corpo))
    return itens


def _notas_do_item(item_foco: ItemDeTrabalho | None) -> list[str]:
    if item_foco is None:
        return []
    notas = [str(n).strip() for n in (item_foco.notas or ()) if str(n).strip()]
    corpo = (item_foco.corpo or "").strip()
    if corpo:
        for linha in corpo.splitlines():
            limpa = linha.strip()
            if limpa and limpa not in notas:
                notas.append(limpa)
    return _dedup(notas)


def _coletar_ponteiros(
    item_foco: ItemDeTrabalho | None,
    estado_sessao: Mapping[str, Any] | None,
    pilha: Sequence[Mapping[str, Any]],
) -> list[str]:
    brutos = [
        *_ponteiros_da_pilha(pilha),
        *_ponteiros_do_estado(estado_sessao),
        *_ponteiros_do_item(item_foco),
    ]
    return _dedup(brutos)


def _renderizar_conteudo(
    roteamento_chapeu: Mapping[str, Any] | None,
    blocos: Mapping[str, Any],
    *,
    lousa_erro: str | None,
) -> str:
    linha_chapeu = _linha_roteamento_chapeu(roteamento_chapeu)
    linhas: list[str] = [_REF_TURNO]
    if linha_chapeu:
        linhas.append(linha_chapeu)
    bloco_foco = blocos.get("foco") if isinstance(blocos.get("foco"), Mapping) else {}
    card_foco = bloco_foco.get("card")
    tem_pilha = bool(bloco_foco.get("processo") or bloco_foco.get("pilha_suspensa"))
    if not card_foco and not tem_pilha:
        if not linha_chapeu:
            linhas.append("sem foco")
        return "\n".join(linhas)

    linhas.append("## Foco")
    if card_foco:
        origem = bloco_foco.get("origem") or "pergunta"
        linhas.append(f"- foco: card #{card_foco} (origem: {origem})")
    proc = bloco_foco.get("processo")
    if isinstance(proc, Mapping) and proc.get("chave"):
        linhas.append(f"- processo ativo: {proc['chave']}")
        if proc.get("texto"):
            linhas.append(str(proc["texto"]))
    for mold in bloco_foco.get("pilha_suspensa") or ():
        if isinstance(mold, Mapping) and mold.get("chave"):
            linhas.append(f"- [suspenso] {mold['chave']}")

    ponteiros = list((blocos.get("ponteiros") or {}).get("itens") or ())
    notas = list((blocos.get("notas") or {}).get("itens") or ())
    if ponteiros or notas or lousa_erro:
        linhas.append("## Ponteiros e notas")
        linhas.extend(f"- {p}" for p in ponteiros)
        linhas.extend(f"- nota: {n}" for n in notas)
        if lousa_erro:
            linhas.append(f"- lousa indisponível ({lousa_erro})")
    return "\n".join(linhas)


def projetar_pauta_sessao(
    trabalhos: Sequence[ItemDeTrabalho],
    *,
    estado_sessao: Mapping[str, Any] | None = None,
    chapeu: str | None = None,
    chapeu_pedido: str | None = None,
    pergunta: str = "",
    lousa_erro: str | None = None,
) -> dict[str, Any]:
    """Projeta a pauta em quatro partes: foco do turno, processo, chapéu e ponteiros/notas."""
    pilha = _extrair_pilha(estado_sessao)
    card_foco, origem_foco = _extrair_card_foco(estado_sessao, pergunta)
    item_foco = _item_do_foco(card_foco, trabalhos)

    bloco_foco: dict[str, Any] = {
        "card": card_foco,
        "origem": origem_foco,
        "trabalho": f"card:{card_foco}" if card_foco else None,
    }
    proc_ativo, suspensos = _formatar_pilha_foco(pilha)
    if proc_ativo is not None:
        bloco_foco["processo"] = proc_ativo
    if suspensos:
        bloco_foco["pilha_suspensa"] = suspensos

    if not card_foco and not pilha:
        blocos: dict[str, Any] = {"foco": bloco_foco}
    else:
        ponteiros = _coletar_ponteiros(item_foco, estado_sessao, pilha)
        notas = _notas_do_item(item_foco)
        blocos = {
            "foco": bloco_foco,
            "ponteiros": {"itens": ponteiros},
            "notas": {"itens": notas},
        }

    roteamento = montar_roteamento_chapeu(pedido=chapeu_pedido or chapeu, vestido=chapeu)
    conteudo = _renderizar_conteudo(roteamento, blocos, lousa_erro=lousa_erro)
    saida: dict[str, Any] = {
        "turno": _REF_TURNO,
        "blocos": blocos,
        "conteudo": conteudo,
    }
    if lousa_erro:
        saida["lousa_erro"] = lousa_erro
    if roteamento:
        saida["roteamento_chapeu"] = roteamento
    return saida
