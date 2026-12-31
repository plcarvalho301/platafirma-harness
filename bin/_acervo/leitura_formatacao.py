# componente: componente:verbo-acervo
"""Formatação em texto e JSON das leituras e verificações do verbo `acervo` via API."""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

_MAX_ACHADOS_TEXTO = 10


def _fmt_data(valor: Any) -> str:
    if not valor:
        return "-"
    txt = str(valor).strip()
    if "T" in txt:
        data, _, hora = txt.partition("T")
        return f"{data} {hora[:5]}"
    return txt[:16]


def _yaml_valor(valor: Any) -> str:
    return json.dumps(valor, ensure_ascii=False)


def _recortar_linhas(texto: str, faixa: str | None) -> tuple[str, list[int] | None, bool]:
    """Recorta `texto` pela faixa 1-indexada `inicio-fim` (inclusiva)."""
    if not faixa:
        return texto, None, False
    ini_s, _, fim_s = faixa.partition("-")
    ini = int(ini_s)
    fim = int(fim_s) if fim_s else ini
    linhas = texto.splitlines()
    total = len(linhas)
    if total == 0:
        return "", [0, 0, 0], False
    ini_ef = max(1, min(ini, total))
    fim_ef = max(ini_ef, min(fim, total))
    recorte = "\n".join(linhas[ini_ef - 1 : fim_ef])
    if texto.endswith("\n"):
        recorte += "\n"
    parcial = ini_ef > 1 or fim_ef < total
    return recorte, [ini_ef, fim_ef, total], parcial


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
    """Monta a cabeça comum de `ler --json` levando o corpo da API em `dado`."""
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
    dado: Any = None,
) -> dict[str, Any]:
    """Monta a cabeça comum de `listar --json` levando os itens e o corpo da API."""
    payload: dict[str, Any] = {
        "classe": classe,
        "itens": itens,
        "total": total,
        "parcial": parcial,
        "cursor": cursor,
        "avisos": list(avisos),
        "proximo": proximo,
    }
    if dado is not None:
        payload["dado"] = dado
    return payload


def formatar_obra_texto(obra: Mapping[str, Any]) -> str:
    """Renderiza `ler <obra>` com situação, arquivo, impressão, conceitos, seções nível 1 e ficha."""
    cod = str(obra.get("codigo") or "")
    sit = str(obra.get("situacao") or "")
    tit = str(obra.get("titulo") or "(sem título)")
    ver = obra.get("versao")
    cab = f"{cod} · {sit} · {tit}"
    if ver is not None:
        cab = f"{cab} · v{ver}"
    linhas: list[str] = [cab]

    arq = obra.get("arquivo")
    if isinstance(arq, Mapping) and arq.get("sha256"):
        sha = str(arq["sha256"])
        fmt = str(arq.get("formato") or "-")
        tam = arq.get("tamanho")
        pags = arq.get("paginas")
        conf = (arq.get("conferencia") or {}).get("resultado") or "-"
        det_arq = f"arquivo:{sha} ({fmt}, {tam} bytes"
        if pags is not None:
            det_arq += f", {pags} págs."
        det_arq += f", guarda={conf})"
        linhas.append(f"arquivo: {det_arq}")
    elif isinstance(arq, str) and arq:
        linhas.append(f"arquivo: arquivo:{arq}")

    imp = obra.get("impressao")
    if isinstance(imp, Mapping) and imp.get("hash"):
        metodo = str(imp.get("metodo") or "-")
        esp = imp.get("espelho") or {}
        esp_bytes = esp.get("bytes")
        det_imp = f"{imp['hash']} ({metodo}"
        if esp_bytes is not None:
            det_imp += f", {esp_bytes} bytes"
        det_imp += ")"
        linhas.append(f"impressão: {det_imp}")

    reparo = obra.get("reparo")
    if isinstance(reparo, Mapping) and reparo:
        linhas.append(f"reparo: {reparo.get('motivo') or '-'} (desde {_fmt_data(reparo.get('desde'))})")

    conceitos = obra.get("conceitos")
    if isinstance(conceitos, list) and conceitos:
        linhas.append(f"conceitos ({len(conceitos)}):")
        for c in conceitos:
            if not isinstance(c, Mapping):
                continue
            c_cod = str(c.get("codigo") or "")
            c_nome = str(c.get("nome") or "-")
            c_tipo = str(c.get("tipo") or "-")
            orig = " [origem]" if c.get("eh_origem") else ""
            linhas.append(f"  - {c_cod} · {c_nome} ({c_tipo}){orig}")

    secoes = obra.get("secoes")
    if isinstance(secoes, list) and secoes:
        linhas.append(f"seções nível 1 ({len(secoes)}):")
        for s in secoes:
            if not isinstance(s, Mapping):
                continue
            anc = str(s.get("ancora") or "")
            stit = str(s.get("titulo") or "(sem título)")
            pags = s.get("paginas")
            p_txt = ""
            if isinstance(pags, Mapping) and (pags.get("inicial") is not None or pags.get("final") is not None):
                p_txt = f" [p. {pags.get('inicial')}-{pags.get('final')}]"
            linhas.append(f"  - {cod}#{anc} · {stit}{p_txt}")

    linhas.append("")
    linhas.append("---")
    campos_ficha = (
        ("titulo", obra.get("titulo")),
        ("subtitulo", obra.get("subtitulo")),
        ("titulo_traduzido", obra.get("titulo_traduzido")),
        ("tipo_documento", obra.get("tipo_documento")),
        ("vinculacao", obra.get("vinculacao")),
        ("genero_prosa", obra.get("genero_prosa")),
        ("lingua", obra.get("lingua")),
        ("edicao", obra.get("edicao")),
        ("data_publicacao", obra.get("data_publicacao")),
        ("publicador", obra.get("publicador")),
        ("publicado_em", obra.get("publicado_em")),
        ("documento_casa", obra.get("documento_casa")),
    )
    for nome, val in campos_ficha:
        if val is not None and val != "":
            linhas.append(f"{nome}: {_yaml_valor(val)}")
    resps = obra.get("responsaveis")
    if isinstance(resps, list) and resps:
        linhas.append("responsaveis:")
        for r in resps:
            if isinstance(r, Mapping):
                linhas.append(
                    f"  - {{agente: {_yaml_valor(r.get('nome') or r.get('agente'))}, "
                    f"papel: {_yaml_valor(r.get('papel'))}, codigo: {_yaml_valor(r.get('agente'))}}}"
                )
    idents = obra.get("identificadores")
    if isinstance(idents, list) and idents:
        linhas.append("identificadores:")
        for i in idents:
            if isinstance(i, Mapping):
                linhas.append(
                    f"  - {{esquema: {_yaml_valor(i.get('esquema'))}, valor: {_yaml_valor(i.get('valor'))}}}"
                )
    tags = obra.get("tags")
    if isinstance(tags, list) and tags:
        linhas.append(f"tags: {_yaml_valor(tags)}")
    linhas.append("---")
    if obra.get("resumo"):
        linhas.append(str(obra["resumo"]).strip())
    if obra.get("nota"):
        if obra.get("resumo"):
            linhas.append("")
        linhas.append(str(obra["nota"]).strip())
    return "\n".join(linhas).rstrip() + "\n"


def formatar_referencia_citacao(ref: Mapping[str, Any]) -> str:
    """Formata o bloco de referência bibliográfica pronta para citar."""
    autores = []
    for r in ref.get("responsaveis") or []:
        if isinstance(r, Mapping) and r.get("nome"):
            autores.append(str(r["nome"]))
    partes: list[str] = []
    if autores:
        partes.append("; ".join(autores))
    if ref.get("titulo"):
        partes.append(str(ref["titulo"]))
    if ref.get("edicao"):
        partes.append(str(ref["edicao"]))
    if ref.get("data_publicacao"):
        partes.append(str(ref["data_publicacao"]))
    sec = ref.get("secao") or {}
    if isinstance(sec, Mapping):
        sec_tit = str(sec.get("titulo") or "")
        sec_anc = str(sec.get("ancora") or "")
        if sec_tit:
            partes.append(f"seção «{sec_tit}» (#{sec_anc})" if sec_anc else f"seção «{sec_tit}»")
        elif sec_anc:
            partes.append(f"#{sec_anc}")
    pags = ref.get("paginas")
    if isinstance(pags, Mapping) and (pags.get("inicial") is not None or pags.get("final") is not None):
        ini, fim = pags.get("inicial"), pags.get("final")
        partes.append(f"p. {ini}" if ini == fim else f"p. {ini}-{fim}")
    obra_cod = str(ref.get("obra") or "")
    imp = str(ref.get("impressao") or "")
    rodape = f"obra {obra_cod}" + (f" · impressão {imp}" if imp else "")
    partes.append(rodape)
    return " · ".join(p for p in partes if p)


def formatar_secao_texto(
    obra_ref: str,
    secao: Mapping[str, Any],
    *,
    faixa_linhas: str | None = None,
) -> tuple[str, list[int] | None, bool]:
    """Renderiza `ler <obra>#<ancora>` com cabeçalho, texto e referência abaixo."""
    ref_obj = secao.get("referencia") or {}
    obra_cod = str(ref_obj.get("obra") or obra_ref)
    ancora = str(secao.get("ancora") or "")
    titulo = str(secao.get("titulo") or "(sem título)")
    recorte = str(secao.get("recorte") or "")
    cab = f"{obra_cod}#{ancora} · {titulo}" + (f" · {recorte}" if recorte else "")

    texto_cru = str(secao.get("texto") or "")
    texto, linhas_info, parcial = _recortar_linhas(texto_cru, faixa_linhas)
    ref_txt = formatar_referencia_citacao(ref_obj) if isinstance(ref_obj, Mapping) and ref_obj else ""

    blocos = [cab, "", texto.rstrip()]
    if ref_txt:
        blocos.extend(["", "---", f"Referência: {ref_txt}"])
    return "\n".join(blocos).rstrip() + "\n", linhas_info, parcial


def formatar_texto_obra(
    obra_ref: str,
    texto_cru: str,
    *,
    etag: str,
    faixa_linhas: str | None = None,
) -> tuple[str, list[int] | None, bool]:
    """Renderiza `ler <obra> --texto` com cabeçalho de impressão e recorte opcional de linhas."""
    texto, linhas_info, parcial = _recortar_linhas(texto_cru, faixa_linhas)
    cab = f"{obra_ref} · texto" + (f" · impressão {etag}" if etag else "")
    if linhas_info:
        cab += f" · linhas {linhas_info[0]}-{linhas_info[1]} de {linhas_info[2]}"
    return f"{cab}\n\n{texto.rstrip()}\n", linhas_info, parcial


def formatar_arquivo_texto(arq: Mapping[str, Any], *, url_conteudo: str) -> str:
    """Renderiza `ler arquivo:<sha256>` com ficha técnica e endereço do original."""
    sha = str(arq.get("sha256") or "")
    fmt = str(arq.get("formato") or "-")
    tam = arq.get("tamanho")
    conf = arq.get("conferencia") or {}
    conf_res = str(conf.get("resultado") or "-")
    conf_em = _fmt_data(conf.get("em"))
    linhas = [
        f"arquivo:{sha} · {fmt} · {tam} bytes · guarda={conf_res}",
        f"nome_original: {arq.get('nome_original') or '-'}",
        f"identificacao: {arq.get('identificacao') or '-'}",
        f"paginas: {arq.get('paginas') if arq.get('paginas') is not None else '-'}",
        f"lingua_detectada: {arq.get('lingua_detectada') or '-'}",
        f"conferencia: {conf_res} ({conf_em})",
        f"url: {url_conteudo}",
    ]
    obras = arq.get("obras") or []
    if obras:
        linhas.append(f"obras: {', '.join(str(o) for o in obras)}")
    return "\n".join(linhas) + "\n"


def formatar_agente_texto(agente: Mapping[str, Any]) -> str:
    """Renderiza `ler agente:<codigo>` com variantes e obras vinculadas."""
    cod = str(agente.get("codigo") or "")
    tipo = str(agente.get("tipo_agente") or "-")
    nome = str(agente.get("nome") or "-")
    linhas = [f"agente:{cod} · {tipo} · {nome}"]
    variantes = agente.get("variantes") or []
    if variantes:
        linhas.append(f"variantes: {', '.join(str(v) for v in variantes)}")
    obras = agente.get("obras") or []
    if obras:
        linhas.append(f"obras ({len(obras)}):")
        for o in obras:
            if isinstance(o, Mapping):
                linhas.append(f"  - {o.get('codigo')} · {o.get('papel')} · {o.get('titulo')}")
    return "\n".join(linhas) + "\n"


def _nome_preferido_conceito(doc: Mapping[str, Any]) -> str:
    ficha = doc.get("ficha")
    if isinstance(ficha, Mapping) and ficha.get("nome_preferido"):
        return str(ficha["nome_preferido"])
    if doc.get("nome"):
        return str(doc["nome"])
    nomes = doc.get("nomes")
    if isinstance(nomes, list):
        for n in nomes:
            if isinstance(n, Mapping) and n.get("tipo") == "preferido" and n.get("forma"):
                return str(n["forma"])
    return "(sem nome)"


def formatar_conceito_texto(doc: Mapping[str, Any]) -> str:
    """Renderiza `ler <conceito>` com ficha, nomes, papéis, relações, obras de lastro e verbete."""
    cod = str(doc.get("codigo") or "")
    estado = str(doc.get("estado") or "")
    ver = doc.get("versao")
    nome = _nome_preferido_conceito(doc)
    cab = f"{cod} · {estado} · {nome}" + (f" · v{ver}" if ver is not None else "")
    linhas: list[str] = [cab]

    ficha = doc.get("ficha") or {}
    if isinstance(ficha, Mapping):
        for campo in ("familia", "natureza", "estatuto", "comunidade", "pergunta_competencia", "nota_historica"):
            if ficha.get(campo):
                linhas.append(f"{campo}: {ficha[campo]}")

    papeis = doc.get("papeis") or []
    if papeis:
        p_txt = ", ".join(
            f"{p.get('papel')} ({p.get('raia')}/d{p.get('degrau')})"
            if isinstance(p, Mapping)
            else str(p)
            for p in papeis
        )
        linhas.append(f"papéis: {p_txt}")

    nomes = doc.get("nomes") or []
    if isinstance(nomes, list) and nomes:
        linhas.append("nomes:")
        for n in nomes:
            if isinstance(n, Mapping):
                linhas.append(f"  - [{n.get('tipo')}/{n.get('lingua') or '-'}] {n.get('forma')}")

    for rotulo, chave_rel in (("pais", "pais"), ("filhos", "filhos"), ("laterais", "laterais"), ("disjuntas", "disjuntas")):
        rels = doc.get(chave_rel) or []
        if isinstance(rels, list) and rels:
            linhas.append(f"{rotulo} ({len(rels)}):")
            for r in rels:
                if isinstance(r, Mapping):
                    rcod = str(r.get("codigo") or "")
                    rtipo = str(r.get("tipo") or "")
                    prof = r.get("profundidade")
                    frase = str(r.get("frase") or "").strip()
                    det = f"  - {rcod}"
                    if rtipo:
                        det += f" ({rtipo}" + (f", d={prof}" if prof is not None else "") + ")"
                    if frase:
                        det += f" — {frase}"
                    linhas.append(det)

    lastro = doc.get("lastro") or []
    if isinstance(lastro, list) and lastro:
        linhas.append(f"obras que sustentam ({len(lastro)}):")
        for l_it in lastro:
            if isinstance(l_it, Mapping):
                obra_c = str(l_it.get("obra") or "")
                tipo_l = str(l_it.get("tipo") or "-")
                orig = " [origem]" if l_it.get("eh_origem") else ""
                frase = str(l_it.get("frase") or "").strip()
                det = f"  - {obra_c} ({tipo_l}){orig}"
                if frase:
                    det += f" — {frase}"
                linhas.append(det)

    garantias = doc.get("garantias") or []
    if isinstance(garantias, list) and garantias:
        linhas.append(f"garantias ({len(garantias)}):")
        for g in garantias:
            if isinstance(g, Mapping):
                g_obra = f" obra={g['obra']}" if g.get("obra") else ""
                linhas.append(f"  - [{g.get('garantia') or '-'}]{g_obra} {g.get('texto') or ''}".rstrip())

    verbete = doc.get("verbete")
    if isinstance(verbete, Mapping) and (verbete.get("abertura") or verbete.get("secoes")):
        linhas.extend(["", "---", ""])
        if verbete.get("abertura"):
            linhas.append(str(verbete["abertura"]).strip())
        for sec in verbete.get("secoes") or []:
            if isinstance(sec, Mapping):
                linhas.extend(["", f"## {sec.get('titulo') or ''}".rstrip(), "", str(sec.get("corpo") or "").strip()])
    return "\n".join(linhas).rstrip() + "\n"


def formatar_verbete_texto(
    doc: Mapping[str, Any],
    *,
    faixa_linhas: str | None = None,
) -> tuple[str, list[int] | None, bool]:
    """Renderiza `ler <conceito>.verbete` com abertura e seções."""
    cod = str(doc.get("codigo") or "")
    nome = _nome_preferido_conceito(doc)
    ver = doc.get("versao")
    cab = f"{cod}.verbete · {nome}" + (f" · v{ver}" if ver is not None else "")
    verbete = doc.get("verbete") or {}
    partes: list[str] = []
    if isinstance(verbete, Mapping):
        if verbete.get("abertura"):
            partes.append(str(verbete["abertura"]).strip())
        for sec in verbete.get("secoes") or []:
            if isinstance(sec, Mapping):
                partes.append(f"## {sec.get('titulo') or ''}\n\n{str(sec.get('corpo') or '').strip()}".strip())
    corpo = "\n\n".join(p for p in partes if p)
    texto, linhas_info, parcial = _recortar_linhas(corpo, faixa_linhas)
    if linhas_info:
        cab += f" · linhas {linhas_info[0]}-{linhas_info[1]} de {linhas_info[2]}"
    return f"{cab}\n\n{texto.rstrip()}\n", linhas_info, parcial


def formatar_candidato_texto(cand: Mapping[str, Any]) -> str:
    """Renderiza `ler candidato:<id>`."""
    cid = cand.get("id")
    dest = str(cand.get("destino") or "pendente")
    termo = str(cand.get("termo") or "")
    linhas = [
        f"candidato:{cid} · {dest} · {termo}",
        f"origem: {cand.get('origem') or '-'}",
        f"obra: {cand.get('obra') or '-'}",
        f"conceito: {cand.get('conceito') or '-'}",
        f"criado_em: {_fmt_data(cand.get('criado_em'))}",
    ]
    if cand.get("necessidade"):
        linhas.append(f"necessidade: {cand['necessidade']}")
    if cand.get("justificativa"):
        linhas.append(f"justificativa: {cand['justificativa']}")
    return "\n".join(linhas) + "\n"


def formatar_lista_valores_texto(nome: str, itens: Sequence[Mapping[str, Any]]) -> str:
    """Renderiza `ler lista:<nome>` ou `listar lista <nome>`."""
    linhas = [f"lista:{nome} · {len(itens)} valor(es)"]
    for it in itens:
        chave = str(it.get("chave") or it.get("valor") or it.get("id") or "")
        rot = str(it.get("rotulo") or it.get("nome") or it.get("descricao") or "")
        defin = str(it.get("definicao") or it.get("nota") or "").replace("\n", " ").strip()
        linhas.append("\t".join(p for p in (chave, rot, defin) if p))
    return "\n".join(linhas) + "\n"


def formatar_lista_obras_texto(
    itens: Sequence[Mapping[str, Any]],
    *,
    total: int,
    proxima_chamada: str | None,
) -> str:
    """Renderiza `listar obra` uma obra por linha com situação e tipo."""
    linhas = [f"obras · {len(itens)} de {total}"]
    for it in itens:
        cod = str(it.get("codigo") or "")
        sit = str(it.get("situacao") or "-")
        tipo = str(it.get("tipo_documento") or "-")
        tit = str(it.get("titulo") or "(sem título)")
        ach = it.get("achada_por")
        suf = f"\t[{', '.join(str(a) for a in ach)}]" if isinstance(ach, list) and ach else ""
        linhas.append(f"{cod}\t{sit}\t{tipo}\t{tit}{suf}")
    if proxima_chamada:
        linhas.append(f"próxima página: {proxima_chamada}")
    return "\n".join(linhas) + "\n"


def formatar_lista_secoes_texto(
    obra: str,
    recorte: str,
    itens: Sequence[Mapping[str, Any]],
    *,
    total: int,
    proxima_chamada: str | None,
) -> str:
    """Renderiza `listar secao <obra>`."""
    linhas = [f"secoes · {obra} · {recorte} · {len(itens)} de {total}"]
    for it in itens:
        anc = str(it.get("ancora") or "")
        nv = it.get("nivel")
        tit = str(it.get("titulo") or "(sem título)")
        faixa = f"{it.get('byte_inicial')}-{it.get('byte_final')}"
        linhas.append(f"{anc}\tn{nv}\t{faixa}\t{tit}")
    if proxima_chamada:
        linhas.append(f"próxima página: {proxima_chamada}")
    return "\n".join(linhas) + "\n"


def formatar_lista_agentes_texto(
    itens: Sequence[Mapping[str, Any]],
    *,
    total: int,
    proxima_chamada: str | None,
) -> str:
    """Renderiza `listar agente`."""
    linhas = [f"agentes · {len(itens)} de {total}"]
    for it in itens:
        linhas.append(
            f"agente:{it.get('codigo')}\t{it.get('tipo_agente') or '-'}\t"
            f"{it.get('obras', 0)} obra(s)\t{it.get('nome') or ''}"
        )
    if proxima_chamada:
        linhas.append(f"próxima página: {proxima_chamada}")
    return "\n".join(linhas) + "\n"


def formatar_lista_tags_texto(
    itens: Sequence[Mapping[str, Any]],
    *,
    total: int,
    proxima_chamada: str | None,
) -> str:
    """Renderiza `listar tag`."""
    linhas = [f"tags · {len(itens)} de {total}"]
    for it in itens:
        rot = str(it.get("rotulo") or it.get("tag") or "")
        qtd = it.get("obras", 0)
        linhas.append(f"{rot}\t{qtd} obra(s)")
    if proxima_chamada:
        linhas.append(f"próxima página: {proxima_chamada}")
    return "\n".join(linhas) + "\n"


def formatar_lista_arquivos_texto(
    itens: Sequence[Mapping[str, Any]],
    *,
    total: int,
    proxima_chamada: str | None,
) -> str:
    """Renderiza `listar arquivo`."""
    linhas = [f"arquivos · {len(itens)} de {total}"]
    for it in itens:
        conf = (it.get("conferencia") or {}).get("resultado") or "-"
        linhas.append(
            f"arquivo:{it.get('sha256')}\t{it.get('formato') or '-'}\t"
            f"{it.get('tamanho', 0)}\t{conf}\t{it.get('nome_original') or ''}"
        )
    if proxima_chamada:
        linhas.append(f"próxima página: {proxima_chamada}")
    return "\n".join(linhas) + "\n"


def formatar_lista_conceitos_texto(
    itens: Sequence[Mapping[str, Any]],
    *,
    total: int,
    proxima_chamada: str | None,
) -> str:
    """Renderiza `listar conceito`."""
    linhas = [f"conceitos · {len(itens)} de {total}"]
    for it in itens:
        cod = str(it.get("codigo") or "")
        est = str(it.get("estado") or "-")
        nome = _nome_preferido_conceito(it)
        papeis = ",".join(
            str(p.get("papel") if isinstance(p, Mapping) else p) for p in (it.get("papeis") or [])
        ) or "-"
        linhas.append(f"{cod}\t{est}\t{papeis}\t{nome}")
    if proxima_chamada:
        linhas.append(f"próxima página: {proxima_chamada}")
    return "\n".join(linhas) + "\n"


def formatar_lista_candidatos_texto(
    itens: Sequence[Mapping[str, Any]],
    *,
    total: int,
    proxima_chamada: str | None,
) -> str:
    """Renderiza `listar candidato`."""
    linhas = [f"candidatos · {len(itens)} de {total}"]
    for it in itens:
        dest = str(it.get("destino") or "pendente")
        linhas.append(
            f"candidato:{it.get('id')}\t{dest}\t{it.get('origem') or '-'}\t{it.get('termo') or ''}"
        )
    if proxima_chamada:
        linhas.append(f"próxima página: {proxima_chamada}")
    return "\n".join(linhas) + "\n"


def formatar_lista_conferencias_texto(itens: Sequence[Mapping[str, Any]]) -> str:
    """Renderiza `listar conferencia`."""
    linhas = [f"conferencias · {len(itens)}"]
    for it in itens:
        sev = "bloqueante" if it.get("bloqueante") else "aviso"
        linhas.append(f"{it.get('regra')}\t{it.get('nome')}\t{sev}\t{it.get('total', 0)}")
    return "\n".join(linhas) + "\n"


def formatar_lista_mudancas_texto(
    registro: str,
    itens: Sequence[Mapping[str, Any]],
    *,
    total: int,
    proxima_chamada: str | None,
) -> str:
    """Renderiza `listar mudanca` para o registro do acervo ou do tesauro."""
    linhas = [f"mudancas · {registro} · {len(itens)} de {total}"]
    for it in itens:
        num = it.get("numero")
        quando = _fmt_data(it.get("em"))
        ato = str(it.get("ato") or "")
        alvo = str(it.get("obra") or it.get("conceito") or "-")
        quem = str(it.get("cadeira") or it.get("sujeito") or "-")
        extra = " [saiu-de-ativo]" if it.get("saiu_de_ativo") else ""
        linhas.append(f"#{num}\t{quando}\t{ato}\t{alvo}\t{quem}{extra}")
    if proxima_chamada:
        linhas.append(f"próxima página: {proxima_chamada}")
    return "\n".join(linhas) + "\n"


def formatar_veredito_tesauro_texto(rel: Mapping[str, Any]) -> str:
    """Renderiza o veredito de `verificar tesauro` segundo `checklist:tesauro`."""
    veredito = "sim (conforme)" if rel.get("conforme") else "nao (divergente)"
    linhas = [
        f"veredito: {veredito} · quesito: checklist:tesauro · "
        f"bloqueantes={rel.get('total_bloqueantes', 0)} · avisos={rel.get('total_avisos', 0)}"
    ]
    for bloco in rel.get("conferencias") or []:
        if not isinstance(bloco, Mapping):
            continue
        tot = int(bloco.get("total") or 0)
        sev = "bloqueante" if bloco.get("bloqueante") else "aviso"
        marca = "ok" if tot == 0 else f"{tot} ({sev})"
        linhas.append(f"  - {bloco.get('regra')} {bloco.get('nome')}: {marca}")
        for ach in (bloco.get("achados") or [])[:_MAX_ACHADOS_TEXTO]:
            linhas.append(f"      * {json.dumps(ach, ensure_ascii=False)}")
        if tot > _MAX_ACHADOS_TEXTO:
            linhas.append(f"      … (+{tot - _MAX_ACHADOS_TEXTO}; use --json ou acervo ler conferencia:{bloco.get('slug')})")
    return "\n".join(linhas) + "\n"


def formatar_veredito_guarda_texto(rel: Mapping[str, Any]) -> str:
    """Renderiza o veredito de `verificar guarda` com contagem e idade das conferências."""
    veredito = "sim (conforme)" if rel.get("conforme") else "nao (divergente)"
    cont = rel.get("por_resultado") or {}
    resumo = ", ".join(f"{k}={v}" for k, v in sorted(cont.items()))
    linhas = [
        f"veredito: {veredito} · quesito: guarda · arquivos={rel.get('total', 0)} · {resumo or 'vazio'}"
    ]
    if rel.get("conferencia_mais_antiga"):
        linhas.append(
            f"idade da conferência: mais antiga={_fmt_data(rel['conferencia_mais_antiga'])} "
            f"({rel.get('idade_max_dias', '?')} d) · mais recente={_fmt_data(rel.get('conferencia_mais_recente'))}"
        )
    else:
        linhas.append("idade da conferência: nenhuma conferência gravada")
    for prob in (rel.get("problemas") or [])[:_MAX_ACHADOS_TEXTO]:
        linhas.append(
            f"  - arquivo:{prob.get('sha256')} · {prob.get('resultado')} · {prob.get('nome_original') or ''}"
        )
    extras = len(rel.get("problemas") or []) - _MAX_ACHADOS_TEXTO
    if extras > 0:
        linhas.append(f"  … (+{extras}; use --json)")
    return "\n".join(linhas) + "\n"


def calcular_idade_dias(iso_texto: str | None) -> int | None:
    """Calcula a idade em dias inteiros entre um timestamp ISO-8601 e agora em UTC."""
    if not iso_texto:
        return None
    try:
        dt = datetime.fromisoformat(str(iso_texto).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = datetime.now(timezone.utc) - dt
        return max(0, delta.days)
    except ValueError:
        return None
