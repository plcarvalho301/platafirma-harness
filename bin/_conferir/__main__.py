#!/usr/bin/env python3
"""Despacho interno do verbo `conferir` para os subatos da casa nova (`ontologia` e `conduta`).

- `ontologia`: confere catálogo e fichário gravados via `Cliente.raciocinar` por HTTP;
- `conduta`: confere chaves de gancho em `cultura:da-casa` e completude das fichas de `parada`
  em modo acusatório (sem barrar promoção).
"""
from __future__ import annotations

import os
import sys
from collections.abc import Callable

from _olaria import saida as sd
from _olaria.cliente import (
    AmbienteIncompleto,
    Cliente,
    PrazoAcabou,
    SemConexao,
    SemResposta,
    preencher_do_cofre,
)
from _olaria.saida import Saida

from . import conduta

PEDIDOS_DE_AJUDA = ("--help", "-h", "--ajuda")
PROXIMO_PADRAO = "conferir ontologia capacidade:<slug>"
MARGEM_PRAZO_S = 0.1

USAGE = """\
uso:
  conferir ontologia <estrato:slug|capacidade:slug|classe> [--json]
  conferir conduta [--json]
  conferir --help

saídas:
  0  conforme: o escopo pedido zera na régua e no raciocinador (ou conduta sem divergências)
  1  divergente: a régua, o raciocinador ou a conferência de conduta acusou divergência
  2  uso: ato desconhecido (aceitos: `ontologia`, `conduta`), argumento ausente ou flag desconhecida
  3  dependência: a Olaria, o banco, o raciocinador ou cultura:da-casa não responderam, ou falta OLARIA_URL / OLARIA_CHAVE
  5  indeterminável: o prazo acabou no meio da conferência
"""


def _separar_json(args: list[str]) -> tuple[list[str], bool]:
    return [a for a in args if a != "--json"], "--json" in args


def _erro_uso(
    onde: str,
    recebido: object,
    cura: str,
    *,
    como_json: bool = False,
    proximo: str = PROXIMO_PADRAO,
) -> Saida:
    return sd.erro_de_uso(
        "uso-invalido",
        onde,
        recebido,
        "A conferência da ontologia exige o escopo: `conferir ontologia <estrato:slug|capacidade:slug|classe>`.",
        cura,
        proximo,
        como_json=como_json,
    )


def _erro_prazo(alvo: str, motivo: str, *, como_json: bool = False) -> Saida:
    d = sd.erro_6(
        "prazo-estourado",
        alvo,
        motivo,
        "A conferência da ontologia tem de terminar dentro do prazo do verbo e do serviço.",
        "Divida o escopo conferindo uma classe por vez ou confira a saúde da Olaria.",
        f"conferir ontologia {alvo}",
    )
    if como_json:
        return Saida(
            sd.INDETERMINAVEL,
            sd._json({"estado": "indeterminavel", "alvo": alvo, "erros": [d], "total": 1}),
        )
    return Saida(
        sd.INDETERMINAVEL,
        sd._linhas(sd.linha_de_erro(d)),
        stderr=f"conferir ontologia: prazo estourado em {alvo}\n",
    )


def _validar_ontologia(resto: list[str], *, como_json: bool) -> tuple[str | None, Saida | None]:
    if not resto:
        return None, _erro_uso(
            "alvo",
            "(ausente)",
            "Informe o estrato (`estrato:<slug>`), a capacidade (`capacidade:<slug>`) ou a classe (`<slug>`).",
            como_json=como_json,
        )
    flags = [a for a in resto if a.startswith("--")]
    if flags:
        return None, _erro_uso(
            "flag",
            flags[0],
            f"Opção desconhecida `{flags[0]}`; use apenas `--json`.",
            como_json=como_json,
        )
    if len(resto) != 1 or not resto[0].strip():
        return None, _erro_uso(
            "alvo",
            " ".join(resto),
            "Passe exatamente um escopo: `estrato:<slug>`, `capacidade:<slug>` ou `<classe>`.",
            como_json=como_json,
        )
    return resto[0].strip(), None


def _executar_ontologia(
    resto: list[str],
    env: dict[str, str],
    *,
    prog: str | None = None,
) -> Saida:
    del prog
    if any(a in PEDIDOS_DE_AJUDA for a in resto):
        return Saida(0, USAGE)
    args, como_json = _separar_json(list(resto))
    alvo, erro = _validar_ontologia(args, como_json=como_json)
    if erro is not None or alvo is None:
        return erro if erro is not None else _erro_uso("alvo", "(ausente)", "Informe o escopo.", como_json=como_json)
    try:
        cliente = Cliente.do_ambiente(env)
    except AmbienteIncompleto as exc:
        return Saida(
            sd.FORA,
            stderr=f"conferir: {exc} não está no ambiente: o verbo não chama o serviço sem ela\n",
        )
    try:
        r = cliente.raciocinar(alvo)
    except SemConexao as exc:
        return Saida(
            sd.FORA,
            stderr=f"conferir: o serviço não responde em {env.get('OLARIA_URL', '')}: {exc}\n",
        )
    except PrazoAcabou:
        return _erro_prazo(alvo, f"após {cliente.prazo_s:g} s", como_json=como_json)
    except SemResposta as exc:
        texto_erro = str(exc)
        if "Timeout" in texto_erro or "timed out" in texto_erro.lower() or cliente.restante() <= MARGEM_PRAZO_S:
            return _erro_prazo(alvo, texto_erro or f"após {cliente.prazo_s:g} s", como_json=como_json)
        return Saida(sd.FORA, stderr=f"conferir: a resposta do serviço não chegou: {texto_erro}\n")
    return sd.traduzir("raciocinar", r.status, r.corpo, como_json=como_json)


_ATOS: dict[str, Callable[..., Saida]] = {
    "ontologia": _executar_ontologia,
    "conduta": conduta.executar,
}


def executar(argv: list[str], env: dict[str, str] | None = None, *, prog: str | None = None) -> Saida:
    do_processo = env is None
    amb = dict(os.environ if env is None else env)
    if do_processo:
        preencher_do_cofre(amb)

    if not argv:
        return _erro_uso("chamada", "(vazio)", "Informe `ontologia` ou `conduta`.", como_json=False)
    if argv[0] in PEDIDOS_DE_AJUDA:
        return Saida(0, USAGE)

    ato, resto = argv[0], list(argv[1:])
    if ato == "--json":
        _, como_json = _separar_json(list(argv))
        return _erro_uso("chamada", "(vazio)", "Informe `ontologia` ou `conduta`.", como_json=como_json)

    handler = _ATOS.get(ato)
    if handler is None:
        _, como_json = _separar_json(list(argv))
        return sd.erro_de_uso(
            "uso-invalido",
            "ato",
            ato,
            "Os atos aceitos neste despachante são `ontologia` e `conduta`.",
            "Use `conferir ontologia <estrato:slug|capacidade:slug|classe>` ou `conferir conduta [--json]`.",
            "conferir conduta",
            como_json=como_json,
        )
    return handler(resto, amb, prog=prog)


def main(argv: list[str] | None = None, *, prog: str | None = None) -> int:
    resultado = executar(list(sys.argv[1:] if argv is None else argv), prog=prog)
    for destino, texto in ((sys.stdout, resultado.stdout), (sys.stderr, resultado.stderr)):
        if hasattr(destino, "reconfigure"):
            destino.reconfigure(encoding="utf-8")
        if texto:
            destino.write(texto)
            destino.flush()
    return resultado.codigo


if __name__ == "__main__":
    raise SystemExit(main())
