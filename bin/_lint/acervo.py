#!/usr/bin/env python3
"""acervo — lint da lista antipadroes-do-acervo exclusivamente via `api:acervo`.

Consome obras, lista `tipo-documento` e conceitos através de `ClienteAcervo`
(`lib/acervo/cliente.py`), sem abrir banco antigo nem banco do acervo diretamente.
Critérios do gabarito antigo sem equivalente no modelo novo (`B3`, `B4`, `B6`, `D11`)
saem em `nao_rodou` até a atualização do gabarito.
"""
from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

_HARNESS_DIR = Path(__file__).resolve().parents[2]
_LIB_DIR = _HARNESS_DIR / "lib"
if str(_LIB_DIR) not in sys.path:
    sys.path.insert(0, str(_LIB_DIR))

from acervo.cliente import ClienteAcervo, ErroAPI

from .lista import resolver_lista

CHAVE_LISTA = "antipadroes-do-acervo"
MARCA_CONFERIDO = "[B-titulo: conferido]"
_MAX_PALAVRAS_ROTULO = 3
_MIN_LETRAS_CAIXA_ALTA = 12
_MAX_TITULO_ROTULO = 80
_TAM_HEX_TITULO = 32
_LIMITE_PAGINA = 200
_MAX_PAGINAS = 50
_SAIDA_OK = 0
_SAIDA_DIVERGENTE = 1
_SAIDA_FORMA = 2
_SAIDA_INDETERMINAVEL = 5

DETECTORES = {
    "A1": "`titulo` sem espaço e com `-` ou `_`, sem `[B-titulo: conferido]` em `anotacao`",
    "A2": "`titulo` contém ` -- `, ` _ `, `Anna's Archive`, `libgen`, `z-lib` ou sequência hexadecimal de 32 caracteres",
    "A3": "`titulo` sem espaço, sem `-` e sem `_`, sem `[B-titulo: conferido]` em `anotacao`",
    "A4": "`titulo` contém `+`, ou não tem letra minúscula e tem 12 letras ou mais, fora da família ato-normativo e sem `[B-titulo: conferido]` em `anotacao`",
    "T1": "`especie_id` nulo",
    "T2": "espécie `norma-tecnica` e nenhum `emitido_por` na lista de organismos de normalização (Contrapontos)",
    "B1": "campo marcado `exige` para a espécie e nulo na obra",
    "B2": "campo marcado `nao comporta` para a espécie e preenchido na obra",
    "B3": "`dominio_id` nulo",
    "B4": "`dominio_id` preenchido e `subdominio_id` nulo",
    "B6": "obra da espécie `lista-de-verificacao` sem linha de derivação",
    "G6": "obra com `reparo_em` preenchido e `reparo_motivo` nulo",
    "S12": "obra com `reparo_em` preenchido que `acervo listar biblioteca obra --sobre <título da obra>` devolve",
    "C1": "obra da coleção firma com apenas 1 conceito distinto em `tesauro.lastro` (banco `acervo`)",
    "D3": "conceito ativo sem linha de tipo `'variante'` em `tesauro.rotulo` (banco `acervo`)",
    "D4": "conceito ativo com apenas 1 obra distinta em `tesauro.lastro` (banco `acervo`)",
    "D7": "forma do rótulo preferido em `tesauro.rotulo` (banco `acervo`) com mais de três palavras fora das palavras funcionais (Contrapontos)",
    "D8": "forma do rótulo preferido em `tesauro.rotulo` (banco `acervo`) contém ` vs `, ` versus `, ` antes de ` ou ` depois de `",
    "D11": "o HermiT sobre a projeção formal acusa a classe `ref:<slug>` equivalente a `owl:Nothing`; o plano de `acervo definir` e `acervo relacionar` mostra a contagem e os nomes que saem",
}

SEM_PREDICADO = {
    "C2": "exige trechos da obra fora da consulta de catálogo do lint",
    "B3": "sem equivalente no modelo novo de api:acervo (domínio por obra retirado)",
    "B4": "sem equivalente no modelo novo de api:acervo (subdomínio por obra retirado)",
    "B6": "sem equivalente no modelo novo de api:acervo (derivação de lista fora da API)",
    "D11": "projeção formal OWL/HermiT fora de api:acervo até revisão do gabarito",
}

CAMPOS_INCIDENCIA = ("emitido_por", "publicacao", "id_canonico")
_HEX32 = re.compile(rf"[0-9a-fA-F]{{{_TAM_HEX_TITULO}}}")


class ErroAcervo(Exception):
    """Erro operacional ao consultar `api:acervo` durante o lint."""

    def __init__(self, rc: int, msg: str) -> None:
        super().__init__(msg)
        self.rc = rc
        self.msg = msg


def _paginar(buscar_pagina: Callable[[Mapping[str, Any]], Any], params_base: Mapping[str, Any]) -> list[dict[str, Any]]:
    itens: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(_MAX_PAGINAS):
        params = dict(params_base)
        params["limite"] = _LIMITE_PAGINA
        if cursor is not None:
            params["cursor"] = cursor
        try:
            dados = buscar_pagina(params).dados
        except ErroAPI as exc:
            raise ErroAcervo(exc.saida, str(exc)) from exc
        if not isinstance(dados, Mapping):
            break
        itens.extend(it for it in (dados.get("itens") or ()) if isinstance(it, Mapping))
        prox = dados.get("proximo")
        if prox is None:
            break
        cursor = str(prox)
    return itens


def _mapa_tipos_documento(cli: ClienteAcervo) -> dict[str, Mapping[str, Any]]:
    try:
        dados = cli.listar_lista_acervo("tipo-documento").dados
    except ErroAPI as exc:
        raise ErroAcervo(exc.saida, str(exc)) from exc
    itens = dados.get("itens") if isinstance(dados, Mapping) else (dados if isinstance(dados, list) else [])
    return {
        str(it.get("codigo") or it.get("slug") or ""): it
        for it in (itens or ())
        if isinstance(it, Mapping) and (it.get("codigo") or it.get("slug"))
    }


def _converter_obra(bruta: Mapping[str, Any], tipos_doc: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    tipo_cod = str(bruta.get("tipo_documento") or "").strip()
    info_tipo = tipos_doc.get(tipo_cod) or {}
    emitentes = [str(bruta["publicador"])] if bruta.get("publicador") else []
    ids = bruta.get("identificadores") if isinstance(bruta.get("identificadores"), list) else []
    id_canon = str(ids[0].get("valor") or "") if ids and isinstance(ids[0], Mapping) else ""
    return {
        "id": str(bruta.get("codigo") or ""),
        "titulo": str(bruta.get("titulo") or ""),
        "anotacao": "",
        "especie": tipo_cod or None,
        "familia": str(info_tipo.get("familia") or "") or None,
        "tem_especie": bool(tipo_cod),
        "emitido_por": emitentes,
        "publicacao": bruta.get("data_publicacao"),
        "id_canonico": id_canon or None,
        "incide_emitido_por": info_tipo.get("incide_emitido_por") or info_tipo.get("emissor"),
        "incide_publicacao": info_tipo.get("incide_publicacao") or info_tipo.get("data"),
        "incide_id_canonico": info_tipo.get("incide_id_canonico") or info_tipo.get("identificador"),
        "n_conceitos": 0,
    }


def ler_achadas(retiradas: list[dict[str, Any]], *, cliente: ClienteAcervo | None = None) -> tuple[dict[str, bool] | None, str]:
    """Confere em `api:acervo` se obras em reparo ainda retornam na listagem por termo."""
    cli = cliente if cliente is not None else ClienteAcervo()
    achadas: dict[str, bool] = {}
    for r in retiradas:
        titulo = str(r.get("titulo") or "").strip()
        if not titulo:
            return None, f"obra retirada {r.get('id')} sem título para consulta"
        try:
            dados = cli.listar_obras({"termo": titulo, "limite": 50}).dados
        except ErroAPI as exc:
            return None, f"api:acervo não respondeu na consulta de reparo: {exc}"
        itens = dados.get("itens") if isinstance(dados, Mapping) else []
        achadas[str(r["id"])] = any(
            str(it.get("codigo") or "") == str(r["id"]) for it in (itens or ()) if isinstance(it, Mapping)
        )
    return achadas, ""


def ler_acervo(cliente: ClienteAcervo | None = None) -> tuple[dict[str, bool], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Coleta obras, tipos de documento e conceitos exclusivamente via `ClienteAcervo`."""
    cli = cliente if cliente is not None else ClienteAcervo()
    tipos_doc = _mapa_tipos_documento(cli)
    obras_raw = _paginar(cli.listar_obras, {})
    conceitos_raw = _paginar(cli.listar_conceitos, {"campos": "codigo,ficha,nomes,obras,estado"})

    obras: list[dict[str, Any]] = []
    retiradas: list[dict[str, Any]] = []
    for bruta in obras_raw:
        reparo = bruta.get("reparo")
        em_reparo = isinstance(reparo, Mapping) or str(bruta.get("situacao") or "") == "em-reparo"
        if em_reparo:
            motivo = reparo.get("motivo") if isinstance(reparo, Mapping) else None
            retiradas.append({
                "id": str(bruta.get("codigo") or ""),
                "titulo": str(bruta.get("titulo") or ""),
                "tem_motivo": bool(motivo),
            })
        else:
            obras.append(_converter_obra(bruta, tipos_doc))

    obras_vivas_ids = {str(o["id"]) for o in obras}
    contagem_obra: dict[str, int] = {}
    conceitos: list[dict[str, Any]] = []
    for c in conceitos_raw:
        cod = str(c.get("codigo") or "")
        ficha = c.get("ficha") if isinstance(c.get("ficha"), Mapping) else {}
        nomes = c.get("nomes") if isinstance(c.get("nomes"), list) else []
        tem_var = any(isinstance(n, Mapping) and n.get("tipo") == "variante" for n in nomes)
        obras_c = {
            str(ob.get("obra") or "")
            for ob in (c.get("obras") or ())
            if isinstance(ob, Mapping) and str(ob.get("obra") or "") in obras_vivas_ids
        }
        for oid in obras_c:
            contagem_obra[oid] = contagem_obra.get(oid, 0) + 1
        conceitos.append({
            "codigo": cod,
            "nome_preferido": str(ficha.get("nome_preferido") or cod),
            "tem_variante": tem_var,
            "n_obras_vivas": len(obras_c),
        })

    for o in obras:
        o["n_conceitos"] = contagem_obra.get(str(o["id"]), 0)

    esquema = {
        "incidencia": bool(tipos_doc),
        "derivacao": False,
        "motivo_retirada": True,
    }
    return esquema, obras, conceitos, retiradas


def _contraponto(corpo: str, rotulo: str) -> list[str] | None:
    plano = re.sub(r"\s+", " ", corpo)
    m = re.search(r"\*\*" + re.escape(rotulo) + r"\*\*\s*(.+?)\.(?:\s|$)", plano)
    if not m:
        return None
    itens = [x.strip().strip("`") for x in m.group(1).split(",")]
    return [x for x in itens if x] or None


def organismos(corpo: str) -> list[str] | None:
    """Extrai a lista de organismos de normalização aceitos por T2."""
    return _contraponto(corpo, "Organismos de normalização que T2 aceita:")


def palavras_funcionais(corpo: str) -> list[str] | None:
    """Extrai a lista de palavras funcionais ignoradas por D7."""
    return _contraponto(corpo, "D7 não conta palavra funcional:")


def _vazio(v: Any) -> bool:
    return v is None or (isinstance(v, str) and not v.strip()) or (isinstance(v, list) and not v)


def _conferido(o: Mapping[str, Any]) -> bool:
    return MARCA_CONFERIDO in (o.get("anotacao") or "")


def a1(o: Mapping[str, Any]) -> bool:
    """Detecta título sem espaço com hífen ou sublinhado sem marca de conferência."""
    t = str(o.get("titulo") or "")
    return bool(t) and not re.search(r"\s", t) and ("-" in t or "_" in t) and not _conferido(o)


def a2(o: Mapping[str, Any]) -> bool:
    """Detecta marcas de origem bruta ou sequência hexadecimal longa no título."""
    t = str(o.get("titulo") or "")
    b = t.lower()
    return (
        " -- " in t
        or " _ " in t
        or "anna's archive" in b
        or "anna’s archive" in b
        or "libgen" in b
        or "z-lib" in b
        or bool(_HEX32.search(t))
    )


def a3(o: Mapping[str, Any]) -> bool:
    """Detecta título monolítico sem espaço, hífen nem sublinhado."""
    t = str(o.get("titulo") or "")
    return bool(t) and not re.search(r"\s", t) and "-" not in t and "_" not in t and not _conferido(o)


def a4(o: Mapping[str, Any]) -> bool:
    """Detecta título com sinal `+` ou totalmente em caixa alta fora de ato normativo."""
    t = str(o.get("titulo") or "")
    if not t or _conferido(o):
        return False
    if "+" in t:
        return True
    letras = [c for c in t if c.isalpha()]
    return (
        not any(c.islower() for c in t)
        and len(letras) >= _MIN_LETRAS_CAIXA_ALTA
        and o.get("familia") != "ato-normativo"
    )


def t2(o: Mapping[str, Any], orgs: list[str]) -> bool:
    """Detecta norma técnica sem emissor na lista de organismos de normalização."""
    if o.get("especie") != "norma-tecnica":
        return False
    aceitos = {x.upper() for x in orgs}
    for e in o.get("emitido_por") or []:
        limpo = (e or "").strip().upper()
        if limpo in aceitos or any(tok in aceitos for tok in re.split(r"[\s/:,\-]+", limpo)):
            return False
    return True


def b1(o: Mapping[str, Any]) -> list[str]:
    """Retorna campos obrigatórios pela espécie que estão ausentes na obra."""
    return [c for c in CAMPOS_INCIDENCIA if o.get(f"incide_{c}") == "exige" and _vazio(o.get(c))]


def b2(o: Mapping[str, Any]) -> list[str]:
    """Retorna campos não comportados pela espécie que estão preenchidos na obra."""
    return [c for c in CAMPOS_INCIDENCIA if o.get(f"incide_{c}") == "nao-comporta" and not _vazio(o.get(c))]


def g6(o: Mapping[str, Any]) -> bool:
    """Detecta obra em reparo sem motivo registrado."""
    return not o.get("tem_motivo")


def d7(c: Mapping[str, Any], funcionais: list[str]) -> bool:
    """Detecta nome preferido de conceito com mais de três palavras não funcionais."""
    fora = {x.lower() for x in funcionais}
    nome = (c.get("nome_preferido") or c.get("slug") or "").lower()
    partes = [p for p in re.split(r"[^a-z0-9à-ÿ]+", nome) if p and p not in fora]
    return len(partes) > _MAX_PALAVRAS_ROTULO


def d8(c: Mapping[str, Any]) -> bool:
    """Detecta nome preferido de conceito formulado como contraste ou comparação."""
    nome = f" {(c.get('nome_preferido') or c.get('slug') or '').lower()} "
    return any(x in nome for x in (" vs ", " versus ", " antes de ", " depois de "))


def _rotulo_obra(o: Mapping[str, Any], extra: str = "") -> str:
    t = str(o.get("titulo") or "").replace("\n", " ")
    t = t if len(t) <= _MAX_TITULO_ROTULO else t[: _MAX_TITULO_ROTULO - 3] + "..."
    return f"obra {o['id']} «{t}»" + (f" [{extra}]" if extra else "")


def medir(
    lista: Mapping[str, Any],
    esquema: Mapping[str, bool],
    obras: list[dict[str, Any]],
    conceitos: list[dict[str, Any]],
    retiradas: list[dict[str, Any]] | None = None,
    projecao: dict[str, Any] | None = None,
    achadas: dict[str, bool] | None = None,
    sem_achadas: str = "",
) -> dict[str, Any]:
    """Executa os detectores mecânicos do gabarito sobre os dados vindos de `api:acervo`."""
    del projecao
    corpo = str(lista.get("corpo") or "")
    itens = {i["id"]: i for i in (lista.get("itens") or ()) if isinstance(i, Mapping) and i.get("id")}
    orgs = organismos(corpo)
    funcionais = palavras_funcionais(corpo)

    por_obra: dict[str, Callable[[Mapping[str, Any]], Any]] = {
        "A1": a1,
        "A2": a2,
        "A3": a3,
        "A4": a4,
        "T1": lambda o: not o.get("tem_especie"),
        "C1": lambda o: (o.get("n_conceitos") or 0) == 1,
    }
    por_retirada: dict[str, Callable[[Mapping[str, Any]], Any]] = {
        "G6": g6,
        "S12": lambda o: bool((achadas or {}).get(str(o["id"]))),
    }
    por_conceito: dict[str, Callable[[Mapping[str, Any]], Any]] = {
        "D3": lambda c: not c.get("tem_variante"),
        "D4": lambda c: (c.get("n_obras_vivas") or 0) == 1,
        "D8": d8,
    }
    nao_rodou: list[dict[str, Any]] = []
    if orgs:
        por_obra["T2"] = lambda o: t2(o, orgs)
    else:
        nao_rodou.append({"id": "T2", "severidade": "aviso", "motivo": "lista sem organismos de normalização"})
    if funcionais:
        por_conceito["D7"] = lambda c: d7(c, funcionais)
    else:
        nao_rodou.append({"id": "D7", "severidade": "aviso", "motivo": "lista sem palavras funcionais"})

    esperam_esquema = set()
    if esquema.get("incidencia"):
        por_obra["B1"] = b1
        por_obra["B2"] = b2
    else:
        esperam_esquema |= {"B1", "B2"}

    criterios: dict[str, dict[str, Any]] = {}
    apontamentos: list[dict[str, Any]] = []
    for cid, item in itens.items():
        det = str(item.get("detector") or "")
        if det.startswith("leitura"):
            continue
        base: dict[str, Any] = {
            "severidade": item.get("severidade", "aviso"),
            "o_que_fere": item.get("o_que_fere", ""),
            "cura": item.get("cura", ""),
            "n": 0,
        }
        if cid in SEM_PREDICADO:
            nao_rodou.append({"id": cid, "severidade": "aviso", "motivo": SEM_PREDICADO[cid]})
            continue
        if cid not in DETECTORES:
            nao_rodou.append({"id": cid, "severidade": base["severidade"], "motivo": "critério novo sem predicado"})
            continue
        if det != DETECTORES[cid]:
            nao_rodou.append({"id": cid, "severidade": base["severidade"], "motivo": "detector divergente da revisão"})
            continue
        if cid in esperam_esquema:
            base["nota"] = "aguarda lista tipo-documento de api:acervo"
            criterios[cid] = base
            continue
        if cid == "S12" and achadas is None:
            nao_rodou.append({"id": cid, "severidade": base["severidade"], "motivo": sem_achadas or "S12 não medido"})
            continue

        if cid in por_obra:
            func, universo, rot = por_obra[cid], obras, "obra"
        elif cid in por_retirada:
            func, universo, rot = por_retirada[cid], retiradas or [], "obra"
        elif cid in por_conceito:
            func, universo, rot = por_conceito[cid], conceitos, "conceito"
        else:
            continue

        criterios[cid] = base
        for x in universo:
            r = func(x)
            if not r:
                continue
            base["n"] += 1
            if rot == "obra":
                alvo = _rotulo_obra(x, ", ".join(r) if isinstance(r, list) else "")
                ident = str(x["id"])
            else:
                codigo = str(x.get("codigo") or x.get("slug") or "")
                nome = str(x.get("nome_preferido") or "")
                alvo = f"conceito {codigo} «{nome}»" if nome else f"conceito {codigo}"
                ident = codigo
            apontamentos.append({
                "id": cid,
                "severidade": base["severidade"],
                "tipo": rot,
                "alvo": ident,
                "descricao": alvo,
                "cura": base["cura"],
            })
    return {"criterios": criterios, "nao_rodou": nao_rodou, "apontamentos": apontamentos}


def _ordem(cid: str) -> tuple[str, int]:
    m = re.match(r"([A-Z]+)(\d+)", cid)
    return (m.group(1), int(m.group(2))) if m else (cid, 0)


def relatorio(medida: dict[str, Any], rev: Any, como_json: bool = False, resumo: bool = False) -> int:
    """Emite o relatório de lint do acervo em texto ou JSON e devolve o código de saída."""
    crit = medida["criterios"]
    total = sum(c["n"] for c in crit.values())
    bloq = sum(c["n"] for c in crit.values() if c["severidade"] == "bloqueante")
    bloq_sem_medida = [x["id"] for x in medida["nao_rodou"] if x.get("severidade") == "bloqueante"]
    ancora = f"«lint acervo firma: {total} apontamentos, {bloq} bloqueantes — {CHAVE_LISTA}@rev{rev}»"
    rc = _SAIDA_INDETERMINAVEL if bloq_sem_medida else (_SAIDA_DIVERGENTE if bloq else _SAIDA_OK)

    if como_json:
        payload: dict[str, Any] = {
            "ancora": ancora,
            "classe": "acervo",
            "chave": CHAVE_LISTA,
            "rev": rev,
            "exit": rc,
            "criterios": crit,
            "nao_rodou": medida["nao_rodou"],
        }
        if not resumo:
            payload["apontamentos"] = medida["apontamentos"]
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
        return rc

    linhas = [ancora]
    for cid in sorted(crit, key=_ordem):
        c = crit[cid]
        nota = f" ({c['nota']})" if c.get("nota") else ""
        linhas.append(f"    {cid:<3} {c['severidade']:<10} {c['n']:>5}  {c['o_que_fere']} — cura {c['cura']}{nota}")
    linhas.extend(f"    {x['id']:<3} nao rodou: {x['motivo']}" for x in medida["nao_rodou"])
    if bloq_sem_medida:
        linhas.append(f"indeterminavel: bloqueante sem medida ({', '.join(bloq_sem_medida)})")
    if not resumo:
        ordenados = sorted(medida["apontamentos"], key=lambda a: (_ordem(a["id"]), a["descricao"]))
        linhas.extend(f"    {a['id']}: {a['descricao']}" for a in ordenados)
    sys.stdout.write("\n".join(linhas) + "\n")
    return rc


def filtrar(medida: dict[str, Any], criterios: list[str] | None = None, so_bloqueantes: bool = False) -> dict[str, Any]:
    """Recorta a medida para os critérios solicitados e/ou somente bloqueantes."""
    conhecidos = set(medida["criterios"]) | {x["id"] for x in medida["nao_rodou"]}
    pedidos = {c.strip().upper() for c in (criterios or []) if c.strip()}
    estranhos = sorted(pedidos - conhecidos)
    if estranhos:
        raise ErroAcervo(_SAIDA_FORMA, f"criterio desconhecido: {', '.join(estranhos)}")

    def fica(cid: str, severidade: str | None) -> bool:
        return (not pedidos or cid in pedidos) and (not so_bloqueantes or severidade == "bloqueante")

    return {
        "criterios": {k: v for k, v in medida["criterios"].items() if fica(k, v["severidade"])},
        "nao_rodou": [x for x in medida["nao_rodou"] if fica(x["id"], x.get("severidade"))],
        "apontamentos": [a for a in medida["apontamentos"] if fica(a["id"], a["severidade"])],
    }


def medir_acervo(
    *,
    lista: dict[str, Any] | None = None,
    criterios: list[str] | None = None,
    so_bloqueantes: bool = False,
) -> tuple[dict[str, Any], Any]:
    """Executa a medida do acervo sem imprimir na saída padrão. Devolve `(medida, rev)`."""
    if lista is None:
        lista = resolver_lista(CHAVE_LISTA)
    if not lista:
        raise ErroAcervo(_SAIDA_INDETERMINAVEL, f"indeterminavel — lista de verificacao '{CHAVE_LISTA}' nao encontrada")
    cli = ClienteAcervo()
    esquema, obras, conceitos, retiradas = ler_acervo(cli)
    quer_s12 = any(i.get("id") == "S12" for i in lista.get("itens", [])) and (
        not criterios or "S12" in {c.strip().upper() for c in criterios}
    )
    achadas, sem_achadas = ler_achadas(retiradas, cliente=cli) if quer_s12 else (None, "")
    medida = filtrar(
        medir(lista, esquema, obras, conceitos, retiradas, None, achadas, sem_achadas),
        criterios,
        so_bloqueantes,
    )
    return medida, lista.get("rev")


def verificar_acervo(
    como_json: bool = False,
    resumo: bool = False,
    criterios: list[str] | None = None,
    so_bloqueantes: bool = False,
) -> int:
    """Roda a verificação de antipadrões do acervo e imprime o relatório."""
    medida, rev = medir_acervo(criterios=criterios, so_bloqueantes=so_bloqueantes)
    return relatorio(medida, rev, como_json, resumo)
