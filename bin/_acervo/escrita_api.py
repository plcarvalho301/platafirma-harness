# componente: componente:verbo-acervo
"""Entrada das doze palavras de escrita do verbo `acervo` pela `api:acervo`."""

from __future__ import annotations

import json
import sys
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

_RAIZ = Path(__file__).resolve().parents[2]
_PASTA_LOCAL = Path(__file__).resolve().parent
for _caminho in (str(_RAIZ / "lib"), str(_PASTA_LOCAL)):
    if _caminho not in sys.path:
        sys.path.insert(0, _caminho)

from acervo.cliente import ClienteAcervo, ErroAPI, OpcoesRequisicao, RespostaAPI
from cliente_io.recusa import Recusa, escrever_lista
from escrita_doc import (
    eh_conceito,
    formatar_linha_escrita,
    ler_documento,
    ler_texto_obrigatorio,
    normalizar_conceito,
    normalizar_obra,
    parse_verbete_markdown,
    resolver_lista_e_chave,
)
from leitura_atos import analisar_opcoes, recusa_forma

_FLAGS_COM_VALOR = frozenset({"--se-hash", "--pedido"})
_FLAGS_SEM_VALOR = frozenset({"--json"})
_SAIDA_INDETERMINAVEL = 5
_ARGS_UM = 1
_ARGS_PAR = 2
_ARGS_TRIO = 3
_PROXIMO_POR_CODIGO = {
    "obra-sustenta-conceito": "acervo deslastrear <obra> <tipo> <conceito>",
    "obra-inexistente": "acervo listar obra",
    "conceito-inexistente": "acervo listar conceito",
}


@dataclass(frozen=True)
class _ResultadoEscrita:
    texto: str
    json_payload: dict[str, Any] | None = None


@dataclass(frozen=True)
class _OperacaoHTTP:
    metodo: str
    caminho: str
    corpo: Any = None
    if_match: str | None = None
    params: Mapping[str, Any] | None = None
    endereco_label: str = ""
    acao_label: str = ""


@dataclass(frozen=True)
class _OpcoesSaida:
    em_json: bool = False
    ensaio: bool = False
    etag: str = ""


@dataclass(frozen=True)
class _ContextoPreparo:
    cli: ClienteAcervo
    ato: str
    pos: list[str]
    vals: dict[str, str]
    stdin_txt: str


def _quote(valor: str) -> str:
    return urllib.parse.quote(valor, safe="")


def _exigir_qtd(ato: str, pos: list[str], esperado: int, uso: str) -> None:
    if len(pos) != esperado:
        cod = "argumento-ausente" if len(pos) < esperado else "argumento-excedente"
        raise recusa_forma(ato, cod, " ".join(pos), uso)


def _montar_saida(endereco: str, acao: str, dado: Any, opcoes: _OpcoesSaida) -> _ResultadoEscrita:
    if opcoes.em_json:
        payload: dict[str, Any] = {"ok": True, "endereco": endereco, "acao": acao, "dado": dado}
        if opcoes.ensaio:
            payload["ensaio"] = True
        if opcoes.etag:
            payload["etag"] = opcoes.etag
        return _ResultadoEscrita("", json_payload=payload)
    texto = formatar_linha_escrita(endereco, acao, dado, ensaio=opcoes.ensaio)
    if opcoes.etag:
        texto += f"  etag: {opcoes.etag}\n"
    return _ResultadoEscrita(texto)


def _obter_if_match(cli: ClienteAcervo, obra: str, flag_hash: str | None) -> str:
    if flag_hash:
        return flag_hash.strip().strip('"')
    resp = cli.ler_impressao(obra)
    if isinstance(resp.dados, Mapping) and resp.dados.get("hash"):
        return str(resp.dados["hash"])
    return resp.etag


def _normalizar_tags(bruto: Any, *, ato: str) -> list[str]:
    if bruto is None:
        return []
    if not isinstance(bruto, list) or not all(isinstance(t, str) and t.strip() for t in bruto):
        raise recusa_forma(ato, "forma-invalida", str(bruto), "`tags` deve ser lista de textos não vazios.")
    return [" ".join(t.split()) for t in bruto]


def _preparar_criar_obra(
    ctx: _ContextoPreparo, dados: dict[str, Any], corpo_txt: str
) -> tuple[_OperacaoHTTP, list[str], dict[str, Any] | None]:
    _exigir_qtd("criar", ctx.pos, _ARGS_UM, "Use `acervo criar obra` com o documento na entrada padrão.")
    tags = _normalizar_tags(dados.pop("tags", None), ato="criar") if "tags" in dados else []
    if corpo_txt and "nota" not in dados:
        dados["nota"] = corpo_txt
    return _OperacaoHTTP("POST", "/obras", dados, endereco_label="obra", acao_label="criada"), tags, None


def _preparar_criar_secao(
    ctx: _ContextoPreparo, dados: dict[str, Any], _corpo_txt: str
) -> tuple[_OperacaoHTTP, list[str], dict[str, Any] | None]:
    _exigir_qtd("criar", ctx.pos, _ARGS_PAR, "Use `acervo criar secao <obra>` com o documento na entrada padrão.")
    obra = normalizar_obra(ctx.pos[1])
    ancora = str(dados.pop("ancora", "") or "").strip()
    if not ancora:
        raise recusa_forma("criar", "argumento-ausente", "ancora", "O documento da seção deve trazer o campo `ancora`.")
    if_match = _obter_if_match(ctx.cli, obra, ctx.vals.get("--se-hash"))
    caminho = f"/obras/{_quote(obra)}/secoes/{urllib.parse.quote(ancora, safe='/')}"
    return _OperacaoHTTP("PUT", caminho, dados, if_match=if_match, endereco_label=f"{obra}#{ancora}", acao_label="marcada"), [], None


def _preparar_criar_conceito(
    ctx: _ContextoPreparo, dados: dict[str, Any], corpo_txt: str
) -> tuple[_OperacaoHTTP, list[str], dict[str, Any] | None]:
    _exigir_qtd("criar", ctx.pos, _ARGS_UM, "Use `acervo criar conceito` com o documento na entrada padrão.")
    verbete = parse_verbete_markdown(corpo_txt, ato="criar") if corpo_txt else None
    return _OperacaoHTTP("POST", "/tesauro/conceitos", dados, endereco_label="conceito", acao_label="criado"), [], verbete


def _preparar_criar_entidade(
    rota: str, rotulo: str
) -> Callable[[_ContextoPreparo, dict[str, Any], str], tuple[_OperacaoHTTP, list[str], dict[str, Any] | None]]:
    def _handler(
        ctx: _ContextoPreparo, dados: dict[str, Any], _corpo_txt: str
    ) -> tuple[_OperacaoHTTP, list[str], dict[str, Any] | None]:
        _exigir_qtd("criar", ctx.pos, _ARGS_UM, f"Use `acervo criar {rotulo}` com o documento na entrada padrão.")
        return _OperacaoHTTP("POST", rota, dados, endereco_label=rotulo, acao_label="criado"), [], None

    return _handler


_CRIADORES = {
    "obra": _preparar_criar_obra,
    "secao": _preparar_criar_secao,
    "seção": _preparar_criar_secao,
    "conceito": _preparar_criar_conceito,
    "agente": _preparar_criar_entidade("/agentes", "agente"),
    "candidato": _preparar_criar_entidade("/tesauro/candidatos", "candidato"),
}


def _preparar_criar(ctx: _ContextoPreparo) -> tuple[_OperacaoHTTP, list[str], dict[str, Any] | None]:
    if not ctx.pos:
        raise recusa_forma("criar", "argumento-ausente", "(ausente)", "Informe obra, secao <obra>, agente, conceito ou candidato.")
    classe = ctx.pos[0].strip().lower()
    handler = _CRIADORES.get(classe)
    if handler is None:
        raise recusa_forma("criar", "valor-fora-da-lista", classe, "Use obra, secao, agente, conceito ou candidato.")
    dados, corpo_txt = ler_documento(ctx.stdin_txt, ato="criar")
    return handler(ctx, dados, corpo_txt)


def _executar_criar(ctx: _ContextoPreparo, *, em_json: bool) -> _ResultadoEscrita:
    op, tags, verbete = _preparar_criar(ctx)
    req = OpcoesRequisicao(if_match=op.if_match, idempotency_key=ctx.vals.get("--pedido"), passo=f"criar {op.endereco_label}")
    resp = ctx.cli.escrever(op.metodo, op.caminho, op.corpo, req)
    dado = resp.dados
    endereco = op.endereco_label
    if isinstance(dado, Mapping) and dado.get("codigo"):
        endereco = str(dado["codigo"])
    elif isinstance(dado, Mapping) and dado.get("id"):
        endereco = f"{op.endereco_label}:{dado['id']}"
    if tags and isinstance(dado, Mapping) and dado.get("codigo"):
        cod = str(dado["codigo"])
        for tag in tags:
            ctx.cli.escrever("PUT", f"/obras/{_quote(cod)}/tags/{_quote(tag)}", opcoes=OpcoesRequisicao(passo=f"rotular {cod}"))
        dado = ctx.cli.ler_obra(cod).dados
    if verbete and isinstance(dado, Mapping) and dado.get("codigo"):
        cod = str(dado["codigo"])
        dado = ctx.cli.escrever(
            "PUT", f"/tesauro/conceitos/{_quote(cod)}/verbete", verbete, OpcoesRequisicao(passo=f"escrever verbete {cod}")
        ).dados
    return _montar_saida(endereco, op.acao_label, dado, _OpcoesSaida(em_json=em_json, etag=resp.etag))


def _preparar_trocar(ctx: _ContextoPreparo) -> tuple[_OperacaoHTTP | None, list[str] | None, dict[str, Any] | None, str]:
    _exigir_qtd("trocar", ctx.pos, _ARGS_UM, "Use `acervo trocar <alvo>` com o documento na entrada padrão.")
    alvo = ctx.pos[0].strip()
    if alvo.endswith(".verbete"):
        cod = normalizar_conceito(alvo.removesuffix(".verbete"))
        verbete = parse_verbete_markdown(ctx.stdin_txt, ato="trocar")
        return _OperacaoHTTP("PUT", f"/tesauro/conceitos/{_quote(cod)}/verbete", verbete, endereco_label=f"{cod}.verbete", acao_label="verbete gravado"), None, None, cod
    dados, corpo_txt = ler_documento(ctx.stdin_txt, ato="trocar")
    if alvo.startswith("agente:"):
        cod = alvo.removeprefix("agente:").strip()
        return _OperacaoHTTP("PATCH", f"/agentes/{_quote(cod)}", dados, endereco_label=alvo, acao_label="atualizado"), None, None, cod
    if alvo.startswith("candidato:"):
        cid = alvo.removeprefix("candidato:").strip()
        return _OperacaoHTTP("PATCH", f"/tesauro/candidatos/{_quote(cid)}", dados, endereco_label=alvo, acao_label="destinado"), None, None, cid
    if alvo.startswith("lista:"):
        escopo, nome, chave = resolver_lista_e_chave(alvo, ato="trocar")
        prefixo = "/listas" if escopo == "acervo" else "/tesauro/listas"
        return _OperacaoHTTP("PUT", f"{prefixo}/{_quote(nome)}/{_quote(chave)}", dados, endereco_label=alvo, acao_label="gravada"), None, None, alvo
    if "#" in alvo:
        obra_ref, ancora = alvo.split("#", 1)
        obra = normalizar_obra(obra_ref)
        if_match = _obter_if_match(ctx.cli, obra, ctx.vals.get("--se-hash"))
        caminho = f"/obras/{_quote(obra)}/secoes/{urllib.parse.quote(ancora, safe='/')}"
        return _OperacaoHTTP("PUT", caminho, dados, if_match=if_match, endereco_label=f"{obra}#{ancora}", acao_label="atualizada"), None, None, obra
    if alvo.startswith("conceito:") or eh_conceito(alvo):
        cod = normalizar_conceito(alvo)
        verbete = parse_verbete_markdown(corpo_txt, ato="trocar") if corpo_txt else None
        op = _OperacaoHTTP("PATCH", f"/tesauro/conceitos/{_quote(cod)}", dados, endereco_label=cod, acao_label="atualizado") if dados else None
        return op, None, verbete, cod
    obra = normalizar_obra(alvo)
    tags = _normalizar_tags(dados.pop("tags", None), ato="trocar") if "tags" in dados else None
    if corpo_txt and "nota" not in dados:
        dados["nota"] = corpo_txt
    op = _OperacaoHTTP("PATCH", f"/obras/{_quote(obra)}", dados, endereco_label=obra, acao_label="atualizada") if dados else None
    return op, tags, None, obra


def _sincronizar_tags(cli: ClienteAcervo, obra: str, desejadas: list[str]) -> Any:
    atual_resp = cli.ler_obra(obra, campos="tags")
    atuais = set(atual_resp.dados.get("tags") or []) if isinstance(atual_resp.dados, Mapping) else set()
    alvo_set = set(desejadas)
    for tag in sorted(alvo_set - atuais):
        cli.escrever("PUT", f"/obras/{_quote(obra)}/tags/{_quote(tag)}", opcoes=OpcoesRequisicao(passo=f"rotular {obra}"))
    for tag in sorted(atuais - alvo_set):
        cli.escrever("DELETE", f"/obras/{_quote(obra)}/tags/{_quote(tag)}", opcoes=OpcoesRequisicao(passo=f"desrotular {obra}"))
    return cli.ler_obra(obra).dados


def _executar_trocar(ctx: _ContextoPreparo, *, em_json: bool) -> _ResultadoEscrita:
    op, tags, verbete, alvo_cod = _preparar_trocar(ctx)
    if op is None and tags is None and verbete is None:
        raise recusa_forma("trocar", "forma-invalida", "(vazio)", "O documento não traz nenhum campo para trocar.")
    resp: RespostaAPI | None = None
    dado: Any = None
    if op is not None:
        req = OpcoesRequisicao(if_match=op.if_match, idempotency_key=ctx.vals.get("--pedido"), passo=f"trocar {op.endereco_label}")
        resp = ctx.cli.escrever(op.metodo, op.caminho, op.corpo, req)
        dado = resp.dados
    if tags is not None:
        dado = _sincronizar_tags(ctx.cli, alvo_cod, tags)
    if verbete is not None:
        resp = ctx.cli.escrever(
            "PUT", f"/tesauro/conceitos/{_quote(alvo_cod)}/verbete", verbete, OpcoesRequisicao(passo=f"escrever verbete {alvo_cod}")
        )
        dado = resp.dados
    endereco = op.endereco_label if op else alvo_cod
    acao = op.acao_label if op else "atualizada"
    return _montar_saida(endereco, acao, dado, _OpcoesSaida(em_json=em_json, etag=resp.etag if resp else ""))


def _prep_reparar(ctx: _ContextoPreparo) -> _OperacaoHTTP:
    _exigir_qtd("reparar", ctx.pos, _ARGS_UM, "Use `acervo reparar <obra>` com o motivo na entrada padrão.")
    obra = normalizar_obra(ctx.pos[0])
    motivo = ler_texto_obrigatorio(ctx.stdin_txt, ato="reparar", campo="o motivo do reparo")
    return _OperacaoHTTP("PUT", f"/obras/{_quote(obra)}/reparo", {"motivo": motivo}, endereco_label=obra, acao_label="em reparo")


def _prep_restaurar(ctx: _ContextoPreparo) -> _OperacaoHTTP:
    _exigir_qtd("restaurar", ctx.pos, _ARGS_UM, "Use `acervo restaurar <obra>`.")
    obra = normalizar_obra(ctx.pos[0])
    return _OperacaoHTTP("DELETE", f"/obras/{_quote(obra)}/reparo", endereco_label=obra, acao_label="restaurada")


def _prep_ligacao(ctx: _ContextoPreparo) -> _OperacaoHTTP:
    _exigir_qtd(ctx.ato, ctx.pos, _ARGS_TRIO, f"Use `acervo {ctx.ato} <origem> <tipo> <destino>`.")
    orig, tipo, dest = normalizar_conceito(ctx.pos[0]), ctx.pos[1].strip(), normalizar_conceito(ctx.pos[2])
    caminho = f"/tesauro/conceitos/{_quote(orig)}/ligacoes/{_quote(tipo)}/{_quote(dest)}"
    rotulo = f"{orig} -{tipo}-> {dest}"
    if ctx.ato == "ligar":
        frase = ctx.stdin_txt.lstrip("\ufeff").strip()
        return _OperacaoHTTP("PUT", caminho, {"frase": frase} if frase else {}, endereco_label=rotulo, acao_label="ligados")
    return _OperacaoHTTP("DELETE", caminho, endereco_label=rotulo, acao_label="desligados")


def _prep_lastro(ctx: _ContextoPreparo) -> _OperacaoHTTP:
    _exigir_qtd(ctx.ato, ctx.pos, _ARGS_TRIO, f"Use `acervo {ctx.ato} <obra> <tipo> <conceito>`.")
    obra, tipo, conc = normalizar_obra(ctx.pos[0]), ctx.pos[1].strip(), normalizar_conceito(ctx.pos[2])
    caminho = f"/tesauro/conceitos/{_quote(conc)}/lastro/{_quote(obra)}/{_quote(tipo)}"
    rotulo = f"{obra} {tipo} {conc}"
    if ctx.ato == "deslastrear":
        return _OperacaoHTTP("DELETE", caminho, endereco_label=rotulo, acao_label="deslastreado")
    bruto = ctx.stdin_txt.lstrip("\ufeff")
    if bruto.lstrip().startswith("---"):
        dados, corpo_txt = ler_documento(bruto, ato=ctx.ato)
        if corpo_txt and "frase" not in dados:
            dados["frase"] = corpo_txt
        corpo: dict[str, Any] = dados
    else:
        corpo = {"frase": ler_texto_obrigatorio(bruto, ato=ctx.ato, campo="a frase do lastro")}
    return _OperacaoHTTP("PUT", caminho, corpo, endereco_label=rotulo, acao_label="lastreado")


def _prep_evidenciar(ctx: _ContextoPreparo) -> _OperacaoHTTP:
    if not ctx.pos or len(ctx.pos) > _ARGS_PAR:
        cod = "argumento-ausente" if not ctx.pos else "argumento-excedente"
        raise recusa_forma("evidenciar", cod, " ".join(ctx.pos), "Use `acervo evidenciar <conceito> [<garantia>]` com o texto na entrada padrão.")
    conc = normalizar_conceito(ctx.pos[0])
    bruto = ctx.stdin_txt.lstrip("\ufeff")
    if bruto.lstrip().startswith("---"):
        dados, corpo_txt = ler_documento(bruto, ato="evidenciar")
        if corpo_txt and "texto" not in dados:
            dados["texto"] = corpo_txt
        if len(ctx.pos) == _ARGS_PAR and "garantia" not in dados:
            dados["garantia"] = ctx.pos[1].strip()
        corpo = dados
    else:
        _exigir_qtd("evidenciar", ctx.pos, _ARGS_PAR, "Informe `<garantia>` na linha ou em documento YAML.")
        corpo = {"garantia": ctx.pos[1].strip(), "texto": ler_texto_obrigatorio(bruto, ato="evidenciar", campo="o texto da evidência")}
    return _OperacaoHTTP("POST", f"/tesauro/conceitos/{_quote(conc)}/evidencias", corpo, endereco_label=conc, acao_label="evidenciado")


def _prep_desevidenciar(ctx: _ContextoPreparo) -> _OperacaoHTTP:
    _exigir_qtd("desevidenciar", ctx.pos, _ARGS_PAR, "Use `acervo desevidenciar <conceito> <evidencia_id>`.")
    conc, ev_id = normalizar_conceito(ctx.pos[0]), ctx.pos[1].strip()
    return _OperacaoHTTP("DELETE", f"/tesauro/conceitos/{_quote(conc)}/evidencias/{_quote(ev_id)}", endereco_label=f"{conc}:{ev_id}", acao_label="evidência removida")


def _prep_apagar(ctx: _ContextoPreparo) -> _OperacaoHTTP:
    _exigir_qtd("apagar", ctx.pos, _ARGS_UM, "Use `acervo apagar <obra|obra#ancora|conceito|lista:nome.chave>`.")
    alvo = ctx.pos[0].strip()
    if alvo.startswith("lista:"):
        escopo, nome, chave = resolver_lista_e_chave(alvo, ato="apagar")
        if escopo != "acervo":
            raise recusa_forma("apagar", "forma-invalida", alvo, "Listas do tesauro não se apagam por este comando.")
        return _OperacaoHTTP("DELETE", f"/listas/{_quote(nome)}/{_quote(chave)}", endereco_label=alvo, acao_label="apagada")
    if "#" in alvo:
        obra_ref, ancora = alvo.split("#", 1)
        obra = normalizar_obra(obra_ref)
        if_match = _obter_if_match(ctx.cli, obra, ctx.vals.get("--se-hash"))
        caminho = f"/obras/{_quote(obra)}/secoes/{urllib.parse.quote(ancora, safe='/')}"
        return _OperacaoHTTP("DELETE", caminho, if_match=if_match, endereco_label=f"{obra}#{ancora}", acao_label="desmarcada")
    if alvo.startswith("conceito:") or eh_conceito(alvo):
        cod = normalizar_conceito(alvo)
        motivo = ctx.stdin_txt.lstrip("\ufeff").strip()
        return _OperacaoHTTP("DELETE", f"/tesauro/conceitos/{_quote(cod)}", params={"motivo": motivo} if motivo else None, endereco_label=cod, acao_label="apagado")
    obra = normalizar_obra(alvo)
    motivo = ler_texto_obrigatorio(ctx.stdin_txt, ato="apagar", campo="o motivo do expurgo")
    return _OperacaoHTTP("POST", f"/obras/{_quote(obra)}/expurgo", {"motivo": motivo}, endereco_label=obra, acao_label="expurgada")


_PREPARADORES_SIMPLES: dict[str, Callable[[_ContextoPreparo], _OperacaoHTTP]] = {
    "reparar": _prep_reparar,
    "restaurar": _prep_restaurar,
    "ligar": _prep_ligacao,
    "desligar": _prep_ligacao,
    "lastrear": _prep_lastro,
    "deslastrear": _prep_lastro,
    "evidenciar": _prep_evidenciar,
    "desevidenciar": _prep_desevidenciar,
    "apagar": _prep_apagar,
}


def _preparar_simples(ctx: _ContextoPreparo) -> _OperacaoHTTP:
    handler = _PREPARADORES_SIMPLES.get(ctx.ato)
    if handler is None:
        raise recusa_forma(ctx.ato, "valor-fora-da-lista", ctx.ato, "Palavra de escrita não suportada.")
    return handler(ctx)


def _executar_ensaiar(ctx: _ContextoPreparo, *, em_json: bool) -> _ResultadoEscrita:
    if not ctx.pos:
        raise recusa_forma("ensaiar", "argumento-ausente", "(ausente)", "Informe a escrita a ensaiar, como `acervo ensaiar trocar <obra>`.")
    sub_ato = ctx.pos[0].strip().lower()
    sub_ctx = _ContextoPreparo(ctx.cli, sub_ato, ctx.pos[1:], ctx.vals, ctx.stdin_txt)
    if sub_ato == "criar":
        op, _, _ = _preparar_criar(sub_ctx)
    elif sub_ato == "trocar":
        op, tags, verbete, alvo_cod = _preparar_trocar(sub_ctx)
        if op is None and verbete is not None:
            op = _OperacaoHTTP("PUT", f"/tesauro/conceitos/{_quote(alvo_cod)}/verbete", verbete, endereco_label=f"{alvo_cod}.verbete", acao_label="verbete gravado")
        elif op is None and tags is not None:
            if not tags:
                raise recusa_forma("ensaiar", "forma-invalida", "tags=[]", "Ensaio de tags exige ao menos uma tag ou outro campo.")
            op = _OperacaoHTTP("PUT", f"/obras/{_quote(alvo_cod)}/tags/{_quote(tags[0])}", endereco_label=alvo_cod, acao_label="atualizada")
        if op is None:
            raise recusa_forma("ensaiar", "forma-invalida", "(vazio)", "O documento não traz nenhum campo para ensaiar.")
    else:
        op = _preparar_simples(sub_ctx)
    endereco_api = f"/api{op.caminho}"
    if op.params:
        endereco_api = f"{endereco_api}?{urllib.parse.urlencode(op.params)}"
    resp = ctx.cli.ensaiar(op.metodo, endereco_api, op.corpo, if_match=op.if_match)
    return _montar_saida(op.endereco_label, op.acao_label, resp.dados, _OpcoesSaida(em_json=em_json, ensaio=True, etag=resp.etag))


def _despachar(cli: ClienteAcervo, ato: str, resto: Sequence[str], stdin_txt: str) -> _ResultadoEscrita:
    pos, vals, bools = analisar_opcoes(ato, resto, _FLAGS_COM_VALOR, _FLAGS_SEM_VALOR)
    em_json = "--json" in bools
    ctx = _ContextoPreparo(cli, ato, pos, vals, stdin_txt)
    if ato == "criar":
        return _executar_criar(ctx, em_json=em_json)
    if ato == "trocar":
        return _executar_trocar(ctx, em_json=em_json)
    if ato == "ensaiar":
        return _executar_ensaiar(ctx, em_json=em_json)
    op = _preparar_simples(ctx)
    req = OpcoesRequisicao(
        if_match=op.if_match,
        params=op.params,
        idempotency_key=vals.get("--pedido"),
        passo=f"{ato} {op.endereco_label}",
    )
    resp = cli.escrever(op.metodo, op.caminho, op.corpo, req)
    return _montar_saida(op.endereco_label, op.acao_label, resp.dados, _OpcoesSaida(em_json=em_json, etag=resp.etag))


def _proximo_para_erro(erro: ErroAPI, fatos: Mapping[str, Any]) -> str:
    if erro.codigo == "impressao-substituida" and fatos.get("hash_atual"):
        return f"acervo ler {fatos.get('obra', '<obra>')} --impressao"
    return _PROXIMO_POR_CODIGO.get(erro.codigo, "")


def _achatar_item(chave: str, item: Any) -> str | bool | int | float | None:
    if item is None or isinstance(item, (str, bool, int, float)):
        return item
    if isinstance(item, Mapping):
        if chave == "lastros" and "conceito" in item and "tipo" in item:
            return f"{item['conceito']} ({item['tipo']})"
        if chave == "evidencias" and "conceito" in item and "id" in item:
            return f"{item['conceito']}#{item['id']} ({item.get('garantia', '')})"
        if chave == "errors" and "codigo" in item:
            return f"{item.get('pointer') or '/'}: {item['codigo']}"
        return json.dumps(dict(item), ensure_ascii=False)
    return str(item)


def _achatar_fatos(brutos: Mapping[str, Any]) -> dict[str, Any]:
    saida: dict[str, Any] = {}
    for chave, valor in brutos.items():
        if isinstance(valor, (list, tuple)):
            itens = [_achatar_item(chave, it) for it in valor]
            if itens:
                saida[chave] = itens
        else:
            saida[chave] = _achatar_item(chave, valor)
    return saida


def _erro_api_para_recusas(erro: ErroAPI, *, ato: str, args: Sequence[str]) -> list[Recusa]:
    brutos: dict[str, Any] = dict(erro.fatos)
    for chave, valor in (("passo", erro.passo), ("retry_after", erro.retry_after)):
        if valor:
            brutos.setdefault(chave, valor)
    if erro.errors:
        brutos["errors"] = erro.errors
    fatos = _achatar_fatos(brutos)
    recusa = Recusa(
        saida=erro.saida,
        codigo=erro.codigo,
        onde=f"acervo {ato}",
        recebido=" ".join(args)[:200],
        regra="api:acervo",
        cura=erro.detail or erro.title,
        proximo=_proximo_para_erro(erro, fatos),
        fatos=fatos,
        efeito="indeterminado" if erro.saida == _SAIDA_INDETERMINAVEL else "nenhum",
        args=tuple(args),
    )
    return [recusa]


def _ler_stdin_se_houver(stream: TextIO) -> str:
    if getattr(stream, "isatty", lambda: False)():
        return ""
    return stream.read()


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    cliente: ClienteAcervo | None = None,
) -> int:
    """Despacha as doze palavras de escrita do acervo contra `api:acervo`."""
    args = list(sys.argv[1:] if argv is None else argv)
    inp = sys.stdin if stdin is None else stdin
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    if not args:
        return escrever_lista([recusa_forma("criar", "argumento-ausente", "(ausente)", "Informe a palavra de escrita do acervo.")], fluxo=err, verbo="acervo")

    ato, resto = args[0].strip().lower(), args[1:]
    try:
        res = _despachar(cliente or ClienteAcervo(), ato, resto, _ler_stdin_se_houver(inp))
    except Recusa as rec:
        return escrever_lista([rec], fluxo=err, verbo="acervo", ato=ato)
    except ErroAPI as exc:
        return escrever_lista(_erro_api_para_recusas(exc, ato=ato, args=resto), fluxo=err, verbo="acervo", ato=ato)

    if res.json_payload is not None:
        out.write(json.dumps(res.json_payload, ensure_ascii=False, indent=2) + "\n")
    else:
        out.write(res.texto)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
