"""Formatação humana e JSON contratual do verbo `tarefas` (arquivo 7)."""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from .documento import ROTULOS_CAMPO


def _fmt_data(iso: Any) -> str:
    texto = str(iso or "").strip()
    if not texto:
        return ""
    try:
        dt = datetime.fromisoformat(texto.replace("Z", "+00:00"))
        return dt.strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return texto


def _fmt_autor(autor: Any) -> str:
    if isinstance(autor, Mapping):
        cad = str(autor.get("cadeira") or "").strip()
        suj = str(autor.get("sujeito") or "").strip()
        if cad and suj and cad != suj:
            return f"{cad} ({suj})"
        return cad or suj or ""
    return str(autor or "").strip()


def _fmt_nivel_selos(nivel: Any, selos: Any) -> str:
    nv = str(nivel or "").strip()
    if isinstance(selos, Sequence) and not isinstance(selos, (str, bytes)):
        s_limpos = [str(s).strip() for s in selos if str(s or "").strip()]
        if s_limpos:
            return f"{nv} [{', '.join(s_limpos)}]"
    return nv


def _fmt_estado_estagio(estado: Any, estagio: Any) -> str:
    est = str(estado or "").strip()
    nome = str(estagio or "").strip()
    if nome and nome != est:
        return f"{est} ({nome})"
    return est


def _yaml_valor(valor: Any) -> str:
    if isinstance(valor, list):
        return "[" + ", ".join(str(x) for x in valor) + "]"
    texto = str(valor)
    if any(ch in texto for ch in (":", "#", "\n")) or texto != texto.strip():
        return json.dumps(texto, ensure_ascii=False)
    return texto


def _fmt_ref_resolvida(item: Any) -> str:
    if isinstance(item, Mapping):
        chave = str(item.get("chave") or "").strip()
        nome = str(item.get("nome") or "").strip()
        a_nascer = bool(item.get("a_nascer"))
        suf = " [a nascer]" if a_nascer else ""
        if nome and nome != chave:
            return f"{chave} ({nome}){suf}"
        return f"{chave}{suf}"
    return str(item)


def _fmt_vinculada_a(vinculada_a: Any) -> str | None:
    if not isinstance(vinculada_a, Mapping) or not vinculada_a.get("chave"):
        return None
    v_ch = str(vinculada_a.get("chave") or "")
    v_est = _fmt_estado_estagio(vinculada_a.get("estado"), vinculada_a.get("estagio"))
    v_tit = str(vinculada_a.get("titulo") or "")
    return f"vinculada a: {v_ch} · {v_est} · {v_tit}".strip(" ·")


def _fmt_linhas_ideias(ideias_vinc: Any) -> list[str]:
    if not isinstance(ideias_vinc, list) or not ideias_vinc:
        return []
    saida = ["ideias:"]
    for it in ideias_vinc:
        if not isinstance(it, Mapping):
            continue
        i_ch = str(it.get("chave") or "")
        i_sit = str(it.get("situacao") or "")
        i_tit = str(it.get("titulo") or "")
        i_rasc = it.get("rascunhos_em_escrita")
        suf_r = f" · {i_rasc} rasc." if isinstance(i_rasc, int) and i_rasc > 0 else ""
        saida.append(f"  {i_ch} · {i_sit}{suf_r} · {i_tit}".strip(" ·"))
    return saida


def _chaves_ideias_vinculadas(ideias_vinc: Any) -> list[str]:
    if not isinstance(ideias_vinc, list):
        return []
    return [
        str(it.get("chave"))
        for it in ideias_vinc
        if isinstance(it, Mapping) and it.get("situacao") == "vinculada" and it.get("chave")
    ]


def formatar_card_texto(card: Mapping[str, Any]) -> str:
    """Renderiza `ler <card>` com a situação no topo seguida do documento YAML + Markdown."""
    chave = str(card.get("chave") or "")
    nv_selos = _fmt_nivel_selos(card.get("nivel"), card.get("selos"))
    est = _fmt_estado_estagio(card.get("estado"), card.get("estagio"))
    titulo = str(card.get("titulo") or "")

    linhas: list[str] = [f"{chave} · {nv_selos} · {est} · {titulo}".strip()]

    mudou = _fmt_autor(card.get("mudou"))
    mudado_em = _fmt_data(card.get("mudado_em"))
    if mudou or mudado_em:
        partes = [p for p in (mudou, mudado_em) if p]
        linhas.append(f"última edição: {', '.join(partes)}")

    parada = card.get("parada")
    if isinstance(parada, Mapping) and parada:
        cod = str(parada.get("codigo") or "")
        txt = str(parada.get("texto") or "")
        causa = str(parada.get("causa") or "")
        desde = _fmt_data(parada.get("desde"))
        det = " — ".join(p for p in (cod, txt) if p)
        if causa:
            det = f"{det} (causa: {causa})" if det else f"causa: {causa}"
        if desde:
            det = f"{det} desde {desde}" if det else f"desde {desde}"
        if det:
            linhas.append(f"parado: {det}")

    destinos = card.get("destinos")
    if isinstance(destinos, list) and destinos:
        anda = [str(d.get("estado")) for d in destinos if isinstance(d, Mapping) and d.get("operacao") == "mover" and d.get("estado")]
        fecha = [str(d.get("estado")) for d in destinos if isinstance(d, Mapping) and d.get("operacao") == "encerrar" and d.get("estado")]
        if anda:
            linhas.append(f"anda para: {', '.join(anda)}")
        if fecha:
            linhas.append(f"fecha em: {', '.join(fecha)}")

    bloqueado_por = card.get("bloqueado_por")
    if isinstance(bloqueado_por, list) and bloqueado_por:
        chaves_bp = [str(x.get("chave") if isinstance(x, Mapping) else x) for x in bloqueado_por]
        linhas.append(f"espera por: {', '.join(chaves_bp)}")

    bloqueia = card.get("bloqueia")
    if isinstance(bloqueia, list) and bloqueia:
        chaves_b = [str(x.get("chave") if isinstance(x, Mapping) else x) for x in bloqueia]
        linhas.append(f"bloqueia: {', '.join(chaves_b)}")

    if linha_vinc := _fmt_vinculada_a(card.get("vinculada_a")):
        linhas.append(linha_vinc)

    tarefas = card.get("tarefas") if card.get("tarefas") is not None else card.get("tasks")
    if isinstance(tarefas, list) and tarefas:
        resumo_t: list[str] = []
        for t in tarefas:
            if not isinstance(t, Mapping):
                continue
            parte = f"t{t.get('numero', '?')} {t.get('estado', '')}".strip()
            com_t = str(t.get("com_quem_esta") or "").strip()
            if com_t:
                parte = f"{parte} ({com_t})"
            resumo_t.append(parte)
        if resumo_t:
            linhas.append(f"tarefas: {', '.join(resumo_t)}")

    contagem = card.get("contagem")
    if isinstance(contagem, Mapping):
        partes_tem: list[str] = []
        rasc = contagem.get("rascunhos_em_escrita")
        if isinstance(rasc, int) and rasc > 0:
            partes_tem.append(f"{rasc} rascunho em escrita" if rasc == 1 else f"{rasc} rascunhos em escrita")
        com = contagem.get("comentarios")
        if isinstance(com, int) and com > 0:
            partes_tem.append(f"{com} comentário" if com == 1 else f"{com} comentários")
        if partes_tem:
            linhas.append(f"tem: {', '.join(partes_tem)}")

    em_branco = card.get("campos_em_branco")
    if isinstance(em_branco, list) and em_branco:
        linhas.append(f"em branco: {', '.join(str(c) for c in em_branco)}")

    restauracao = card.get("restauracao")
    if isinstance(restauracao, Mapping) and restauracao:
        tipo_r = str(restauracao.get("tipo") or "")
        medida = bool(restauracao.get("medida"))
        minutos = restauracao.get("minutos")
        if medida and minutos is not None:
            linhas.append(f"restauração: {tipo_r} · {minutos} min".strip(" ·"))
        elif tipo_r:
            linhas.append(f"restauração: {tipo_r} · não medida")

    filhas = card.get("filhas")
    if isinstance(filhas, list) and filhas:
        linhas.append("filhas:")
        for f in filhas:
            if isinstance(f, Mapping):
                f_ch = str(f.get("chave") or "")
                f_nv = _fmt_nivel_selos(f.get("nivel"), f.get("selos"))
                f_est = _fmt_estado_estagio(f.get("estado"), f.get("estagio"))
                f_tit = str(f.get("titulo") or "")
                linhas.append(f"  {f_ch} · {f_nv} · {f_est} · {f_tit}")

    lote = card.get("lote")
    if isinstance(lote, list) and lote:
        linhas.append("lote:")
        for it in lote:
            if isinstance(it, Mapping):
                balde = str(it.get("balde") or "")
                ch_it = str(it.get("chave") or "")
                sit = str(it.get("situacao") or "")
                mot = str(it.get("motivo") or "")
                det = f" ({mot})" if mot else ""
                linhas.append(f"  {balde}:{ch_it} · {sit}{det}".lstrip(":"))

    linhas.extend(_fmt_linhas_ideias(card.get("ideias")))

    # Bloco do documento (só quando o card não veio recortado sem esses campos)
    dados_doc: list[tuple[str, Any]] = []
    if titulo:
        dados_doc.append(("titulo", titulo))
    pai = card.get("pai")
    if isinstance(pai, Mapping) and pai.get("chave"):
        dados_doc.append(("pai", pai["chave"]))
    elif isinstance(pai, str) and pai:
        dados_doc.append(("pai", pai))
    for k in ("fluxo", "cadeira", "executor", "alvo", "produto"):
        if card.get(k):
            dados_doc.append((k, card[k]))
    for k in ("capacidades", "componentes"):
        v = card.get(k)
        if isinstance(v, list) and v:
            dados_doc.append((k, v))
    if ideias_ativas := _chaves_ideias_vinculadas(card.get("ideias")):
        dados_doc.append(("ideias", ideias_ativas))

    campos_lista = card.get("campos")
    texto_ideia = card.get("texto")
    if dados_doc or campos_lista or texto_ideia:
        linhas.append("")
        linhas.append("---")
        for k, v in dados_doc:
            linhas.append(f"{k}: {_yaml_valor(v)}")
        linhas.append("---")
        if isinstance(campos_lista, list) and campos_lista:
            for c in campos_lista:
                if not isinstance(c, Mapping):
                    continue
                txt = str(c.get("texto") or "").strip()
                if not txt:
                    continue
                nome_c = str(c.get("campo") or "")
                rotulo = str(c.get("rotulo") or ROTULOS_CAMPO.get(nome_c) or nome_c)
                linhas.append(f"## {rotulo}")
                linhas.append("")
                linhas.append(txt)
                linhas.append("")
        elif isinstance(texto_ideia, str) and texto_ideia.strip():
            linhas.append(texto_ideia.strip())

    return "\n".join(linhas).rstrip() + "\n"


def formatar_tarefa_texto(tarefa: Mapping[str, Any]) -> str:
    chave = str(tarefa.get("chave") or "")
    estado = str(tarefa.get("estado") or "")
    titulo = str(tarefa.get("titulo") or "")
    card = str(tarefa.get("card") or tarefa.get("story") or "")
    com_quem_esta = str(tarefa.get("com_quem_esta") or "").strip()
    linhas = [f"{chave} · tarefa · {estado} · {titulo}".strip()]
    if card:
        linhas.append(f"card: {card}")
    if com_quem_esta:
        linhas.append(f"com quem está: {com_quem_esta}")
    linhas.append("")
    linhas.append("---")
    if titulo:
        linhas.append(f"titulo: {_yaml_valor(titulo)}")
    if com_quem_esta:
        linhas.append(f"com_quem_esta: {_yaml_valor(com_quem_esta)}")
    linhas.append("---")
    texto = str(tarefa.get("texto") or "").strip()
    if texto:
        linhas.append(texto)
    return "\n".join(linhas).rstrip() + "\n"


def formatar_lista_tarefas_texto(
    itens: Sequence[Mapping[str, Any]],
    *,
    total: int,
    proxima_chamada: str | None = None,
) -> str:
    linhas = [f"tarefas · {len(itens)} de {total}"]
    for it in itens:
        chave = str(it.get("chave") or "")
        est = str(it.get("estado") or "")
        com = str(it.get("com_quem_esta") or "-")
        tit = str(it.get("titulo") or "")
        linhas.append(f"{chave}\t{est}\t{com}\t{tit}")
    if proxima_chamada:
        linhas.append(f"próxima página: {proxima_chamada}")
    return "\n".join(linhas) + "\n"


def formatar_insumo_texto(insumo: Mapping[str, Any]) -> str:
    num = insumo.get("numero")
    chave = f"insumo:{num}" if num is not None else "insumo"
    estado = str(insumo.get("estado") or "")
    titulo = str(insumo.get("titulo") or "")
    card = str(insumo.get("card") or "")
    linhas = [f"{chave} · {estado} · {titulo}".strip()]
    if card:
        linhas.append(f"card: {card}")
    if insumo.get("tarefa") is not None:
        linhas.append(f"tarefa: t{insumo['tarefa']}")
    if insumo.get("posicao"):
        linhas.append(f"posição: {insumo['posicao']}")
    if insumo.get("com_quem_esta"):
        linhas.append(f"com quem está: {insumo['com_quem_esta']}")
    vira = insumo.get("vira")
    if vira:
        linhas.append(f"vira: {_fmt_ref_resolvida(vira)}")
    alvos = insumo.get("alvos")
    if isinstance(alvos, list) and alvos:
        linhas.append(f"alvos: {', '.join(str(a) for a in alvos)}")
    gera = insumo.get("gera")
    if isinstance(gera, list) and gera:
        linhas.append(f"gera: {', '.join(_fmt_ref_resolvida(g) for g in gera)}")
    destinos = insumo.get("destinos")
    if isinstance(destinos, list) and destinos:
        linhas.append(f"destinos: {', '.join(_fmt_ref_resolvida(d) for d in destinos)}")
    if insumo.get("motivo_descarte"):
        linhas.append(f"motivo do descarte: {insumo['motivo_descarte']}")
    autor = _fmt_autor(insumo.get("autor"))
    mudado = _fmt_data(insumo.get("mudado_em") or insumo.get("criado_em"))
    if autor or mudado:
        linhas.append(f"última edição: {', '.join(p for p in (autor, mudado) if p)}")

    texto = str(insumo.get("texto") or "").strip()
    if texto:
        linhas.append("")
        linhas.append("---")
        linhas.append(f"titulo: {_yaml_valor(titulo)}")
        if isinstance(vira, Mapping) and vira.get("chave"):
            linhas.append(f"vira: {_yaml_valor(vira['chave'])}")
        elif isinstance(vira, str) and vira:
            linhas.append(f"vira: {_yaml_valor(vira)}")
        if insumo.get("tarefa") is not None:
            linhas.append(f"tarefa: {insumo['tarefa']}")
        linhas.append("---")
        linhas.append(texto)
    return "\n".join(linhas).rstrip() + "\n"


def formatar_comentario_texto(com: Mapping[str, Any]) -> str:
    num = com.get("numero")
    chave = f"comentario:{num}" if num is not None else "comentario"
    card = str(com.get("card") or "")
    autor = _fmt_autor(com.get("autor"))
    quando = _fmt_data(com.get("criado_em"))
    cab = " · ".join(p for p in (chave, card, autor, quando) if p)
    texto = str(com.get("texto") or "").strip()
    return f"{cab}\n\n{texto}\n" if texto else f"{cab}\n"


def formatar_fluxo_texto(fluxo: Mapping[str, Any]) -> str:
    nome = str(fluxo.get("fluxo") or "")
    versao = str(fluxo.get("versao") or "")
    cab = f"fluxo:{nome} · versão {versao}" if versao else f"fluxo:{nome}"
    linhas = [cab]

    estagios = fluxo.get("estagios")
    if isinstance(estagios, list) and estagios:
        linhas.append("")
        linhas.append("Estágios:")
        for e in estagios:
            if not isinstance(e, Mapping):
                continue
            eid = str(e.get("estado") or e.get("nome") or e.get("id") or "")
            col = str(e.get("coluna") or e.get("fase") or "")
            papel = str(e.get("papel") or "")
            nomes = e.get("nomes_por_nivel") or e.get("niveis") or {}
            extra_nv = ""
            if isinstance(nomes, Mapping) and nomes:
                pares = [f"{k}={v}" for k, v in nomes.items()]
                extra_nv = f" ({', '.join(pares)})"
            linhas.append(f"  {eid} · {col} · {papel}{extra_nv}".rstrip(" ·"))

    passagens = fluxo.get("passagens") or fluxo.get("transicoes")
    if isinstance(passagens, list) and passagens:
        linhas.append("")
        linhas.append("Passagens:")
        for p in passagens:
            if not isinstance(p, Mapping):
                continue
            de = str(p.get("de") or p.get("origem") or "")
            para = str(p.get("para") or p.get("destino") or "")
            sent = str(p.get("sentido") or "")
            conds = p.get("condicoes") or []
            c_txt = f" [{', '.join(str(c) for c in conds)}]" if isinstance(conds, list) and conds else ""
            linhas.append(f"  {de} -> {para} ({sent}){c_txt}")

    campos = fluxo.get("campos") or fluxo.get("secoes")
    if isinstance(campos, list) and campos:
        linhas.append("")
        linhas.append("Campos do corpo:")
        for c in campos:
            if isinstance(c, Mapping):
                cid = str(c.get("campo") or c.get("chave") or "")
                rot = str(c.get("rotulo") or "")
                grp = str(c.get("grupo") or "")
                linhas.append(f"  {cid} · {rot}" + (f" [{grp}]" if grp else ""))

    motivos = fluxo.get("motivos_parada") or fluxo.get("motivos")
    if isinstance(motivos, list) and motivos:
        linhas.append("")
        linhas.append("Motivos de parada:")
        for m in motivos:
            if isinstance(m, Mapping):
                linhas.append(f"  {m.get('codigo', '')} · {m.get('rotulo') or m.get('descricao') or ''}".rstrip(" ·"))
            else:
                linhas.append(f"  {m}")

    return "\n".join(linhas).rstrip() + "\n"


def _linha_de_card(it: Mapping[str, Any], *, com_produto: bool) -> str:
    ch = str(it.get("chave") or "")
    nv = _fmt_nivel_selos(it.get("nivel"), it.get("selos"))
    est = _fmt_estado_estagio(it.get("estado"), it.get("estagio"))
    cad = str(it.get("cadeira") or "-")
    exe = str(it.get("executor") or "-")
    tit = str(it.get("titulo") or "")
    if com_produto and it.get("produto"):
        tit = f"{tit} [{it['produto']}]".strip()
    vinc = it.get("vinculada_a")
    if isinstance(vinc, Mapping) and vinc.get("chave"):
        tit = f"{tit} [vinculada a {vinc['chave']}]".strip()
    return f"{ch}\t{nv}\t{est}\t{cad}\t{exe}\t{tit}"


def _agrupar_por_produto(
    itens: Sequence[Mapping[str, Any]],
) -> list[tuple[str, list[Mapping[str, Any]]]]:
    """Os grupos na ordem da primeira ideia de cada produto, com as ideias sem produto no fim.

    É a mesma regra do backlog da tela, e a ordem recebida vale dentro de cada grupo.
    """
    grupos: dict[str, list[Mapping[str, Any]]] = {}
    for it in itens:
        grupos.setdefault(str(it.get("produto") or ""), []).append(it)
    sem_produto = grupos.pop("", None)
    ordenados = list(grupos.items())
    if sem_produto:
        ordenados.append(("sem produto", sem_produto))
    return ordenados


def formatar_lista_cards_texto(
    itens: Sequence[Mapping[str, Any]],
    *,
    total: int,
    proxima_chamada: str | None = None,
    por_produto: bool = False,
) -> str:
    """Uma linha por card, na ordem recebida ou, com `por_produto`, sob a chave de cada produto.

    Fora do agrupamento, o card que tem produto o traz ao lado do título. Quando a projeção de campos
    deixa o produto de fora, a lista sai sem grupo, porque não se sabe de que produto é cada ideia.
    """
    linhas = [f"cards · {len(itens)} de {total}"]
    if por_produto and all("produto" in it for it in itens):
        for produto, ideias in _agrupar_por_produto(itens):
            linhas.append(produto)
            linhas.extend(_linha_de_card(it, com_produto=False) for it in ideias)
    else:
        linhas.extend(_linha_de_card(it, com_produto=True) for it in itens)
    if proxima_chamada:
        linhas.append(f"próxima página: {proxima_chamada}")
    return "\n".join(linhas) + "\n"


def formatar_quadro_texto(quadro: Mapping[str, Any]) -> str:
    raias = quadro.get("raias") or []
    linhas = ["quadro"]
    for raia in raias:
        if not isinstance(raia, Mapping):
            continue
        nome_raia = str(raia.get("raia") or "")
        linhas.append(f"\n[{nome_raia}]")
        for col in raia.get("colunas") or []:
            if not isinstance(col, Mapping):
                continue
            fase = str(col.get("fase") or "")
            est = _fmt_estado_estagio(col.get("estado"), col.get("estagio"))
            cont = col.get("contagem")
            cards = col.get("cards") or []
            qtd = cont if isinstance(cont, int) else len(cards)
            linhas.append(f"  {fase} · {est} ({qtd})")
            for c in cards:
                if isinstance(c, Mapping):
                    ch = str(c.get("chave") or "")
                    cad = str(c.get("cadeira") or "-")
                    exe = str(c.get("executor") or "-")
                    tit = str(c.get("titulo") or "")
                    linhas.append(f"    {ch}\t{cad}\t{exe}\t{tit}")
    return "\n".join(linhas).rstrip() + "\n"


def formatar_espera_dono_texto(
    dados: Mapping[str, Any], *, proxima_chamada: str | None = None
) -> str:
    itens = dados.get("itens") or []
    total = int(dados.get("total") or 0)
    orfaos = int(dados.get("orfaos") or 0)
    linhas = [f"espera-dono · {total} aguardando decisão · {orfaos} órfãos"]
    for it in itens:
        if not isinstance(it, Mapping):
            continue
        motivo = str(it.get("motivo") or "")
        desde = _fmt_data(it.get("desde"))
        card = it.get("card")
        tarefa = it.get("tarefa")
        rasc = it.get("rascunho")
        alvo = ""
        tit = ""
        if isinstance(tarefa, Mapping) and (tarefa.get("chave") or tarefa.get("numero") is not None):
            if tarefa.get("chave"):
                alvo = str(tarefa["chave"])
            elif isinstance(card, Mapping) and card.get("chave"):
                alvo = f"{card['chave']}.t{tarefa['numero']}"
            else:
                alvo = f"t{tarefa['numero']}"
            tit = str(tarefa.get("titulo") or "")
        elif isinstance(rasc, Mapping) and rasc.get("numero") is not None:
            alvo = f"insumo:{rasc['numero']}"
            tit = str(rasc.get("titulo") or "")
            if isinstance(card, Mapping) and card.get("chave"):
                alvo = f"{alvo} ({card['chave']})"
        elif isinstance(card, Mapping):
            alvo = str(card.get("chave") or "")
            tit = str(card.get("titulo") or "")
        linhas.append(f"{alvo}\t{motivo}\t{desde}\t{tit}")
    if proxima_chamada:
        linhas.append(f"próxima página: {proxima_chamada}")
    return "\n".join(linhas) + "\n"


def formatar_lista_insumos_texto(
    itens: Sequence[Mapping[str, Any]],
    *,
    total: int,
    proxima_chamada: str | None = None,
) -> str:
    linhas = [f"insumos · {len(itens)} de {total}"]
    for it in itens:
        num = it.get("numero")
        card = str(it.get("card") or "")
        est = str(it.get("estado") or "")
        tar = f"t{it['tarefa']}" if it.get("tarefa") is not None else "-"
        tit = str(it.get("titulo") or "")
        linhas.append(f"insumo:{num}\t{card}\t{est}\t{tar}\t{tit}")
    if proxima_chamada:
        linhas.append(f"próxima página: {proxima_chamada}")
    return "\n".join(linhas) + "\n"


def formatar_lista_comentarios_texto(
    itens: Sequence[Mapping[str, Any]],
    *,
    total: int,
    proxima_chamada: str | None = None,
) -> str:
    linhas = [f"comentarios · {len(itens)} de {total}"]
    for it in itens:
        num = it.get("numero")
        autor = _fmt_autor(it.get("autor"))
        quando = _fmt_data(it.get("criado_em"))
        texto = str(it.get("texto") or "").strip().replace("\n", " ")
        linhas.append(f"comentario:{num}\t{quando}\t{autor}\t{texto}")
    if proxima_chamada:
        linhas.append(f"próxima página: {proxima_chamada}")
    return "\n".join(linhas) + "\n"


def formatar_lista_transicoes_texto(
    itens: Sequence[Mapping[str, Any]],
    *,
    total: int,
    proxima_chamada: str | None = None,
) -> str:
    linhas = [f"transicoes · {len(itens)} de {total}"]
    for it in itens:
        quando = _fmt_data(it.get("ocorrida_em"))
        de = str(it.get("de") or "-")
        para = str(it.get("para") or "")
        autor = _fmt_autor(it.get("autor"))
        auto = " [auto]" if it.get("automatica") else ""
        motivo = str(it.get("motivo_codigo") or "")
        if it.get("motivo"):
            motivo = f"{motivo}: {it['motivo']}" if motivo else str(it["motivo"])
        causa = f" (causa: {it['causa']})" if it.get("causa") else ""
        linhas.append(f"{quando}\t{de} -> {para}{auto}\t{autor}\t{motivo}{causa}".rstrip("\t"))
    if proxima_chamada:
        linhas.append(f"próxima página: {proxima_chamada}")
    return "\n".join(linhas) + "\n"


def formatar_lista_fluxos_texto(itens: Sequence[Mapping[str, Any]]) -> str:
    linhas = [f"fluxos · {len(itens)}"]
    for it in itens:
        nome = str(it.get("fluxo") or "")
        versao = str(it.get("versao") or "")
        niveis = it.get("niveis") or []
        nv_txt = ", ".join(str(n) for n in niveis) if isinstance(niveis, list) else ""
        linhas.append(f"fluxo:{nome}\t{versao}\t{nv_txt}".rstrip("\t"))
    return "\n".join(linhas) + "\n"


def envelope_json_ler(
    *,
    chave: str,
    classe: str,
    versao: str | None,
    conteudo: str,
    linhas: list[int] | None,
    parcial: bool,
    avisos: Sequence[str],
    proximo: str | None,
    dado: Any,
) -> dict[str, Any]:
    return {
        "chave": chave,
        "classe": classe,
        "versao": versao,
        "conteudo": conteudo,
        "linhas": linhas,
        "parcial": parcial,
        "avisos": list(avisos),
        "proximo": proximo,
        "dado": None if parcial else dado,
    }


def envelope_json_listar(
    *,
    classe: str,
    itens: Any,
    total: int,
    parcial: bool,
    cursor: str | None,
    avisos: Sequence[str],
    proximo: str | None,
) -> dict[str, Any]:
    return {
        "classe": classe,
        "itens": itens,
        "total": total,
        "parcial": parcial,
        "cursor": cursor,
        "avisos": list(avisos),
        "proximo": proximo,
    }


def envelope_json_escrita(
    *,
    chave: str,
    classe: str,
    forma: str,
    versao: str | None,
    pedido: str | None,
    alterou: bool,
    avisos: Sequence[str],
    dado: Any,
) -> dict[str, Any]:
    return {
        "ok": True,
        "chave": chave,
        "classe": classe,
        "forma": forma,
        "versao": versao,
        "pedido": pedido,
        "alterou": alterou,
        "avisos": list(avisos),
        "dado": dado,
    }
