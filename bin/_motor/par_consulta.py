"""`motor rag parear biblioteca` — a comparação das formas de consultar o motor.

Sobre as perguntas do piloto da escada, três formas de consultar o motor, com a MESMA geração, o MESMO k e o
embedder fixo (só muda o texto que chega a ele):

  A  `servido`  a chamada de hoje, como a cadeira a fez e o log guardou (avaliacao/escada-sentido-v1.jsonl)
  C  `frase`    a frase que o DONO escreveu para aquela necessidade (a cadeira não a redige: seria a inferência
                que a comparação mede)
  D  `montada`  a lista que `motor buscar` monta a partir da frase: a frase e a frase com os rótulos do chapéu
                (sem o pedido, porque as chamadas do piloto são anteriores ao #3345 e não o gravaram)

O que sai é o top-8 de cada braço e a sobreposição entre eles, para ler lado a lado.

Com `--do-log` a população não é o piloto: são as chamadas do log com eleito, e os braços são dois, na mesma
geração:

  C  `frase`   a busca de hoje: a necessidade do evento, sem chapéu
  E  `eleito`  a mesma necessidade com o chapéu do evento e `eleicao_chapeu: true` no corpo, só na requisição

Só a lógica mora aqui; a busca entra por `bin/motor`.
"""
from __future__ import annotations

import json
import re

import consulta

K = 8
BRACOS_DO_PAR = ("servido", "frase", "montada")
LETRA = {"servido": "A", "frase": "C", "montada": "D", "eleito": "E"}
NOME = {"servido": "a chamada de hoje", "frase": "a sua frase", "montada": "a lista montada"}

# `parear --do-log`: a população são as chamadas do log com eleito; dois braços, mesma geração e mesmo k.
# C é a busca de hoje (a necessidade, sem chapéu); E é a mesma necessidade com o chapéu e
# `eleicao_chapeu: true` no corpo, só na requisição.
BRACOS_DO_LOG = ("frase", "eleito")
NOME_LOG = {"frase": "a busca de hoje (a necessidade, sem chapéu)", "eleito": "a busca com o eleito do chapéu"}


# --- entrada: as frases do dono ------------------------------------------------------------------------

def ler_frases(texto: str, ids_do_piloto) -> dict:
    """{pergunta_id: {"frase", "chapeu", "cadeira"}}. O arquivo é um objeto JSON: a chave é o id da pergunta do
    piloto; o valor, a frase (string) ou {"frase", "chapeu"?, "cadeira"?}. ValueError diz o que está errado."""
    try:
        bruto = json.loads(texto)
    except ValueError as e:
        raise ValueError(f"o arquivo de frases não é JSON ({e})") from None
    if not isinstance(bruto, dict) or not bruto:
        raise ValueError("o arquivo de frases é um objeto JSON {pergunta_id: frase}, com ao menos uma")
    ids = set(ids_do_piloto)
    fora = sorted(k for k in bruto if k not in ids)
    if fora:
        raise ValueError(f"pergunta(s) que não são do piloto: {', '.join(fora)}")
    out = {}
    for pid, v in bruto.items():
        item = {"frase": v} if isinstance(v, str) else v
        if not isinstance(item, dict) or not isinstance(item.get("frase"), str) or not item["frase"].strip():
            raise ValueError(f"{pid}: falta a frase")
        for campo in ("chapeu", "cadeira"):
            if item.get(campo) is not None and not isinstance(item[campo], str):
                raise ValueError(f"{pid}: {campo} é texto")
        out[pid] = {"frase": " ".join(item["frase"].split()), "chapeu": (item.get("chapeu") or "").strip() or None,
                    "cadeira": (item.get("cadeira") or "").strip() or None}
        if out[pid]["chapeu"] and not out[pid]["cadeira"]:
            raise ValueError(f"{pid}: o chapeu {out[pid]['chapeu']!r} vem com a cadeira (rotas-chapeu.json e cadeira → chapeu)")
    return out


# --- as seções que a busca devolveu --------------------------------------------------------------------

def titulo_da_fonte(f: dict) -> str:
    """Obra › trilha da seção. A trilha do /search já começa no primeiro título da obra, não no nome dela."""
    obra = (f.get("obra") or "").strip()
    trilha = [x for x in (f.get("breadcrumb") or []) if x]
    return f"{obra} › {' › '.join(trilha)}" if trilha else obra


def blocos_do_contexto(contexto: str) -> dict:
    """n -> texto da seção, do campo `contexto` do /search: blocos `[n] (arquivo · section_id) — trilha` separados
    por linha em branco. `fontes[].texto` vem nulo mesmo com texto='secao': o texto mora aqui. O cabeçalho do
    bloco sai (a trilha já está no título); fica o contexto do pai e o corpo da seção."""
    out = {}
    for parte in re.split(r"\n\n(?=\[\d+\] \()", contexto or ""):
        m = re.match(r"\[(\d+)\] \(", parte)
        if m:
            out[int(m.group(1))] = parte.split("\n", 1)[1].strip() if "\n" in parte else ""
    return out


def secoes_do_servido(resposta: dict, k: int = K) -> list:
    """As seções que o /search devolveu (texto='secao'), na ordem do braço. A chave é o uuid da seção
    (o `section_id` curto repete entre obras); o `section_id` e o arquivo ficam para quem resolver o alvo."""
    blocos = blocos_do_contexto(resposta.get("contexto"))
    out, vistas = [], set()
    for f in resposta.get("fontes") or []:
        chave = f.get("secao_id")
        texto = (f.get("texto") or blocos.get(f.get("n")) or "").strip()
        if not chave or chave in vistas or not texto:
            continue
        vistas.add(chave)
        out.append({"chave": chave, "titulo": titulo_da_fonte(f), "texto": texto, "secao_id": chave,
                    "section_id": f.get("section_id"), "arquivo": f.get("arquivo")})
        if len(out) == k:
            break
    return out


def jaccard(a: list, b: list) -> float:
    ca, cb = {s["chave"] for s in a}, {s["chave"] for s in b}
    return len(ca & cb) / max(len(ca | cb), 1)


# --- as três consultas ---------------------------------------------------------------------------------

def consultas(pergunta_do_log: str, frase: str, rotulos) -> dict:
    """{braco: consulta enviada à API}. A lista de D só entra quando difere da frase sozinha: sem chapéu (sem
    rótulos) a lista montada é a própria frase, e D seria C com outro nome."""
    out = {"servido": pergunta_do_log, "frase": frase}
    lista = getattr(consulta, "montar_com_rotulos", consulta.montar)(frase, rotulos)
    if lista != [frase]:
        out["montada"] = lista
    return out


def jaccard_dos_bracos(recuperado: dict) -> dict:
    """Jaccard do top-8 de C e de D contra A (as chaves são o uuid da seção)."""
    a = recuperado.get("servido") or []
    return {LETRA[b] + "xA": round(jaccard(recuperado[b], a), 3)
            for b in ("frase", "montada") if b in recuperado}


def consultas_do_log(necessidade: str, cadeira: str, chapeu: str, rotulos) -> dict:
    """{braco: {"pergunta", "corpo"}} do `parear --do-log`. `pergunta` é a necessidade do evento nos dois
    braços; `corpo` é o que se soma ao corpo da requisição. O braço `frase` não manda `chapeu` nem `eleicao_chapeu` (a busca
    de hoje); o `eleito` manda o chapéu {cadeira, chapeu, rotulos} e `eleicao_chapeu: true`, só nesta requisição."""
    return {"frase": {"pergunta": necessidade, "corpo": {}},
            "eleito": {"pergunta": necessidade,
                       "corpo": {"chapeu": {"cadeira": cadeira, "chapeu": chapeu, "rotulos": list(rotulos)},
                                 "eleicao_chapeu": True}}}


def jaccard_eleito(recuperado: dict) -> dict:
    """Jaccard do top-8 do eleito (E) contra a busca de hoje (C); {} se falta um dos dois braços."""
    if "eleito" in recuperado and "frase" in recuperado:
        return {"ExC": round(jaccard(recuperado["eleito"], recuperado["frase"]), 3)}
    return {}


# --- o que o dono lê -----------------------------------------------------------------------------------

def linha_da_tabela(i: int, pid: str, frase: str, jacc: dict, tem_montada: bool) -> str:
    cxa = jacc.get("CxA", "-")
    dxa = jacc.get("DxA", "-") if tem_montada else "= C (sem chapéu)"
    return f"| {i} | {pid[4:]} | {frase[:60]} | {cxa} | {dxa} |"


def tabela(linhas: list) -> str:
    return "\n".join(["| # | pergunta | sua frase | Jaccard C×A | Jaccard D×A |",
                      "|---|---|---|---|---|", *linhas])


def blocos_markdown(itens: list) -> str:
    """Um bloco por pergunta: a chamada de hoje, a frase e os títulos do top-8 de cada braço.
    `itens`: [{id, pergunta_do_log, frase, recuperado, jaccard}]."""
    out = []
    for i, it in enumerate(itens, 1):
        out += [f"### {i}. {it['frase']}", "", f"- chamada de hoje (A): `{it['pergunta_do_log'][:140]}`",
                "- Jaccard do top-8 contra A: " + (", ".join(f"{k} {v}" for k, v in it["jaccard"].items()) or "-"), ""]
        for b in BRACOS_DO_PAR:
            if b in it["recuperado"]:
                out.append(f"**{LETRA[b]} — {NOME[b]}**")
                out += [f"{n}. {s['titulo'][:110]}" for n, s in enumerate(it["recuperado"][b], 1)] or ["(nenhuma seção)"]
                out.append("")
    return "\n".join(out)


# --- o que o dono lê, sobre as chamadas do log ----------------------------------------------------------------

def linha_da_tabela_log(i: int, pid: str, necessidade: str, cadeira: str, chapeu: str, jacc: dict) -> str:
    return f"| {i} | {pid} | {necessidade[:60]} | {cadeira}/{chapeu} | {jacc.get('ExC', '-')} |"


def tabela_log(linhas: list) -> str:
    return "\n".join(["| # | evento | necessidade | cadeira/chapéu | Jaccard E×C |", "|---|---|---|---|---|", *linhas])


def blocos_markdown_log(itens: list) -> str:
    """Um bloco por chamada do log: a necessidade, o evento, o Jaccard do top-8 E×C e os títulos de cada braço.
    `itens`: [{id, frase, cadeira, chapeu, recuperado, jaccard}]."""
    out = []
    for i, it in enumerate(itens, 1):
        out += [f"### {i}. {it['frase']}", "", f"- evento do log: `{it['id']}` · {it['cadeira']}/{it['chapeu']}",
                "- Jaccard do top-8, E contra C: " + (", ".join(f"{k} {v}" for k, v in it["jaccard"].items()) or "-"), ""]
        for b in BRACOS_DO_LOG:
            if b in it["recuperado"]:
                out.append(f"**{LETRA[b]} — {NOME_LOG[b]}**")
                out += [f"{n}. {s['titulo'][:110]}" for n, s in enumerate(it["recuperado"][b], 1)] or ["(nenhuma seção)"]
                out.append("")
    return "\n".join(out)
