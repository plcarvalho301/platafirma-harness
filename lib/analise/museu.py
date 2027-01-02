"""`dados … museu`: tombar, ler e listar o arquivo frio do museu (2027.0022).

O museu só recebe linha. `tombar` lê a origem pela conta `analise_leitura`, pelo socket do
contêiner e numa transação REPEATABLE READ READ ONLY, como a extração das receitas. Depois
grava numa transação só, pela conta `museu_carga`, com ON CONFLICT DO NOTHING, e fecha a
carga com uma linha em `guarda.tombamento` na mesma transação. A conferência procura no
museu cada chave lida: se alguma faltar, ou se a origem devolver chave repetida, o
tombamento fecha `divergente` e o ato sai 1.

A peça que mudou na origem depois de tombada não se reescreve, porque o museu não tem
UPDATE. Ela conta como repetida e aparece em `detalhe.mudaram_depois`.

`ler` e `listar` leem só as vistas do museu, em transação só de leitura.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import subprocess
import sys
import uuid
from datetime import date

from . import Falha, agora, exigir, json_canonico
from .extrator import _causa, _comando
from .receita import bancos_registrados

csv.field_size_limit(sys.maxsize)

BANCO = "museu"
CONTA_CARGA = "museu_carga"
COFRE = "segredos/museu"
SENHA = "MUSEU_CARGA_PASSWORD"
CONJUNTOS = ("card", "doc")
PRAZO_ORIGEM_S = 600
TAMANHO_LOTE = 500
TETO_LISTAGEM = 200
TETO_AMOSTRA = 20

# Atalho curto da release de platafirma-casa em /opt/platafirma/current/<familia-curta>.
FAMILIA_CASA = "casa"
PASTA_DOCS = "referencias/instancias/doc"
_RE_DOC = re.compile(r"^(\d{4}-\d{2}-\d{2})-([a-z0-9][a-z0-9-]*)\.md$")
_RE_GENERO = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_RE_SHA = re.compile(r"^[0-9a-f]{40}$")

# Cards encerrados do rastreador, um por linha, com campos, passagens, comentários,
# insumos e tarefas montados na origem. A data do fecho é a última passagem.
SQL_CARD_RASTREADOR = """
SELECT c.chave,
       COALESCE(
         (SELECT max(p.ocorrida_em) FROM leitura.passagem p WHERE p.card = c.chave),
         c.mudado_em
       ) AS data_fecho,
       jsonb_build_object(
         'titulo', c.titulo,
         'nivel', c.nivel,
         'estado_final', c.estado,
         'pai', c.pai,
         'fluxo', c.fluxo,
         'cadeira', c.cadeira,
         'executor', c.executor,
         'incidente', c.incidente,
         'pequena_entrega', c.pequena_entrega,
         'criado_em', c.criado_em,
         'mudado_em', c.mudado_em,
         'campos', COALESCE(
           (SELECT jsonb_object_agg(f.campo, f.texto) FROM leitura.campo f WHERE f.card = c.chave),
           '{}'::jsonb),
         'passagens', COALESCE(
           (SELECT jsonb_agg(jsonb_build_object(
                     'id', p.id, 'de', p.de, 'para', p.para, 'em', p.ocorrida_em,
                     'quem', COALESCE(p.cadeira::text, p.sujeito::text),
                     'motivo', p.motivo, 'motivo_codigo', p.motivo_codigo,
                     'automatica', p.automatica, 'causa', p.causa)
                   ORDER BY p.ocorrida_em, p.id)
              FROM leitura.passagem p WHERE p.card = c.chave),
           '[]'::jsonb),
         'comentarios', COALESCE(
           (SELECT jsonb_agg(jsonb_build_object(
                     'numero', m.numero, 'autor', COALESCE(m.cadeira::text, m.sujeito::text),
                     'em', m.criado_em, 'texto', m.texto)
                   ORDER BY m.numero)
              FROM leitura.comentario m WHERE m.card = c.chave),
           '[]'::jsonb),
         'insumos', COALESCE(
           (SELECT jsonb_agg(jsonb_build_object(
                     'numero', i.numero, 'titulo', i.titulo, 'vira', i.vira, 'estado', i.estado,
                     'tarefa', i.tarefa, 'motivo_descarte', i.motivo_descarte, 'texto', i.texto,
                     'autor', COALESCE(i.cadeira::text, i.sujeito::text),
                     'criado_em', i.criado_em, 'mudado_em', i.mudado_em)
                   ORDER BY i.numero)
              FROM leitura.insumo i WHERE i.card = c.chave),
           '[]'::jsonb),
         'tarefas', COALESCE(
           (SELECT jsonb_agg(jsonb_build_object(
                     'numero', t.numero, 'estado', t.estado,
                     'com_quem_esta', t.com_quem_esta, 'criado_em', t.criado_em)
                   ORDER BY t.numero)
              FROM leitura.tarefa t WHERE t.card = c.chave),
           '[]'::jsonb)
       )::text AS conteudo
  FROM leitura.card c
 WHERE NOT c.aberto
 ORDER BY c.chave
"""

SQL_CHAVES_RASTREADOR = "SELECT c.chave FROM leitura.card c ORDER BY c.chave"

# Cards do banco de eventos: a passagem mais recente com texto_final dá o estado final e a
# data do fecho, e as passagens de transição do card vêm junto.
SQL_CARD_EVENTOS = """
WITH t AS (
  SELECT e.evento_id, e.ts, e.origem, e.quem, e.sobre, e.payload
    FROM vista.evento e
   WHERE e.classe = 'transicao'
     AND e.sobre LIKE 'card:%'
), f AS (
  SELECT DISTINCT ON (t.sobre) t.sobre, t.ts, t.payload
    FROM t
   WHERE jsonb_typeof(t.payload -> 'texto_final') = 'object'
   ORDER BY t.sobre, t.ts DESC, t.evento_id DESC
), p AS (
  SELECT t.sobre,
         jsonb_agg(jsonb_build_object(
           'de', t.payload ->> 'de', 'para', t.payload ->> 'para', 'em', t.ts,
           'quem', COALESCE(t.payload ->> 'cadeira', t.quem::text),
           'motivo', t.payload ->> 'motivo', 'passagem', t.payload -> 'passagem',
           'origem', t.origem)
         ORDER BY t.ts, t.evento_id) AS passagens
    FROM t
   WHERE t.sobre IN (SELECT f.sobre FROM f)
   GROUP BY t.sobre
)
SELECT substr(f.sobre, 6) AS chave,
       f.ts AS data_fecho,
       jsonb_build_object(
         'titulo', f.payload -> 'texto_final' ->> 'titulo',
         'nivel', f.payload -> 'texto_final' ->> 'nivel',
         'estado_final', f.payload ->> 'para',
         'cadeira', f.payload ->> 'cadeira',
         'campos', COALESCE(f.payload -> 'texto_final' -> 'campos', '{}'::jsonb),
         'tarefas', COALESCE(f.payload -> 'texto_final' -> 'tasks', '[]'::jsonb),
         'texto_final', f.payload -> 'texto_final',
         'passagens', COALESCE(p.passagens, '[]'::jsonb),
         'comentarios', '[]'::jsonb
       )::text AS conteudo
  FROM f
  LEFT JOIN p USING (sobre)
 ORDER BY 1
"""

_SQL_GRAVA_REGISTRO = """
INSERT INTO guarda.registro (tabela_origem, chave, origem, data_fecho, conteudo, sha256, tombamento)
SELECT %(tabela)s, x.chave, x.origem, x.data_fecho, x.conteudo::jsonb, x.sha256, %(tombamento)s
  FROM unnest(%(chaves)s::text[], %(origens)s::text[], %(fechos)s::timestamptz[],
              %(conteudos)s::text[], %(somas)s::bytea[])
       AS x(chave, origem, data_fecho, conteudo, sha256)
ON CONFLICT (tabela_origem, chave) DO NOTHING
"""

_SQL_GRAVA_DOCUMENTO = """
INSERT INTO guarda.documento (chave, genero, data, caminho, origem, tipo_midia, texto, sha256, tombamento)
SELECT x.chave, x.genero, x.data, x.caminho, %(origem)s, 'text/markdown', x.texto, x.sha256, %(tombamento)s
  FROM unnest(%(chaves)s::text[], %(generos)s::text[], %(datas)s::date[],
              %(caminhos)s::text[], %(textos)s::text[], %(somas)s::bytea[])
       AS x(chave, genero, data, caminho, texto, sha256)
ON CONFLICT (chave) DO NOTHING
"""

_SQL_CONFERE_REGISTRO = """
SELECT count(r.chave) AS presentes,
       count(r.chave) FILTER (WHERE r.sha256 <> x.sha256) AS mudaram,
       (array_agg(x.chave ORDER BY x.chave) FILTER (WHERE r.chave IS NULL))[1:%(teto)s] AS faltam,
       (array_agg(x.chave ORDER BY x.chave) FILTER (WHERE r.sha256 <> x.sha256))[1:%(teto)s] AS amostra
  FROM unnest(%(chaves)s::text[], %(somas)s::bytea[]) AS x(chave, sha256)
  LEFT JOIN guarda.registro r ON r.tabela_origem = %(tabela)s AND r.chave = x.chave
"""

_SQL_CONFERE_DOCUMENTO = """
SELECT count(d.chave) AS presentes,
       count(d.chave) FILTER (WHERE d.sha256 <> x.sha256) AS mudaram,
       (array_agg(x.chave ORDER BY x.chave) FILTER (WHERE d.chave IS NULL))[1:%(teto)s] AS faltam,
       (array_agg(x.chave ORDER BY x.chave) FILTER (WHERE d.sha256 <> x.sha256))[1:%(teto)s] AS amostra
  FROM unnest(%(chaves)s::text[], %(somas)s::bytea[]) AS x(chave, sha256)
  LEFT JOIN guarda.documento d ON d.chave = x.chave
"""

_SQL_GRAVA_TOMBAMENTO = """
INSERT INTO guarda.tombamento
  (tombamento, conjunto, origens, iniciado_em, lidas, gravadas, repetidas, contagem_museu, estado, detalhe)
VALUES (%(tombamento)s, %(conjunto)s, %(origens)s, %(iniciado_em)s, %(lidas)s, %(gravadas)s,
        %(repetidas)s, %(contagem_museu)s, %(estado)s, %(detalhe)s::jsonb)
"""


# ---------------------------------------------------------------------------
# Origem e destino
# ---------------------------------------------------------------------------


def _ler_origem(slug: str, sql: str) -> list[dict[str, str]]:
    """Lê uma consulta da origem pela conta analise_leitura e devolve as linhas do CSV."""
    banco = bancos_registrados().get(slug)
    exigir(isinstance(banco, dict), "banco-fora-do-registro:" + slug, 3)
    roteiro = "\n".join(
        [
            "\\set ON_ERROR_STOP 1",
            "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;",
            f"SET LOCAL statement_timeout = '{PRAZO_ORIGEM_S}s';",
            "SET LOCAL lock_timeout = '2s';",
            "SET LOCAL TimeZone = 'UTC';",
            "SET LOCAL DateStyle = 'ISO, YMD';",
            "COPY (\n" + sql.strip().rstrip(";") + "\n) TO STDOUT WITH (FORMAT csv, HEADER true);",
            "ROLLBACK;",
            "",
        ]
    )
    try:
        p = subprocess.run(
            _comando(banco),
            input=roteiro,
            capture_output=True,
            text=True,
            timeout=PRAZO_ORIGEM_S + 30,
            check=False,
        )
    except OSError:
        raise Falha(3, "docker-ausente") from None
    except subprocess.TimeoutExpired:
        raise Falha(5, "extracao-estourou-prazo:" + slug) from None
    if p.returncode:
        raise _causa(slug, p.returncode, p.stderr)
    return list(csv.DictReader(io.StringIO(p.stdout)))


def _conectar():
    """Conexão com o museu pela conta museu_carga, na porta da projeção de bancos."""
    from raizes import instancia

    banco = bancos_registrados().get(BANCO)
    exigir(isinstance(banco, dict), "banco-fora-do-registro:" + BANCO, 3)
    exigir(
        banco.get("base") and type(banco.get("porta")) is int,
        "destino-incompleto-no-registro:" + BANCO,
        3,
    )
    arq = instancia() / COFRE / SENHA
    senha = arq.read_text().strip() if arq.is_file() else ""
    exigir(senha, "credencial-ausente:" + COFRE + "/" + SENHA, 3)
    try:
        import psycopg

        return psycopg.connect(
            host=banco.get("host", "127.0.0.1"),
            port=banco["porta"],
            dbname=banco["base"],
            user=CONTA_CARGA,
            password=senha,
            connect_timeout=5,
            application_name="dados-museu",
        )
    except ImportError:
        raise Falha(3, "driver-ausente") from None
    except Exception:
        raise Falha(3, "banco-indisponivel:" + BANCO) from None


def _soma_json(texto: str) -> bytes:
    return hashlib.sha256(json_canonico(json.loads(texto)).encode("utf-8")).digest()


def _lotes(itens: list, tamanho: int = TAMANHO_LOTE):
    for i in range(0, len(itens), tamanho):
        yield itens[i : i + tamanho]


# ---------------------------------------------------------------------------
# Conjuntos
# ---------------------------------------------------------------------------


def _ler_cards() -> tuple[list[dict], dict]:
    rastreador = _ler_origem("rastreador", SQL_CARD_RASTREADOR)
    no_rastreador = {r["chave"] for r in _ler_origem("rastreador", SQL_CHAVES_RASTREADOR)}
    eventos_todos = _ler_origem("eventos", SQL_CARD_EVENTOS)
    eventos = [r for r in eventos_todos if r["chave"] not in no_rastreador]
    linhas = [
        {
            "chave": r["chave"],
            "origem": origem,
            "data_fecho": r["data_fecho"] or None,
            "conteudo": r["conteudo"],
            "sha256": _soma_json(r["conteudo"]),
        }
        for origem, grupo in (("rastreador", rastreador), ("eventos", eventos))
        for r in grupo
    ]
    origem = {
        "rastreador_encerrados": len(rastreador),
        "eventos_com_texto_final": len(eventos_todos),
        "eventos_fora_do_rastreador": len(eventos),
    }
    return linhas, origem


def _ler_documentos() -> tuple[list[dict], dict, str]:
    from raizes import release

    raiz = (release() / FAMILIA_CASA).resolve()
    pasta = raiz / PASTA_DOCS
    exigir(pasta.is_dir(), "origem-ausente:platafirma-casa:" + PASTA_DOCS, 3)
    versao = next((p.name for p in (raiz, *raiz.parents) if _RE_SHA.match(p.name)), "")
    origem = "release:platafirma-casa" + ("@" + versao if versao else "")
    docs: list[dict] = []
    fora_do_padrao: list[str] = []
    for dir_genero in sorted(p for p in pasta.iterdir() if p.is_dir() and not p.is_symlink()):
        genero = dir_genero.name
        for arq in sorted(dir_genero.iterdir()):
            if not arq.is_file() or arq.is_symlink():
                continue
            m = _RE_DOC.match(arq.name)
            valido = bool(m and _RE_GENERO.match(genero))
            if valido:
                try:
                    date.fromisoformat(m[1])
                except ValueError:
                    valido = False
            if not valido:
                fora_do_padrao.append(f"{genero}/{arq.name}")
                continue
            bruto = arq.read_bytes()
            docs.append(
                {
                    "chave": f"doc:{genero}:{arq.stem}",
                    "genero": genero,
                    "data": m[1],
                    "caminho": f"platafirma-casa:{PASTA_DOCS}/{genero}/{arq.name}",
                    "texto": bruto.decode("utf-8"),
                    "sha256": hashlib.sha256(bruto).digest(),
                }
            )
    return docs, {"arquivos_datados": len(docs), "fora_do_padrao": fora_do_padrao[:TETO_AMOSTRA]}, origem


# ---------------------------------------------------------------------------
# Atos
# ---------------------------------------------------------------------------


def tombar(conjunto: str) -> tuple[int, dict]:
    """Carrega o conjunto no museu sem duplicar e fecha o tombamento conferido ou divergente."""
    exigir(conjunto in CONJUNTOS, "conjunto-desconhecido:" + str(conjunto))
    iniciado = agora()
    tomb = str(uuid.uuid4())
    if conjunto == "card":
        linhas, contagem_origem = _ler_cards()
        origens = ["rastreador", "eventos"]
        origem_doc = ""
    else:
        linhas, contagem_origem, origem_doc = _ler_documentos()
        origens = [origem_doc]
    chaves = [r["chave"] for r in linhas]
    somas = [r["sha256"] for r in linhas]
    lidas = len(linhas)
    unicas = len(set(chaves))

    conn = _conectar()
    try:
        with conn.transaction(), conn.cursor() as cur:
            gravadas = 0
            for lote in _lotes(linhas):
                if conjunto == "card":
                    cur.execute(
                        _SQL_GRAVA_REGISTRO,
                        {
                            "tabela": "card",
                            "tombamento": tomb,
                            "chaves": [r["chave"] for r in lote],
                            "origens": [r["origem"] for r in lote],
                            "fechos": [r["data_fecho"] for r in lote],
                            "conteudos": [r["conteudo"] for r in lote],
                            "somas": [r["sha256"] for r in lote],
                        },
                    )
                else:
                    cur.execute(
                        _SQL_GRAVA_DOCUMENTO,
                        {
                            "origem": origem_doc,
                            "tombamento": tomb,
                            "chaves": [r["chave"] for r in lote],
                            "generos": [r["genero"] for r in lote],
                            "datas": [r["data"] for r in lote],
                            "caminhos": [r["caminho"] for r in lote],
                            "textos": [r["texto"] for r in lote],
                            "somas": [r["sha256"] for r in lote],
                        },
                    )
                gravadas += max(cur.rowcount, 0)
            repetidas = lidas - gravadas
            if conjunto == "card":
                cur.execute(
                    _SQL_CONFERE_REGISTRO,
                    {"tabela": "card", "chaves": chaves, "somas": somas, "teto": TETO_AMOSTRA},
                )
            else:
                cur.execute(
                    _SQL_CONFERE_DOCUMENTO,
                    {"chaves": chaves, "somas": somas, "teto": TETO_AMOSTRA},
                )
            presentes, mudaram, faltam, amostra = cur.fetchone()
            if conjunto == "card":
                cur.execute("SELECT count(*) FROM guarda.registro WHERE tabela_origem = 'card'")
            else:
                cur.execute("SELECT count(*) FROM guarda.documento")
            contagem_museu = cur.fetchone()[0]
            conferido = presentes == lidas and unicas == lidas
            estado = "conferido" if conferido else "divergente"
            detalhe = {
                "origem": contagem_origem,
                "chaves_unicas_lidas": unicas,
                "presentes_no_museu": presentes,
                "faltam": list(faltam or []),
                "mudaram_depois": mudaram,
                "mudaram_depois_amostra": list(amostra or []),
            }
            cur.execute(
                _SQL_GRAVA_TOMBAMENTO,
                {
                    "tombamento": tomb,
                    "conjunto": conjunto,
                    "origens": origens,
                    "iniciado_em": iniciado,
                    "lidas": lidas,
                    "gravadas": gravadas,
                    "repetidas": repetidas,
                    "contagem_museu": contagem_museu,
                    "estado": estado,
                    "detalhe": json_canonico(detalhe),
                },
            )
    finally:
        conn.close()

    bloco = {
        "estado": "pronta" if conferido else "divergente",
        "tombamento": tomb,
        "conjunto": conjunto,
        "conferencia": estado,
        "lidas": lidas,
        "gravadas": gravadas,
        "repetidas": repetidas,
        "contagem_museu": contagem_museu,
        "detalhe": detalhe,
    }
    if not conferido:
        raise Falha(
            1,
            "tombamento-divergente:" + conjunto,
            f"lidas={lidas};gravadas={gravadas};repetidas={repetidas};presentes={presentes}",
        )
    return 0, bloco


def _normalizar_chave(bruto: str) -> tuple[str, str]:
    chave = (bruto or "").strip()
    exigir(chave, "objeto-ausente")
    if chave.startswith("doc:"):
        return "doc", chave
    return "card", chave.removeprefix("card:").lstrip("#")


def ler(bruto: str) -> tuple[int, dict]:
    """Devolve o card encerrado ou o documento datado tombado, com a data do fecho e a origem."""
    tipo, chave = _normalizar_chave(bruto)
    conn = _conectar()
    try:
        conn.read_only = True
        with conn.transaction(), conn.cursor() as cur:
            if tipo == "doc":
                cur.execute(
                    "SELECT chave, genero, data, caminho, origem, tipo_midia, texto, bytes, sha256,"
                    " tombamento, gravado_em FROM vista.documento WHERE chave = %s",
                    (chave,),
                )
                linha = cur.fetchone()
                if linha is None:
                    raise Falha(1, "peca-fora-do-museu:" + chave)
                nomes = [d.name for d in cur.description]
                return 0, {"estado": "pronta", "tipo": "documento", "documento": dict(zip(nomes, linha))}
            cur.execute(
                "SELECT chave, titulo, nivel, estado_final, data_fecho, origem, campos, tombamento,"
                " gravado_em FROM vista.card WHERE chave = %s",
                (chave,),
            )
            linha = cur.fetchone()
            if linha is None:
                raise Falha(1, "peca-fora-do-museu:card:" + chave)
            nomes = [d.name for d in cur.description]
            card = dict(zip(nomes, linha))
            cur.execute(
                "SELECT ordem, de, para, em, quem FROM vista.card_passagem WHERE card = %s ORDER BY ordem",
                (chave,),
            )
            card["passagens"] = [dict(zip(("ordem", "de", "para", "em", "quem"), r)) for r in cur.fetchall()]
            cur.execute(
                "SELECT ordem, autor, em, texto FROM vista.card_comentario WHERE card = %s ORDER BY ordem",
                (chave,),
            )
            card["comentarios"] = [dict(zip(("ordem", "autor", "em", "texto"), r)) for r in cur.fetchall()]
            return 0, {"estado": "pronta", "tipo": "card", "card": card}
    finally:
        conn.close()


def listar(conjunto: str | None = None) -> tuple[int, dict]:
    """Lista os tombamentos do museu, do mais recente ao mais antigo."""
    if conjunto:
        exigir(conjunto in CONJUNTOS, "conjunto-desconhecido:" + conjunto)
    conn = _conectar()
    try:
        conn.read_only = True
        with conn.transaction(), conn.cursor() as cur:
            cur.execute(
                "SELECT tombamento, conjunto, origens, iniciado_em, fechado_em, lidas, gravadas,"
                " repetidas, contagem_museu, estado, detalhe FROM vista.tombamento"
                " WHERE %(conjunto)s::text IS NULL OR conjunto = %(conjunto)s"
                " ORDER BY fechado_em DESC LIMIT %(teto)s",
                {"conjunto": conjunto, "teto": TETO_LISTAGEM},
            )
            nomes = [d.name for d in cur.description]
            itens = [dict(zip(nomes, r)) for r in cur.fetchall()]
    finally:
        conn.close()
    return 0, {"estado": "pronta", "itens": itens}


def executar(sub: str | None, arg: str | None) -> tuple[int, dict]:
    """Despacha o subcomando do museu vindo de `bin/analise museu <sub> [<arg>]`."""
    if sub == "tombar":
        exigir(arg, "conjunto-ausente")
        return tombar(arg)
    if sub == "ler":
        return ler(arg or "")
    if sub == "listar":
        return listar(arg)
    raise Falha(2, "subcomando-museu-desconhecido:" + str(sub))


__all__ = ["CONJUNTOS", "executar", "ler", "listar", "tombar"]
