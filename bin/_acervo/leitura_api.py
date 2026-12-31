# componente: componente:verbo-acervo
"""Ponto de entrada CLI das palavras `ler`, `listar` e `verificar` contra `api:acervo`."""
from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

_AQUI = Path(__file__).resolve().parent
_RAIZ = _AQUI.parents[1]
_LIB = _RAIZ / "lib"
for _p in (str(_LIB), str(_AQUI)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from acervo import ClienteAcervo, ErroAPI
from cliente_io.recusa import Recusa, escrever_lista
from leitura_atos import executar_ler, executar_listar, executar_verificar, recusa_forma


def _erro_api_para_recusas(erro: ErroAPI, *, ato: str, args: Sequence[str]) -> list[Recusa]:
    fatos = dict(erro.fatos)
    if erro.passo:
        fatos.setdefault("passo", erro.passo)
    if erro.retry_after:
        fatos.setdefault("retry_after", erro.retry_after)
    if erro.saida == 5:
        fatos["somente_leitura"] = True

    proximo = ""
    if erro.codigo in ("obra-sem-texto", "obra-em-reparo") and fatos.get("arquivo"):
        proximo = f"acervo ler arquivo:{fatos['arquivo']}"
    elif erro.codigo == "obra-inexistente":
        proximo = "acervo listar obra"
    elif erro.codigo == "conceito-inexistente":
        proximo = "acervo listar conceito"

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


def main(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    cliente: ClienteAcervo | None = None,
) -> int:
    """Despacha `ler`, `listar` ou `verificar` da biblioteca e do tesauro via `api:acervo`."""
    args = list(sys.argv[1:] if argv is None else argv)
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    if not args:
        rec = recusa_forma("ler", "argumento-ausente", "(ausente)", "Informe o ato: ler, listar ou verificar.")
        return escrever_lista([rec], fluxo=err, verbo="acervo")

    ato = args[0].strip().lower()
    resto = args[1:]
    try:
        cli = cliente or ClienteAcervo()
        if ato == "ler":
            res = executar_ler(cli, resto)
        elif ato == "listar":
            res = executar_listar(cli, resto)
        elif ato == "verificar":
            res = executar_verificar(cli, resto)
        else:
            raise recusa_forma(ato, "valor-fora-da-lista", ato, "Ato não atendido por leitura_api.")
    except Recusa as rec:
        return escrever_lista([rec], fluxo=err, verbo="acervo", ato=ato)
    except ErroAPI as exc:
        return escrever_lista(_erro_api_para_recusas(exc, ato=ato, args=resto), fluxo=err, verbo="acervo", ato=ato)

    for aviso in res.avisos:
        if aviso.strip():
            err.write(aviso.rstrip() + "\n")
    if res.avisos:
        err.flush()

    if res.json_payload is not None:
        out.write(json.dumps(res.json_payload, ensure_ascii=False) + "\n")
    else:
        out.write(res.texto)
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
