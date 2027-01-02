# componente: componente:verbo-acervo
"""Implementação dos atos `ler`, `listar` e `verificar` da biblioteca e do tesauro via `api:acervo`."""
from __future__ import annotations

import json
import os
import re
import shlex
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from acervo import ClienteAcervo
from cliente_io.recusa import Recusa
from leitura_formatacao import (
    EnvelopeLeitura,
    EnvelopeLista,
    calcular_idade_dias,
    formatar_agente_texto,
    formatar_arquivo_texto,
    formatar_candidato_texto,
    formatar_conceito_texto,
    formatar_lista_agentes_texto,
    formatar_lista_arquivos_texto,
    formatar_lista_candidatos_texto,
    formatar_lista_conceitos_texto,
    formatar_lista_conferencias_texto,
    formatar_lista_lotes_texto,
    formatar_lista_obras_texto,
    formatar_lista_secoes_texto,
    formatar_lista_tags_texto,
    formatar_lista_valores_texto,
    formatar_lote_texto,
    formatar_obra_texto,
    formatar_secao_texto,
    formatar_texto_obra,
    formatar_verbete_texto,
    formatar_veredito_guarda_texto,
    formatar_veredito_tesauro_texto,
)

_RE_CONCEITO = re.compile(r"^c[0-9]{5,}$")
_RE_LINHAS = re.compile(r"^(\d+)(?:-(\d+))?$")
_LIMITE_MIN = 1
_LIMITE_MAX = 200
_MAX_PAGINAS_VARREDURA = 100
_MIN_ARGS_PARTICAO = 2

LISTAS_ACERVO = (
    "tipo-documento",
    "vinculacao",
    "genero-prosa",
    "formato-digital",
    "papel-responsavel",
    "esquema-identificador",
    "fonte-campo",
    "pendencias-de-lote",
)
LISTAS_TESAURO = (
    "raia",
    "papel",
    "familia",
    "natureza",
    "estatuto",
    "garantia",
    "tipo-ligacao",
    "tipo-lastro",
    "candidata-raiz",
)
TODAS_LISTAS = (*LISTAS_ACERVO, *LISTAS_TESAURO)

CLASSES_LISTAR: dict[str, str] = {
    "obra": "obra", "obras": "obra",
    "secao": "secao", "secoes": "secao",
    "impressao": "impressao", "impressoes": "impressao",
    "verbete": "verbete", "verbetes": "verbete",
    "agente": "agente", "agentes": "agente",
    "tag": "tag", "tags": "tag",
    "arquivo": "arquivo", "arquivos": "arquivo",
    "conceito": "conceito", "conceitos": "conceito",
    "candidato": "candidato", "candidatos": "candidato",
    "conferencia": "conferencia", "conferencias": "conferencia",
    "mudanca": "mudanca", "mudancas": "mudanca",
    "lista": "lista", "listas": "lista",
    "lote": "lote", "lotes": "lote",
}
_CLASSES_CONSUMO = frozenset({"obra", "secao", "conceito", "impressao", "verbete"})


def _eh_face(env: Mapping[str, str] | None = None) -> bool:
    amb = os.environ if env is None else env
    return (amb.get("PF_TURNO_FONTE") or "").strip().lower() == "face"


def _recusar_leitura_fora(ato: str, *, recebido: str, classe: str, comando: str) -> Recusa:
    return Recusa(
        saida=2,
        codigo="leitura-fora-do-verbo",
        onde=f"acervo {ato}",
        recebido=recebido,
        regra="verbo:acervo#o-que-sai-do-verbo",
        cura=f"A leitura de {classe} saiu do verbo acervo; use {comando}.",
        proximo=comando,
        fatos={"classe": classe, "comando": comando},
    )


@dataclass
class ResultadoLeitura:
    """Saída pronta de um ato bem-sucedido (saída 0)."""

    texto: str
    json_payload: dict[str, Any] | None = None
    avisos: list[str] = field(default_factory=list)


def recusa_forma(ato: str, codigo: str, recebido: str, cura: str, **fatos: Any) -> Recusa:
    """Constrói recusa de sintaxe ou forma em saída 2 antes de acionar a rede."""
    return Recusa(
        saida=2,
        codigo=codigo,
        onde=f"acervo {ato}",
        recebido=recebido,
        regra=f"verbo:acervo#{ato}",
        cura=cura,
        proximo=f"acervo {ato} --help",
        fatos=fatos,
    )


def _consumir_flag_valor(ato: str, args: Sequence[str], idx: int, vals: dict[str, str]) -> int:
    chave, sep, val_inline = args[idx].partition("=")
    if sep:
        valor, proximo_idx = val_inline, idx + 1
    else:
        if idx + 1 >= len(args):
            raise recusa_forma(ato, "argumento-ausente", chave, f"A opção '{chave}' exige um valor.", opcao=chave)
        valor, proximo_idx = args[idx + 1], idx + 2
    if not valor.strip():
        raise recusa_forma(ato, "argumento-ausente", chave, f"A opção '{chave}' não aceita valor vazio.", opcao=chave)
    if chave in vals:
        raise recusa_forma(ato, "combinacao-invalida", chave, f"A opção '{chave}' não pode ser repetida.", opcao=chave)
    vals[chave] = valor
    return proximo_idx


def _consumir_flag_bool(ato: str, tok: str, bools: set[str]) -> None:
    chave, sep, val_inline = tok.partition("=")
    if not sep:
        bools.add(chave)
        return
    low = val_inline.lower()
    if low in ("true", "1", "sim"):
        bools.add(chave)
    elif low not in ("false", "0", "nao"):
        raise recusa_forma(ato, "valor-fora-da-lista", tok, f"'{chave}' aceita apenas true ou false.", opcao=chave)


def analisar_opcoes(
    ato: str,
    args: Sequence[str],
    com_valor: frozenset[str],
    sem_valor: frozenset[str],
) -> tuple[list[str], dict[str, str], set[str]]:
    """Analisa opções de linha de comando recusando flags desconhecidas ou mal formadas."""
    pos: list[str] = []
    vals: dict[str, str] = {}
    bools: set[str] = set()
    i = 0
    parar = False
    while i < len(args):
        tok = args[i]
        if not parar and tok == "--":
            parar = True
            i += 1
        elif not parar and tok.startswith("-"):
            chave = tok.partition("=")[0]
            if chave in com_valor:
                i = _consumir_flag_valor(ato, args, i, vals)
            elif chave in sem_valor:
                _consumir_flag_bool(ato, tok, bools)
                i += 1
            else:
                raise recusa_forma(ato, "flag-desconhecida", chave, f"Opção desconhecida '{chave}' em acervo {ato}.", flag=chave)
        else:
            pos.append(tok)
            i += 1
    return pos, vals, bools


def _validar_inteiro(ato: str, flag: str, bruto: str | None, *, minimo: int, maximo: int | None = None) -> int | None:
    if bruto is None:
        return None
    try:
        num = int(bruto)
    except ValueError as exc:
        raise recusa_forma(ato, "forma-invalida", f"{flag} {bruto}", f"'{flag}' exige número inteiro.", campo=flag) from exc
    if num < minimo or (maximo is not None and num > maximo):
        lim = f"{minimo}..{maximo}" if maximo is not None else f">= {minimo}"
        raise recusa_forma(ato, "valor-fora-da-lista", f"{flag} {bruto}", f"'{flag}' exige valor em {lim}.", campo=flag)
    return num


def _validar_linhas(faixa: str | None) -> str | None:
    if not faixa:
        return None
    m = _RE_LINHAS.match(faixa.strip())
    if not m:
        raise recusa_forma("ler", "forma-invalida", faixa, "--linhas exige o formato <inicio>-<fim> (ex.: 1-80).")
    ini, fim = int(m.group(1)), int(m.group(2)) if m.group(2) else int(m.group(1))
    if ini < 1 or fim < ini:
        raise recusa_forma("ler", "valor-fora-da-lista", faixa, "--linhas exige inicio >= 1 e fim >= inicio.")
    return f"{ini}-{fim}"


def _montar_proxima(subcomando: Sequence[str], args_orig: Sequence[str], *, flag: str, valor: Any) -> str:
    limpos: list[str] = []
    i = 0
    while i < len(args_orig):
        tok = args_orig[i]
        if tok == flag:
            i += 2
        elif tok.startswith(f"{flag}="):
            i += 1
        else:
            limpos.append(tok)
            i += 1
    limpos.extend([flag, str(valor)])
    return " ".join(["acervo", *subcomando, *(shlex.quote(a) for a in limpos)])


def _ler_lista(cli: ClienteAcervo, nome: str) -> tuple[str, list[dict[str, Any]]]:
    norm = nome.strip().lower().replace("_", "-")
    if norm in LISTAS_ACERVO:
        return norm, list(cli.listar_lista_acervo(norm).dados.get("itens") or [])
    if norm in LISTAS_TESAURO:
        return norm, list(cli.listar_lista_tesauro(norm).dados.get("itens") or [])
    raise Recusa(
        saida=1,
        codigo="lista-inexistente",
        onde="acervo ler",
        recebido=f"lista:{nome}",
        regra="api:acervo",
        cura=f"Lista '{nome}' não existe.",
        proximo="acervo listar lista",
        fatos={"lista": nome, "aceitos": list(TODAS_LISTAS)},
    )


def _ler_candidato_por_id(cli: ClienteAcervo, cid: int) -> dict[str, Any]:
    cursor: str | None = None
    for _ in range(_MAX_PAGINAS_VARREDURA):
        params: dict[str, Any] = {"limite": _LIMITE_MAX, **({"cursor": cursor} if cursor is not None else {})}
        dados = cli.listar_candidatos(params).dados
        for item in dados.get("itens") or []:
            if isinstance(item, Mapping) and int(item.get("id") or -1) == cid:
                return dict(item)
        if dados.get("proximo") is None:
            break
        cursor = str(dados["proximo"])
    raise Recusa(
        saida=1,
        codigo="candidato-inexistente",
        onde="acervo ler",
        recebido=f"candidato:{cid}",
        regra="api:acervo",
        cura=f"Candidato {cid} não encontrado no tesauro.",
        proximo="acervo listar candidato",
        fatos={"candidato": cid},
    )


def _res_ler(env: EnvelopeLeitura, *, quer_json: bool) -> ResultadoLeitura:
    return ResultadoLeitura(texto=env.conteudo, json_payload=env.para_dict() if quer_json else None)


def _res_listar(classe: str, dados: Mapping[str, Any], txt: str, *, quer_json: bool, prox_cmd: str | None) -> ResultadoLeitura:
    prox = dados.get("proximo")
    itens = dados.get("itens") or []
    total = int(dados.get("total") if dados.get("total") is not None else len(itens))
    env = EnvelopeLista(
        classe=classe,
        itens=itens,
        total=total,
        cursor=str(prox) if prox is not None else None,
        proximo=prox_cmd,
        dado=dados,
    )
    return ResultadoLeitura(texto=txt, json_payload=env.para_dict() if quer_json else None)


def _com_prefixo(prefixo: str, valor: str) -> str:
    return valor if (not prefixo or valor.startswith(prefixo)) else f"{prefixo}{valor}"


def _normalizar_args_ler(args: Sequence[str]) -> list[str]:
    lista = list(args)
    if len(lista) < _MIN_ARGS_PARTICAO:
        return lista
    p0, ent, resto = lista[0].lower(), lista[1].lower(), lista[2:]
    mapa_tes = {"conceito": "conceito:", "conceitos": "conceito:", "candidato": "candidato:", "candidatos": "candidato:", "lista": "lista:", "listas": "lista:", "conferencia": "conferencia:", "conferencias": "conferencia:"}
    mapa_bib = {"obra": "obra:", "arquivo": "arquivo:", "conceito": "conceito:", "secao": "secao:", "impressao": "impressao:"}
    if p0 == "tesauro" and ent in mapa_tes and resto:
        return [_com_prefixo(mapa_tes[ent], resto[0]), *resto[1:]]
    if p0 == "biblioteca" and ent in mapa_bib and resto:
        return [_com_prefixo(mapa_bib[ent], resto[0]), *resto[1:]]
    return lista


def _ler_prefixado(
    cli: ClienteAcervo,
    alvo: str,
    vals: Mapping[str, str],
    *,
    quer_json: bool,
) -> ResultadoLeitura | None:
    if alvo.startswith("arquivo:"):
        sha = alvo.removeprefix("arquivo:")
        resp = cli.ler_arquivo(sha)
        url_cont = cli.url_conteudo_arquivo(str(resp.dados.get("sha256") or sha))
        txt = formatar_arquivo_texto(resp.dados, url_conteudo=url_cont)
        return _res_ler(EnvelopeLeitura(chave=alvo, classe="arquivo", conteudo=txt, dado={**resp.dados, "url": url_cont}), quer_json=quer_json)

    if alvo.startswith("agente:"):
        resp = cli.ler_agente(alvo.removeprefix("agente:"))
        return _res_ler(EnvelopeLeitura(chave=alvo, classe="agente", conteudo=formatar_agente_texto(resp.dados), dado=resp.dados), quer_json=quer_json)

    if alvo.startswith("candidato:"):
        cid = _validar_inteiro("ler", "candidato", alvo.removeprefix("candidato:"), minimo=1)
        if cid is None:
            raise recusa_forma("ler", "forma-invalida", alvo, "candidato:<id> exige inteiro positivo.")
        cand = _ler_candidato_por_id(cli, cid)
        return _res_ler(EnvelopeLeitura(chave=f"candidato:{cid}", classe="candidato", conteudo=formatar_candidato_texto(cand), dado=cand), quer_json=quer_json)

    if alvo.startswith("lista:"):
        nome_l, sep, item_chave = alvo.removeprefix("lista:").partition(".")
        norm_l, itens = _ler_lista(cli, nome_l)
        if sep:
            achado = next((it for it in itens if str(it.get("chave") or it.get("valor") or it.get("id") or "") == item_chave), None)
            if achado is None:
                raise Recusa(saida=1, codigo="valor-inexistente", onde="acervo ler", recebido=alvo, regra="api:acervo", cura=f"Valor '{item_chave}' não existe na lista '{norm_l}'.", proximo=f"acervo ler lista:{norm_l}", fatos={"lista": norm_l, "valor": item_chave})
            return _res_ler(EnvelopeLeitura(chave=alvo, classe="lista", conteudo=json.dumps(achado, ensure_ascii=False, indent=2) + "\n", dado=achado), quer_json=quer_json)
        return _res_ler(EnvelopeLeitura(chave=alvo, classe="lista", conteudo=formatar_lista_valores_texto(norm_l, itens), dado={"lista": norm_l, "itens": itens, "total": len(itens)}), quer_json=quer_json)

    if alvo.startswith("conferencia:"):
        conf_chave = alvo.removeprefix("conferencia:")
        lim = _validar_inteiro("ler", "--limite", vals.get("--limite"), minimo=_LIMITE_MIN, maximo=_LIMITE_MAX)
        params_c: dict[str, Any] = {k: v for k, v in (("limite", lim), ("cursor", vals.get("--cursor"))) if v is not None}
        dados = cli.ler_conferencia(conf_chave, params_c or None).dados
        itens = dados.get("itens") or []
        linhas_out = [f"conferencia:{dados.get('conferencia', conf_chave)} · regra={dados.get('regra')} · bloqueante={dados.get('bloqueante')} · {len(itens)} de {dados.get('total', len(itens))}"]
        linhas_out.extend(f"  - {json.dumps(it, ensure_ascii=False)}" for it in itens)
        prox = str(dados["proximo"]) if dados.get("proximo") is not None else None
        return _res_ler(EnvelopeLeitura(chave=alvo, classe="conferencia", conteudo="\n".join(linhas_out) + "\n", dado=dados, proximo=prox), quer_json=quer_json)

    if alvo.startswith("lote:"):
        return _ler_lote_prefixado(cli, alvo, vals, quer_json=quer_json)
    return None


def _ler_lote_prefixado(
    cli: ClienteAcervo,
    alvo: str,
    vals: Mapping[str, str],
    *,
    quer_json: bool,
) -> ResultadoLeitura:
    ref = alvo.removeprefix("lote:").strip()
    if not ref:
        raise recusa_forma("ler", "forma-invalida", alvo, "Informe o número ou código do lote em lote:<n>.")
    esperar_s = _validar_inteiro("ler", "--esperar", vals.get("--esperar"), minimo=0, maximo=86400)
    dados = _ler_lote_com_espera(cli, ref, esperar_s)
    txt = formatar_lote_texto(dados)
    res = _res_ler(EnvelopeLeitura(chave=str(dados.get("lote") or alvo), classe="lote", conteudo=txt, dado=dados), quer_json=quer_json)
    if quer_json and res.json_payload is not None:
        res.json_payload.update(
            {
                "numero": dados.get("numero"),
                "lote": dados.get("lote") or alvo,
                "estado": dados.get("estado"),
                "concluidos": int(dados.get("concluidos") or 0),
                "pendentes_decisao": int(dados.get("pendentes_decisao") or 0),
                "cancelados": int(dados.get("cancelados") or 0),
            }
        )
    return res


def _ler_lote_com_espera(cli: ClienteAcervo, ref: str, esperar_s: int | None) -> dict[str, Any]:
    dados = dict(cli.ler_lote(ref).dados)
    if not esperar_s:
        return dados
    prazo = time.monotonic() + esperar_s
    while dados.get("estado") in ("pendente", "em_execucao") and time.monotonic() < prazo:
        restante = prazo - time.monotonic()
        time.sleep(min(2.0, max(0.1, restante)))
        dados = dict(cli.ler_lote(ref).dados)
    return dados


def _ler_obra_ou_texto(
    cli: ClienteAcervo,
    alvo: str,
    vals: Mapping[str, str],
    bools: set[str],
    faixa_linhas: str | None,
) -> ResultadoLeitura:
    quer_json = "--json" in bools
    obra_cod = alvo.removeprefix("impressao:").removeprefix("obra:")
    if "--texto" in bools:
        resp = cli.ler_texto_obra(obra_cod, faixa=vals.get("--faixa"), if_match=vals.get("--se-hash"))
        txt, linhas_info, parcial = formatar_texto_obra(obra_cod, resp.texto_bruto or "", etag=resp.etag, faixa_linhas=faixa_linhas)
        env = EnvelopeLeitura(chave=obra_cod, classe="texto", versao=resp.etag or None, conteudo=txt, linhas=linhas_info, parcial=parcial, dado={"obra": obra_cod, "impressao": resp.etag, "texto": resp.texto_bruto})
        return _res_ler(env, quer_json=quer_json)

    if alvo.startswith("impressao:") or "--impressao" in bools:
        resp = cli.ler_impressao(obra_cod)
        env = EnvelopeLeitura(chave=f"impressao:{obra_cod}", classe="impressao", versao=resp.etag or None, conteudo=json.dumps(resp.dados, ensure_ascii=False, indent=2) + "\n", dado=resp.dados)
        return _res_ler(env, quer_json=quer_json)

    resp = cli.ler_obra(obra_cod, campos=vals.get("--campos"))
    ver_o = str(resp.dados["versao"]) if resp.dados.get("versao") is not None else None
    env = EnvelopeLeitura(chave=str(resp.dados.get("codigo") or obra_cod), classe="obra", versao=ver_o, conteudo=formatar_obra_texto(resp.dados), dado=resp.dados)
    return _res_ler(env, quer_json=quer_json)


def executar_ler(
    cli: ClienteAcervo,
    args: Sequence[str],
    *,
    permitir_consumo: bool | None = None,
) -> ResultadoLeitura:
    """Executa `acervo ler` para alvos operacionais e, na face do dono, para leitura de consumo."""
    pos, vals, bools = analisar_opcoes(
        "ler",
        _normalizar_args_ler(args),
        com_valor=frozenset({"--campos", "--linhas", "--paginas", "--faixa", "--recorte", "--se-hash", "--limite", "--cursor", "--esperar"}),
        sem_valor=frozenset({"--texto", "--impressao", "--json", "--situacao"}),
    )
    if not pos:
        raise recusa_forma("ler", "argumento-ausente", "(ausente)", "Informe o endereço a ler.")
    if len(pos) > 1:
        raise recusa_forma("ler", "argumento-extra", " ".join(pos), "acervo ler aceita apenas um endereço por chamada.")

    alvo = pos[0].strip()
    quer_json = "--json" in bools
    faixa_linhas = _validar_linhas(vals.get("--linhas"))
    consumo_ok = _eh_face() if permitir_consumo is None else permitir_consumo

    pref = _ler_prefixado(cli, alvo, vals, quer_json=quer_json)
    if pref is not None:
        return pref

    return _ler_consumo(cli, _PedidoLer(alvo, vals, bools, faixa_linhas, consumo_ok=consumo_ok))


@dataclass(frozen=True)
class _PedidoLer:
    alvo: str
    vals: Mapping[str, str]
    bools: set[str]
    faixa_linhas: str | None
    consumo_ok: bool

    @property
    def quer_json(self) -> bool:
        return "--json" in self.bools


def _ler_secao_consumo(cli: ClienteAcervo, ped: _PedidoLer) -> ResultadoLeitura:
    ref_secao = ped.alvo.removeprefix("secao:").removeprefix("obra:")
    if not ped.consumo_ok:
        raise _recusar_leitura_fora("ler", recebido=ped.alvo, classe="seção", comando=f"busca ler secao:{ref_secao}")
    obra_ref, _, ancora = ref_secao.partition("#")
    if not obra_ref or not ancora:
        raise recusa_forma("ler", "forma-invalida", ped.alvo, "Endereço de seção exige <obra>#<âncora>.")
    resp = cli.ler_secao(
        obra_ref,
        ancora,
        recorte=ped.vals.get("--recorte"),
        faixa=ped.vals.get("--faixa"),
        if_match=ped.vals.get("--se-hash"),
    )
    txt, linhas_info, parcial = formatar_secao_texto(obra_ref, resp.dados, faixa_linhas=ped.faixa_linhas)
    env = EnvelopeLeitura(
        chave=f"{obra_ref}#{ancora}",
        classe="secao",
        versao=resp.etag or None,
        conteudo=txt,
        linhas=linhas_info,
        parcial=parcial,
        dado=resp.dados,
    )
    return _res_ler(env, quer_json=ped.quer_json)


def _ler_conceito_consumo(
    cli: ClienteAcervo,
    ped: _PedidoLer,
    cand_cod: str,
    *,
    so_verbete: bool,
) -> ResultadoLeitura:
    if not ped.consumo_ok:
        cls_nome = "verbete" if so_verbete else "conceito"
        raise _recusar_leitura_fora("ler", recebido=ped.alvo, classe=cls_nome, comando=f"busca ler conceito:{cand_cod}")
    resp = cli.ler_conceito(cand_cod, campos=ped.vals.get("--campos"))
    ver_str = str(resp.dados["versao"]) if resp.dados.get("versao") is not None else None
    if so_verbete:
        txt, linhas_info, parcial = formatar_verbete_texto(resp.dados, faixa_linhas=ped.faixa_linhas)
        env = EnvelopeLeitura(
            chave=f"{cand_cod}.verbete",
            classe="verbete",
            versao=ver_str,
            conteudo=txt,
            linhas=linhas_info,
            parcial=parcial,
            dado=resp.dados.get("verbete"),
        )
        return _res_ler(env, quer_json=ped.quer_json)
    env = EnvelopeLeitura(chave=cand_cod, classe="conceito", versao=ver_str, conteudo=formatar_conceito_texto(resp.dados), dado=resp.dados)
    return _res_ler(env, quer_json=ped.quer_json)


def _ler_consumo(cli: ClienteAcervo, ped: _PedidoLer) -> ResultadoLeitura:
    if "#" in ped.alvo or ped.alvo.startswith("secao:"):
        return _ler_secao_consumo(cli, ped)
    sem_pref_c = ped.alvo.removeprefix("conceito:")
    so_verbete = sem_pref_c.endswith(".verbete")
    cand_cod = sem_pref_c.removesuffix(".verbete") if so_verbete else sem_pref_c
    if ped.alvo.startswith("conceito:") or so_verbete or _RE_CONCEITO.match(cand_cod):
        return _ler_conceito_consumo(cli, ped, cand_cod, so_verbete=so_verbete)
    if not ped.consumo_ok:
        obra_cod = ped.alvo.removeprefix("impressao:").removeprefix("obra:")
        cls_nome = "impressão" if (ped.alvo.startswith("impressao:") or "--impressao" in ped.bools) else "obra"
        raise _recusar_leitura_fora("ler", recebido=ped.alvo, classe=cls_nome, comando=f"busca ler obra:{obra_cod}")
    return _ler_obra_ou_texto(cli, ped.alvo, ped.vals, ped.bools, ped.faixa_linhas)


def _normalizar_args_listar(args: Sequence[str]) -> tuple[str, list[str]]:
    lista = list(args)
    if not lista or lista[0].startswith("-"):
        return "obra", lista
    p0 = lista[0].lower()
    if p0 == "tesauro":
        if len(lista) < _MIN_ARGS_PARTICAO or lista[1].startswith("-"):
            return "conceito", lista[1:]
        ent = lista[1].lower()
        if ent in ("mudanca", "mudancas"):
            return "mudanca", ["--registro", "tesauro", *lista[2:]]
        if ent in CLASSES_LISTAR:
            return CLASSES_LISTAR[ent], lista[2:]
        raise recusa_forma("listar", "valor-fora-da-lista", ent, "Entidade desconhecida em acervo listar tesauro.", entidade=ent)
    if p0 == "biblioteca":
        if len(lista) < _MIN_ARGS_PARTICAO or lista[1].startswith("-"):
            return "obra", lista[1:]
        ent = lista[1].lower()
        if ent in CLASSES_LISTAR:
            return CLASSES_LISTAR[ent], lista[2:]
        raise recusa_forma("listar", "valor-fora-da-lista", ent, "Entidade desconhecida em acervo listar biblioteca.", entidade=ent)
    if p0 in CLASSES_LISTAR:
        return CLASSES_LISTAR[p0], lista[1:]
    raise recusa_forma("listar", "valor-fora-da-lista", lista[0], "Classe desconhecida em acervo listar.", classe=lista[0])


def _listar_obras(cli: ClienteAcervo, resto: Sequence[str]) -> ResultadoLeitura:
    pos, vals, bools = analisar_opcoes(
        "listar",
        resto,
        com_valor=frozenset({"--termo", "--sobre", "--conceito", "--tipo", "--tag", "--situacao", "--lingua", "--vinculacao", "--agente", "--identificador", "--confianca", "--chaves", "--campos", "--limite", "--cursor"}),
        sem_valor=frozenset({"--documento-da-casa", "--json"}),
    )
    if pos:
        raise recusa_forma("listar", "argumento-extra", " ".join(pos), "Use --termo ou --sobre para filtrar obras.")
    params: dict[str, Any] = {k.lstrip("-").replace("-", "_"): v for k, v in vals.items() if k != "--limite"}
    lim = _validar_inteiro("listar", "--limite", vals.get("--limite"), minimo=_LIMITE_MIN, maximo=_LIMITE_MAX)
    if lim is not None:
        params["limite"] = lim
    if "--documento-da-casa" in bools:
        params["documento_da_casa"] = True
    dados = cli.listar_obras(params or None).dados
    prox = dados.get("proximo")
    prox_cmd = _montar_proxima(("listar", "obra"), resto, flag="--cursor", valor=prox) if prox is not None else None
    txt = formatar_lista_obras_texto(dados.get("itens") or [], total=int(dados.get("total") or 0), proxima_chamada=prox_cmd)
    return _res_listar("obra", dados, txt, quer_json="--json" in bools, prox_cmd=prox_cmd)


def _listar_secoes(cli: ClienteAcervo, resto: Sequence[str]) -> ResultadoLeitura:
    pos, vals, bools = analisar_opcoes("listar", resto, com_valor=frozenset({"--recorte", "--nivel", "--se-hash", "--limite", "--cursor"}), sem_valor=frozenset({"--texto", "--json"}))
    if not pos:
        raise recusa_forma("listar", "argumento-ausente", "(ausente)", "Informe o código da obra em acervo listar secao <obra>.")
    obra_ref = pos[0].removeprefix("obra:")
    params: dict[str, Any] = {k: v for k, v in (("recorte", vals.get("--recorte")), ("cursor", vals.get("--cursor"))) if v}
    nv = _validar_inteiro("listar", "--nivel", vals.get("--nivel"), minimo=0, maximo=20)
    if nv is not None:
        params["nivel"] = nv
    lim = _validar_inteiro("listar", "--limite", vals.get("--limite"), minimo=_LIMITE_MIN, maximo=_LIMITE_MAX)
    if lim is not None:
        params["limite"] = lim
    if "--texto" in bools:
        params["texto"] = True
    dados = cli.listar_secoes(obra_ref, params or None, if_match=vals.get("--se-hash")).dados
    prox = dados.get("proximo")
    prox_cmd = _montar_proxima(("listar", "secao"), resto, flag="--cursor", valor=prox) if prox is not None else None
    txt = formatar_lista_secoes_texto(obra_ref, str(dados.get("recorte") or "-"), dados.get("itens") or [], total=int(dados.get("total") or 0), proxima_chamada=prox_cmd)
    return _res_listar("secao", dados, txt, quer_json="--json" in bools, prox_cmd=prox_cmd)




def _listar_simples(cli: ClienteAcervo, classe: str, resto: Sequence[str]) -> ResultadoLeitura:
    specs: dict[str, tuple[frozenset[str], frozenset[str], Any, Any]] = {
        "agente": (frozenset({"--termo", "--tipo", "--limite", "--cursor"}), frozenset({"--json"}), cli.listar_agentes, formatar_lista_agentes_texto),
        "tag": (frozenset({"--termo", "--limite", "--cursor"}), frozenset({"--json"}), cli.listar_tags, formatar_lista_tags_texto),
        "arquivo": (frozenset({"--conferencia", "--formato", "--limite", "--cursor"}), frozenset({"--json"}), cli.listar_arquivos, formatar_lista_arquivos_texto),
        "conceito": (frozenset({"--codigos", "--termo", "--papel", "--obra", "--campos", "--limite", "--cursor"}), frozenset({"--rascunho", "--incluir-rascunho", "--json"}), cli.listar_conceitos, formatar_lista_conceitos_texto),
        "candidato": (frozenset({"--destino", "--origem", "--obra", "--termo", "--limite", "--cursor"}), frozenset({"--pendentes", "--json"}), cli.listar_candidatos, formatar_lista_candidatos_texto),
        "lote": (frozenset({"--tipo", "--estado", "--limite", "--cursor"}), frozenset({"--json"}), cli.listar_lotes, formatar_lista_lotes_texto),
    }
    com_val, sem_val, fn_api, fn_fmt = specs[classe]
    pos, vals, bools = analisar_opcoes("listar", resto, com_valor=com_val, sem_valor=sem_val)
    if pos:
        raise recusa_forma("listar", "argumento-extra", " ".join(pos), f"acervo listar {classe} não aceita argumentos posicionais.")
    params: dict[str, Any] = {k.lstrip("-"): v for k, v in vals.items() if k != "--limite"}
    lim = _validar_inteiro("listar", "--limite", vals.get("--limite"), minimo=_LIMITE_MIN, maximo=_LIMITE_MAX)
    if lim is not None:
        params["limite"] = lim
    if "--rascunho" in bools or "--incluir-rascunho" in bools:
        params["rascunho"] = True
    if "--pendentes" in bools:
        params["pendentes"] = True
    dados = fn_api(params or None).dados
    prox = dados.get("proximo")
    prox_cmd = _montar_proxima(("listar", classe), resto, flag="--cursor", valor=prox) if prox is not None else None
    txt = fn_fmt(dados.get("itens") or [], total=int(dados.get("total") or 0), proxima_chamada=prox_cmd)
    return _res_listar(classe, dados, txt, quer_json="--json" in bools, prox_cmd=prox_cmd)


def _comando_consumo_listar(classe: str, resto: Sequence[str]) -> tuple[str, str]:
    if classe in ("conceito", "verbete"):
        return classe, "busca listar conceito"
    if classe == "secao":
        obra_pos = next((tok for tok in resto if not tok.startswith("-")), "")
        cmd = f"busca ler obra:{obra_pos.removeprefix('obra:')}" if obra_pos else 'busca buscar biblioteca --necessidade "<assunto>"'
        return "seção", cmd
    if classe == "impressao":
        return "impressão", 'busca buscar biblioteca --necessidade "<assunto>"'
    return "obra", 'busca buscar biblioteca --necessidade "<assunto>"'


def executar_listar(
    cli: ClienteAcervo,
    args: Sequence[str],
    *,
    permitir_consumo: bool | None = None,
) -> ResultadoLeitura:
    """Executa `acervo listar` para classes operacionais e, na face do dono, para leitura de consumo."""
    consumo_ok = _eh_face() if permitir_consumo is None else permitir_consumo
    classe, resto = _normalizar_args_listar(args)
    if classe == "mudanca":
        raise _recusar_leitura_fora(
            "listar",
            recebido=" ".join(args) or "mudanca",
            classe="trilha de mudanças",
            comando="busca ler exploracao:escavar",
        )
    if classe in _CLASSES_CONSUMO and not consumo_ok:
        cls_nome, cmd = _comando_consumo_listar(classe, resto)
        raise _recusar_leitura_fora("listar", recebido=" ".join(args) or classe, classe=cls_nome, comando=cmd)
    if classe in ("impressao", "verbete"):
        raise recusa_forma("listar", "valor-fora-da-lista", classe, f"Classe '{classe}' não possui listagem direta em acervo listar.", classe=classe)
    if classe == "obra":
        return _listar_obras(cli, resto)
    if classe == "secao":
        return _listar_secoes(cli, resto)
    if classe in ("agente", "tag", "arquivo", "conceito", "candidato", "lote"):
        return _listar_simples(cli, classe, resto)
    if classe == "conferencia":
        pos, _, bools = analisar_opcoes("listar", resto, com_valor=frozenset(), sem_valor=frozenset({"--json"}))
        if pos:
            raise recusa_forma("listar", "argumento-extra", " ".join(pos), "acervo listar conferencia não aceita argumentos posicionais.")
        dados = cli.listar_conferencias().dados
        return _res_listar("conferencia", dados, formatar_lista_conferencias_texto(dados.get("itens") or []), quer_json="--json" in bools, prox_cmd=None)

    pos, _, bools = analisar_opcoes("listar", resto, com_valor=frozenset(), sem_valor=frozenset({"--json"}))
    if not pos:
        itens_nomes = [{"nome": n, "escopo": "acervo" if n in LISTAS_ACERVO else "tesauro"} for n in TODAS_LISTAS]
        txt = "\n".join([f"listas · {len(itens_nomes)}", *(f"lista:{it['nome']}\t{it['escopo']}" for it in itens_nomes)]) + "\n"
        return _res_listar("lista", {"itens": itens_nomes, "total": len(itens_nomes), "proximo": None}, txt, quer_json="--json" in bools, prox_cmd=None)
    norm_l, itens = _ler_lista(cli, pos[0].removeprefix("lista:"))
    return _res_listar("lista", {"lista": norm_l, "itens": itens, "total": len(itens), "proximo": None}, formatar_lista_valores_texto(norm_l, itens), quer_json="--json" in bools, prox_cmd=None)


def _verificar_tesauro(cli: ClienteAcervo, resto: Sequence[str]) -> ResultadoLeitura:
    pos, vals, bools = analisar_opcoes("verificar", resto, com_valor=frozenset({"--apenas"}), sem_valor=frozenset({"--json"}))
    if pos:
        raise recusa_forma("verificar", "argumento-extra", " ".join(pos), "Use --apenas <nomes> em acervo verificar tesauro.")
    filtro = {p.strip().lower() for p in vals["--apenas"].split(",") if p.strip()} if vals.get("--apenas") else None
    todas = list(cli.listar_conferencias().dados.get("itens") or [])
    selecionadas = [c for c in todas if filtro is None or any(str(c.get(k) or "").lower() in filtro for k in ("nome", "slug", "regra"))]
    if filtro is not None and not selecionadas:
        raise recusa_forma("verificar", "valor-fora-da-lista", vals["--apenas"], "Nenhuma conferência corresponde a --apenas.")
    blocos: list[dict[str, Any]] = []
    tot_bloq = 0
    tot_av = 0
    for conf in selecionadas:
        bloco = dict(conf)
        tot = int(conf.get("total") or 0)
        if conf.get("bloqueante"):
            tot_bloq += tot
        else:
            tot_av += tot
        bloco["achados"] = (cli.ler_conferencia(str(conf["nome"]), {"limite": 20}).dados.get("itens") or []) if tot > 0 else []
        blocos.append(bloco)
    rel = {"quesito": "checklist:tesauro", "conforme": tot_bloq == 0, "veredito": "sim" if tot_bloq == 0 else "nao", "total_bloqueantes": tot_bloq, "total_avisos": tot_av, "conferencias": blocos}
    return ResultadoLeitura(texto=formatar_veredito_tesauro_texto(rel), json_payload=rel if "--json" in bools else None)


def _verificar_guarda(cli: ClienteAcervo, resto: Sequence[str]) -> ResultadoLeitura:
    pos, _, bools = analisar_opcoes("verificar", resto, com_valor=frozenset(), sem_valor=frozenset({"--json"}))
    if pos:
        raise recusa_forma("verificar", "argumento-extra", " ".join(pos), "acervo verificar guarda não aceita argumentos posicionais.")
    arquivos: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(_MAX_PAGINAS_VARREDURA):
        dados = cli.listar_arquivos({"limite": _LIMITE_MAX, **({"cursor": cursor} if cursor is not None else {})}).dados
        arquivos.extend(dict(a) for a in (dados.get("itens") or []) if isinstance(a, Mapping))
        if dados.get("proximo") is None:
            break
        cursor = str(dados["proximo"])
    por_resultado: dict[str, int] = {}
    problemas: list[dict[str, Any]] = []
    datas: list[str] = []
    for arq in arquivos:
        conf = arq.get("conferencia") or {}
        res = str(conf.get("resultado") or "sem-conferencia")
        por_resultado[res] = por_resultado.get(res, 0) + 1
        if conf.get("em"):
            datas.append(str(conf["em"]))
        if res != "integro":
            problemas.append({"sha256": arq.get("sha256"), "resultado": res, "em": conf.get("em"), "nome_original": arq.get("nome_original")})
    datas.sort()
    mais_antiga = datas[0] if datas else None
    rel_g = {"quesito": "guarda", "conforme": not problemas, "veredito": "sim" if not problemas else "nao", "total": len(arquivos), "por_resultado": por_resultado, "conferencia_mais_antiga": mais_antiga, "conferencia_mais_recente": datas[-1] if datas else None, "idade_max_dias": calcular_idade_dias(mais_antiga), "problemas": problemas}
    return ResultadoLeitura(texto=formatar_veredito_guarda_texto(rel_g), json_payload=rel_g if "--json" in bools else None)


def executar_verificar(cli: ClienteAcervo, args: Sequence[str]) -> ResultadoLeitura:
    """Executa `acervo verificar tesauro` e `acervo verificar guarda` via `api:acervo`."""
    if not args:
        raise recusa_forma("verificar", "argumento-ausente", "(ausente)", "Informe tesauro ou guarda em acervo verificar.")
    alvo, resto = args[0].strip().lower(), args[1:]
    if alvo == "tesauro":
        return _verificar_tesauro(cli, resto)
    if alvo == "guarda":
        return _verificar_guarda(cli, resto)
    raise recusa_forma("verificar", "valor-fora-da-lista", alvo, "Alvo desconhecido; use tesauro ou guarda.")
