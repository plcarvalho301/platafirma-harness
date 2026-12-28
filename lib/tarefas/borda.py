"""Borda do verbo `tarefas` de doze atos.

Integra:
- `ajuda.servir` para ajuda nos degraus 1 e 2;
- `tarefas.legado` para tradução das palavras antigas (leitura executa e avisa, escrita sai em 2 com `proximo`);
- validação de forma antes da rede (saída 2, nunca saída 5);
- `cliente_io.recusa` (`biblioteca:desfechante`) para toda saída 1..5.
"""
from __future__ import annotations

import json
import shlex
import sys
from collections.abc import Sequence
from typing import TextIO

from ajuda.servir import (
    avaliar_pedido_ajuda,
    construir_recusa_ato,
)
from cliente_io.recusa import Recusa, escrever_lista
from rastreador import ClienteRastreador, ErroAPI

from .atos import (
    ResultadoAto,
    executar_apagar,
    executar_bloquear,
    executar_comentar,
    executar_criar,
    executar_desbloquear,
    executar_encerrar,
    executar_ler,
    executar_listar,
    executar_mover,
    executar_ordenar,
    executar_trocar,
    executar_verificar,
)
from .legado import ATOS_BALDE_RETIRADOS, traduzir_chamada_antiga

ATOS_DECLARADOS: frozenset[str] = frozenset(
    {
        "apagar",
        "bloquear",
        "comentar",
        "criar",
        "desbloquear",
        "encerrar",
        "ler",
        "listar",
        "mover",
        "ordenar",
        "trocar",
        "verificar",
    }
)

ATOS_SOMENTE_LEITURA: frozenset[str] = frozenset({"ler", "listar", "verificar"})
ATOS_QUE_LEEM_STDIN: frozenset[str] = frozenset({"criar", "trocar", "comentar", "mover", "encerrar"})


def _ler_stdin_se_houver(ato: str, fluxo: TextIO | None) -> str:
    if ato not in ATOS_QUE_LEEM_STDIN:
        return ""
    ent = sys.stdin if fluxo is None else fluxo
    try:
        if ent.isatty():
            return ""
    except (AttributeError, OSError):
        pass
    try:
        return ent.read()
    except OSError:
        return ""


def _proximo_para_erro_api(erro: ErroAPI, ato: str, args: Sequence[str]) -> str:
    if erro.codigo == "posto-em-disputa" and ato == "ordenar":
        return " ".join(["tarefas", "ordenar", *(shlex.quote(a) for a in args)])
    if erro.saida == 5 and erro.escrita and erro.pedido:
        limpos: list[str] = []
        i = 0
        while i < len(args):
            if args[i] == "--pedido":
                i += 2
                continue
            if args[i].startswith("--pedido="):
                i += 1
                continue
            limpos.append(args[i])
            i += 1
        limpos.extend(["--pedido", erro.pedido])
        return " ".join(["tarefas", ato, *(shlex.quote(a) for a in limpos)])
    return ""


def _erro_api_para_recusas(erro: ErroAPI, *, ato: str, args: Sequence[str]) -> list[Recusa]:
    eh_leitura = ato in ATOS_SOMENTE_LEITURA
    efeito = "nenhum" if eh_leitura else erro.efeito
    proximo = _proximo_para_erro_api(erro, ato, args)
    fatos_base = dict(erro.fatos)
    if erro.passo:
        fatos_base.setdefault("passo", erro.passo)
    if erro.retry_after:
        fatos_base.setdefault("retry_after", erro.retry_after)
    if eh_leitura and erro.saida == 5:
        fatos_base["somente_leitura"] = True

    cura_base = erro.detail or erro.title
    if eh_leitura and erro.saida == 5:
        cura_base = (
            f"{cura_base} (ato somente de leitura; nada foi alterado no alvo)."
            if cura_base
            else "Falha interna na leitura; nada foi alterado no alvo."
        )

    principal = Recusa(
        saida=erro.saida,
        codigo=erro.codigo,
        onde=f"tarefas {ato}".strip(),
        recebido=" ".join(args)[:200],
        regra="api:rastreador-v2",
        cura=cura_base,
        proximo=proximo,
        fatos=fatos_base,
        efeito=efeito,
        args=tuple(args),
        pedido=erro.pedido if not eh_leitura else None,
    )

    if len(erro.errors) <= 1:
        return [principal]

    lista = [principal]
    for extra in erro.errors[1:]:
        cod_e = str(extra.get("codigo") or erro.codigo).strip()
        ptr_e = str(extra.get("pointer") or f"tarefas {ato}").strip()
        fatos_e = dict(extra.get("fatos")) if isinstance(extra.get("fatos"), dict) else {}
        lista.append(
            Recusa(
                saida=erro.saida,
                codigo=cod_e,
                onde=ptr_e,
                recebido="",
                regra="api:rastreador-v2",
                cura="",
                proximo="",
                fatos=fatos_e,
                efeito=efeito,
            )
        )
    return lista


def _despachar_ato(
    ato: str,
    args: Sequence[str],
    stdin_texto: str,
    avisos: Sequence[str],
    cliente: ClienteRastreador,
) -> ResultadoAto:
    if ato == "criar":
        return executar_criar(cliente, args, stdin_texto, avisos=avisos)
    if ato == "ler":
        return executar_ler(cliente, args, avisos=avisos)
    if ato == "listar":
        return executar_listar(cliente, args, avisos=avisos)
    if ato == "verificar":
        return executar_verificar(args, avisos=avisos)
    if ato == "trocar":
        return executar_trocar(cliente, args, stdin_texto, avisos=avisos)
    if ato == "comentar":
        return executar_comentar(cliente, args, stdin_texto, avisos=avisos)
    if ato == "mover":
        return executar_mover(cliente, args, stdin_texto, avisos=avisos)
    if ato == "encerrar":
        return executar_encerrar(cliente, args, stdin_texto, avisos=avisos)
    if ato == "apagar":
        return executar_apagar(cliente, args, avisos=avisos)
    if ato == "bloquear":
        return executar_bloquear(cliente, args, avisos=avisos)
    if ato == "desbloquear":
        return executar_desbloquear(cliente, args, avisos=avisos)
    if ato == "ordenar":
        return executar_ordenar(cliente, args, avisos=avisos)
    raise construir_recusa_ato("tarefas", ato, args=args)


def main(
    argv: Sequence[str] | None = None,
    *,
    prog: str = "tarefas",
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    cliente: ClienteRastreador | None = None,
) -> int:
    """Executa uma chamada CLI do verbo `tarefas` e retorna o código de saída 0..5."""
    _ = prog
    args = list(sys.argv[1:] if argv is None else argv)
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr

    # Baldes retirados antes mesmo de --help
    if args and args[0] in ATOS_BALDE_RETIRADOS:
        try:
            traduzir_chamada_antiga(args[0], args[1:])
        except Recusa as rec:
            return escrever_lista([rec], fluxo=err, verbo="tarefas", ato=args[0])
    if len(args) >= 2 and args[0] in ("--help", "--ajuda", "-h", "ajuda", "help") and args[1] in ATOS_BALDE_RETIRADOS:
        try:
            traduzir_chamada_antiga(args[1], args[2:])
        except Recusa as rec:
            return escrever_lista([rec], fluxo=err, verbo="tarefas", ato=args[1])

    # Ajuda nos degraus 1 e 2 via despachante comum
    resp_ajuda = avaliar_pedido_ajuda("tarefas", args)
    if resp_ajuda.atendido:
        if resp_ajuda.stderr:
            err.write(resp_ajuda.stderr)
            err.flush()
        if resp_ajuda.recusa is not None:
            return escrever_lista(
                [resp_ajuda.recusa],
                fluxo=err,
                verbo="tarefas",
                ato=resp_ajuda.ato,
            )
        if resp_ajuda.stdout:
            out.write(resp_ajuda.stdout)
            out.flush()
        return resp_ajuda.saida

    if not args:
        resp_geral = avaliar_pedido_ajuda("tarefas", ["--help"])
        if resp_geral.stdout:
            out.write(resp_geral.stdout)
            out.flush()
        return resp_geral.saida

    ato_raw = args[0].strip()
    resto_raw = args[1:]
    avisos: list[str] = []

    # Lê stdin se o ato original ou traduzido puder usá-lo (para montar `# stdin:` em proximo)
    stdin_texto = ""
    _insumo_escrita = (
        ato_raw == "insumo"
        and bool(resto_raw)
        and resto_raw[0].strip().lower() in ("criar", "editar", "integrar", "descartar")
    )
    if ato_raw in ATOS_QUE_LEEM_STDIN or ato_raw in ("editar", "fechar", "pedir", "sub") or _insumo_escrita:
        stdin_texto = _ler_stdin_se_houver("criar", stdin)

    try:
        trad = traduzir_chamada_antiga(ato_raw, resto_raw, stdin_texto)
        if trad is not None:
            ato = trad.ato
            resto = list(trad.args)
            if trad.aviso:
                avisos.append(trad.aviso)
        else:
            ato = ato_raw
            resto = list(resto_raw)

        if ato not in ATOS_DECLARADOS:
            rec_ato = construir_recusa_ato("tarefas", ato, args=resto)
            return escrever_lista([rec_ato], fluxo=err, verbo="tarefas", ato=ato)

        cli = cliente or ClienteRastreador()
        resultado = _despachar_ato(ato, resto, stdin_texto, avisos, cli)
    except Recusa as rec:
        return escrever_lista([rec], fluxo=err, verbo="tarefas", ato=ato_raw)
    except ErroAPI as exc:
        recusas = _erro_api_para_recusas(exc, ato=ato_raw, args=resto_raw)
        return escrever_lista(recusas, fluxo=err, verbo="tarefas", ato=ato_raw)

    for aviso in resultado.avisos:
        if aviso.strip():
            err.write(aviso.rstrip() + "\n")
    if resultado.avisos:
        err.flush()

    if resultado.raw_passthrough:
        if resultado.texto:
            out.write(resultado.texto)
            out.flush()
        return resultado.exit_code

    if resultado.json_payload is not None:
        out.write(json.dumps(resultado.json_payload, ensure_ascii=False) + "\n")
    else:
        out.write(resultado.texto)
    out.flush()
    return resultado.exit_code
