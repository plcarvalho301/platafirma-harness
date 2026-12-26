# componente: componente:verbo-seg
"""Leitura, listagem e fichamento de fichas da classe `segredo` na Olaria (sem valor de segredo).

Serve `seg segredo fichas`, `seg segredo ficha <chave|stack:nome>` (DT 1576) e
`seg segredo fichar <criar|trocar|ensaiar|transitar|apagar>` (DT 1577).
Leitura consulta exclusivamente `casa.ficha` via `Retrato` somente-leitura, nunca o cofre em disco,
e redige defensivamente qualquer campo sensível. Escrita valida que todas as fichas pertencem à
classe `segredo`, recusa qualquer campo de valor/credencial na borda (saída 4) e grava apenas
metadados na Olaria pelo escritor único (verbo `seg`); o valor do segredo nunca sai do cofre.
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

import yaml

_RAIZ = Path(__file__).resolve().parents[1]
_LIB = _RAIZ / "lib"
_BIN = _RAIZ / "bin"
for _p in (_LIB, _BIN):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from cliente_io.recusa import Recusa, escrever, escrever_lista
from cliente_io.retrato import Retrato

_REGRA_FICHA = "verbo:seg §segredo ficha"
_REGRA_FICHAR = "verbo:seg §segredo fichar"
_CHAVES_SENSIVEIS = frozenset(
    {
        "valor",
        "secret",
        "senha",
        "token",
        "chave_privada",
        "password",
        "client_secret",
        "private_key",
        "passphrase",
    }
)
_RE_ALVO_VALIDO = re.compile(r"^[a-z0-9][a-z0-9._:/-]*$")
_RE_PARTE_YAML = re.compile(r"(?m)^\s*(?:#\s*parte\b|parte\s*:\s*true\b)")
_RE_UUID7 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
_SECOES_CATALOGO = frozenset(
    {"classes", "shapes", "dicionarios", "tipos_de_ligacao", "axiomas", "tipos_de_evento"}
)
_FORMAS_FICHAR = frozenset({"criar", "trocar", "ensaiar", "transitar", "apagar"})
_FORMAS_ENSAIO = frozenset({"criar", "trocar"})
_FORMAS_SEM_ENTRADA = frozenset({"transitar", "apagar"})
_POS_TRANSITAR = 2
_SAIDA_QUEBRA = 3
_SAIDA_BLOQUEIO = 4
_SAIDA_INCERTA = 5
_RE_PASSAGEM = re.compile(
    r"(?:falta (?P<falta>\S+) para )?(?P<atual>\(inicial\)|\S+) -> (?P<destino>\S+)"
)

_SQL_LISTAR_FICHAS_SEGREDO = """
SELECT f.chave_humana AS chave,
       coalesce(
           (SELECT d.valor #>> '{}'
              FROM casa.dado d
              JOIN casa.restricao r ON r.id = d.restricao AND r.shape = f.classe
              JOIN casa.propriedade p ON p.id = r.propriedade AND p.slug = 'rotulo'
             WHERE d.ficha = f.uuid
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
                  SELECT d.iniciou AS ev FROM casa.dado d WHERE d.ficha = f.uuid
                  UNION ALL
                  SELECT l.iniciou AS ev FROM casa.ligacao l WHERE l."de" = f.uuid
                  UNION ALL
                  SELECT e.uuid AS ev FROM casa.ficha_evento e
                   WHERE jsonb_typeof(e.payload->'relatorio'->'gravadas') = 'array'
                     AND (e.payload->'relatorio'->'gravadas') ? f.chave_humana
                  UNION ALL
                  SELECT e.uuid AS ev FROM casa.ficha_evento e
                   WHERE e.payload ? 'uuid'
                     AND e.payload->>'uuid' = f.uuid::text
                  UNION ALL
                  SELECT e.uuid AS ev FROM casa.ficha_evento e
                   WHERE e.payload->>'uso' = 'transitar'
                     AND e.payload->>'ficha' = f.uuid::text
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
                        WHERE d.ficha = f.uuid
                        GROUP BY p.slug) x), '{}'::jsonb),
           'ligacoes', jsonb_build_object(
               'saida', coalesce((
                   SELECT jsonb_object_agg(y.slug, y.para)
                     FROM (SELECT p.slug,
                                  jsonb_agg(t.chave_humana ORDER BY l.posicao NULLS LAST, t.chave_humana) AS para
                             FROM casa.ligacao l
                             JOIN casa.propriedade p ON p.id = l.propriedade
                             JOIN casa.ficha t ON t.uuid = l.para
                            WHERE l."de" = f.uuid
                            GROUP BY p.slug) y), '{}'::jsonb),
               'chegada', coalesce((
                   SELECT jsonb_object_agg(z.slug, z.origens)
                     FROM (SELECT p.slug,
                                  jsonb_agg(o.chave_humana ORDER BY l.posicao NULLS LAST, o.chave_humana) AS origens
                             FROM casa.ligacao l
                             JOIN casa.propriedade p ON p.id = l.propriedade
                             JOIN casa.ficha o ON o.uuid = l."de"
                            WHERE l.para = f.uuid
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


@dataclass(frozen=True, slots=True)
class PedidoFicharSegredo:
    """Pedido validado de `seg segredo fichar <criar|trocar|ensaiar|transitar|apagar>`."""

    forma: str
    forma_ensaiada: str | None
    chave: str | None
    versao: str | None
    entrada: str | None
    pedido: str | None
    como_json: bool
    para: str | None = None
    motivo: str | None = None


def _declarado(codigo: str) -> bool:
    """Diz se a tabela de desfechos de `seg segredo` traz o código."""
    from desfechante import Fatos, resolver

    try:
        return resolver(Fatos("seg", "segredo", "nenhum", codigo=codigo)).codigo == codigo
    except (OSError, TypeError, ValueError):
        return False


def _escrever_recusa(rec: Recusa, erro: TextIO) -> int:
    """Entrega à porta a recusa que saiu antes de qualquer escrita na Olaria."""
    if rec.saida == _SAIDA_INCERTA or (
        rec.saida == _SAIDA_QUEBRA and not _declarado(rec.codigo)
    ):
        rec = Recusa(
            _SAIDA_QUEBRA,
            "dependencia-indisponivel",
            onde=rec.onde,
            recebido=rec.codigo,
            fatos={"dependencia": "leitura do fichário", "ato": "segredo"},
        )
    return escrever(rec, fluxo=erro, verbo="seg", ato="segredo")


def _fatos_da_transicao(recebido: str, chave: str) -> dict[str, str]:
    """Lê `<atual> -> <destino>` ou `falta <dado> para <atual> -> <destino>`, como a Olaria devolve."""
    achado = _RE_PASSAGEM.fullmatch(recebido.strip())
    if achado is None:
        return {"chave": chave}
    fatos = {"chave": chave, "destino": achado["destino"]}
    if achado["falta"]:
        fatos["falta"] = achado["falta"]
    else:
        fatos["atual"] = "nenhum" if achado["atual"] == "(inicial)" else achado["atual"]
    return fatos


def _recusa_do_escritor(err: Any, ped: PedidoFicharSegredo, chave: str) -> Recusa:
    """Traduz a recusa do escritor para um código que `seg` declara.

    O escritor devolve `conteudo-recusado` e guarda o código da Olaria no começo da regra.
    Só a saída 5 de uma escrita deixa dúvida sobre a ficha; toda outra recusa vem antes de gravar.
    """
    codigo, saida = str(err.codigo), int(err.saida)
    regra, recebido = str(err.regra or ""), str(err.recebido or "")
    fatos: dict[str, str] = {}
    original, separador, _ = regra.partition(": ")
    if codigo == "conteudo-recusado" and separador and _declarado(original):
        codigo = original
    if codigo == "ficha-estado-fora-da-transicao":
        fatos = _fatos_da_transicao(recebido, chave)
    incerta = saida == _SAIDA_INCERTA and ped.forma != "ensaiar"
    ensaio_sem_resposta = saida == _SAIDA_INCERTA and not incerta
    if ensaio_sem_resposta or (saida == _SAIDA_QUEBRA and not _declarado(codigo)):
        codigo, saida = "dependencia-indisponivel", _SAIDA_QUEBRA
        fatos = {"dependencia": "escrita no fichário", "ato": "segredo"}
    elif not _declarado(codigo):
        regra = regra or codigo
        codigo = {_SAIDA_BLOQUEIO: "acesso-negado", _SAIDA_INCERTA: "indeterminavel"}.get(
            saida, "conteudo-recusado"
        )
    if codigo == "conteudo-recusado" and regra:
        fatos = {"detalhe": regra.rstrip(".")}
    return Recusa(
        saida,
        codigo,
        onde=f"seg segredo fichar {ped.forma}",
        recebido=recebido,
        fatos=fatos,
        efeito="desconhecido" if incerta else "nenhum",
        pedido=ped.pedido,
    )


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


def _buscar_campo_sensivel(obj: Any) -> str | None:
    if isinstance(obj, Mapping):
        for chave, valor in obj.items():
            nome = str(chave).strip().lower()
            if nome in _CHAVES_SENSIVEIS:
                return nome
            achado = _buscar_campo_sensivel(valor)
            if achado is not None:
                return achado
    elif isinstance(obj, list):
        for item in obj:
            achado = _buscar_campo_sensivel(item)
            if achado is not None:
                return achado
    return None


def _validar_ficha_segredo(
    item: Mapping[str, Any],
    classe_envelope: str | None,
    forma: str,
) -> str:
    sensivel = _buscar_campo_sensivel(item)
    if sensivel is not None:
        raise Recusa(
            4,
            "segredo-recusado",
            onde="dados",
            recebido=sensivel,
            regra="a ficha de segredo na Olaria guarda apenas metadados, nunca o valor do segredo",
            cura=(
                f"remova o campo sensível {sensivel!r} do YAML da ficha; "
                "grave o valor no cofre com 'seg segredo gravar <stack>/<nome>'"
            ),
            proximo="",
            fatos={"campo": sensivel},
        )
    chave = str(item.get("chave") or "").strip()
    classe_raw = str(item.get("classe") or classe_envelope or "").strip()
    if not classe_raw and ":" in chave:
        classe_raw = chave.split(":", 1)[0]
    if classe_raw != "segredo" or (chave and not chave.startswith("segredo:")):
        raise Recusa(
            2,
            "classe-fora-do-verbo",
            onde="classe",
            recebido=chave or classe_raw or "(sem classe)",
            regra="seg segredo fichar grava exclusivamente fichas da classe segredo",
            cura="use 'casa' para gravar fichas de outras classes",
            proximo=f"casa {forma} -",
        )
    return chave or "segredo:lote"


def _validar_doc_segredo(doc: Any, *, forma: str) -> list[str]:
    if not isinstance(doc, Mapping):
        raise Recusa(
            2,
            "yaml-invalido",
            onde="yaml",
            recebido=type(doc).__name__,
            regra=_REGRA_FICHAR,
            cura="cada documento YAML deve ser um mapeamento de ficha segredo",
            proximo=f"seg segredo fichar {forma} -",
        )
    if any(k in doc for k in _SECOES_CATALOGO):
        raise Recusa(
            2,
            "classe-fora-do-verbo",
            onde="yaml",
            recebido="catalogo",
            regra="seg segredo fichar grava exclusivamente fichas da classe segredo",
            cura="use 'casa' para alterar o catálogo",
            proximo=f"casa {forma} -",
        )
    classe_env = str(doc.get("classe") or "").strip() or None
    if classe_env is not None and classe_env != "segredo":
        raise Recusa(
            2,
            "classe-fora-do-verbo",
            onde="classe",
            recebido=classe_env,
            regra="seg segredo fichar grava exclusivamente fichas da classe segredo",
            cura="use 'casa' para gravar fichas de outras classes",
            proximo=f"casa {forma} -",
        )
    fichas = doc.get("fichas")
    if isinstance(fichas, list):
        chaves: list[str] = []
        for item in fichas:
            if not isinstance(item, Mapping):
                raise Recusa(
                    2,
                    "yaml-invalido",
                    onde="fichas",
                    recebido=type(item).__name__,
                    regra=_REGRA_FICHAR,
                    cura="cada item em fichas deve ser um objeto YAML",
                    proximo=f"seg segredo fichar {forma} -",
                )
            chaves.append(_validar_ficha_segredo(item, classe_env, forma))
        return chaves
    if "chave" in doc or "classe" in doc:
        return [_validar_ficha_segredo(doc, classe_env, forma)]
    return []


def validar_yaml_segredo(texto: str, *, forma: str) -> list[str]:
    """Valida o YAML de metadados de `segredo` antes do envio à Olaria."""
    if not texto or not texto.strip():
        raise Recusa(
            2,
            "conteudo-vazio",
            onde="stdin",
            recebido="(vazio)",
            regra=_REGRA_FICHAR,
            cura="envie o YAML da ficha de segredo pela entrada padrão ou por arquivo",
            proximo=f"seg segredo fichar {forma} -",
        )
    if _RE_PARTE_YAML.search(texto):
        raise Recusa(
            2,
            "conteudo-parcial",
            onde="yaml",
            recebido="parte",
            regra="recorte parcial de leitura não pode ser gravado como ficha inteira",
            cura="leia a ficha inteira antes de gravar",
            proximo="seg segredo fichas",
        )
    try:
        docs = [d for d in yaml.safe_load_all(texto) if d is not None]
    except yaml.YAMLError as exc:
        # A mensagem do leitor de YAML cita o trecho enviado, que pode trazer um valor de segredo.
        marca = getattr(exc, "problem_mark", None)
        lugar = f"linha {marca.line + 1}, coluna {marca.column + 1}" if marca is not None else ""
        raise Recusa(
            2,
            "yaml-invalido",
            onde="yaml",
            recebido=lugar,
            regra=_REGRA_FICHAR,
            cura="conserte a sintaxe YAML da entrada no ponto indicado",
            proximo=f"seg segredo fichar {forma} -",
            fatos={"lugar": lugar} if lugar else {},
        ) from exc

    chaves: list[str] = []
    for doc in docs:
        chaves.extend(_validar_doc_segredo(doc, forma=forma))

    if not chaves:
        raise Recusa(
            2,
            "conteudo-vazio",
            onde="yaml",
            recebido="(sem fichas)",
            regra=_REGRA_FICHAR,
            cura="informe ao menos uma ficha da classe segredo no YAML",
            proximo=f"seg segredo fichar {forma} -",
        )
    return chaves


def _e_entrada_yaml(arg: str) -> bool:
    return arg == "-" or arg.endswith((".yaml", ".yml"))


def _parsear_flags_fichar(args: Sequence[str]) -> tuple[list[str], str | None, bool]:
    pos: list[str] = []
    pedido: str | None = None
    como_json = False
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--json":
            como_json = True
            i += 1
        elif tok == "--pedido":
            if i + 1 >= len(args) or not _RE_UUID7.match(args[i + 1]):
                raise Recusa(
                    2,
                    "pedido-invalido",
                    onde="--pedido",
                    recebido=args[i + 1] if i + 1 < len(args) else "",
                    regra=_REGRA_FICHAR,
                    cura="--pedido exige um UUIDv7 válido",
                    proximo="seg segredo fichar criar -",
                )
            pedido = args[i + 1]
            i += 2
        elif tok.startswith("--pedido="):
            val = tok.split("=", 1)[1]
            if not _RE_UUID7.match(val):
                raise Recusa(
                    2,
                    "pedido-invalido",
                    onde="--pedido",
                    recebido=val,
                    regra=_REGRA_FICHAR,
                    cura="--pedido exige um UUIDv7 válido",
                    proximo="seg segredo fichar criar -",
                )
            pedido = val
            i += 1
        elif tok.startswith("-") and tok != "-":
            raise Recusa(
                2,
                "flag-desconhecida",
                onde=tok,
                recebido=tok,
                regra=_REGRA_FICHAR,
                cura=f"flag desconhecida {tok!r}; aceita --pedido <uuid7> e --json",
                proximo="seg segredo fichar criar -",
            )
        else:
            pos.append(tok)
            i += 1
    return pos, pedido, como_json


def _extrair_chave_versao_entrada(
    forma: str,
    tokens: Sequence[str],
) -> tuple[str | None, str | None, str | None]:
    entrada: str | None = None
    restantes: list[str] = []
    for tok in tokens:
        if _e_entrada_yaml(tok) and entrada is None:
            entrada = tok
        else:
            restantes.append(tok)

    if forma == "criar":
        if len(restantes) > 1:
            raise Recusa(
                2,
                "forma-invalida",
                onde="seg segredo fichar criar",
                recebido=" ".join(tokens),
                regra=_REGRA_FICHAR,
                cura="use 'seg segredo fichar criar [-|<arquivo.yaml>]'",
                proximo="seg segredo fichar criar -",
            )
        chave = normalizar_chave_segredo(restantes[0]) if restantes else None
        return chave, None, entrada

    if len(restantes) == 1:
        return None, restantes[0], entrada
    if len(restantes) == 2:
        return normalizar_chave_segredo(restantes[0]), restantes[1], entrada
    if forma == "trocar":
        raise Recusa(
            2,
            "versao-ausente",
            onde="versao",
            recebido=" ".join(tokens),
            regra="trocar ficha guardada exige a versão lida da Olaria",
            cura="informe a versão lida: seg segredo fichar trocar [<chave>] <versao> -",
            proximo="seg segredo fichas",
        )
    if restantes:
        raise Recusa(
            2,
            "forma-invalida",
            onde="seg segredo fichar ensaiar",
            recebido=" ".join(tokens),
            regra=_REGRA_FICHAR,
            cura="use 'seg segredo fichar ensaiar <criar|trocar> [<chave>] [<versao>] [-|<arquivo.yaml>]'",
            proximo="seg segredo fichar ensaiar criar -",
        )
    return None, None, entrada


def _extrair_chave_estado(tokens: Sequence[str]) -> tuple[str, str]:
    if len(tokens) != _POS_TRANSITAR:
        raise Recusa(
            2,
            "forma-invalida",
            onde="seg segredo fichar transitar",
            recebido=" ".join(tokens),
            regra=_REGRA_FICHAR,
            cura="informe a chave da ficha e o estado de destino: seg segredo fichar transitar <chave> <estado>",
            proximo="seg segredo fichas",
        )
    return normalizar_chave_segredo(tokens[0]), tokens[1]


def _extrair_chave_motivo(tokens: Sequence[str]) -> tuple[str, str]:
    motivo = " ".join(tokens[1:]).strip()
    if not tokens or not motivo:
        raise Recusa(
            2,
            "argumento-ausente",
            onde="seg segredo fichar apagar",
            recebido=" ".join(tokens),
            regra=_REGRA_FICHAR,
            cura="informe a chave da ficha e o motivo: seg segredo fichar apagar <chave> <motivo>",
            proximo="seg segredo fichas",
            fatos={"argumento": "<motivo>" if tokens else "<chave|stack:nome>"},
        )
    return normalizar_chave_segredo(tokens[0]), motivo


def parsear_fichar_segredo(args: Sequence[str]) -> PedidoFicharSegredo:
    """Converte os argumentos após `seg segredo fichar` em `PedidoFicharSegredo`."""
    pos, pedido, como_json = _parsear_flags_fichar(args)
    if not pos:
        raise Recusa(
            2,
            "forma-invalida",
            onde="seg segredo fichar",
            recebido="",
            regra=_REGRA_FICHAR,
            cura="informe a forma: criar, trocar, ensaiar, transitar ou apagar",
            proximo="seg segredo fichar ensaiar criar -",
        )
    forma = pos[0]
    if forma not in _FORMAS_FICHAR:
        raise Recusa(
            2,
            "forma-invalida",
            onde="forma",
            recebido=forma,
            regra=_REGRA_FICHAR,
            cura="formas aceitas em seg segredo fichar: criar, trocar, ensaiar, transitar ou apagar",
            proximo="seg segredo fichar ensaiar criar -",
        )
    resto = pos[1:]
    if forma == "transitar":
        chave_transitada, para = _extrair_chave_estado(resto)
        return PedidoFicharSegredo(
            forma=forma,
            forma_ensaiada=None,
            chave=chave_transitada,
            versao=None,
            entrada=None,
            pedido=pedido,
            como_json=como_json,
            para=para,
        )
    if forma == "apagar":
        chave_apagada, motivo = _extrair_chave_motivo(resto)
        return PedidoFicharSegredo(
            forma=forma,
            forma_ensaiada=None,
            chave=chave_apagada,
            versao=None,
            entrada=None,
            pedido=pedido,
            como_json=como_json,
            motivo=motivo,
        )
    forma_ensaiada: str | None = None
    if forma == "ensaiar" and resto and resto[0] in _FORMAS_ENSAIO:
        forma_ensaiada = resto[0]
        resto = resto[1:]
    chave, versao, entrada = _extrair_chave_versao_entrada(
        forma_ensaiada if forma == "ensaiar" and forma_ensaiada else forma,
        resto,
    )
    if forma == "trocar" and not versao:
        raise Recusa(
            2,
            "versao-ausente",
            onde="versao",
            recebido="",
            regra="trocar ficha guardada exige a versão lida da Olaria",
            cura="informe a versão lida: seg segredo fichar trocar [<chave>] <versao> -",
            proximo="seg segredo fichas",
        )
    return PedidoFicharSegredo(
        forma=forma,
        forma_ensaiada=forma_ensaiada,
        chave=chave,
        versao=versao,
        entrada=entrada,
        pedido=pedido,
        como_json=como_json,
    )


def _ler_texto_entrada(entrada: str | None, stdin_texto: str | None, forma: str) -> str:
    if stdin_texto is not None and (entrada is None or entrada == "-"):
        return stdin_texto
    if entrada is not None and entrada != "-":
        try:
            return Path(entrada).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise Recusa(
                2,
                "arquivo-ilegivel",
                onde="arquivo",
                recebido=entrada,
                regra=_REGRA_FICHAR,
                cura=f"não foi possível ler {entrada!r}: {exc}",
                proximo=f"seg segredo fichar {forma} -",
            ) from exc
    if entrada == "-" or not sys.stdin.isatty():
        return sys.stdin.read()
    return ""


def _argv_escritor_segredo(ped: PedidoFicharSegredo, chave: str, pedido_id: str) -> list[str]:
    """Monta o argv do escritor único para a forma pedida sobre a ficha de segredo."""
    if ped.forma == "transitar":
        return ["transitar", "segredo", chave, str(ped.para), "--pedido", pedido_id]
    if ped.forma == "apagar":
        return ["apagar", "segredo", chave, str(ped.motivo), "--pedido", pedido_id]
    if ped.forma == "ensaiar":
        alvo = ped.forma_ensaiada or "criar"
        return ["ensaiar", alvo, "segredo", chave, *([ped.versao] if ped.versao else [])]
    if ped.forma == "criar":
        return ["criar", "segredo", chave, "--pedido", pedido_id]
    return ["trocar", "segredo", chave, str(ped.versao), "--pedido", pedido_id]


def _emitir_sucesso_fichar(
    pedido_obj: PedidoFicharSegredo,
    chaves: Sequence[str],
    versao: str | None,
    pedido_id: str,
    *,
    saida: TextIO,
) -> int:
    gravadas = list(chaves)
    resumo_forma = {
        "criar": "criado",
        "trocar": "trocado",
        "ensaiar": "ensaiado",
        "transitar": f"em {pedido_obj.para}",
        "apagar": "apagado",
    }[pedido_obj.forma]
    if pedido_obj.como_json:
        doc: dict[str, Any] = {
            "ok": True,
            "classe": "segredo",
            "forma": pedido_obj.forma,
            "chaves": gravadas,
            "versao": versao,
            "pedido": pedido_id if pedido_obj.forma != "ensaiar" else None,
            "ensaiado": pedido_obj.forma == "ensaiar",
        }
        if pedido_obj.para is not None:
            doc["para"] = pedido_obj.para
        if pedido_obj.motivo is not None:
            doc["motivo"] = pedido_obj.motivo
        saida.write(json.dumps(doc, ensure_ascii=False) + "\n")
    elif pedido_obj.forma == "apagar":
        saida.write(f"{', '.join(gravadas)} · {resumo_forma}\n")
    else:
        cab_chaves = ", ".join(gravadas)
        cab_ver = versao or "ensaio"
        saida.write(f"{cab_chaves} · versão {cab_ver} · {resumo_forma}\n")
    saida.flush()
    return 0


def _contexto_escrita_seg() -> Any:
    from cliente_io.escritor_borda import ler_token_descritor
    from cliente_io.escritor_tipos import ContextoEscrita

    return ContextoEscrita(
        verbo="seg",
        sujeito=os.environ.get("PF_SUJEITO") or "",
        sessao_id=os.environ.get("PF_SESSAO") or "",
        ordem_id=os.environ.get("PF_ORDEM_ID") or os.environ.get("PF_SESSAO") or "",
        card=os.environ.get("PF_CARD") or "",
        token=ler_token_descritor(),
    )


def fichar_segredo(
    args: Sequence[str],
    *,
    stdin_texto: str | None = None,
    saida: TextIO = sys.stdout,
    erro: TextIO = sys.stderr,
    opcoes_repasse: Any | None = None,
) -> int:
    """Cria, troca, ensaia, transita ou apaga fichas da classe `segredo` pelo escritor único, sem aceitar valores."""
    from cliente_io.escritor import OpcoesRepasse, repassar_escrita
    from cliente_io.escritor_borda import desligar_core_dump, gerar_uuidv7
    from cliente_io.escritor_tipos import RecusaEscrita

    desligar_core_dump()
    try:
        ped = parsear_fichar_segredo(args)
        texto: str | None = None
        if ped.forma in _FORMAS_SEM_ENTRADA:
            chaves = [str(ped.chave)]
        else:
            texto = _ler_texto_entrada(ped.entrada, stdin_texto, ped.forma)
            chaves = validar_yaml_segredo(texto, forma=ped.forma)
    except Recusa as exc:
        return _escrever_recusa(exc, erro)

    pedido_id = ped.pedido or gerar_uuidv7()
    argv = _argv_escritor_segredo(ped, ped.chave or chaves[0], pedido_id)
    try:
        res = repassar_escrita(
            "seg",
            argv,
            None if texto is None else texto.encode("utf-8"),
            contexto=_contexto_escrita_seg(),
            opcoes=opcoes_repasse if opcoes_repasse is not None else OpcoesRepasse(),
        )
    except RecusaEscrita as exc:
        recusas = [_recusa_do_escritor(err, ped, ped.chave or chaves[0]) for err in exc.erros]
        return escrever_lista(recusas, fluxo=erro, verbo="seg", ato="segredo")
    return _emitir_sucesso_fichar(ped, chaves, res.fornada or res.versao, pedido_id, saida=saida)


def main(
    argv: Sequence[str] | None = None,
    *,
    saida: TextIO = sys.stdout,
    erro: TextIO = sys.stderr,
    abrir_retrato: Callable[[], Any] = Retrato,
    opcoes_repasse: Any | None = None,
    stdin_texto: str | None = None,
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
                cura="use `seg segredo fichas [--json]`, `seg segredo ficha <chave>` ou `seg segredo fichar <criar|trocar|ensaiar|transitar|apagar>`",
                proximo="seg segredo fichas",
            ),
            erro,
        )

    ato = args[0]
    resto = args[1:]
    if ato == "fichar":
        return fichar_segredo(
            resto,
            stdin_texto=stdin_texto,
            saida=saida,
            erro=erro,
            opcoes_repasse=opcoes_repasse,
        )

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
                    "argumento-excedente",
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
            cura="use `seg segredo fichas`, `seg segredo ficha <chave>` ou `seg segredo fichar <criar|trocar|ensaiar|transitar|apagar>`",
            proximo="seg segredo fichas",
        ),
        erro,
    )


if __name__ == "__main__":
    raise SystemExit(main())
