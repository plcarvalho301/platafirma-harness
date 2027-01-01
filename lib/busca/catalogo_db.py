"""catalogo_db.py — consultas de catálogo do banco casa para `busca` e `verificador` (card #4515).

Mantém em `stack:verbos` apenas a sessão `REPEATABLE READ READ ONLY` (`Retrato`) e as
consultas SQL do catálogo usadas por `busca consultar`, `busca ler` (modo retrato) e
`verificador`, sem importar módulos de servidor de `platafirma-leitor-escritor`.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, Self

import yaml
from cliente_io import PRAZO_CHAMADA, Recusa, Retrato, release_raiz

_SQL_DIR = Path(__file__).resolve().parent / "sql"
_REGRA_VERSAO = "verbo:busca §A versão da classe"

CLASSE_DAS_CLASSES = "shape"
MORADA_LIDA = "git"

_CHAVES_VERSAO = frozenset({"versao", "fontes", "casos", "eventos", "mais_recente"})
_FONTES_VERSAO = frozenset(
    {
        "fornada-da-classe",
        "iniciou-do-dado-vigente",
        "iniciou-da-ligacao-vigente",
        "evento-que-cita-a-classe",
    }
)
_CASOS_VERSAO = {
    "shape": ["fornada-de-toda-classe"],
    "dicionario": ["fornada-de-todo-dicionario", "fornada-de-todo-valor"],
}
_MAIS_RECENTE_VERSAO = ["ocorrido_em desc", "uuid desc"]

SQL_CLASSES_DISPONIVEIS = """
SELECT DISTINCT classe FROM casa_leitura.linhagem_das_classes ORDER BY classe
"""

SQL_DIGEST_UNIVERSO = """
SELECT 'v1:' || encode(sha256(convert_to(
         coalesce(jsonb_agg(u.chave_humana ORDER BY u.chave_humana COLLATE "C")::text, '[]'),
         'UTF8')), 'hex') AS digest
  FROM casa.ficha u
"""

SQL_FILHAS_DA_CLASSE = """
SELECT DISTINCT classe_uuid::text AS uuid, classe
  FROM casa_leitura.linhagem_das_classes
 WHERE ancestral_uuid = $1::uuid
 ORDER BY classe
"""

SQL_UUID_DA_CLASSE = """
SELECT uuid::text AS uuid, slug AS classe FROM casa.shape WHERE slug = $1
"""

SQL_CONTAR_INSTANCIAS = """
SELECT count(*) AS total
  FROM casa.ficha f
  JOIN casa.shape s ON s.uuid = f.classe
 WHERE s.slug = $1
"""

SQL_SLUG_DAS_CLASSES = "SELECT uuid::text AS uuid, slug FROM casa.shape WHERE uuid = ANY ($1::uuid[]) ORDER BY slug"

SQL_VALORES_DO_DICIONARIO = """
SELECT v.slug, v.rotulo
  FROM casa.valor v
  JOIN casa.dicionario d ON d.uuid = v.dicionario
 WHERE d.slug = $1
 ORDER BY v.ordem, v.slug
"""

SQL_FICHA = """
SELECT f.uuid::text AS uuid, f.chave_humana AS chave, c.slug AS classe, c.uuid::text AS classe_uuid
  FROM casa.ficha f JOIN casa.shape c ON c.uuid = f.classe
 WHERE f.chave_humana = $1
"""

_RE_URL_FIGURA_TERMO = re.compile(
    r"^https?://casa\.platafirma\.org/figuras/([a-z0-9][a-z0-9-]{3,63})(?:[/?#].*)?$",
    re.IGNORECASE,
)

SQL_CONSULTAR_DESENHOS = """
SELECT d.id::text AS id,
       d.tipo,
       v.titulo,
       v.formato,
       v.numero
  FROM figuras.desenho d
  JOIN LATERAL (
    SELECT titulo, formato, numero
      FROM figuras.versao
     WHERE desenho_id = d.id
     ORDER BY numero DESC
     LIMIT 1
  ) v ON TRUE
 WHERE d.id::text = $1
    OR casa.normalizar(v.titulo) = casa.normalizar($2)
 ORDER BY v.numero DESC, d.id
 LIMIT 20
"""

SQL_MOLDE = """
SELECT 'golden' AS fonte, g.tipo AS tipo, g.endereco AS endereco
  FROM casa.golden g WHERE g.ficha = $1::uuid
UNION ALL
SELECT 'referencia', NULL, r.endereco
  FROM casa.referencia r WHERE r.ficha = $1::uuid
UNION ALL
SELECT 'estrutura', e.regime, e.morada
  FROM casa.estrutura_de_documento e WHERE e.shape = $1::uuid AND e.encerra_em IS NULL
"""

_SQL_DADOS_FICHA = """
         'chave', f.chave_humana,
         'classe', c.slug,
         'versao', coalesce(
            (SELECT s.fornada::text FROM casa.shape s WHERE s.uuid = f.uuid),
            (SELECT dc.fornada::text FROM casa.dicionario dc WHERE dc.uuid = f.uuid),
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
         ),
         'criada_em', f.criada_em,
         'dados', coalesce((
            SELECT jsonb_object_agg(x.slug, x.valores)
              FROM (SELECT p.slug, jsonb_agg(coalesce(d.valor, to_jsonb(d.valor_de_dicionario)) ORDER BY d.id) AS valores
                      FROM casa.dado d
                      JOIN casa.restricao r ON r.id = d.restricao
                      JOIN casa.propriedade p ON p.id = r.propriedade
                     WHERE d.ficha = f.uuid
                     GROUP BY p.slug) x), '{}'::jsonb),
"""

_SQL_DECLARACAO_E_FROM = """
         'declaracao', (SELECT jsonb_strip_nulls(to_jsonb(s) - 'uuid' - 'fornada')
                          FROM casa.shape s WHERE s.uuid = f.uuid),
         'referencia', (SELECT jsonb_strip_nulls(jsonb_build_object(
                          'endereco', r.endereco,
                          'resumo', r.resumo,
                          'chave', CASE WHEN r.endereco LIKE 'referencias/classes/%.md'
                                        THEN 'referencia:' || regexp_replace(
                                               r.endereco, '^referencias/classes/(.+)\\.md$', '\\1')
                                        ELSE NULL END,
                          'ler', CASE WHEN r.endereco LIKE 'referencias/classes/%.md'
                                      THEN 'busca ler referencia:' || regexp_replace(
                                             r.endereco, '^referencias/classes/(.+)\\.md$', '\\1')
                                      ELSE NULL END))
                          FROM casa.referencia r WHERE r.ficha = f.uuid LIMIT 1),
         'golden', (SELECT jsonb_agg(jsonb_build_object('tipo', g.tipo, 'endereco', g.endereco)
                                     ORDER BY g.tipo, g.endereco)
                      FROM casa.golden g WHERE g.ficha = f.uuid)
       ) AS ficha
  FROM casa.ficha f JOIN casa.shape c ON c.uuid = f.classe
 WHERE f.uuid = $1::uuid
"""

SQL_CLASSES_COM_DOCUMENTO_SERVIDO = """
SELECT s.slug AS classe, g.endereco AS endereco
  FROM casa.shape s
  LEFT JOIN casa.golden g ON g.ficha = s.uuid AND g.tipo = 'servido'
 ORDER BY s.slug, g.endereco
"""

_SQL_BLOCO_LIGACOES = """
         'ligacoes', jsonb_build_object(
            'saida', coalesce((
               SELECT jsonb_object_agg(y.slug, y.para)
                 FROM (SELECT p.slug,
                              jsonb_agg(
                                  CASE
                                      WHEN (l.atributos IS NOT NULL AND l.atributos <> '{}'::jsonb)
                                        OR l.data IS NOT NULL
                                        OR NULLIF(btrim(l.lastro), '') IS NOT NULL
                                        OR l.ficha IS NOT NULL
                                      THEN jsonb_strip_nulls(jsonb_build_object(
                                               'data', l.data,
                                               'lastro', NULLIF(btrim(l.lastro), ''),
                                               'ficha', COALESCE(fref.chave_humana, l.ficha::text)
                                           ))
                                           || coalesce(l.atributos, '{}'::jsonb)
                                           || jsonb_build_object('alvo', t.chave_humana)
                                      ELSE to_jsonb(t.chave_humana)
                                  END
                                  ORDER BY l.posicao NULLS LAST, t.chave_humana
                              ) AS para
                         FROM casa.ligacao l
                         JOIN casa.propriedade p ON p.id = l.propriedade
                         JOIN casa.ficha t ON t.uuid = l.para
                         LEFT JOIN casa.ficha fref ON fref.uuid = l.ficha
                        WHERE l."de" = f.uuid
                        GROUP BY p.slug) y), '{}'::jsonb),
            'chegada', coalesce((
               SELECT jsonb_object_agg(z.slug, z.origens)
                 FROM (SELECT p.slug, jsonb_agg(o.chave_humana ORDER BY l.posicao NULLS LAST, o.chave_humana) AS origens
                         FROM casa.ligacao l
                         JOIN casa.propriedade p ON p.id = l.propriedade
                         JOIN casa.ficha o ON o.uuid = l."de"
                        WHERE l.para = f.uuid
                        GROUP BY p.slug) z), '{}'::jsonb)
         ),
"""

SQL_FICHA_INTEIRA = "SELECT jsonb_build_object(\n" + _SQL_DADOS_FICHA + _SQL_BLOCO_LIGACOES + _SQL_DECLARACAO_E_FROM
SQL_FICHA_SEM_LIGACOES = "SELECT jsonb_build_object(\n" + _SQL_DADOS_FICHA + _SQL_DECLARACAO_E_FROM

_MARCADORES = re.compile(r"<[^<>/]+>(?:[/-]<[^<>/]+>)*")
_SEGMENTO = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


class Consulta(Protocol):
    def consultar(self, sql: str, *parametros: Any) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class Ficha:
    uuid: str
    chave: str
    classe: str
    classe_uuid: str

    @property
    def e_classe(self) -> bool:
        return self.classe == CLASSE_DAS_CLASSES

    @property
    def chave_lida(self) -> str:
        return f"{CLASSE_DAS_CLASSES}:{self.chave}" if self.e_classe else self.chave


@dataclass(frozen=True)
class Alvo:
    ficha: Ficha
    caminho: Path | None
    documento: str | None
    motivo: str


def ficha(retrato_con: Consulta, chave: str) -> Ficha | None:
    linhas = retrato_con.consultar(SQL_FICHA, chave)
    return Ficha(**linhas[0]) if linhas else None


def ficha_da_chave(retrato_con: Consulta, chave: str) -> Ficha | None:
    """Resolve ficha pela chave humana exata ou `<classe>:` / `shape:<classe>`."""
    achada = ficha(retrato_con, chave)
    if achada is not None:
        return achada
    candidata = None
    if chave.endswith(":") and ":" not in chave[:-1]:
        candidata = chave[:-1]
    elif chave.startswith(f"{CLASSE_DAS_CLASSES}:"):
        candidata = chave[len(CLASSE_DAS_CLASSES) + 1 :]
    if not candidata:
        return None
    achada = ficha(retrato_con, candidata)
    return achada if achada is not None and achada.e_classe else None


def caminho_do_molde(molde: str, f: Ficha) -> tuple[str | None, str]:
    """Monta o caminho relativo à casa servida a partir do molde da classe."""
    m = molde.split(",", 1)[0].strip()
    if not m.endswith(".md") or "<" not in m:
        return None, "molde-sem-arquivo"
    fixo = m[: m.index("<")]
    resto = m[len(fixo) : -len(".md")]
    if not fixo.endswith(f"/{f.classe}/") or not _MARCADORES.fullmatch(resto):
        return None, "molde-nao-entendido"
    slug = f.chave.split(":", 1)[1] if ":" in f.chave else f.chave
    partes = slug.split(":")
    if not all(_SEGMENTO.fullmatch(p) and ".." not in p for p in partes):
        return None, "chave-fora-do-molde"
    if len(partes) != resto.count("/") + 1:
        return None, "chave-nao-cabe-no-molde"
    return fixo + "/".join(partes) + ".md", "molde"


def _molde_da_classe(linhas: list[dict[str, Any]]) -> tuple[str | None, str]:
    golden = [ln for ln in linhas if ln["fonte"] == "golden"]
    referencia = [ln for ln in linhas if ln["fonte"] == "referencia"]
    for ln in golden:
        if ln["tipo"] == "casa":
            return str(ln["endereco"]), "golden"
    for ln in referencia:
        return str(ln["endereco"]), "referencia"
    if golden:
        return None, f"golden-de-tipo-{golden[0]['tipo']}"
    return None, "classe-sem-documento"


def casa_na_release(release: Path) -> Path:
    return Path(release) / "current" / "casa"


def resolver(retrato_con: Consulta, f: Ficha, release: Path) -> Alvo:
    """Resolve o arquivo na morada git da casa ou indica retorno de ficha inteira."""
    linhas = retrato_con.consultar(SQL_MOLDE, f.classe_uuid)
    molde, fonte = _molde_da_classe(linhas)
    if molde is None:
        return Alvo(f, None, None, fonte)
    estrutura = [ln for ln in linhas if ln["fonte"] == "estrutura"]
    morada = estrutura[0]["endereco"] if estrutura else MORADA_LIDA
    if morada != MORADA_LIDA:
        return Alvo(f, None, None, f"morada-{morada}-nao-lida")
    rel, motivo = caminho_do_molde(molde, f)
    if rel is None:
        return Alvo(f, None, None, motivo)
    base = casa_na_release(release)
    alvo = base / rel
    base_real = os.path.realpath(base)
    if not os.path.realpath(alvo).startswith(base_real.rstrip(os.sep) + os.sep):
        return Alvo(f, None, None, "caminho-fora-da-morada")
    if not alvo.is_file():
        return Alvo(f, None, rel, "arquivo-ausente-na-release")
    return Alvo(f, alvo, rel, fonte)


def _ordenar_ficha(crua: dict[str, Any], *, com_ligacoes: bool) -> dict[str, Any]:
    dados_brutos = crua.get("dados")
    dados = dict(sorted(dados_brutos.items())) if isinstance(dados_brutos, dict) else {}
    decl_bruta = crua.get("declaracao")
    decl = dict(sorted(decl_bruta.items())) if isinstance(decl_bruta, dict) else decl_bruta
    ordenada: dict[str, Any] = {}
    for ch in ("chave", "classe", "versao", "criada_em"):
        if ch in crua:
            ordenada[ch] = crua[ch]
    ordenada["dados"] = dados
    if com_ligacoes:
        ligs = crua.get("ligacoes") if isinstance(crua.get("ligacoes"), dict) else {}
        saida = ligs.get("saida") if isinstance(ligs.get("saida"), dict) else {}
        chegada = ligs.get("chegada") if isinstance(ligs.get("chegada"), dict) else {}
        ordenada["ligacoes"] = {
            "saida": dict(sorted(saida.items())),
            "chegada": dict(sorted(chegada.items())),
        }
    if "declaracao" in crua:
        ordenada["declaracao"] = decl
    for ch, val in crua.items():
        if ch not in ordenada and (com_ligacoes or ch != "ligacoes"):
            ordenada[ch] = val
    return ordenada


def ficha_inteira(retrato_con: Consulta, f: Ficha, *, com_ligacoes: bool = True) -> dict[str, Any]:
    sql = SQL_FICHA_INTEIRA if com_ligacoes else SQL_FICHA_SEM_LIGACOES
    linhas = retrato_con.consultar(sql, f.uuid)
    if not linhas:
        return {}
    return _ordenar_ficha(dict(linhas[0]["ficha"]), com_ligacoes=com_ligacoes)


@dataclass(frozen=True)
class ColunaFixa:
    """Metadado de uma coluna consultável de `casa.shape` ou `casa.dicionario`."""

    nome: str
    fonte: str
    tipo: str
    classe_alvo: str | None = None
    dicionario_slug: str | None = None


COLUNAS_SHAPE: dict[str, ColunaFixa] = {
    c.nome: c
    for c in (
        ColunaFixa("slug", "shape", "texto"),
        ColunaFixa("rotulo", "shape", "texto"),
        ColunaFixa("iri", "shape", "texto"),
        ColunaFixa("capacidade", "shape", "ficha", classe_alvo="capacidade"),
        ColunaFixa("raiz", "shape", "ficha", classe_alvo="shape"),
        ColunaFixa("instanciavel", "shape", "booleano"),
        ColunaFixa("fechada", "shape", "booleano"),
        ColunaFixa("calculada_de_eventos", "shape", "booleano"),
        ColunaFixa("definicao", "shape", "texto"),
        ColunaFixa("criterio", "shape", "texto"),
        ColunaFixa("porque", "shape", "texto"),
        ColunaFixa("variantes", "shape", "lista"),
        ColunaFixa("resumo", "shape", "texto"),
        ColunaFixa("inicio", "shape", "texto"),
        ColunaFixa("fim", "shape", "texto"),
        ColunaFixa("categoria", "shape", "dicionario", dicionario_slug="categoria"),
        ColunaFixa("estrato", "shape", "dicionario", dicionario_slug="estrato"),
        ColunaFixa("rigidez", "shape", "dicionario", dicionario_slug="rigidez"),
        ColunaFixa("genero", "shape", "dicionario", dicionario_slug="genero-de-prosa"),
        ColunaFixa("genero_referencia", "shape", "dicionario", dicionario_slug="genero-de-prosa"),
        ColunaFixa("densidade", "shape", "dicionario", dicionario_slug="densidade-do-texto"),
    )
}

COLUNAS_DICIONARIO: dict[str, ColunaFixa] = {
    c.nome: c
    for c in (
        ColunaFixa("slug", "dicionario", "texto"),
        ColunaFixa("rotulo", "dicionario", "texto"),
        ColunaFixa("definicao", "dicionario", "texto"),
        ColunaFixa("criterio", "dicionario", "texto"),
        ColunaFixa("capacidade", "dicionario", "ficha", classe_alvo="capacidade"),
        ColunaFixa("disjuntas", "dicionario", "booleano"),
        ColunaFixa("do_framework", "dicionario", "booleano"),
        ColunaFixa("endereco_das_entradas", "dicionario", "texto"),
        ColunaFixa("resumo", "dicionario", "texto"),
        ColunaFixa("estrato", "dicionario", "dicionario", dicionario_slug="estrato"),
    )
}


def colunas_da_classe(slug: str) -> dict[str, ColunaFixa]:
    if slug == "shape":
        return COLUNAS_SHAPE
    if slug == "dicionario":
        return COLUNAS_DICIONARIO
    return {}


@dataclass(frozen=True)
class PredicadoLigacao:
    """Um predicado de ligação pronto para a caminhada por nível."""

    n: int
    propriedade_id: str | None
    sentido: str
    alvos: tuple[str, ...]
    passos: int


@dataclass(frozen=True)
class NoAlcance:
    """Ficha alcançada na caminhada por nível."""

    ficha: str
    nivel: int
    pai: str
    propriedade: str
    posicao: int | None


@dataclass(frozen=True)
class ResultadoNome:
    """Saída de `resolver_nomes`."""

    linhas: list[dict[str, Any]]
    digest: str | None = None


def _falha_versao(detalhe: str) -> Recusa:
    return Recusa(5, "falha-interna", onde="versao-da-classe.yaml", regra=_REGRA_VERSAO, cura=detalhe)


def carregar_eventos_da_versao(release: Path | None = None) -> list[str]:
    """Lê e valida `versao-da-classe.yaml` na release servida."""
    env = os.getenv("PF_VERSAO_CLASSE_YAML")
    arq = Path(env) if env else (release_raiz(release) / "current/conhecimento/ontologia/olaria/versao-da-classe.yaml")
    try:
        dados = yaml.safe_load(arq.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        raise _falha_versao(f"a configuração {arq} não se lê na release") from None
    if not isinstance(dados, dict) or set(dados) != _CHAVES_VERSAO or dados.get("versao") != 1:
        raise _falha_versao("chaves ou versão inválidas em versao-da-classe.yaml")
    fontes = dados.get("fontes")
    if not isinstance(fontes, list) or len(fontes) != len(set(fontes)) or set(fontes) != _FONTES_VERSAO:
        raise _falha_versao("fontes de versao-da-classe.yaml divergem das suportadas pelo leitor")
    if dados.get("casos") != _CASOS_VERSAO or dados.get("mais_recente") != _MAIS_RECENTE_VERSAO:
        raise _falha_versao("casos ou critério mais_recente de versao-da-classe.yaml divergem do leitor")
    eventos = dados.get("eventos")
    if not isinstance(eventos, list) or not eventos or not all(isinstance(e, str) and e.strip() for e in eventos):
        raise _falha_versao("eventos ausentes ou inválidos em versao-da-classe.yaml")
    return list(eventos)


def _sql_arquivo(nome: str) -> str:
    return (_SQL_DIR / nome).read_text(encoding="utf-8")


class SessaoLeitura:
    """Retrato aberto do banco casa com as consultas do catálogo."""

    def __init__(
        self,
        contexto: Mapping[str, Any] | None = None,
        par: tuple[str, str | None] | None = None,
        prazo: float = PRAZO_CHAMADA,
        **opcoes: Any,
    ) -> None:
        conexao = opcoes.get("conexao")
        self._contexto = dict(contexto or {})
        self._par = par
        self._origem: str | None = opcoes.get("origem")
        self._prazo = prazo
        self._conexao_injetada = conexao
        self._con: Any = None
        self._dono_conexao = conexao is None
        self._release: Path | None = opcoes.get("release")

    def __enter__(self) -> Self:
        if self._dono_conexao:
            self._con = Retrato(prazo=self._prazo).__enter__()
        else:
            entrar = getattr(self._conexao_injetada, "__enter__", None)
            self._con = entrar() if entrar is not None else self._conexao_injetada
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        if self._con is not None and hasattr(self._con, "__exit__"):
            self._con.__exit__(exc_type, exc_val, exc_tb)
        self._con = None

    @property
    def sujeito(self) -> str | None:
        val = self._contexto.get("sujeito") or os.getenv("PF_SUJEITO")
        return str(val) if val else None

    def resolver_nomes(self, termos: Sequence[str]) -> ResultadoNome:
        if hasattr(self._con, "resolver_nomes"):
            brutas = self._con.resolver_nomes(list(termos))
        else:
            brutas = self._con.consultar(_sql_arquivo("resolver_nomes.sql"), list(termos))
        por_ord: dict[int, list[dict[str, Any]]] = {}
        for ln in brutas:
            por_ord.setdefault(int(ln["ord"]), []).append(ln)

        digest: str | None = None
        for ln in brutas:
            if "digest" in ln:
                val = ln.get("digest")
                digest = str(val) if val is not None else None
                break

        linhas = [ln for _, grupo in sorted(por_ord.items()) for ln in grupo]
        return ResultadoNome(linhas, digest=digest)

    def digest_universo(self) -> str | None:
        """Calcula o digest `v1:<sha256>` do universo de fichas no retrato atual."""
        if hasattr(self._con, "digest_universo"):
            val = self._con.digest_universo()
            return str(val) if val is not None else None
        linhas = self._con.consultar(SQL_DIGEST_UNIVERSO)
        if not linhas:
            return None
        val = linhas[0].get("digest")
        return str(val) if val is not None else None

    def ficha_da_chave(self, chave: str) -> Ficha | None:
        return ficha_da_chave(self._con, chave)

    def resolver_alvo(self, f: Ficha, raiz: Path) -> Alvo:
        return resolver(self._con, f, raiz)

    def ficha_inteira(self, f: Ficha, *, com_ligacoes: bool = True) -> dict[str, Any]:
        return ficha_inteira(self._con, f, com_ligacoes=com_ligacoes)

    def ler_ficha(self, chave: str, *, com_ligacoes: bool = True) -> dict[str, Any]:
        f = ficha_da_chave(self._con, chave)
        if f is None:
            return {}
        return ficha_inteira(self._con, f, com_ligacoes=com_ligacoes)

    def uuid_da_classe(self, slug: str) -> str | None:
        linhas = self._con.consultar(SQL_UUID_DA_CLASSE, slug)
        return str(linhas[0]["uuid"]) if linhas else None

    def contar_instancias(self, classe_slug: str) -> int | None:
        """Conta instâncias gravadas de `classe_slug`."""
        if hasattr(self._con, "contar_instancias"):
            return int(self._con.contar_instancias(classe_slug))
        linhas = self._con.consultar(SQL_CONTAR_INSTANCIAS, classe_slug)
        if not linhas or "total" not in linhas[0]:
            return None
        return int(linhas[0]["total"])

    def consultar_desenhos(self, termo: str) -> list[dict[str, Any]]:
        """Procura desenhos publicados pelo identificador, endereço ou título normalizado."""
        if hasattr(self._con, "consultar_desenhos"):
            return list(self._con.consultar_desenhos(termo))
        if not isinstance(self._con, Retrato):
            return []
        limpo = termo.strip()
        m_url = _RE_URL_FIGURA_TERMO.fullmatch(limpo)
        if m_url is not None:
            ident = m_url.group(1).lower()
        elif limpo.lower().startswith(("desenho:", "figura:", "diagrama:")):
            ident = limpo.split(":", 1)[1].split("!", 1)[0].strip().lower()
        else:
            ident = limpo.lower()
        return list(self._con.consultar(SQL_CONSULTAR_DESENHOS, ident, limpo))

    def filhas_da_classe_brutas(self, classe_uuid: str) -> list[tuple[str, str]]:
        linhas = self._con.consultar(SQL_FILHAS_DA_CLASSE, classe_uuid)
        return [(str(ln["uuid"]), str(ln["classe"])) for ln in linhas]

    def filhas_da_classe(self, classe_uuid: str) -> list[tuple[str, str]]:
        return self.filhas_da_classe_brutas(classe_uuid)

    def classes_disponiveis(self) -> list[str]:
        linhas = self._con.consultar(SQL_CLASSES_DISPONIVEIS)
        return [str(ln["classe"]) for ln in linhas]

    def classes_com_documento_servido(self) -> dict[str, list[str]]:
        """Toda classe do catálogo, com os endereços dos documentos dela que valem fora da casa."""
        moldes: dict[str, list[str]] = {}
        for ln in self._con.consultar(SQL_CLASSES_COM_DOCUMENTO_SERVIDO):
            enderecos = moldes.setdefault(str(ln["classe"]), [])
            if ln.get("endereco"):
                enderecos.append(str(ln["endereco"]))
        return moldes

    def textos_das_fichas(self, classes: Sequence[str]) -> list[dict[str, Any]]:
        """O texto de cada campo das fichas, das classes e dos dicionários pedidos."""
        return self._con.consultar(_sql_arquivo("textos_das_fichas.sql"), list(classes))

    def candidatos_proximos(self, tokens: Sequence[str]) -> list[dict[str, Any]]:
        """Devolve classes e fichas candidatas para ordenação por proximidade."""
        lista_tokens = [str(t) for t in tokens if str(t).strip()]
        if hasattr(self._con, "candidatos_proximos"):
            brutas = list(self._con.candidatos_proximos(lista_tokens))
        else:
            brutas = self._con.consultar(_sql_arquivo("catalogo_proximidade.sql"), lista_tokens)
        if not brutas:
            return []
        return [ln for ln in brutas if ln.get("classe") and ln.get("chave")]

    def valores_do_dicionario(self, dicionario_slug: str) -> list[dict[str, Any]]:
        linhas = self._con.consultar(SQL_VALORES_DO_DICIONARIO, dicionario_slug)
        return [{"slug": str(ln["slug"]), "rotulo": ln.get("rotulo")} for ln in linhas]

    def catalogo_da_classe(self, classes_uuids: Sequence[str]) -> list[dict[str, Any]]:
        return self._con.consultar(_sql_arquivo("catalogo_da_classe.sql"), list(classes_uuids))

    def universo_das_classes(self, classes_uuids: Sequence[str]) -> list[dict[str, Any]]:
        """Junta ao uuid de cada classe do plano o que o leitor único diz de onde ela mora."""
        lista = [str(u) for u in classes_uuids if u]
        if not lista:
            return []
        slug_por_uuid = {str(ln["uuid"]): str(ln["slug"]) for ln in self._con.consultar(SQL_SLUG_DAS_CLASSES, lista)}
        alcance = {
            str(a["classe"]): a for a in self._con.alcance_das_classes(sorted(set(slug_por_uuid.values())))
        }
        return [{"uuid": uid, **alcance[slug]} for uid, slug in slug_por_uuid.items() if slug in alcance]

    def caminhar_ligacao(self, pred: PredicadoLigacao) -> dict[str, NoAlcance]:
        sql = _sql_arquivo("alcance_nivel.sql")
        visitadas: set[str] = set(pred.alvos)
        fronteira: list[str] = list(pred.alvos)
        alcance: dict[str, NoAlcance] = {}
        for nivel in range(1, pred.passos + 1):
            if not fronteira:
                break
            linhas = self._con.consultar(sql, fronteira, pred.propriedade_id, pred.sentido)
            proxima: list[str] = []
            for ln in linhas:
                f_uid = str(ln["ficha"])
                if f_uid in visitadas:
                    continue
                visitadas.add(f_uid)
                pos = ln.get("posicao")
                alcance[f_uid] = NoAlcance(
                    ficha=f_uid,
                    nivel=nivel,
                    pai=str(ln["pai"]),
                    propriedade=str(ln["propriedade"]),
                    posicao=int(pos) if pos is not None else None,
                )
                proxima.append(f_uid)
            fronteira = proxima
        return alcance

    def _reconstruir_caminhos(
        self,
        alcances: Sequence[dict[str, NoAlcance]],
        uuids_pagina: Sequence[str],
    ) -> dict[str, list[dict[str, str]]]:
        if not alcances or not uuids_pagina:
            return {}
        primario = alcances[0]
        trilhas_uuid: dict[str, list[tuple[str, str, str]]] = {}
        participantes: set[str] = set()
        for f_uid in uuids_pagina:
            if f_uid not in primario:
                continue
            passos: list[tuple[str, str, str]] = []
            atual = f_uid
            while atual in primario:
                no = primario[atual]
                passos.append((no.pai, no.propriedade, no.ficha))
                participantes.add(no.pai)
                participantes.add(no.ficha)
                atual = no.pai
            passos.reverse()
            trilhas_uuid[f_uid] = passos
        if not participantes:
            return {}
        linhas_rastro = self._con.consultar(_sql_arquivo("rastro.sql"), sorted(participantes))
        chaves = {str(ln["uuid"]): str(ln["chave_humana"]) for ln in linhas_rastro}
        return {
            f_uid: [
                {"de": chaves.get(pai, pai), "ligacao": prop, "para": chaves.get(filho, filho)}
                for pai, prop, filho in passos
            ]
            for f_uid, passos in trilhas_uuid.items()
        }

    def consultar_fichas(
        self,
        filtro: Mapping[str, Any],
        cursor: tuple[int, str] | None = None,
        *,
        cursor_ordem: int | None = None,
        cursor_chave: str | None = None,
        tamanho_pagina: int = 50,
    ) -> dict[str, Any]:
        if cursor is not None:
            cursor_ordem, cursor_chave = cursor
        eventos = carregar_eventos_da_versao(self._release)
        classes_uuids: list[str] = list(filtro["classes_uuids"])
        preds_prop: list[dict[str, Any]] = list(filtro.get("propriedades") or [])
        preds_lig: list[PredicadoLigacao] = list(filtro.get("ligacoes") or [])
        faltas_lig: list[dict[str, Any]] = list(filtro.get("faltas_ligacao") or [])
        estado: str | None = filtro.get("estado")

        alcances_por_pred: list[dict[str, NoAlcance]] = []
        alcance_json: list[dict[str, Any]] = []
        for pred in preds_lig:
            mapa = self.caminhar_ligacao(pred)
            alcances_por_pred.append(mapa)
            for no in mapa.values():
                alcance_json.append(
                    {
                        "n": pred.n,
                        "ficha": no.ficha,
                        "passos": no.nivel,
                        "posicao": no.posicao,
                    }
                )

        linhas = self._con.consultar(
            _sql_arquivo("consultar_fichas.sql"),
            classes_uuids,
            json.dumps(preds_prop, ensure_ascii=False),
            json.dumps(alcance_json, ensure_ascii=False),
            str(len(preds_lig)),
            estado,
            str(cursor_ordem) if cursor_ordem is not None else None,
            cursor_chave,
            str(tamanho_pagina),
            eventos,
            json.dumps(faltas_lig, ensure_ascii=False),
        )
        if not linhas:
            raise Recusa(
                5,
                "falha-interna",
                onde="consultar_fichas",
                regra="verbo:busca §consultar_fichas",
                cura="consultar_fichas voltou sem linha de cabeçalho",
                proximo="busca consultar --classe shape",
            )

        cab = linhas[0]
        itens_pagina = [ln for ln in linhas if ln.get("chave") is not None]
        itens_pagina.sort(key=lambda r: (int(r["ordem"]), str(r["chave"])))
        caminhos = self._reconstruir_caminhos(alcances_por_pred, [str(ln["uuid"]) for ln in itens_pagina])

        fichas = [
            {
                "uuid": str(ln["uuid"]),
                "ordem": int(ln["ordem"]),
                "chave": str(ln["chave"]),
                "classe": str(ln["classe"]),
                "rotulo": ln.get("rotulo"),
                "estado": ln.get("estado"),
                "caminho": caminhos.get(str(ln["uuid"])),
            }
            for ln in itens_pagina
        ]
        return {
            "total": int(cab.get("total") or 0),
            "antes": int(cab.get("antes") or 0),
            "digest": str(cab.get("digest") or ""),
            "fornada": str(cab["fornada"]) if cab.get("fornada") is not None else None,
            "fichas": fichas,
        }

    def valores_da_propriedade(
        self,
        fonte: str,
        restricoes: Sequence[str],
        coluna: str | None,
        classes_uuids: Sequence[str],
    ) -> list[dict[str, Any]]:
        linhas = self._con.consultar(
            _sql_arquivo("valores_da_propriedade.sql"),
            fonte,
            list(restricoes),
            coluna,
            list(classes_uuids),
        )
        return [{"valor": str(ln["valor"]), "contagem": int(ln["fichas"])} for ln in linhas]

    def ligacoes_opostas(
        self,
        classes_uuids: Sequence[str],
        ligacoes: Sequence[PredicadoLigacao],
    ) -> list[dict[str, Any]]:
        if not ligacoes:
            return []
        if hasattr(self._con, "ligacoes_opostas"):
            linhas = self._con.ligacoes_opostas(list(classes_uuids), list(ligacoes))
        else:
            preds_json = [
                {"propriedade_id": p.propriedade_id, "sentido": p.sentido, "alvos": list(p.alvos)}
                for p in ligacoes
            ]
            linhas = self._con.consultar(
                _sql_arquivo("ligacoes_opostas.sql"),
                list(classes_uuids),
                json.dumps(preds_json, ensure_ascii=False),
            )
        return [
            {
                "propriedade": str(ln["propriedade"]),
                "sentido": str(ln["sentido"]),
                "alvo": str(ln["alvo"]),
                "contagem": int(ln["fichas"]),
            }
            for ln in linhas
            if int(ln.get("fichas") or 0) > 0
        ]


def retrato(
    contexto: Mapping[str, Any] | None = None,
    par: tuple[str, str | None] | None = None,
    prazo: float = PRAZO_CHAMADA,
    **opcoes: Any,
) -> SessaoLeitura:
    """Abre um retrato de leitura do banco casa para uma chamada do verbo."""
    return SessaoLeitura(contexto, par, prazo, **opcoes)
