# componente: componente:verbo-acervo
"""Ponto de entrada CLI das palavras `ler`, `listar` e `verificar` contra `api:acervo`."""
from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TextIO

_AQUI = Path(__file__).resolve().parent
_RAIZ = _AQUI.parents[1]
_LIB = _RAIZ / "lib"
for _p in (str(_LIB), str(_AQUI)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from acervo import ClienteAcervo, ErroAPI, achatar_fatos
from cliente_io.recusa import Recusa, escrever_lista
from leitura_atos import (
    ResultadoLeitura,
    executar_ler,
    executar_listar,
    executar_verificar,
    recusa_forma,
)

_SAIDA_INDETERMINAVEL = 5


def _eh_face(env: Mapping[str, str] | None = None) -> bool:
    amb = os.environ if env is None else env
    return (amb.get("PF_TURNO_FONTE") or "").strip().lower() == "face"


def _erro_api_para_recusas(erro: ErroAPI, *, ato: str, args: Sequence[str]) -> list[Recusa]:
    fatos = dict(erro.fatos)
    if erro.passo:
        fatos.setdefault("passo", erro.passo)
    if erro.retry_after:
        fatos.setdefault("retry_after", erro.retry_after)
    if erro.saida == _SAIDA_INDETERMINAVEL:
        fatos["somente_leitura"] = True
    fatos = achatar_fatos(fatos)

    proximo = ""
    if erro.codigo in ("obra-sem-texto", "obra-em-reparo") and fatos.get("arquivo"):
        proximo = f"acervo ler arquivo:{fatos['arquivo']}"
    elif erro.codigo == "obra-inexistente":
        proximo = 'busca buscar biblioteca --necessidade "<assunto>"'
    elif erro.codigo == "conceito-inexistente":
        proximo = "busca listar conceito"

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
            efeito="nenhum",
            args=tuple(args),
        )
    ]


def _despachar(
    cli: ClienteAcervo,
    ato: str,
    resto: Sequence[str],
    *,
    permitir_consumo: bool,
) -> ResultadoLeitura:
    if ato == "ler":
        return executar_ler(cli, resto, permitir_consumo=permitir_consumo)
    if ato == "listar":
        return executar_listar(cli, resto, permitir_consumo=permitir_consumo)
    if ato == "verificar":
        return executar_verificar(cli, resto)
    raise recusa_forma(ato, "valor-fora-da-lista", ato, "Ato não atendido por leitura_api.")


def _emitir_resultado(res: ResultadoLeitura, out: TextIO, err: TextIO) -> int:
    for aviso in res.avisos:
        if aviso.strip():
            err.write(aviso.rstrip() + "\n")
    if res.avisos:
        err.flush()
    out.write((json.dumps(res.json_payload, ensure_ascii=False) + "\n") if res.json_payload is not None else res.texto)
    out.flush()
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    cliente: ClienteAcervo | None = None,
    env: Mapping[str, str] | None = None,
) -> int:
    """Despacha `ler`, `listar` ou `verificar` da biblioteca e do tesauro via `api:acervo`.

    Libera leitura e listagem de consumo (obra, seção, conceito, verbete e impressão)
    apenas quando `PF_TURNO_FONTE=face`; fora da face recusa direcionando ao verbo `busca`.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    if not args:
        return escrever_lista([recusa_forma("ler", "argumento-ausente", "(ausente)", "Informe ler, listar ou verificar.")], fluxo=err, verbo="acervo")

    ato, resto = args[0].strip().lower(), args[1:]
    try:
        res = _despachar(cliente or ClienteAcervo(), ato, resto, permitir_consumo=_eh_face(env))
    except Recusa as rec:
        return escrever_lista([rec], fluxo=err, verbo="acervo", ato=ato)
    except ErroAPI as exc:
        return escrever_lista(_erro_api_para_recusas(exc, ato=ato, args=resto), fluxo=err, verbo="acervo", ato=ato)
    return _emitir_resultado(res, out, err)


if __name__ == "__main__":
    sys.exit(main())
