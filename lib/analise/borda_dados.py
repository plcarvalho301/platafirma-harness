"""Borda de linha de comando do verbo `dados` sobre o especialista `bin/analise`."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TextIO

from ajuda.servir import (
    atender_ajuda_se_pedida,
    construir_recusa_argumento_ausente,
    construir_recusa_argumento_excedente,
    construir_recusa_valor_fora_da_lista,
    recusar_ato,
)
from cliente_io.recusa import Recusa, escrever_lista

REGRA_VERBO_DADOS = "verbo:dados"
SAIDA_ERRO = 2
SAIDA_QUEBRA = 3
SAIDA_INDETERMINAVEL = 5
PRAZO_ANALISE_S = 1800

_RAIZ = Path(__file__).resolve().parents[2]
_PREFIXOS_OBJETO = ("base:", "resultado:", "execucao:")
_MAPA_TIPOS_LISTAR = {
    "base": "bases",
    "bases": "bases",
    "resultado": "resultados",
    "resultados": "resultados",
    "execucao": "execucoes",
    "execucoes": "execucoes",
}
_MIN_ARGS_ENTREGAR = 2
_MIN_ARGS_DESPACHAR = 2
_SUBCOMANDOS_DESPACHAR = frozenset({"preparar", "montar"})
_CONJUNTOS_MUSEU = ("card", "doc")


def _limpar_id_objeto(bruto: str) -> str:
    texto = bruto.strip()
    for pref in _PREFIXOS_OBJETO:
        if texto.lower().startswith(pref):
            return texto[len(pref) :].strip()
    return texto


def _tem_flag_com_valor(args: Sequence[str], nome: str) -> bool:
    for idx, tok in enumerate(args):
        if tok == nome:
            return idx + 1 < len(args) and bool(args[idx + 1].strip())
        if tok.startswith(f"{nome}="):
            return bool(tok.split("=", 1)[1].strip())
    return False


def _primeiro_posicional(args: Sequence[str]) -> str:
    for tok in args:
        if not tok.startswith("-"):
            return tok
    return ""


def _retirar_prefixo_analise(args: Sequence[str]) -> list[str]:
    if args and args[0] == "analise":
        return list(args[1:])
    return list(args)


def _traduzir_listar_museu(resto: Sequence[str]) -> list[str]:
    if resto and not resto[0].startswith("-") and resto[0] not in _CONJUNTOS_MUSEU:
        raise construir_recusa_valor_fora_da_lista(
            "dados",
            "listar",
            "conjunto",
            resto[0],
            _CONJUNTOS_MUSEU,
            onde="dados listar museu",
        )
    return ["museu", "listar", *resto]


def _traduzir_listar(args: Sequence[str]) -> list[str]:
    if not args or args[0].startswith("-"):
        raise construir_recusa_argumento_ausente("dados", "listar", "<banco|analise|museu>", onde="dados listar")
    alvo, resto = args[0], args[1:]
    if alvo == "banco":
        return ["bancos", *resto]
    if alvo == "museu":
        return _traduzir_listar_museu(resto)
    if alvo == "analise":
        if not resto or resto[0].startswith("-"):
            return ["listar", "bases", *resto]
        norm = _MAPA_TIPOS_LISTAR.get(resto[0].lower())
        if norm is None:
            raise construir_recusa_valor_fora_da_lista(
                "dados",
                "listar",
                "tipo",
                resto[0],
                ("bases", "resultados", "execucoes"),
                onde="dados listar analise",
            )
        return ["listar", norm, *resto[1:]]
    raise construir_recusa_valor_fora_da_lista(
        "dados",
        "listar",
        "alvo",
        alvo,
        ("banco", "analise", "museu"),
        onde="dados listar",
    )


def _traduzir_ler(args: Sequence[str]) -> list[str]:
    if not args or args[0].startswith("-"):
        raise construir_recusa_argumento_ausente("dados", "ler", "<banco|analise|museu>", onde="dados ler")
    alvo, resto = args[0], args[1:]
    if alvo == "banco":
        if not resto or resto[0].startswith("-"):
            raise construir_recusa_argumento_ausente("dados", "ler", "<banco>", onde="dados ler banco")
        return ["bancos", *resto]
    if alvo == "museu":
        if not resto or resto[0].startswith("-"):
            raise construir_recusa_argumento_ausente("dados", "ler", "<chave>", onde="dados ler museu")
        return ["museu", "ler", *resto]
    if alvo == "analise":
        if _tem_flag_com_valor(resto, "--receita") and (not resto or resto[0].startswith("-")):
            return ["ler", *resto]
        if not resto or resto[0].startswith("-"):
            raise construir_recusa_argumento_ausente("dados", "ler", "<id>", onde="dados ler analise")
        obj_id = _limpar_id_objeto(resto[0])
        if not obj_id:
            raise construir_recusa_argumento_ausente("dados", "ler", "<id>", onde="dados ler analise")
        return ["ler", obj_id, *resto[1:]]
    raise construir_recusa_valor_fora_da_lista(
        "dados",
        "ler",
        "alvo",
        alvo,
        ("banco", "analise", "museu"),
        onde="dados ler",
    )


def _traduzir_criar(args: Sequence[str]) -> list[str]:
    resto = _retirar_prefixo_analise(args)
    if not resto or resto[0].startswith("-"):
        raise construir_recusa_argumento_ausente("dados", "criar", "<tabela>", onde="dados criar analise")
    if not _tem_flag_com_valor(resto[1:], "--arquivo"):
        raise construir_recusa_argumento_ausente(
            "dados", "criar", "--arquivo", formato="<caminho>", onde="dados criar analise"
        )
    return ["carregar", *resto]


def _traduzir_despachar_museu(resto: Sequence[str]) -> list[str]:
    onde = "dados despachar museu"
    if not resto or resto[0].startswith("-"):
        raise construir_recusa_argumento_ausente("dados", "despachar", "<tombar>", onde=onde)
    if resto[0] != "tombar":
        raise construir_recusa_valor_fora_da_lista(
            "dados", "despachar", "subcomando", resto[0], ("tombar",), onde=onde
        )
    if len(resto) < _MIN_ARGS_DESPACHAR or resto[1].startswith("-"):
        raise construir_recusa_argumento_ausente("dados", "despachar", "<conjunto>", onde=onde + " tombar")
    if resto[1] not in _CONJUNTOS_MUSEU:
        raise construir_recusa_valor_fora_da_lista(
            "dados", "despachar", "conjunto", resto[1], _CONJUNTOS_MUSEU, onde=onde + " tombar"
        )
    if len(resto) > _MIN_ARGS_DESPACHAR:
        raise construir_recusa_argumento_excedente(
            "dados",
            "despachar",
            " ".join(resto[_MIN_ARGS_DESPACHAR:]),
            aceitos="museu tombar <card|doc>",
            onde=onde + " tombar",
        )
    return ["museu", "tombar", resto[1]]


def _traduzir_despachar(args: Sequence[str]) -> list[str]:
    if args and args[0] == "museu":
        return _traduzir_despachar_museu(args[1:])
    resto = _retirar_prefixo_analise(args)
    if not resto:
        raise construir_recusa_argumento_ausente(
            "dados", "despachar", "<preparar|montar>", onde="dados despachar analise"
        )
    if resto[0] not in _SUBCOMANDOS_DESPACHAR:
        raise construir_recusa_valor_fora_da_lista(
            "dados",
            "despachar",
            "subcomando",
            resto[0],
            ("preparar", "montar"),
            onde="dados despachar analise",
        )
    if len(resto) < _MIN_ARGS_DESPACHAR or resto[1].startswith("-"):
        raise construir_recusa_argumento_ausente(
            "dados", "despachar", "<receita>", onde=f"dados despachar analise {resto[0]}"
        )
    sub, receita, flags = resto[0], resto[1], resto[2:]
    if sub == "montar" and not _tem_flag_com_valor(flags, "--base"):
        raise construir_recusa_argumento_ausente(
            "dados", "despachar", "--base", formato="<base_id>", onde="dados despachar analise montar"
        )
    return [sub, receita, *flags]


def _traduzir_verificar(args: Sequence[str]) -> list[str]:
    resto = _retirar_prefixo_analise(args)
    if not resto or resto[0].startswith("-"):
        raise construir_recusa_argumento_ausente("dados", "verificar", "<execucao_id>", onde="dados verificar analise")
    ex_id = _limpar_id_objeto(resto[0])
    if not ex_id:
        raise construir_recusa_argumento_ausente("dados", "verificar", "<execucao_id>", onde="dados verificar analise")
    return ["refazer", ex_id, *resto[1:]]


def _traduzir_apagar(args: Sequence[str]) -> list[str]:
    resto = _retirar_prefixo_analise(args)
    if not resto or resto[0].startswith("-"):
        raise construir_recusa_argumento_ausente("dados", "apagar", "<id>", onde="dados apagar analise")
    obj_id = _limpar_id_objeto(resto[0])
    if not obj_id:
        raise construir_recusa_argumento_ausente("dados", "apagar", "<id>", onde="dados apagar analise")
    return ["descartar", obj_id, *resto[1:]]


def _traduzir_entregar(args: Sequence[str]) -> list[str]:
    resto = _retirar_prefixo_analise(args)
    if len(resto) < _MIN_ARGS_ENTREGAR or resto[0].startswith("-") or resto[1].startswith("-"):
        arg_falt = "<objeto_id>" if (not resto or resto[0].startswith("-")) else "<sujeito|todos>"
        raise construir_recusa_argumento_ausente("dados", "entregar", arg_falt, onde="dados entregar")
    obj_id = _limpar_id_objeto(resto[0])
    if not obj_id:
        raise construir_recusa_argumento_ausente("dados", "entregar", "<objeto_id>", onde="dados entregar")
    return ["entregar", obj_id, *resto[1:]]


def _extrair_posicional_sql(args: Sequence[str]) -> tuple[str | None, list[str], list[str]]:
    sql_pos: str | None = None
    outros: list[str] = []
    excedentes: list[str] = []
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok in {"--sql", "--limite"}:
            outros.append(tok)
            if idx + 1 < len(args):
                outros.append(args[idx + 1])
                idx += 2
                continue
            idx += 1
            continue
        if tok.startswith("-"):
            outros.append(tok)
            idx += 1
            continue
        if sql_pos is None:
            sql_pos = tok
            idx += 1
            continue
        excedentes.append(tok)
        idx += 1
    return sql_pos, outros, excedentes


def _traduzir_consultar(
    args: Sequence[str],
    *,
    stdin_tty: bool,
    stdin_texto: str = "",
) -> list[str]:
    banco = _primeiro_posicional(args)
    if not banco or args[0].startswith("-"):
        raise construir_recusa_argumento_ausente("dados", "consultar", "<banco>", onde="dados consultar")
    resto = args[1:]
    sql_pos, outros, excedentes = _extrair_posicional_sql(resto)
    if _tem_flag_com_valor(resto, "--sql"):
        sobras = [p for p in (sql_pos, *excedentes) if p is not None]
        if sobras:
            raise construir_recusa_argumento_excedente(
                "dados",
                "consultar",
                " ".join(sobras),
                aceitos="<banco> --sql <sql> [--limite <n>]",
                onde="dados consultar",
            )
        return ["consultar", *args]
    if excedentes:
        raise construir_recusa_argumento_excedente(
            "dados",
            "consultar",
            " ".join(excedentes),
            aceitos="<banco> [<sql>] [--sql <sql>] [--limite <n>]",
            onde="dados consultar",
        )
    if sql_pos is not None and sql_pos.strip():
        return ["consultar", banco, "--sql", sql_pos, *outros]
    if not stdin_tty and stdin_texto.strip():
        return ["consultar", banco, "--sql", stdin_texto, *outros]
    raise construir_recusa_argumento_ausente(
        "dados", "consultar", "--sql", formato='"SELECT ..."', onde=f"dados consultar {banco}"
    )


_TRADUTORES = {
    "listar": _traduzir_listar,
    "ler": _traduzir_ler,
    "criar": _traduzir_criar,
    "despachar": _traduzir_despachar,
    "verificar": _traduzir_verificar,
    "entregar": _traduzir_entregar,
    "apagar": _traduzir_apagar,
}


def _caminho_bin_analise(bin_analise: Path | None, env: Mapping[str, str]) -> Path:
    if bin_analise is not None:
        return Path(bin_analise)
    env_bin = env.get("PF_BIN_ANALISE")
    return Path(env_bin) if env_bin else (_RAIZ / "bin" / "analise")


def executar(
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    bin_analise: Path | None = None,
    erro: TextIO | None = None,
) -> int:
    """Valida a chamada do verbo `dados` e despacha ao especialista `bin/analise`.

    Preserva o código de saída e propaga `PF_VERBO_ORIGEM=dados` para que as recusas
    e o desfechante respondam sob o escopo do verbo `dados`. Aplica prazo máximo de
    1800 segundos na borda de execução.
    """
    amb = os.environ if env is None else env
    fluxo_erro = sys.stderr if erro is None else erro
    bruto = list(argv)

    rc_ajuda = atender_ajuda_se_pedida("dados", bruto)
    if rc_ajuda is not None:
        return rc_ajuda

    if not bruto:
        return recusar_ato("dados", "")

    ato, resto = bruto[0], bruto[1:]
    try:
        if ato == "consultar":
            stdin_tty = sys.stdin.isatty()
            stdin_texto = ""
            if (
                not stdin_tty
                and resto
                and not resto[0].startswith("-")
                and not _tem_flag_com_valor(resto[1:], "--sql")
                and _extrair_posicional_sql(resto[1:])[0] is None
            ):
                stdin_texto = sys.stdin.read()
            cmd_args = _traduzir_consultar(resto, stdin_tty=stdin_tty, stdin_texto=stdin_texto)
        elif ato in _TRADUTORES:
            cmd_args = _TRADUTORES[ato](resto)
        else:
            return recusar_ato("dados", ato)
    except Recusa as rec:
        return escrever_lista([rec], fluxo=fluxo_erro, verbo="dados", ato=ato)

    exe = _caminho_bin_analise(bin_analise, amb)
    if not exe.is_file() or not os.access(exe, os.X_OK):
        rec = Recusa(
            saida=SAIDA_QUEBRA,
            codigo="dependencia-indisponivel",
            onde=f"dados {ato}",
            recebido=str(exe),
            regra=REGRA_VERBO_DADOS,
            cura=f"Executor de análise ausente ou sem permissão de execução ({exe}).",
            proximo="ops listar instancia",
        )
        return escrever_lista([rec], fluxo=fluxo_erro, verbo="dados", ato=ato)

    try:
        amb_filho = {**dict(amb), "PF_VERBO_ORIGEM": "dados"}
        proc = subprocess.run([str(exe), *cmd_args], env=amb_filho, timeout=PRAZO_ANALISE_S, check=False)
    except subprocess.TimeoutExpired:
        rec = Recusa(
            saida=SAIDA_INDETERMINAVEL,
            codigo="tempo-esgotado",
            onde=f"dados {ato}",
            recebido=" ".join(cmd_args),
            regra=REGRA_VERBO_DADOS,
            cura="A execução analítica excedeu o prazo máximo da borda.",
            proximo="dados listar analise execucoes",
        )
        return escrever_lista([rec], fluxo=fluxo_erro, verbo="dados", ato=ato)
    return int(proc.returncode)
