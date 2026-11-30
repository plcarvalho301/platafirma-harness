# componente: componente:verbo-seg
"""Leitura e listagem de fichas da classe `segredo` no fichário da casa (sem valor de segredo).

Serve `seg segredo fichas` e `seg segredo ficha <chave|stack:nome>` (DT 1576).
Lê exclusivamente a tabela `casa.ficha` via `Retrato` somente-leitura, nunca o cofre em disco,
e redige defensivamente qualquer campo de dado com nome sensível caso chegue a existir.
"""
from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, TextIO

_RAIZ = Path(__file__).resolve().parents[1]
_LIB = _RAIZ / "lib"
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

from cliente_io.recusa import Recusa
from cliente_io.retrato import Retrato

_REGRA_FICHA = "verbo:seg §segredo ficha"
_CHAVES_SENSIVEIS = frozenset({"valor", "secret", "senha", "token", "chave_privada", "password"})
_RE_ALVO_VALIDO = re.compile(r"^[a-z0-9][a-z0-9._:/-]*$")

_SQL_LISTAR_FICHAS_SEGREDO = """
SELECT f.chave_humana AS chave,
       coalesce(
           (SELECT d.valor #>> '{}'
              FROM casa.dado d
              JOIN casa.restricao r ON r.id = d.restricao
              JOIN casa.propriedade p ON p.id = r.propriedade AND p.slug = 'rotulo'
             WHERE d.ficha = f.uuid AND d.terminou IS NULL
             LIMIT 1),
           ''
       ) AS rotulo,
       coalesce(c.fornada::text, '0') AS versao
  FROM casa.ficha f
  JOIN casa.shape c ON c.uuid = f.classe
 WHERE c.slug = 'segredo'
 ORDER BY f.chave_humana ASC
"""

_SQL_LER_FICHA_SEGREDO = """
SELECT coalesce(
           (SELECT fe.uuid::text
              FROM (
                  SELECT d.iniciou AS ev FROM casa.dado d WHERE d.ficha = f.uuid AND d.terminou IS NULL
                  UNION ALL
                  SELECT l.iniciou AS ev FROM casa.ligacao l WHERE l."de" = f.uuid AND l.terminou IS NULL
                  UNION ALL
                  SELECT c.fornada AS ev
              ) cand
              JOIN casa.ficha_evento fe ON fe.uuid = cand.ev
             ORDER BY fe.ocorrido_em DESC, fe.uuid DESC
             LIMIT 1),
           c.fornada::text,
           '0'
       ) AS versao,
       jsonb_build_object(
           'chave', f.chave_humana,
           'classe', c.slug,
           'criada_em', f.criada_em,
           'dados', coalesce((
               SELECT jsonb_object_agg(x.slug, x.valores)
                 FROM (SELECT p.slug,
                              jsonb_agg(coalesce(d.valor, to_jsonb(d.valor_de_dicionario)) ORDER BY d.id) AS valores
                         FROM casa.dado d
                         JOIN casa.restricao r ON r.id = d.restricao
                         JOIN casa.propriedade p ON p.id = r.propriedade
                        WHERE d.ficha = f.uuid AND d.terminou IS NULL
                        GROUP BY p.slug) x), '{}'::jsonb),
           'ligacoes', jsonb_build_object(
               'saida', coalesce((
                   SELECT jsonb_object_agg(y.slug, y.para)
                     FROM (SELECT p.slug,
                                  jsonb_agg(t.chave_humana ORDER BY l.posicao NULLS LAST, t.chave_humana) AS para
                             FROM casa.ligacao l
                             JOIN casa.propriedade p ON p.id = l.propriedade
                             JOIN casa.ficha t ON t.uuid = l.para
                            WHERE l."de" = f.uuid AND l.terminou IS NULL
                            GROUP BY p.slug) y), '{}'::jsonb),
               'chegada', coalesce((
                   SELECT jsonb_object_agg(z.slug, z.origens)
                     FROM (SELECT p.slug,
                                  jsonb_agg(o.chave_humana ORDER BY l.posicao NULLS LAST, o.chave_humana) AS origens
                             FROM casa.ligacao l
                             JOIN casa.propriedade p ON p.id = l.propriedade
                             JOIN casa.ficha o ON o.uuid = l."de"
                            WHERE l.para = f.uuid AND l.terminou IS NULL
                            GROUP BY p.slug) z), '{}'::jsonb)
           ),
           'referencia', (SELECT jsonb_strip_nulls(jsonb_build_object(
                              'endereco', r.endereco,
                              'resumo', r.resumo
                          ))
                            FROM casa.referencia r
                           WHERE r.ficha = f.uuid
                           LIMIT 1),
           'golden', (SELECT jsonb_build_object('tipo', g.tipo, 'endereco', g.endereco)
                        FROM casa.golden g
                       WHERE g.ficha = f.uuid
                       LIMIT 1)
       ) AS corpo
  FROM casa.ficha f
  JOIN casa.shape c ON c.uuid = f.classe
 WHERE c.slug = 'segredo'
   AND f.chave_humana = $1
"""


def _escrever_recusa(rec: Recusa, erro: TextIO) -> int:
    payload = {
        "codigo": rec.codigo,
        "onde": rec.onde,
        "recebido": rec.recebido,
        "regra": rec.regra,
        "cura": rec.cura,
        "proximo": rec.proximo,
    }
    erro.write(json.dumps(payload, ensure_ascii=False) + "\n")
    erro.flush()
    return rec.saida


def normalizar_chave_segredo(alvo: str) -> str:
    """Normaliza `<stack>:<nome>`, `<stack>/<nome>` ou `segredo:<stack>:<nome>` para a chave canônica."""
    limpo = alvo.strip()
    if not limpo or ".." in limpo or limpo.startswith("/") or not _RE_ALVO_VALIDO.match(limpo):
        raise Recusa(
            2,
            "chave-invalida",
            onde="alvo",
            recebido=alvo,
            regra=_REGRA_FICHA,
            cura="informe a chave da ficha de segredo (<stack>:<nome> ou segredo:<stack>:<nome>)",
            proximo="seg segredo fichas",
        )
    if limpo.startswith("segredo:"):
        corpo = limpo[len("segredo:") :]
    else:
        corpo = limpo
    corpo = corpo.replace("/", ":")
    if not corpo or corpo.startswith(":") or corpo.endswith(":"):
        raise Recusa(
            2,
            "chave-invalida",
            onde="alvo",
            recebido=alvo,
            regra=_REGRA_FICHA,
            cura="informe a chave no formato <stack>:<nome> ou segredo:<stack>:<nome>",
            proximo="seg segredo fichas",
        )
    return f"segredo:{corpo}"


def _sanitizar_corpo_ficha(corpo: dict[str, Any]) -> dict[str, Any]:
    """Garante por defesa em profundidade que nenhum valor de segredo apareça no corpo da ficha."""
    limpo = dict(corpo)
    dados = limpo.get("dados")
    if isinstance(dados, dict):
        limpo["dados"] = {
            k: v for k, v in dados.items() if str(k).lower() not in _CHAVES_SENSIVEIS
        }
    return limpo


def listar_fichas_segredo(
    *,
    como_json: bool = False,
    saida: TextIO = sys.stdout,
    erro: TextIO = sys.stderr,
    abrir_retrato: Callable[[], Any] = Retrato,
) -> int:
    """Lista todas as fichas da classe `segredo` no fichário da casa (sem valores)."""
    try:
        with abrir_retrato() as r:
            linhas = r.consultar(_SQL_LISTAR_FICHAS_SEGREDO)
    except Recusa as exc:
        return _escrever_recusa(exc, erro)

    versao = str(linhas[0].get("versao") or "0") if linhas else "0"
    itens = [
        {"chave": str(ln.get("chave") or ""), "rotulo": str(ln.get("rotulo") or "")}
        for ln in linhas
    ]
    total = len(itens)
    if como_json:
        saida.write(
            json.dumps(
                {"classe": "segredo", "versao": versao, "total": total, "itens": itens},
                ensure_ascii=False,
            )
            + "\n"
        )
        saida.flush()
        return 0

    faixa = f"1-{total} de {total}" if total > 0 else "0 itens"
    saida.write(f"segredo · versão {versao} · {faixa}\n")
    for it in itens:
        rot = f" · {it['rotulo']}" if it["rotulo"] and it["rotulo"] != it["chave"] else ""
        saida.write(f"{it['chave']}{rot}\n")
    saida.flush()
    return 0


def ler_ficha_segredo(
    alvo: str,
    *,
    como_json: bool = False,
    saida: TextIO = sys.stdout,
    erro: TextIO = sys.stderr,
    abrir_retrato: Callable[[], Any] = Retrato,
) -> int:
    """Lê uma ficha da classe `segredo` no fichário da casa, sem expor valor do cofre."""
    try:
        chave = normalizar_chave_segredo(alvo)
        with abrir_retrato() as r:
            linhas = r.consultar(_SQL_LER_FICHA_SEGREDO, chave)
    except Recusa as exc:
        return _escrever_recusa(exc, erro)

    if not linhas:
        return _escrever_recusa(
            Recusa(
                1,
                "chave-inexistente",
                onde="morada:banco",
                recebido=chave,
                regra=_REGRA_FICHA,
                cura=f"ficha {chave!r} não encontrada na classe 'segredo' do fichário",
                proximo="seg segredo fichas",
            ),
            erro,
        )

    linha = linhas[0]
    versao = str(linha.get("versao") or "0")
    corpo_bruto = linha.get("corpo")
    corpo = _sanitizar_corpo_ficha(corpo_bruto if isinstance(corpo_bruto, dict) else {})
    if como_json:
        saida.write(
            json.dumps({"chave": chave, "versao": versao, "ficha": corpo}, ensure_ascii=False)
            + "\n"
        )
        saida.flush()
        return 0

    saida.write(f"{chave} · versão {versao}\n")
    saida.write(json.dumps(corpo, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
    saida.flush()
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    saida: TextIO = sys.stdout,
    erro: TextIO = sys.stderr,
    abrir_retrato: Callable[[], Any] = Retrato,
) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        return _escrever_recusa(
            Recusa(
                2,
                "forma-invalida",
                onde="seg segredo",
                recebido="",
                regra=_REGRA_FICHA,
                cura="use `seg segredo fichas [--json]` ou `seg segredo ficha <chave|stack:nome> [--json]`",
                proximo="seg segredo fichas",
            ),
            erro,
        )

    ato = args[0]
    resto = args[1:]
    como_json = False
    pos: list[str] = []
    for tok in resto:
        if tok == "--json":
            como_json = True
        elif tok.startswith("-"):
            return _escrever_recusa(
                Recusa(
                    2,
                    "flag-desconhecida",
                    onde=tok,
                    recebido=tok,
                    regra=_REGRA_FICHA,
                    cura=f"flag desconhecida {tok!r}; aceita apenas --json",
                    proximo=f"seg segredo {ato}",
                ),
                erro,
            )
        else:
            pos.append(tok)

    if ato == "fichas":
        if pos:
            return _escrever_recusa(
                Recusa(
                    2,
                    "argumento-inesperado",
                    onde="args",
                    recebido=" ".join(pos),
                    regra=_REGRA_FICHA,
                    cura="seg segredo fichas não aceita argumento posicional; para ler uma ficha use seg segredo ficha <chave>",
                    proximo=f"seg segredo ficha {pos[0]}",
                ),
                erro,
            )
        return listar_fichas_segredo(como_json=como_json, saida=saida, erro=erro, abrir_retrato=abrir_retrato)

    if ato == "ficha":
        if len(pos) != 1:
            return _escrever_recusa(
                Recusa(
                    2,
                    "forma-invalida",
                    onde="seg segredo ficha",
                    recebido=" ".join(pos),
                    regra=_REGRA_FICHA,
                    cura="informe exatamente a chave da ficha: seg segredo ficha <chave|stack:nome>",
                    proximo="seg segredo fichas",
                ),
                erro,
            )
        return ler_ficha_segredo(pos[0], como_json=como_json, saida=saida, erro=erro, abrir_retrato=abrir_retrato)

    return _escrever_recusa(
        Recusa(
            2,
            "ato-desconhecido",
            onde="seg segredo",
            recebido=ato,
            regra=_REGRA_FICHA,
            cura="use `seg segredo fichas` ou `seg segredo ficha <chave>`",
            proximo="seg segredo fichas",
        ),
        erro,
    )


if __name__ == "__main__":
    raise SystemExit(main())
