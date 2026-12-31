# componente: componente:verbo-acervo
"""Ponto de entrada CLI das doze palavras de escrita do verbo `acervo` contra `api:acervo`."""
from __future__ import annotations

import json
import sys
import urllib.parse
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

_AQUI = Path(__file__).resolve().parent
_RAIZ = _AQUI.parents[1]
_LIB = _RAIZ / "lib"
for _p in (str(_LIB), str(_AQUI)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from acervo import ClienteAcervo, ErroAPI, RespostaAPI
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

_SAIDA_INDETERMINAVEL = 5
_FLAGS_COM_VALOR = frozenset({"--se-hash", "--pedido"})
_FLAGS_SEM_VALOR = frozenset({"--json"})


@dataclass(frozen=True, slots=True)
class _ResultadoEscrita:
    texto: str
    json_payload: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class _OperacaoHTTP:
    metodo: str
    caminho: str
    corpo: dict[str, Any] | None = None
    if_match: str | None = None
    params: dict[str, Any] | None = None
    endereco_label: str = ""
    acao_label: str = "gravada"


def _quote(seg: str) -> str:
    return urllib.parse.quote(seg, safe="")


def _montar_saida(
    endereco: str,
    acao: str,
    dado: Any,
    *,
    em_json: bool,
    ensaio: bool = False,
    etag: str = "",
) -> _ResultadoEscrita:
    if em_json:
        payload: dict[str, Any] = {"ok": True, "endereco": endereco, "acao": acao, "dado": dado}
        if ensaio:
            payload["ensaio"] = True
        if etag:
            payload["etag"] = etag
        return _ResultadoEscrita("", json_payload=payload)
    texto = formatar_linha_escrita(endereco, acao, dado, ensaio=ensaio)
    if etag:
        texto += f"  etag: {etag}\n"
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


def _preparar_criar(
    cli: ClienteAcervo,
    pos: list[str],
    vals: dict[str, str],
    stdin_txt: str,
) -> tuple[_OperacaoHTTP, list[str], dict[str, Any] | None]:
    if not pos:
        raise recusa_forma("criar", "argumento-ausente", "(ausente)", "Informe obra, secao <obra>, agente, conceito ou candidato.")
    classe = pos[0].strip().lower()
    dados, corpo_txt = ler_documento(stdin_txt, ato="criar")
    if classe == "obra":
        if len(pos) != 1:
            raise recusa_forma("criar", "argumento-excedente", " ".join(pos[1:]), "Use `acervo criar obra` com o documento na entrada padrão.")
        tags = _normalizar_tags(dados.pop("tags", None), ato="criar") if "tags" in dados else []
        if corpo_txt and "nota" not in dados:
            dados["nota"] = corpo_txt
        return _OperacaoHTTP("POST", "/obras", dados, endereco_label="obra", acao_label="criada"), tags, None
    if classe in ("secao", "seção"):
        if len(pos) != 2:
            raise recusa_forma("criar", "argumento-ausente", " ".join(pos), "Use `acervo criar secao <obra>` com o documento na entrada padrão.")
        obra = normalizar_obra(pos[1])
        ancora = str(dados.pop("ancora", "") or "").strip()
        if not ancora:
            raise recusa_forma("criar", "argumento-ausente", "ancora", "O documento da seção deve trazer o campo `ancora`.")
        if_match = _obter_if_match(cli, obra, vals.get("--se-hash"))
        return _OperacaoHTTP("PUT", f"/obras/{_quote(obra)}/secoes/{urllib.parse.quote(ancora, safe='/')}", dados, if_match=if_match, endereco_label=f"{obra}#{ancora}", acao_label="marcada"), [], None
    if classe == "agente":
        if len(pos) != 1:
            raise recusa_forma("criar", "argumento-excedente", " ".join(pos[1:]), "Use `acervo criar agente` com o documento na entrada padrão.")
        return _OperacaoHTTP("POST", "/agentes", dados, endereco_label="agente", acao_label="criado"), [], None
    if classe == "conceito":
        if len(pos) != 1:
            raise recusa_forma("criar", "argumento-excedente", " ".join(pos[1:]), "Use `acervo criar conceito` com o documento na entrada padrão.")
        verbete = parse_verbete_markdown(corpo_txt, ato="criar") if corpo_txt else None
        return _OperacaoHTTP("POST", "/tesauro/conceitos", dados, endereco_label="conceito", acao_label="criado"), [], verbete
    if classe == "candidato":
        if len(pos) != 1:
            raise recusa_forma("criar", "argumento-excedente", " ".join(pos[1:]), "Use `acervo criar candidato` com o documento na entrada padrão.")
        return _OperacaoHTTP("POST", "/tesauro/candidatos", dados, endereco_label="candidato", acao_label="criado"), [], None
    raise recusa_forma("criar", "valor-fora-da-lista", classe, "Use obra, secao, agente, conceito ou candidato.")


def _executar_criar(cli: ClienteAcervo, pos: list[str], vals: dict[str, str], stdin_txt: str, *, em_json: bool) -> _ResultadoEscrita:
    op, tags, verbete = _preparar_criar(cli, pos, vals, stdin_txt)
    resp = cli.escrever(op.metodo, op.caminho, op.corpo, if_match=op.if_match, idempotency_key=vals.get("--pedido"), passo=f"criar {op.endereco_label}")
    dado = resp.dados
    endereco = op.endereco_label
    if isinstance(dado, Mapping) and dado.get("codigo"):
        endereco = str(dado["codigo"])
    elif isinstance(dado, Mapping) and dado.get("id"):
        endereco = f"{op.endereco_label}:{dado['id']}"
    if tags and isinstance(dado, Mapping) and dado.get("codigo"):
        cod = str(dado["codigo"])
        for tag in tags:
            cli.escrever("PUT", f"/obras/{_quote(cod)}/tags/{_quote(tag)}", passo=f"rotular {cod}")
        dado = cli.ler_obra(cod).dados
    if verbete and isinstance(dado, Mapping) and dado.get("codigo"):
        cod = str(dado["codigo"])
        dado = cli.escrever("PUT", f"/tesauro/conceitos/{_quote(cod)}/verbete", verbete, passo=f"escrever verbete {cod}").dados
    return _montar_saida(endereco, op.acao_label, dado, em_json=em_json, etag=resp.etag)


def _preparar_trocar(
    cli: ClienteAcervo,
    pos: list[str],
    vals: dict[str, str],
    stdin_txt: str,
) -> tuple[_OperacaoHTTP | None, list[str] | None, dict[str, Any] | None, str]:
    if len(pos) != 1:
        raise recusa_forma("trocar", "argumento-ausente" if not pos else "argumento-excedente", " ".join(pos), "Use `acervo trocar <alvo>` com o documento na entrada padrão.")
    alvo = pos[0].strip()
    if alvo.endswith(".verbete"):
        cod = normalizar_conceito(alvo[:-8])
        verbete = parse_verbete_markdown(stdin_txt, ato="trocar")
        return _OperacaoHTTP("PUT", f"/tesauro/conceitos/{_quote(cod)}/verbete", verbete, endereco_label=f"{cod}.verbete", acao_label="verbete gravado"), None, None, cod
    dados, corpo_txt = ler_documento(stdin_txt, ato="trocar")
    if alvo.startswith("agente:"):
        cod = alvo[7:].strip()
        return _OperacaoHTTP("PATCH", f"/agentes/{_quote(cod)}", dados, endereco_label=alvo, acao_label="atualizado"), None, None, cod
    if alvo.startswith("candidato:"):
        cid = alvo[10:].strip()
        return _OperacaoHTTP("PATCH", f"/tesauro/candidatos/{_quote(cid)}", dados, endereco_label=alvo, acao_label="destinado"), None, None, cid
    if alvo.startswith("lista:"):
        escopo, nome, chave = resolver_lista_e_chave(alvo, ato="trocar")
        prefixo = "/listas" if escopo == "acervo" else "/tesauro/listas"
        return _OperacaoHTTP("PUT", f"{prefixo}/{_quote(nome)}/{_quote(chave)}", dados, endereco_label=alvo, acao_label="gravada"), None, None, alvo
    if "#" in alvo:
        obra_ref, ancora = alvo.split("#", 1)
        obra = normalizar_obra(obra_ref)
        if_match = _obter_if_match(cli, obra, vals.get("--se-hash"))
        return _OperacaoHTTP("PUT", f"/obras/{_quote(obra)}/secoes/{urllib.parse.quote(ancora, safe='/')}", dados, if_match=if_match, endereco_label=f"{obra}#{ancora}", acao_label="atualizada"), None, None, obra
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


def _executar_trocar(cli: ClienteAcervo, pos: list[str], vals: dict[str, str], stdin_txt: str, *, em_json: bool) -> _ResultadoEscrita:
    op, tags, verbete, alvo_cod = _preparar_trocar(cli, pos, vals, stdin_txt)
    if op is None and tags is None and verbete is None:
        raise recusa_forma("trocar", "forma-invalida", "(vazio)", "O documento não traz nenhum campo para trocar.")
    resp: RespostaAPI | None = None
    dado: Any = None
    if op is not None:
        resp = cli.escrever(op.metodo, op.caminho, op.corpo, if_match=op.if_match, idempotency_key=vals.get("--pedido"), passo=f"trocar {op.endereco_label}")
        dado = resp.dados
    if tags is not None:
        atual_resp = cli.ler_obra(alvo_cod, campos="tags")
        atuais = set(atual_resp.dados.get("tags") or []) if isinstance(atual_resp.dados, Mapping) else set()
        desejadas = set(tags)
        for tag in sorted(desejadas - atuais):
            cli.escrever("PUT", f"/obras/{_quote(alvo_cod)}/tags/{_quote(tag)}", passo=f"rotular {alvo_cod}")
        for tag in sorted(atuais - desejadas):
            cli.escrever("DELETE", f"/obras/{_quote(alvo_cod)}/tags/{_quote(tag)}", passo=f"desrotular {alvo_cod}")
        dado = cli.ler_obra(alvo_cod).dados
    if verbete is not None:
        resp = cli.escrever("PUT", f"/tesauro/conceitos/{_quote(alvo_cod)}/verbete", verbete, passo=f"escrever verbete {alvo_cod}")
        dado = resp.dados
    endereco = op.endereco_label if op else alvo_cod
    acao = op.acao_label if op else "atualizada"
    return _montar_saida(endereco, acao, dado, em_json=em_json, etag=resp.etag if resp else "")


def _preparar_simples(
    cli: ClienteAcervo,
    ato: str,
    pos: list[str],
    vals: dict[str, str],
    stdin_txt: str,
) -> _OperacaoHTTP:
    if ato == "reparar":
        if len(pos) != 1:
            raise recusa_forma(ato, "argumento-ausente" if not pos else "argumento-excedente", " ".join(pos), "Use `acervo reparar <obra>` com o motivo na entrada padrão.")
        obra = normalizar_obra(pos[0])
        motivo = ler_texto_obrigatorio(stdin_txt, ato=ato, campo="o motivo do reparo")
        return _OperacaoHTTP("PUT", f"/obras/{_quote(obra)}/reparo", {"motivo": motivo}, endereco_label=obra, acao_label="em reparo")
    if ato == "restaurar":
        if len(pos) != 1:
            raise recusa_forma(ato, "argumento-ausente" if not pos else "argumento-excedente", " ".join(pos), "Use `acervo restaurar <obra>`.")
        obra = normalizar_obra(pos[0])
        return _OperacaoHTTP("DELETE", f"/obras/{_quote(obra)}/reparo", endereco_label=obra, acao_label="restaurada")
    if ato in ("ligar", "desligar"):
        if len(pos) != 3:
            raise recusa_forma(ato, "argumento-ausente" if len(pos) < 3 else "argumento-excedente", " ".join(pos), f"Use `acervo {ato} <origem> <tipo> <destino>`.")
        orig, tipo, dest = normalizar_conceito(pos[0]), pos[1].strip(), normalizar_conceito(pos[2])
        caminho = f"/tesauro/conceitos/{_quote(orig)}/ligacoes/{_quote(tipo)}/{_quote(dest)}"
        if ato == "ligar":
            frase = stdin_txt.lstrip("\ufeff").strip()
            corpo = {"frase": frase} if frase else {}
            return _OperacaoHTTP("PUT", caminho, corpo, endereco_label=f"{orig} -{tipo}-> {dest}", acao_label="ligados")
        return _OperacaoHTTP("DELETE", caminho, endereco_label=f"{orig} -{tipo}-> {dest}", acao_label="desligados")
    if ato in ("lastrear", "deslastrear"):
        if len(pos) != 3:
            raise recusa_forma(ato, "argumento-ausente" if len(pos) < 3 else "argumento-excedente", " ".join(pos), f"Use `acervo {ato} <obra> <tipo> <conceito>`.")
        obra, tipo, conc = normalizar_obra(pos[0]), pos[1].strip(), normalizar_conceito(pos[2])
        caminho = f"/tesauro/conceitos/{_quote(conc)}/lastro/{_quote(obra)}/{_quote(tipo)}"
        if ato == "lastrear":
            bruto = stdin_txt.lstrip("\ufeff")
            if bruto.lstrip().startswith("---"):
                dados, corpo_txt = ler_documento(bruto, ato=ato)
                if corpo_txt and "frase" not in dados:
                    dados["frase"] = corpo_txt
                corpo = dados
            else:
                corpo = {"frase": ler_texto_obrigatorio(bruto, ato=ato, campo="a frase do lastro")}
            return _OperacaoHTTP("PUT", caminho, corpo, endereco_label=f"{obra} {tipo} {conc}", acao_label="lastreado")
        return _OperacaoHTTP("DELETE", caminho, endereco_label=f"{obra} {tipo} {conc}", acao_label="deslastreado")
    if ato == "evidenciar":
        if not pos or len(pos) > 2:
            raise recusa_forma(ato, "argumento-ausente" if not pos else "argumento-excedente", " ".join(pos), "Use `acervo evidenciar <conceito> [<garantia>]` com o texto na entrada padrão.")
        conc = normalizar_conceito(pos[0])
        bruto = stdin_txt.lstrip("\ufeff")
        if bruto.lstrip().startswith("---"):
            dados, corpo_txt = ler_documento(bruto, ato=ato)
            if corpo_txt and "texto" not in dados:
                dados["texto"] = corpo_txt
            if len(pos) == 2 and "garantia" not in dados:
                dados["garantia"] = pos[1].strip()
            corpo = dados
        else:
            if len(pos) != 2:
                raise recusa_forma(ato, "argumento-ausente", " ".join(pos), "Informe `<garantia>` na linha ou em documento YAML.")
            corpo = {"garantia": pos[1].strip(), "texto": ler_texto_obrigatorio(bruto, ato=ato, campo="o texto da evidência")}
        return _OperacaoHTTP("POST", f"/tesauro/conceitos/{_quote(conc)}/evidencias", corpo, endereco_label=conc, acao_label="evidenciado")
    if ato == "desevidenciar":
        if len(pos) != 2:
            raise recusa_forma(ato, "argumento-ausente" if len(pos) < 2 else "argumento-excedente", " ".join(pos), "Use `acervo desevidenciar <conceito> <evidencia_id>`.")
        conc, ev_id = normalizar_conceito(pos[0]), pos[1].strip()
        return _OperacaoHTTP("DELETE", f"/tesauro/conceitos/{_quote(conc)}/evidencias/{_quote(ev_id)}", endereco_label=f"{conc}:{ev_id}", acao_label="evidência removida")
    if ato == "apagar":
        if len(pos) != 1:
            raise recusa_forma(ato, "argumento-ausente" if not pos else "argumento-excedente", " ".join(pos), "Use `acervo apagar <obra|obra#ancora|conceito|lista:nome.chave>`.")
        alvo = pos[0].strip()
        if alvo.startswith("lista:"):
            escopo, nome, chave = resolver_lista_e_chave(alvo, ato=ato)
            if escopo != "acervo":
                raise recusa_forma(ato, "forma-invalida", alvo, "Listas do tesauro não se apagam por este comando.")
            return _OperacaoHTTP("DELETE", f"/listas/{_quote(nome)}/{_quote(chave)}", endereco_label=alvo, acao_label="apagada")
        if "#" in alvo:
            obra_ref, ancora = alvo.split("#", 1)
            obra = normalizar_obra(obra_ref)
            if_match = _obter_if_match(cli, obra, vals.get("--se-hash"))
            return _OperacaoHTTP("DELETE", f"/obras/{_quote(obra)}/secoes/{urllib.parse.quote(ancora, safe='/')}", if_match=if_match, endereco_label=f"{obra}#{ancora}", acao_label="desmarcada")
        if alvo.startswith("conceito:") or eh_conceito(alvo):
            cod = normalizar_conceito(alvo)
            motivo = stdin_txt.lstrip("\ufeff").strip()
            params = {"motivo": motivo} if motivo else None
            return _OperacaoHTTP("DELETE", f"/tesauro/conceitos/{_quote(cod)}", params=params, endereco_label=cod, acao_label="apagado")
        obra = normalizar_obra(alvo)
        motivo = ler_texto_obrigatorio(stdin_txt, ato=ato, campo="o motivo do expurgo")
        return _OperacaoHTTP("POST", f"/obras/{_quote(obra)}/expurgo", {"motivo": motivo}, endereco_label=obra, acao_label="expurgada")
    raise recusa_forma(ato, "valor-fora-da-lista", ato, "Palavra de escrita não suportada.")


def _executar_ensaiar(cli: ClienteAcervo, pos: list[str], vals: dict[str, str], stdin_txt: str, *, em_json: bool) -> _ResultadoEscrita:
    if not pos:
        raise recusa_forma("ensaiar", "argumento-ausente", "(ausente)", "Informe a escrita a ensaiar, como `acervo ensaiar trocar <obra>`.")
    sub_ato, sub_pos = pos[0].strip().lower(), pos[1:]
    if sub_ato == "criar":
        op, _, _ = _preparar_criar(cli, sub_pos, vals, stdin_txt)
    elif sub_ato == "trocar":
        op, tags, verbete, alvo_cod = _preparar_trocar(cli, sub_pos, vals, stdin_txt)
        if op is None and verbete is not None:
            op = _OperacaoHTTP("PUT", f"/tesauro/conceitos/{_quote(alvo_cod)}/verbete", verbete, endereco_label=f"{alvo_cod}.verbete", acao_label="verbete gravado")
        elif op is None and tags is not None:
            tag_alvo = tags[0] if tags else ""
            if not tag_alvo:
                raise recusa_forma("ensaiar", "forma-invalida", "tags=[]", "Ensaio de tags exige ao menos uma tag ou outro campo.")
            op = _OperacaoHTTP("PUT", f"/obras/{_quote(alvo_cod)}/tags/{_quote(tag_alvo)}", endereco_label=alvo_cod, acao_label="atualizada")
        if op is None:
            raise recusa_forma("ensaiar", "forma-invalida", "(vazio)", "O documento não traz nenhum campo para ensaiar.")
    else:
        op = _preparar_simples(cli, sub_ato, sub_pos, vals, stdin_txt)
    endereco_api = f"/api{op.caminho}"
    if op.params:
        endereco_api = f"{endereco_api}?{urllib.parse.urlencode(op.params)}"
    resp = cli.ensaiar(op.metodo, endereco_api, op.corpo, if_match=op.if_match)
    return _montar_saida(op.endereco_label, op.acao_label, resp.dados, em_json=em_json, ensaio=True, etag=resp.etag)


def _despachar(cli: ClienteAcervo, ato: str, resto: Sequence[str], stdin_txt: str) -> _ResultadoEscrita:
    pos, vals, bools = analisar_opcoes(ato, resto, _FLAGS_COM_VALOR, _FLAGS_SEM_VALOR)
    em_json = "--json" in bools
    if ato == "criar":
        return _executar_criar(cli, pos, vals, stdin_txt, em_json=em_json)
    if ato == "trocar":
        return _executar_trocar(cli, pos, vals, stdin_txt, em_json=em_json)
    if ato == "ensaiar":
        return _executar_ensaiar(cli, pos, vals, stdin_txt, em_json=em_json)
    op = _preparar_simples(cli, ato, pos, vals, stdin_txt)
    resp = cli.escrever(
        op.metodo,
        op.caminho,
        op.corpo,
        if_match=op.if_match,
        params=op.params,
        idempotency_key=vals.get("--pedido"),
        passo=f"{ato} {op.endereco_label}",
    )
    return _montar_saida(op.endereco_label, op.acao_label, resp.dados, em_json=em_json, etag=resp.etag)


def _erro_api_para_recusas(erro: ErroAPI, *, ato: str, args: Sequence[str]) -> list[Recusa]:
    fatos = dict(erro.fatos)
    if erro.passo:
        fatos.setdefault("passo", erro.passo)
    if erro.retry_after:
        fatos.setdefault("retry_after", erro.retry_after)
    if erro.errors:
        fatos["errors"] = erro.errors
    proximo = ""
    if erro.codigo == "obra-sustenta-conceito":
        proximo = "acervo deslastrear <obra> <tipo> <conceito>"
    elif erro.codigo == "impressao-substituida" and fatos.get("hash_atual"):
        proximo = f"acervo ler {fatos.get('obra', '<obra>')} --impressao"
    elif erro.codigo == "obra-inexistente":
        proximo = "acervo listar obra"
    elif erro.codigo == "conceito-inexistente":
        proximo = "acervo listar conceito"
    efeito = "indeterminado" if erro.saida == _SAIDA_INDETERMINAVEL else "nenhum"
    return [
        Recusa(
            saida=erro.saida,
            codigo=erro.codigo,
            onde=f"acervo {ato}",
            recebido=" ".join(args)[:200],
            regra="api:acervo",
            cura=erro.detail or erro.title,
            proximo=proximo,
            fatos=fatos,
            efeito=efeito,
            args=tuple(args),
        )
    ]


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
    out.write((json.dumps(res.json_payload, ensure_ascii=False) + "\n") if res.json_payload is not None else res.texto)
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
