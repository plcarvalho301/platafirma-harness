# componente: componente:verbo-acervo
"""Formatação em texto e JSON das leituras e verificações do verbo `acervo` via API."""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

_MAX_ACHADOS_TEXTO = 10


@dataclass(frozen=True)
class EnvelopeLeitura:
    """Cabeça comum de resposta `--json` para `acervo ler`."""

    chave: str
    classe: str
    conteudo: str
    dado: Any
    versao: str | None = None
    linhas: list[int] | None = None
    parcial: bool = False
    avisos: Sequence[str] = field(default_factory=tuple)
    proximo: str | None = None

    def para_dict(self) -> dict[str, Any]:
        """Serializa o envelope no contrato comum de `ler --json`."""
        return {
            "chave": self.chave,
            "classe": self.classe,
            "versao": self.versao,
            "conteudo": self.conteudo,
            "linhas": self.linhas,
            "parcial": self.parcial,
            "avisos": list(self.avisos),
            "proximo": self.proximo,
            "dado": None if self.parcial else self.dado,
        }


@dataclass(frozen=True)
class EnvelopeLista:
    """Cabeça comum de resposta `--json` para `acervo listar`."""

    classe: str
    itens: Any
    total: int
    cursor: str | None = None
    proximo: str | None = None
    dado: Any = None
    avisos: Sequence[str] = field(default_factory=tuple)

    def para_dict(self) -> dict[str, Any]:
        """Serializa o envelope no contrato comum de `listar --json`."""
        corpo: dict[str, Any] = {
            "classe": self.classe,
            "itens": self.itens,
            "total": self.total,
            "parcial": self.cursor is not None,
            "cursor": self.cursor,
            "avisos": list(self.avisos),
            "proximo": self.proximo,
        }
        if self.dado is not None:
            corpo["dado"] = self.dado
        return corpo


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
    return recorte, [ini_ef, fim_ef, total], ini_ef > 1 or fim_ef < total


def _linhas_estado_obra(obra: Mapping[str, Any]) -> list[str]:
    linhas: list[str] = []
    arq = obra.get("arquivo")
    if isinstance(arq, Mapping) and arq.get("sha256"):
        conf = (arq.get("conferencia") or {}).get("resultado") or "-"
        pags = f", {arq['paginas']} págs." if arq.get("paginas") is not None else ""
        linhas.append(f"arquivo: arquivo:{arq['sha256']} ({arq.get('formato') or '-'}, {arq.get('tamanho')} bytes{pags}, guarda={conf})")
    elif isinstance(arq, str) and arq:
        linhas.append(f"arquivo: arquivo:{arq}")

    imp = obra.get("impressao")
    if isinstance(imp, Mapping) and imp.get("hash"):
        esp_b = (imp.get("espelho") or {}).get("bytes")
        extra = f", {esp_b} bytes" if esp_b is not None else ""
        linhas.append(f"impressão: {imp['hash']} ({imp.get('metodo') or '-'}{extra})")

    reparo = obra.get("reparo")
    if isinstance(reparo, Mapping) and reparo:
        linhas.append(f"reparo: {reparo.get('motivo') or '-'} (desde {_fmt_data(reparo.get('desde'))})")
    return linhas


def _linhas_conceitos_secoes_obra(cod: str, obra: Mapping[str, Any]) -> list[str]:
    linhas: list[str] = []
    conceitos = [c for c in (obra.get("conceitos") or []) if isinstance(c, Mapping)]
    if conceitos:
        linhas.append(f"conceitos ({len(conceitos)}):")
        linhas.extend(
            f"  - {c.get('codigo') or ''} · {c.get('nome') or '-'} ({c.get('tipo') or '-'})"
            + (" [origem]" if c.get("eh_origem") else "")
            for c in conceitos
        )
    secoes = [s for s in (obra.get("secoes") or []) if isinstance(s, Mapping)]
    if secoes:
        linhas.append(f"seções nível 1 ({len(secoes)}):")
        for s in secoes:
            pags = s.get("paginas")
            p_txt = (
                f" [p. {pags.get('inicial')}-{pags.get('final')}]"
                if isinstance(pags, Mapping) and (pags.get("inicial") is not None or pags.get("final") is not None)
                else ""
            )
            linhas.append(f"  - {cod}#{s.get('ancora') or ''} · {s.get('titulo') or '(sem título)'}{p_txt}")
    return linhas


def _linhas_ficha_obra(obra: Mapping[str, Any]) -> list[str]:
    campos = (
        "titulo", "subtitulo", "titulo_traduzido", "tipo_documento", "familia_documento",
        "vinculacao", "genero_prosa", "lingua", "edicao", "data_publicacao", "publicador",
        "publicado_em", "documento_casa",
    )
    linhas = ["", "---"]
    linhas.extend(f"{nome}: {_yaml_valor(obra[nome])}" for nome in campos if obra.get(nome) not in (None, ""))
    resps = [r for r in (obra.get("responsaveis") or []) if isinstance(r, Mapping)]
    if resps:
        linhas.append("responsaveis:")
        linhas.extend(
            f"  - {{agente: {_yaml_valor(r.get('nome') or r.get('agente'))}, "
            f"papel: {_yaml_valor(r.get('papel'))}, codigo: {_yaml_valor(r.get('agente'))}}}"
            for r in resps
        )
    idents = [i for i in (obra.get("identificadores") or []) if isinstance(i, Mapping)]
    if idents:
        linhas.append("identificadores:")
        linhas.extend(
            f"  - {{esquema: {_yaml_valor(i.get('esquema'))}, valor: {_yaml_valor(i.get('valor'))}}}"
            for i in idents
        )
    if obra.get("tags"):
        linhas.append(f"tags: {_yaml_valor(obra['tags'])}")
    linhas.append("---")
    if obra.get("resumo"):
        linhas.append(str(obra["resumo"]).strip())
    if obra.get("nota"):
        if obra.get("resumo"):
            linhas.append("")
        linhas.append(str(obra["nota"]).strip())
    return linhas


def formatar_obra_texto(obra: Mapping[str, Any]) -> str:
    """Renderiza `ler <obra>` com situação, arquivo, impressão, conceitos, seções nível 1 e ficha."""
    cod = str(obra.get("codigo") or "")
    sit = str(obra.get("situacao") or "")
    tit = str(obra.get("titulo") or "(sem título)")
    ver = obra.get("versao")
    cab = f"{cod} · {sit} · {tit}" + (f" · v{ver}" if ver is not None else "")
    linhas = [cab, *_linhas_estado_obra(obra), *_linhas_conceitos_secoes_obra(cod, obra), *_linhas_ficha_obra(obra)]
    return "\n".join(linhas).rstrip() + "\n"


def _parte_secao_ref(sec: Any) -> str:
    if not isinstance(sec, Mapping):
        return ""
    tit = str(sec.get("titulo") or "")
    anc = str(sec.get("ancora") or "")
    if tit:
        return f"seção «{tit}» (#{anc})" if anc else f"seção «{tit}»"
    return f"#{anc}" if anc else ""


def _parte_paginas_ref(pags: Any) -> str:
    if not isinstance(pags, Mapping):
        return ""
    ini, fim = pags.get("inicial"), pags.get("final")
    if ini is None and fim is None:
        return ""
    return f"p. {ini}" if ini == fim else f"p. {ini}-{fim}"


def formatar_referencia_citacao(ref: Mapping[str, Any]) -> str:
    """Formata o bloco de referência bibliográfica pronta para citar."""
    autores = [str(r["nome"]) for r in (ref.get("responsaveis") or []) if isinstance(r, Mapping) and r.get("nome")]
    rodape = f"obra {ref.get('obra') or ''}" + (f" · impressão {ref['impressao']}" if ref.get("impressao") else "")
    partes = [
        "; ".join(autores),
        str(ref.get("titulo") or ""),
        str(ref.get("edicao") or ""),
        str(ref.get("data_publicacao") or ""),
        _parte_secao_ref(ref.get("secao")),
        _parte_paginas_ref(ref.get("paginas")),
        rodape,
    ]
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
    cab = f"{obra_cod}#{secao.get('ancora') or ''} · {secao.get('titulo') or '(sem título)'}"
    if secao.get("recorte"):
        cab += f" · {secao['recorte']}"
    texto, linhas_info, parcial = _recortar_linhas(str(secao.get("texto") or ""), faixa_linhas)
    blocos = [cab, "", texto.rstrip()]
    if isinstance(ref_obj, Mapping) and ref_obj:
        blocos.extend(["", "---", f"Referência: {formatar_referencia_citacao(ref_obj)}"])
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
    conf = arq.get("conferencia") or {}
    conf_res = str(conf.get("resultado") or "-")
    linhas = [
        f"arquivo:{sha} · {arq.get('formato') or '-'} · {arq.get('tamanho')} bytes · guarda={conf_res}",
        f"nome_original: {arq.get('nome_original') or '-'}",
        f"identificacao: {arq.get('identificacao') or '-'}",
        f"paginas: {arq.get('paginas') if arq.get('paginas') is not None else '-'}",
        f"lingua_detectada: {arq.get('lingua_detectada') or '-'}",
        f"conferencia: {conf_res} ({_fmt_data(conf.get('em'))})",
        f"url: {url_conteudo}",
    ]
    if arq.get("obras"):
        linhas.append(f"obras: {', '.join(str(o) for o in arq['obras'])}")
    return "\n".join(linhas) + "\n"


def formatar_agente_texto(agente: Mapping[str, Any]) -> str:
    """Renderiza `ler agente:<codigo>` com variantes e obras vinculadas."""
    linhas = [f"agente:{agente.get('codigo') or ''} · {agente.get('tipo_agente') or '-'} · {agente.get('nome') or '-'}"]
    if agente.get("variantes"):
        linhas.append(f"variantes: {', '.join(str(v) for v in agente['variantes'])}")
    obras = [o for o in (agente.get("obras") or []) if isinstance(o, Mapping)]
    if obras:
        linhas.append(f"obras ({len(obras)}):")
        linhas.extend(f"  - {o.get('codigo')} · {o.get('papel')} · {o.get('titulo')}" for o in obras)
    return "\n".join(linhas) + "\n"


def _nome_preferido_conceito(doc: Mapping[str, Any]) -> str:
    ficha = doc.get("ficha")
    if isinstance(ficha, Mapping) and ficha.get("nome_preferido"):
        return str(ficha["nome_preferido"])
    if doc.get("nome"):
        return str(doc["nome"])
    nomes = doc.get("nomes")
    if isinstance(nomes, list):
        return next((str(n["forma"]) for n in nomes if isinstance(n, Mapping) and n.get("tipo") == "preferido" and n.get("forma")), "(sem nome)")
    return "(sem nome)"


def _linhas_relacoes_conceito(doc: Mapping[str, Any]) -> list[str]:
    linhas: list[str] = []
    for chave_rel in ("pais", "filhos", "laterais", "disjuntas"):
        rels = [r for r in (doc.get(chave_rel) or []) if isinstance(r, Mapping)]
        if not rels:
            continue
        linhas.append(f"{chave_rel} ({len(rels)}):")
        for r in rels:
            rtipo = str(r.get("tipo") or "")
            prof = f", d={r['profundidade']}" if r.get("profundidade") is not None else ""
            frase = f" — {str(r['frase']).strip()}" if str(r.get("frase") or "").strip() else ""
            linhas.append(f"  - {r.get('codigo') or ''}" + (f" ({rtipo}{prof})" if rtipo else "") + frase)
    return linhas


def _linhas_lastro_conceito(doc: Mapping[str, Any]) -> list[str]:
    linhas: list[str] = []
    lastro = [it for it in (doc.get("lastro") or []) if isinstance(it, Mapping)]
    if lastro:
        linhas.append(f"obras que sustentam ({len(lastro)}):")
        linhas.extend(
            f"  - {it.get('obra') or ''} ({it.get('tipo') or '-'})"
            + (" [origem]" if it.get("eh_origem") else "")
            + (f" — {str(it['frase']).strip()}" if str(it.get("frase") or "").strip() else "")
            for it in lastro
        )
    garantias = [g for g in (doc.get("garantias") or []) if isinstance(g, Mapping)]
    if garantias:
        linhas.append(f"garantias ({len(garantias)}):")
        linhas.extend(
            f"  - [{g.get('garantia') or '-'}]" + (f" obra={g['obra']}" if g.get("obra") else "") + f" {g.get('texto') or ''}".rstrip()
            for g in garantias
        )
    return linhas


def _linhas_verbete_corpo(verbete: Any) -> list[str]:
    if not isinstance(verbete, Mapping) or not (verbete.get("abertura") or verbete.get("secoes")):
        return []
    linhas = ["", "---", ""]
    if verbete.get("abertura"):
        linhas.append(str(verbete["abertura"]).strip())
    for sec in verbete.get("secoes") or []:
        if isinstance(sec, Mapping):
            linhas.extend(["", f"## {sec.get('titulo') or ''}".rstrip(), "", str(sec.get("corpo") or "").strip()])
    return linhas


def formatar_conceito_texto(doc: Mapping[str, Any]) -> str:
    """Renderiza `ler <conceito>` com ficha, nomes, papéis, relações, obras de lastro e verbete."""
    ver = doc.get("versao")
    cab = f"{doc.get('codigo') or ''} · {doc.get('estado') or ''} · {_nome_preferido_conceito(doc)}" + (f" · v{ver}" if ver is not None else "")
    linhas = [cab]
    ficha = doc.get("ficha")
    if isinstance(ficha, Mapping):
        campos = ("familia", "natureza", "estatuto", "comunidade", "pergunta_competencia", "nota_historica")
        linhas.extend(f"{c}: {ficha[c]}" for c in campos if ficha.get(c))
    if doc.get("papeis"):
        p_txt = ", ".join(
            f"{p.get('papel')} ({p.get('raia')}/d{p.get('degrau')})" if isinstance(p, Mapping) else str(p)
            for p in doc["papeis"]
        )
        linhas.append(f"papéis: {p_txt}")
    nomes = [n for n in (doc.get("nomes") or []) if isinstance(n, Mapping)]
    if nomes:
        linhas.append("nomes:")
        linhas.extend(f"  - [{n.get('tipo')}/{n.get('lingua') or '-'}] {n.get('forma')}" for n in nomes)
    linhas.extend(_linhas_relacoes_conceito(doc))
    linhas.extend(_linhas_lastro_conceito(doc))
    linhas.extend(_linhas_verbete_corpo(doc.get("verbete")))
    return "\n".join(linhas).rstrip() + "\n"


def formatar_verbete_texto(doc: Mapping[str, Any], *, faixa_linhas: str | None = None) -> tuple[str, list[int] | None, bool]:
    """Renderiza `ler <conceito>.verbete` com abertura e seções."""
    ver = doc.get("versao")
    cab = f"{doc.get('codigo') or ''}.verbete · {_nome_preferido_conceito(doc)}" + (f" · v{ver}" if ver is not None else "")
    verbete = doc.get("verbete") or {}
    partes: list[str] = []
    if isinstance(verbete, Mapping):
        if verbete.get("abertura"):
            partes.append(str(verbete["abertura"]).strip())
        partes.extend(
            f"## {sec.get('titulo') or ''}\n\n{str(sec.get('corpo') or '').strip()}".strip()
            for sec in (verbete.get("secoes") or [])
            if isinstance(sec, Mapping)
        )
    texto, linhas_info, parcial = _recortar_linhas("\n\n".join(p for p in partes if p), faixa_linhas)
    if linhas_info:
        cab += f" · linhas {linhas_info[0]}-{linhas_info[1]} de {linhas_info[2]}"
    return f"{cab}\n\n{texto.rstrip()}\n", linhas_info, parcial


def formatar_candidato_texto(cand: Mapping[str, Any]) -> str:
    """Renderiza `ler candidato:<id>`."""
    linhas = [
        f"candidato:{cand.get('id')} · {cand.get('destino') or 'pendente'} · {cand.get('termo') or ''}",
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


def formatar_lote_texto(doc: Mapping[str, Any]) -> str:
    """Renderiza `ler lote:<n>` com resumo agregado e lista de itens com estado, obra e pendência."""
    num = doc.get("numero")
    lote_ref = doc.get("lote") or (f"lote:{num}" if num is not None else str(doc.get("codigo") or "lote"))
    cab = (
        f"{lote_ref} · {doc.get('tipo') or 'entrada'} · {doc.get('estado') or ''} · "
        f"metodo={doc.get('metodo') or '-'}"
    )
    resumo = (
        f"itens: {doc.get('total_itens', 0)} "
        f"(concluidos={doc.get('concluidos', 0)}, pendentes={doc.get('pendentes', 0)}, "
        f"em_execucao={doc.get('em_execucao', 0)}, aguardando_decisao={doc.get('pendentes_decisao', 0)}, "
        f"cancelados={doc.get('cancelados', 0)})"
    )
    linhas = [cab, resumo]
    for it in doc.get("itens") or []:
        if not isinstance(it, Mapping):
            continue
        partes = [f"  {it.get('posicao')}. [{it.get('estado')}] {it.get('nome') or '-'}"]
        if it.get("obra"):
            partes.append(f"obra={it['obra']}")
        if it.get("pendencia"):
            partes.append(f"pendencia={it['pendencia']}")
        if it.get("decisao"):
            partes.append(f"decisao={it['decisao']}")
        rel = it.get("relatorio")
        if isinstance(rel, Mapping):
            if rel.get("obra_existente"):
                partes.append(f"existente={rel['obra_existente']}")
            elif rel.get("erro"):
                partes.append(f"erro={str(rel['erro'])[:120]}")
        linhas.append(" | ".join(partes))
    return "\n".join(linhas) + "\n"


def formatar_lista_lotes_texto(
    itens: Sequence[Mapping[str, Any]],
    *,
    total: int,
    proxima_chamada: str | None = None,
) -> str:
    """Renderiza `listar lote` com número, tipo, estado e contagens por lote."""
    linhas = [f"lotes · {len(itens)} de {total}"]
    for it in itens:
        ref = it.get("lote") or f"lote:{it.get('numero')}"
        linhas.append(
            f"{ref}\t{it.get('tipo') or '-'}\t{it.get('estado') or '-'}\t"
            f"itens={it.get('total_itens', 0)} (ok={it.get('concluidos', 0)}, "
            f"dec={it.get('pendentes_decisao', 0)}, pend={it.get('pendentes', 0)})"
        )
    if proxima_chamada:
        linhas.append(f"próxima: {proxima_chamada}")
    return "\n".join(linhas) + "\n"


def formatar_lista_valores_texto(nome: str, itens: Sequence[Mapping[str, Any]]) -> str:
    """Renderiza `ler lista:<nome>` ou `listar lista <nome>`."""
    linhas = [f"lista:{nome} · {len(itens)} valor(es)"]
    linhas.extend(
        "\t".join(
            p for p in (
                str(it.get("chave") or it.get("valor") or it.get("id") or ""),
                str(it.get("rotulo") or it.get("nome") or it.get("descricao") or ""),
                str(it.get("definicao") or it.get("nota") or "").replace("\n", " ").strip(),
            ) if p
        )
        for it in itens
    )
    return "\n".join(linhas) + "\n"


def _fechar_lista(linhas: list[str], proxima_chamada: str | None) -> str:
    if proxima_chamada:
        linhas.append(f"próxima página: {proxima_chamada}")
    return "\n".join(linhas) + "\n"


def formatar_lista_obras_texto(itens: Sequence[Mapping[str, Any]], *, total: int, proxima_chamada: str | None) -> str:
    """Renderiza `listar obra` uma obra por linha com situação e tipo."""
    linhas = [f"obras · {len(itens)} de {total}"]
    linhas.extend(
        f"{it.get('codigo') or ''}\t{it.get('situacao') or '-'}\t{it.get('tipo_documento') or '-'}\t{it.get('titulo') or '(sem título)'}"
        + (f"\t[{', '.join(str(a) for a in it['achada_por'])}]" if isinstance(it.get("achada_por"), list) and it["achada_por"] else "")
        for it in itens
    )
    return _fechar_lista(linhas, proxima_chamada)


def formatar_lista_secoes_texto(obra: str, recorte: str, itens: Sequence[Mapping[str, Any]], *, total: int, proxima_chamada: str | None) -> str:
    """Renderiza `listar secao <obra>`."""
    linhas = [f"secoes · {obra} · {recorte} · {len(itens)} de {total}"]
    linhas.extend(
        f"{it.get('ancora') or ''}\tn{it.get('nivel')}\t{it.get('byte_inicial')}-{it.get('byte_final')}\t{it.get('titulo') or '(sem título)'}"
        for it in itens
    )
    return _fechar_lista(linhas, proxima_chamada)


def formatar_lista_agentes_texto(itens: Sequence[Mapping[str, Any]], *, total: int, proxima_chamada: str | None) -> str:
    """Renderiza `listar agente`."""
    linhas = [f"agentes · {len(itens)} de {total}"]
    linhas.extend(
        f"agente:{it.get('codigo')}\t{it.get('tipo_agente') or '-'}\t{it.get('obras', 0)} obra(s)\t{it.get('nome') or ''}"
        for it in itens
    )
    return _fechar_lista(linhas, proxima_chamada)


def formatar_lista_tags_texto(itens: Sequence[Mapping[str, Any]], *, total: int, proxima_chamada: str | None) -> str:
    """Renderiza `listar tag`."""
    linhas = [f"tags · {len(itens)} de {total}"]
    linhas.extend(f"{it.get('rotulo') or it.get('tag') or ''}\t{it.get('obras', 0)} obra(s)" for it in itens)
    return _fechar_lista(linhas, proxima_chamada)


def formatar_lista_arquivos_texto(itens: Sequence[Mapping[str, Any]], *, total: int, proxima_chamada: str | None) -> str:
    """Renderiza `listar arquivo`."""
    linhas = [f"arquivos · {len(itens)} de {total}"]
    linhas.extend(
        f"arquivo:{it.get('sha256')}\t{it.get('formato') or '-'}\t{it.get('tamanho', 0)}\t"
        f"{(it.get('conferencia') or {}).get('resultado') or '-'}\t{it.get('nome_original') or ''}"
        for it in itens
    )
    return _fechar_lista(linhas, proxima_chamada)


def formatar_lista_conceitos_texto(itens: Sequence[Mapping[str, Any]], *, total: int, proxima_chamada: str | None) -> str:
    """Renderiza `listar conceito`."""
    linhas = [f"conceitos · {len(itens)} de {total}"]
    for it in itens:
        papeis = ",".join(str(p.get("papel") if isinstance(p, Mapping) else p) for p in (it.get("papeis") or [])) or "-"
        linhas.append(f"{it.get('codigo') or ''}\t{it.get('estado') or '-'}\t{papeis}\t{_nome_preferido_conceito(it)}")
    return _fechar_lista(linhas, proxima_chamada)


def formatar_lista_candidatos_texto(itens: Sequence[Mapping[str, Any]], *, total: int, proxima_chamada: str | None) -> str:
    """Renderiza `listar candidato`."""
    linhas = [f"candidatos · {len(itens)} de {total}"]
    linhas.extend(
        f"candidato:{it.get('id')}\t{it.get('destino') or 'pendente'}\t{it.get('origem') or '-'}\t{it.get('termo') or ''}"
        for it in itens
    )
    return _fechar_lista(linhas, proxima_chamada)


def formatar_lista_conferencias_texto(itens: Sequence[Mapping[str, Any]]) -> str:
    """Renderiza `listar conferencia`."""
    linhas = [f"conferencias · {len(itens)}"]
    linhas.extend(
        f"{it.get('regra')}\t{it.get('nome')}\t{'bloqueante' if it.get('bloqueante') else 'aviso'}\t{it.get('total', 0)}"
        for it in itens
    )
    return "\n".join(linhas) + "\n"


def formatar_lista_mudancas_texto(registro: str, itens: Sequence[Mapping[str, Any]], *, total: int, proxima_chamada: str | None) -> str:
    """Renderiza `listar mudanca` para o registro do acervo ou do tesauro."""
    linhas = [f"mudancas · {registro} · {len(itens)} de {total}"]
    linhas.extend(
        f"#{it.get('numero')}\t{_fmt_data(it.get('em'))}\t{it.get('ato') or ''}\t"
        f"{it.get('obra') or it.get('conceito') or '-'}\t{it.get('cadeira') or it.get('sujeito') or '-'}"
        + (" [saiu-de-ativo]" if it.get("saiu_de_ativo") else "")
        for it in itens
    )
    return _fechar_lista(linhas, proxima_chamada)


def formatar_veredito_tesauro_texto(rel: Mapping[str, Any]) -> str:
    """Renderiza o veredito de `verificar tesauro` segundo `checklist:tesauro`."""
    veredito = "sim (conforme)" if rel.get("conforme") else "nao (divergente)"
    cab = (
        f"veredito: {veredito} · quesito: checklist:tesauro · "
        f"bloqueantes={rel.get('total_bloqueantes', 0)} · avisos={rel.get('total_avisos', 0)}"
    )
    linhas = [cab]
    for bloco in rel.get("conferencias") or []:
        if not isinstance(bloco, Mapping):
            continue
        tot = int(bloco.get("total") or 0)
        sev = "bloqueante" if bloco.get("bloqueante") else "aviso"
        linhas.append(f"  - {bloco.get('regra')} {bloco.get('nome')}: {'ok' if tot == 0 else f'{tot} ({sev})'}")
        linhas.extend(f"      * {json.dumps(ach, ensure_ascii=False)}" for ach in (bloco.get("achados") or [])[:_MAX_ACHADOS_TEXTO])
        if tot > _MAX_ACHADOS_TEXTO:
            linhas.append(f"      … (+{tot - _MAX_ACHADOS_TEXTO}; use --json ou acervo ler conferencia:{bloco.get('slug')})")
    return "\n".join(linhas) + "\n"


def formatar_veredito_guarda_texto(rel: Mapping[str, Any]) -> str:
    """Renderiza o veredito de `verificar guarda` com contagem e idade das conferências."""
    veredito = "sim (conforme)" if rel.get("conforme") else "nao (divergente)"
    resumo = ", ".join(f"{k}={v}" for k, v in sorted((rel.get("por_resultado") or {}).items()))
    linhas = [f"veredito: {veredito} · quesito: guarda · arquivos={rel.get('total', 0)} · {resumo or 'vazio'}"]
    if rel.get("conferencia_mais_antiga"):
        linhas.append(
            f"idade da conferência: mais antiga={_fmt_data(rel['conferencia_mais_antiga'])} "
            f"({rel.get('idade_max_dias', '?')} d) · mais recente={_fmt_data(rel.get('conferencia_mais_recente'))}"
        )
    else:
        linhas.append("idade da conferência: nenhuma conferência gravada")
    probs = rel.get("problemas") or []
    linhas.extend(
        f"  - arquivo:{p.get('sha256')} · {p.get('resultado')} · {p.get('nome_original') or ''}"
        for p in probs[:_MAX_ACHADOS_TEXTO]
    )
    if len(probs) > _MAX_ACHADOS_TEXTO:
        linhas.append(f"  … (+{len(probs) - _MAX_ACHADOS_TEXTO}; use --json)")
    return "\n".join(linhas) + "\n"


def calcular_idade_dias(iso_texto: str | None) -> int | None:
    """Calcula a idade em dias inteiros entre um timestamp ISO-8601 e agora em UTC."""
    if not iso_texto:
        return None
    dt = datetime.fromisoformat(str(iso_texto).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return max(0, (datetime.now(timezone.utc) - dt).days)
