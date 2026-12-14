"""Adaptador dos atos analíticos do verbo `acervo` sobre `bin/analise` (story #4757)."""
from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TextIO

_RAIZ = Path(__file__).resolve().parents[2]
_LIB = _RAIZ / "lib"
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

from cliente_io.recusa import Recusa, escrever_lista

REGRA_ACERVO_ANALISE = "verbo:acervo §Produção analítica"
SAIDA_ERRO = 2
SAIDA_QUEBRA = 3
SAIDA_INDETERMINAVEL = 5
PRAZO_ANALISE_S = 1800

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


def _recusar_forma(ato: str, recebido: str, cura: str, proximo: str) -> Recusa:
    return Recusa(
        saida=SAIDA_ERRO,
        codigo="forma-invalida",
        onde=f"acervo {ato}",
        recebido=recebido,
        regra=REGRA_ACERVO_ANALISE,
        cura=cura,
        proximo=proximo,
    )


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


def _traduzir_listar_banco(args: Sequence[str]) -> list[str]:
    return ["bancos", *args]


def _traduzir_ler_banco(args: Sequence[str]) -> list[str]:
    if not args or args[0].startswith("-"):
        raise _recusar_forma(
            "ler",
            " ".join(args),
            "informe o nome do banco em acervo ler banco <banco>",
            "acervo listar banco",
        )
    return ["bancos", *args]


def _traduzir_listar_analise(args: Sequence[str]) -> list[str]:
    if not args:
        return ["listar", "bases"]
    prim = args[0]
    if prim.startswith("-"):
        return ["listar", "bases", *args]
    norm = _MAPA_TIPOS_LISTAR.get(prim.lower())
    if norm is None:
        raise _recusar_forma(
            "listar",
            prim,
            "tipo inválido em acervo listar analise; use bases, resultados ou execucoes",
            "acervo listar analise bases",
        )
    return ["listar", norm, *args[1:]]


def _traduzir_ler_analise(args: Sequence[str]) -> list[str]:
    if not args or args[0].startswith("-"):
        raise _recusar_forma(
            "ler",
            " ".join(args),
            "informe o identificador do objeto analítico em acervo ler analise <id>",
            "acervo listar analise bases",
        )
    obj_id = _limpar_id_objeto(args[0])
    if not obj_id:
        raise _recusar_forma(
            "ler",
            args[0],
            "identificador de objeto analítico vazio",
            "acervo listar analise bases",
        )
    return ["ler", obj_id, *args[1:]]


def _traduzir_criar(args: Sequence[str]) -> list[str]:
    if not args or args[0].startswith("-"):
        raise _recusar_forma(
            "criar",
            " ".join(args),
            "informe a tabela e --arquivo em acervo criar analise <tabela> --arquivo <caminho>",
            "acervo criar analise <tabela> --arquivo <caminho>",
        )
    if not _tem_flag_com_valor(args[1:], "--arquivo"):
        raise _recusar_forma(
            "criar",
            " ".join(args),
            "--arquivo é obrigatório em acervo criar analise <tabela> --arquivo <caminho>",
            f"acervo criar analise {args[0]} --arquivo <caminho>",
        )
    return ["carregar", *args]


def _traduzir_despachar(args: Sequence[str]) -> list[str]:
    if len(args) < _MIN_ARGS_DESPACHAR or args[0] not in {"preparar", "montar"}:
        raise _recusar_forma(
            "despachar",
            " ".join(args),
            "use acervo despachar analise preparar <receita> ou acervo despachar analise montar <receita> --base <base_id>",
            "acervo despachar analise preparar <receita>",
        )
    sub, receita, resto = args[0], args[1], args[2:]
    if receita.startswith("-"):
        raise _recusar_forma(
            "despachar",
            " ".join(args),
            f"informe o slug da receita após {sub}",
            f"acervo despachar analise {sub} <receita>",
        )
    if sub == "montar" and not _tem_flag_com_valor(resto, "--base"):
        raise _recusar_forma(
            "despachar",
            " ".join(args),
            "montar exige --base <base_id>",
            f"acervo despachar analise montar {receita} --base <base_id>",
        )
    return [sub, receita, *resto]


def _traduzir_verificar(args: Sequence[str]) -> list[str]:
    if not args or args[0].startswith("-"):
        raise _recusar_forma(
            "verificar",
            " ".join(args),
            "informe o execucao_id em acervo verificar analise <execucao_id> [--reler]",
            "acervo listar analise execucoes",
        )
    ex_id = _limpar_id_objeto(args[0])
    if not ex_id:
        raise _recusar_forma(
            "verificar",
            args[0],
            "identificador de execução vazio em acervo verificar analise",
            "acervo listar analise execucoes",
        )
    return ["refazer", ex_id, *args[1:]]


def _traduzir_apagar(args: Sequence[str]) -> list[str]:
    if not args or args[0].startswith("-"):
        raise _recusar_forma(
            "apagar",
            " ".join(args),
            "informe o identificador do objeto em acervo apagar analise <id>",
            "acervo listar analise bases",
        )
    obj_id = _limpar_id_objeto(args[0])
    if not obj_id:
        raise _recusar_forma(
            "apagar",
            args[0],
            "identificador de objeto vazio em acervo apagar analise",
            "acervo listar analise bases",
        )
    return ["descartar", obj_id, *args[1:]]


def _extrair_posicional_sql(args: Sequence[str]) -> tuple[str | None, list[str]]:
    sql_pos: str | None = None
    outros: list[str] = []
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
        outros.append(tok)
        idx += 1
    return sql_pos, outros


def _traduzir_consultar(
    args: Sequence[str],
    *,
    stdin_tty: bool,
    stdin_texto: str = "",
) -> list[str]:
    banco = _primeiro_posicional(args)
    if not banco or args[0].startswith("-"):
        raise _recusar_forma(
            "consultar",
            " ".join(args),
            'Informe o banco e a consulta SQL em acervo consultar <banco> --sql "SELECT ..." (ou passe o SQL após o nome do banco).',
            "acervo listar banco",
        )
    resto = args[1:]
    if _tem_flag_com_valor(resto, "--sql"):
        return ["consultar", *args]
    sql_pos, outros = _extrair_posicional_sql(resto)
    if sql_pos is not None and sql_pos.strip():
        return ["consultar", banco, "--sql", sql_pos, *outros]
    if not stdin_tty and stdin_texto.strip():
        return ["consultar", banco, "--sql", stdin_texto, *outros]
    raise _recusar_forma(
        "consultar",
        " ".join(args),
        (
            f"Falta a consulta SQL em acervo consultar {banco}. "
            f'Passe a consulta após o nome do banco ou com --sql: acervo consultar {banco} --sql "SELECT ...". '
            f"Para inspecionar tabelas do banco, use acervo ler banco {banco}."
        ),
        f"acervo ler banco {banco}",
    )


def _traduzir_entregar(args: Sequence[str]) -> list[str]:
    if len(args) < _MIN_ARGS_ENTREGAR or args[0].startswith("-") or args[1].startswith("-"):
        raise _recusar_forma(
            "entregar",
            " ".join(args),
            "informe objeto e destino em acervo entregar <objeto_id> <sujeito|todos>",
            "acervo entregar <objeto_id> <sujeito>",
        )
    obj_id = _limpar_id_objeto(args[0])
    if not obj_id:
        raise _recusar_forma(
            "entregar",
            args[0],
            "identificador de objeto vazio em acervo entregar",
            "acervo listar analise bases",
        )
    return ["entregar", obj_id, *args[1:]]


_ROTEADORES = {
    "listar-banco": ("listar", _traduzir_listar_banco),
    "ler-banco": ("ler", _traduzir_ler_banco),
    "listar-analise": ("listar", _traduzir_listar_analise),
    "ler-analise": ("ler", _traduzir_ler_analise),
    "criar": ("criar", _traduzir_criar),
    "despachar": ("despachar", _traduzir_despachar),
    "verificar": ("verificar", _traduzir_verificar),
    "apagar": ("apagar", _traduzir_apagar),
    "entregar": ("entregar", _traduzir_entregar),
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
    """Valida a entrada de `acervo` e delega a `bin/analise` preservando saída e código."""
    amb = os.environ if env is None else env
    fluxo_erro = sys.stderr if erro is None else erro
    if not argv:
        rec = _recusar_forma("analise", "", "informe o ato analítico a despachar", "acervo --help")
        return escrever_lista([rec], fluxo=fluxo_erro, verbo="acervo")

    modo, resto = argv[0], list(argv[1:])
    ato_nome = modo
    try:
        if modo == "consultar":
            ato_nome = "consultar"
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
        elif modo in _ROTEADORES:
            ato_nome, tradutor = _ROTEADORES[modo]
            cmd_args = tradutor(resto)
        else:
            raise _recusar_forma(modo, " ".join(argv), f"subcomando analítico '{modo}' desconhecido", "acervo --help")
    except Recusa as rec:
        return escrever_lista([rec], fluxo=fluxo_erro, verbo="acervo", ato=ato_nome)

    exe = _caminho_bin_analise(bin_analise, amb)
    if not exe.is_file() or not os.access(exe, os.X_OK):
        rec = Recusa(
            saida=SAIDA_QUEBRA,
            codigo="dependencia-indisponivel",
            onde=f"acervo {ato_nome}",
            recebido=str(exe),
            regra=REGRA_ACERVO_ANALISE,
            cura=f"executor de analise ausente ou sem permissão de execução ({exe})",
            proximo="ops listar instancia",
        )
        return escrever_lista([rec], fluxo=fluxo_erro, verbo="acervo", ato=ato_nome)

    try:
        proc = subprocess.run([str(exe), *cmd_args], env=dict(amb), timeout=PRAZO_ANALISE_S, check=False)
    except subprocess.TimeoutExpired:
        rec = Recusa(
            saida=SAIDA_INDETERMINAVEL,
            codigo="tempo-esgotado",
            onde=f"acervo {ato_nome}",
            recebido=" ".join(cmd_args),
            regra=REGRA_ACERVO_ANALISE,
            cura="a execução analítica excedeu o prazo máximo da borda",
            proximo="acervo listar analise execucoes",
        )
        return escrever_lista([rec], fluxo=fluxo_erro, verbo="acervo", ato=ato_nome)
    return int(proc.returncode)


if __name__ == "__main__":
    sys.exit(executar(sys.argv[1:]))
