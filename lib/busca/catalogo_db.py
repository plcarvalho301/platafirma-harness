"""catalogo_db.py — consultas de catálogo do banco casa para `busca` e `verificador` (card #4515).

Mantém em `stack:verbos` apenas a sessão `REPEATABLE READ READ ONLY` (`Retrato`) e as
consultas SQL do catálogo usadas por `busca consultar`, `busca ler` (modo retrato) e
`verificador`, sem importar módulos de servidor de `platafirma-leitor-escritor`.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, Self

import yaml
from cliente_io import PRAZO_CHAMADA, Recusa, Retrato, release_raiz

_RAIZ_HARNESS = Path(__file__).resolve().parents[2]
_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_SQL_DIR = Path(__file__).resolve().parent / "sql"
_REGRA_AUT = "verbo:busca §O que o verbo faz com o que voltou"
_REGRA_VERSAO = "verbo:busca §A versão da classe"
_PRAZO_ACESSO = 5.0
_TAMANHO_PAR = 2
_SAIDA_DEPENDENCIA = 3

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

_STOPWORDS_REF = frozenset({
    "a", "as", "o", "os", "e", "em", "de", "da", "do", "das", "dos",
    "na", "no", "nas", "nos", "para", "por", "com", "um", "uma", "que",
    "qual", "como", "se", "ao", "aos",
})
_MIN_TOKEN_LEN = 3


def _normalizar_ref(texto: str) -> str:
    sem_acento = "".join(
        ch for ch in unicodedata.normalize("NFD", texto) if unicodedata.category(ch) != "Mn"
    )
    return re.sub(r"\s+", " ", sem_acento.lower()).strip()


def _tokens_significativos_ref(termo: str) -> list[str]:
    norm = _normalizar_ref(termo)
    brutos = re.findall(r"[a-z0-9]+", norm)
    sig = [t for t in brutos if t not in _STOPWORDS_REF and len(t) >= 2]
    return sig if sig else brutos


def _dir_casa_referencias(release: Path | None = None) -> Path | None:
    candidatos: list[Path] = []
    if release is not None:
        candidatos.extend([release / "casa", release / "current" / "casa", release])
    else:
        rel_env = (os.getenv("PLATAFIRMA_RELEASE") or "").strip()
        if rel_env:
            candidatos.append(Path(rel_env) / "casa")
        raiz_env = (os.getenv("PF_RELEASE_RAIZ") or os.getenv("PLATAFIRMA_RELEASE_RAIZ") or "").strip()
        if raiz_env:
            candidatos.append(Path(raiz_env) / "current" / "casa")
        candidatos.append(Path("/opt/platafirma/current/casa"))
    for pasta in candidatos:
        if (pasta / "referencias").is_dir():
            return pasta
    return None


def _pontuar_documento_ref(
    caminho: Path,
    casa_dir: Path,
    chave: str,
    eh_classe: bool,
    frase_norm: str,
    tokens: Sequence[str],
) -> tuple[int, int, str, dict[str, Any]] | None:
    try:
        linhas = caminho.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    rel = caminho.relative_to(casa_dir).as_posix()
    slug = caminho.stem.lower()
    titulo = slug
    for ln in linhas[:15]:
        if ln.startswith("# "):
            titulo = ln[2:].strip()
            break

    titulo_norm = _normalizar_ref(titulo)
    slug_norm = _normalizar_ref(slug.replace("-", " "))
    texto_norm = _normalizar_ref("\n".join(linhas))

    melhor_score = 0
    melhor_linha = 1
    if frase_norm and (frase_norm in titulo_norm or frase_norm == slug_norm):
        melhor_score = 100
        melhor_linha = 1
    else:
        for idx, ln in enumerate(linhas, start=1):
            if ln.startswith("#"):
                h_norm = _normalizar_ref(ln.lstrip("#").strip())
                if frase_norm and frase_norm in h_norm:
                    melhor_score = 95
                    melhor_linha = idx
                    break
                if tokens and all(t in h_norm for t in tokens):
                    if melhor_score < 85:
                        melhor_score = 85
                        melhor_linha = idx
        if melhor_score == 0 and tokens:
            slug_tokens = set(re.findall(r"[a-z0-9]+", slug_norm))
            no_slug = [t for t in tokens if t in slug_tokens]
            restantes = [t for t in tokens if t not in slug_tokens]
            if no_slug and all(t in texto_norm for t in restantes):
                melhor_score = 75
                for idx, ln in enumerate(linhas, start=1):
                    ln_norm = _normalizar_ref(ln)
                    if restantes and any(t in ln_norm for t in restantes):
                        melhor_linha = idx
                        break
            elif frase_norm and len(frase_norm) >= _MIN_TOKEN_LEN and frase_norm in texto_norm:
                melhor_score = 60
                for idx, ln in enumerate(linhas, start=1):
                    if frase_norm in _normalizar_ref(ln):
                        melhor_linha = idx
                        break
            elif len(tokens) >= 2:
                for idx, ln in enumerate(linhas, start=1):
                    ln_norm = _normalizar_ref(ln)
                    if all(t in ln_norm for t in tokens):
                        melhor_score = 45
                        melhor_linha = idx
                        break

    if melhor_score == 0:
        return None
    if eh_classe:
        melhor_score += 10
    ler_cmd = f"busca ler {chave}" if melhor_linha <= 5 else f"busca ler {chave} --linhas {melhor_linha}-"
    return (
        -melhor_score,
        0 if eh_classe else 1,
        chave,
        {
            "chave": chave,
            "endereco": rel,
            "titulo": titulo,
            "linha": melhor_linha,
            "ler": ler_cmd,
        },
    )


def buscar_referencias_na_release(
    termo: str,
    release: Path | None = None,
    *,
    limite: int = 8,
) -> list[dict[str, Any]]:
    """Procura o termo nas referências de classe e de instância da casa servida na release."""
    frase_norm = _normalizar_ref(termo)
    tokens = _tokens_significativos_ref(termo)
    if not frase_norm or not tokens:
        return []
    casa_dir = _dir_casa_referencias(release)
    if casa_dir is None:
        return []

    achados: list[tuple[int, int, str, dict[str, Any]]] = []
    dir_classes = casa_dir / "referencias" / "classes"
    if dir_classes.is_dir():
        for arq in sorted(dir_classes.glob("*.md")):
            item = _pontuar_documento_ref(
                arq, casa_dir, f"referencia:{arq.stem}", True, frase_norm, tokens
            )
            if item is not None:
                achados.append(item)

    dir_inst = casa_dir / "referencias" / "instancias"
    if dir_inst.is_dir():
        for arq in sorted(dir_inst.rglob("*.md")):
            rel_inst = arq.relative_to(dir_inst)
            if len(rel_inst.parts) < 2:
                continue
            cls_nome = rel_inst.parts[0]
            slug = ":".join([*rel_inst.parts[1:-1], arq.stem])
            item = _pontuar_documento_ref(
                arq, casa_dir, f"{cls_nome}:{slug}", False, frase_norm, tokens
            )
            if item is not None:
                achados.append(item)

    achados.sort(key=lambda x: (x[0], x[1], x[2]))
    return [x[3] for x in achados[:limite]]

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
        ColunaFixa("mae", "shape", "ficha", classe_alvo="shape"),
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
        ColunaFixa("relacao_com_mae", "shape", "dicionario", dicionario_slug="tipo-de-relacao"),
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
    """Saída autorizada de `resolver_nomes`."""

    linhas: list[dict[str, Any]]
    ords_negados: frozenset[int]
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


def _interpretar_saida_acesso(unicos: list[str], texto_stdout: str, amostra: str) -> dict[str, bool]:
    try:
        dados = json.loads(texto_stdout)
    except ValueError:
        raise Recusa(
            5, "falha-interna", onde="autorizacao", recebido=amostra,
            regra=_REGRA_AUT, cura="a decisão de acesso devolveu JSON inválido",
        ) from None
    if not isinstance(dados, dict):
        raise Recusa(
            5, "falha-interna", onde="autorizacao", recebido=amostra,
            regra=_REGRA_AUT, cura="a decisão de acesso devolveu formato inesperado",
        )
    if len(unicos) == 1 and "permitido" in dados:
        if dados.get("faltou"):
            raise Recusa(
                5, "falha-interna", onde="autorizacao", recebido=amostra,
                regra=_REGRA_AUT, cura="faltou atributo na projeção do sujeito",
            )
        return {unicos[0]: bool(dados["permitido"])}
    itens = dados.get("itens")
    if not isinstance(itens, list):
        raise Recusa(
            5, "falha-interna", onde="autorizacao", recebido=amostra,
            regra=_REGRA_AUT, cura="a decisão em lote de acesso não trouxe a lista itens",
        )
    mapa: dict[str, bool] = {}
    for it in itens:
        if not isinstance(it, dict) or it.get("faltou"):
            raise Recusa(
                5, "falha-interna", onde="autorizacao", recebido=amostra,
                regra=_REGRA_AUT, cura="faltou atributo na projeção do sujeito",
            )
        rec = str(it.get("recurso") or "")
        if rec.startswith("classe:"):
            mapa[rec.removeprefix("classe:")] = bool(it.get("permitido"))
    if any(s not in mapa for s in unicos):
        raise Recusa(
            5, "falha-interna", onde="autorizacao", recebido=amostra,
            regra=_REGRA_AUT, cura="a decisão em lote não respondeu para todas as classes pedidas",
        )
    return mapa


_PDP_TRAVA = threading.Lock()
_PDP_CACHE: dict[str, Any] = {
    "pdp_chave": None,
    "pdp_mod": None,
    "pol_chave": None,
    "pol_obj": None,
    "suj_chave": None,
    "suj_data": None,
}


def _stat_completo(caminho: Path) -> tuple[str, int, int, int, int, int]:
    st = os.stat(caminho)
    return (str(caminho), st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)


def _limpar_cache_pdp() -> None:
    with _PDP_TRAVA:
        for chave in _PDP_CACHE:
            _PDP_CACHE[chave] = None


def _resolver_politica_dir() -> Path:
    env = (os.getenv("ACESSO_POLITICA_DIR") or "").strip()
    if env:
        return Path(env)
    cur = Path(os.getenv("PF_RELEASE_CURRENT", "/opt/platafirma/current"))
    cand_core = cur / "core" / "acesso"
    if (cand_core / "politica.yaml").is_file():
        return cand_core
    cand_pol = cur / "politica-acesso"
    if (cand_pol / "politica.yaml").is_file():
        return cand_pol
    return cand_core


def _localizar_pdp_py(politica_dir: Path) -> Path:
    cur = Path(os.getenv("PF_RELEASE_CURRENT", "/opt/platafirma/current"))
    for cand in (
        politica_dir / "pdp.py",
        cur / "core" / "acesso" / "pdp.py",
        cur / "politica-acesso" / "pdp.py",
    ):
        if cand.is_file():
            return cand
    return politica_dir / "pdp.py"


def _carregar_pdp_modulo(caminho_pdp: Path) -> Any:
    spec = importlib.util.spec_from_file_location("_pf_harness_catalogo_db_pdp", str(caminho_pdp))
    if spec is None or spec.loader is None:
        raise RuntimeError("não foi possível preparar loader de pdp.py")
    modulo = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = modulo
    try:
        spec.loader.exec_module(modulo)
    except BaseException:
        sys.modules.pop(spec.name, None)
        raise
    return modulo


def _carregar_sujeitos_yaml(suj_path: Path) -> dict[str, Any]:
    bruto = yaml.load(suj_path.read_text(encoding="utf-8"), Loader=_YAML_LOADER)  # noqa: S506 -- CSafeLoader é safe loader em C
    if bruto is not None and not isinstance(bruto, dict):
        raise ValueError("formato inválido em sujeitos.yaml")
    suj_raw = (bruto or {}).get("sujeitos")
    if suj_raw is not None and not isinstance(suj_raw, dict):
        raise ValueError("seção sujeitos inválida")
    return suj_raw or {}


def _obter_estado_pdp(amostra: str) -> tuple[Any, Any, dict[str, Any]]:
    politica_dir = _resolver_politica_dir()
    pdp_path = _localizar_pdp_py(politica_dir)
    pol_path = politica_dir / "politica.yaml"
    suj_path = politica_dir / "sujeitos.yaml"
    try:
        pdp_chave = _stat_completo(pdp_path)
        pol_chave = _stat_completo(pol_path)
        suj_chave = _stat_completo(suj_path)
    except OSError:
        _limpar_cache_pdp()
        raise Recusa(
            3, "banco-indisponivel", onde="autorizacao", recebido=amostra,
            regra=_REGRA_AUT, cura="a política ou projeção de acesso está indisponível",
        ) from None
    with _PDP_TRAVA:
        pdp_mudou = _PDP_CACHE["pdp_chave"] != pdp_chave or _PDP_CACHE["pdp_mod"] is None
        pol_mudou = pdp_mudou or _PDP_CACHE["pol_chave"] != pol_chave or _PDP_CACHE["pol_obj"] is None
        suj_mudou = _PDP_CACHE["suj_chave"] != suj_chave or _PDP_CACHE["suj_data"] is None
        if not (pdp_mudou or pol_mudou or suj_mudou):
            return _PDP_CACHE["pdp_mod"], _PDP_CACHE["pol_obj"], _PDP_CACHE["suj_data"]
        try:
            pdp_mod = _carregar_pdp_modulo(pdp_path) if pdp_mudou else _PDP_CACHE["pdp_mod"]
            pol_obj = pdp_mod.Politica.de_arquivo(pol_path) if pol_mudou else _PDP_CACHE["pol_obj"]
            suj_data = _carregar_sujeitos_yaml(suj_path) if suj_mudou else _PDP_CACHE["suj_data"]
        except Exception:  # noqa: BLE001 -- falha na política ou projeção falha fechado em saída 3
            for chave in _PDP_CACHE:
                _PDP_CACHE[chave] = None
            raise Recusa(
                3, "banco-indisponivel", onde="autorizacao", recebido=amostra,
                regra=_REGRA_AUT, cura="a política ou projeção de acesso está indisponível",
            ) from None
        _PDP_CACHE["pdp_chave"] = pdp_chave
        _PDP_CACHE["pdp_mod"] = pdp_mod
        _PDP_CACHE["pol_chave"] = pol_chave
        _PDP_CACHE["pol_obj"] = pol_obj
        _PDP_CACHE["suj_chave"] = suj_chave
        _PDP_CACHE["suj_data"] = suj_data
        return pdp_mod, pol_obj, suj_data


def _autorizar_classes_em_processo(
    unicos: list[str],
    sujeito: str | None,
    amostra: str,
    prazo_fim: float,
) -> dict[str, bool]:
    quem = (sujeito or os.getenv("PF_SUJEITO") or "").strip()
    if not quem:
        raise Recusa(
            5, "falha-interna", onde="autorizacao", recebido=amostra,
            regra=_REGRA_AUT, cura="sujeito ausente para decisão de acesso",
        )
    pdp_mod, pol, suj_data = _obter_estado_pdp(amostra)
    atrib_raw = suj_data.get(quem)
    atrib = atrib_raw if isinstance(atrib_raw, Mapping) else {}
    suj = pdp_mod.Sujeito(
        id=quem,
        natureza=atrib.get("natureza", "pessoa"),
        papeis=tuple(atrib.get("papeis") or ()),
        dominios=tuple(atrib.get("dominios") or ()),
        temas=tuple(atrib.get("temas") or ()),
        vetos=tuple(atrib.get("vetos") or ()),
        habilitacao=atrib.get("habilitacao", "publico"),
    )
    mapa: dict[str, bool] = {}
    for slug in unicos:
        if time.monotonic() >= prazo_fim:
            raise Recusa(
                5, "prazo-estourado", onde="autorizacao", recebido=amostra,
                regra=_REGRA_AUT, cura="a decisão de acesso excedeu o prazo da chamada",
            )
        ds = [
            pdp_mod.decide(
                suj,
                "ler",
                pdp_mod.Recurso(
                    tipo="classe",
                    id=rid,
                    dominio="plataforma-fichario",
                    tema="-",
                    sigilo="publico",
                ),
                pol,
            )
            for rid in (f"classe:{slug}", slug)
        ]
        neg = [
            x
            for x in ds
            if not x.permitido and (x.regra or "default") != "default" and not x.faltou
        ]
        per = [x for x in ds if x.permitido]
        decisao = neg[0] if neg else (per[0] if per else ds[0])
        if decisao.faltou:
            raise Recusa(
                5, "falha-interna", onde="autorizacao", recebido=amostra,
                regra=_REGRA_AUT, cura="faltou atributo na projeção do sujeito",
            )
        mapa[slug] = bool(decisao.permitido)
    return mapa


def autorizar_classes(
    slugs: Sequence[str],
    sujeito: str | None = None,
    *,
    prazo_restante: float | None = None,
    bin_acesso: Path | None = None,
) -> dict[str, bool]:
    """Decide `(ler, classe:<slug>)` via PDP em processo ou `acesso decidir` quando sobrescrito."""
    unicos = list(dict.fromkeys(str(s) for s in slugs if s))
    if not unicos:
        return {}
    amostra = f"classe:{unicos[0]}" if len(unicos) == 1 else f"classe:{unicos[0]}+{len(unicos) - 1}"
    limite = _PRAZO_ACESSO if prazo_restante is None else prazo_restante
    if limite <= 0:
        raise Recusa(
            5, "prazo-estourado", onde="autorizacao", recebido=amostra,
            regra=_REGRA_AUT, cura="o prazo da chamada acabou antes da autorização",
        )
    if bin_acesso is None and not (os.getenv("PF_ACESSO_BIN") or "").strip():
        return _autorizar_classes_em_processo(unicos, sujeito, amostra, time.monotonic() + limite)
    exe = bin_acesso or Path(os.getenv("PF_ACESSO_BIN") or (_RAIZ_HARNESS / "bin" / "acesso"))
    cmd = [str(exe), "decidir", "ler", *(f"classe:{s}" for s in unicos), "--json"]
    if sujeito:
        cmd.extend(["--sujeito", sujeito])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=limite, check=False)
    except subprocess.TimeoutExpired:
        raise Recusa(
            5, "prazo-estourado", onde="autorizacao", recebido=amostra,
            regra=_REGRA_AUT, cura="a decisão de acesso excedeu o prazo da chamada",
        ) from None
    except OSError:
        raise Recusa(
            3, "banco-indisponivel", onde="autorizacao", recebido=amostra,
            regra=_REGRA_AUT, cura="o executável de acesso não pôde ser chamado",
        ) from None
    if proc.returncode == _SAIDA_DEPENDENCIA:
        raise Recusa(
            3, "banco-indisponivel", onde="autorizacao", recebido=amostra,
            regra=_REGRA_AUT, cura="a política ou projeção de acesso está indisponível",
        )
    if proc.returncode not in (0, 1):
        raise Recusa(
            5, "falha-interna", onde="autorizacao", recebido=amostra,
            regra=_REGRA_AUT, cura="o verbo acesso falhou ao decidir a autorização",
        )
    return _interpretar_saida_acesso(unicos, proc.stdout, amostra)


def autorizar_classe(
    slug: str,
    sujeito: str | None = None,
    *,
    bin_acesso: Path | None = None,
    prazo_restante: float | None = None,
) -> bool:
    return autorizar_classes([slug], sujeito, prazo_restante=prazo_restante, bin_acesso=bin_acesso)[slug]


def _sql_arquivo(nome: str) -> str:
    return (_SQL_DIR / nome).read_text(encoding="utf-8")


class SessaoLeitura:
    """Retrato aberto do banco casa com autorização por classe e consultas do catálogo."""

    def __init__(
        self,
        contexto: Mapping[str, Any] | None = None,
        par: tuple[str, str | None] | None = None,
        prazo: float = PRAZO_CHAMADA,
        **opcoes: Any,
    ) -> None:
        conexao = opcoes.get("conexao")
        autorizador: Callable[[str, str | None], bool] | None = opcoes.get("autorizador")
        self._contexto = dict(contexto or {})
        self._par = par
        self._origem: str | None = opcoes.get("origem")
        self._prazo = prazo
        self._inicio = 0.0
        self._conexao_injetada = conexao
        self._con: Any = None
        self._dono_conexao = conexao is None
        self._autorizador = autorizador
        self._bin_acesso: Path | None = opcoes.get("bin_acesso")
        self._relogio: Callable[[], float] = opcoes.get("relogio") or time.monotonic
        self._release: Path | None = opcoes.get("release")
        self._cache_aut: dict[str, bool] = {}

    def __enter__(self) -> Self:
        self._inicio = self._relogio()
        if self._dono_conexao:
            self._con = Retrato(prazo=self._prazo).__enter__()
        else:
            entrar = getattr(self._conexao_injetada, "__enter__", None)
            self._con = entrar() if entrar is not None else self._conexao_injetada
        try:
            if self._par is not None and len(self._par) == _TAMANHO_PAR and self._par[1]:
                self.exigir_autorizacao(str(self._par[1]))
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        if self._con is not None and hasattr(self._con, "__exit__"):
            self._con.__exit__(exc_type, exc_val, exc_tb)
        self._con = None

    @property
    def sujeito(self) -> str | None:
        val = self._contexto.get("sujeito") or os.getenv("PF_SUJEITO")
        return str(val) if val else None

    def _tempo_restante(self) -> float:
        if self._con is not None and hasattr(self._con, "resta"):
            return float(self._con.resta())
        if self._inicio > 0:
            return self._prazo - (self._relogio() - self._inicio)
        return self._prazo

    def _conferir_prazo(self) -> float:
        resta = self._tempo_restante()
        if resta <= 0:
            raise Recusa(
                5,
                "prazo-estourado",
                onde="autorizacao",
                regra=_REGRA_AUT,
                cura="o prazo da chamada acabou durante a autorização",
                proximo="busca consultar --classe shape",
            )
        return resta

    def autorizar_lote(self, slugs: Sequence[str]) -> dict[str, bool]:
        faltantes = [s for s in dict.fromkeys(str(x) for x in slugs if x) if s not in self._cache_aut]
        if faltantes:
            if self._autorizador is not None:
                for s in faltantes:
                    self._conferir_prazo()
                    self._cache_aut[s] = bool(self._autorizador(s, self.sujeito))
                self._conferir_prazo()
            else:
                decisoes = autorizar_classes(
                    faltantes,
                    self.sujeito,
                    prazo_restante=self._conferir_prazo(),
                    bin_acesso=self._bin_acesso,
                )
                self._conferir_prazo()
                self._cache_aut.update(decisoes)
        return {str(s): self._cache_aut[str(s)] for s in slugs if s}

    def autorizar(self, classe_slug: str) -> bool:
        return self.autorizar_lote([classe_slug])[classe_slug]

    def exigir_autorizacao(self, classe_slug: str) -> None:
        if not self.autorizar(classe_slug):
            raise Recusa(
                4,
                "acesso-negado",
                onde="classe",
                recebido=classe_slug,
                regra=_REGRA_AUT,
                cura=f"acesso negado para ler a classe {classe_slug}",
                proximo="busca consultar --classe shape",
            )

    def resolver_nomes(self, termos: Sequence[str]) -> ResultadoNome:
        if hasattr(self._con, "resolver_nomes"):
            brutas = self._con.resolver_nomes(list(termos))
        else:
            brutas = self._con.consultar(_sql_arquivo("resolver_nomes.sql"), list(termos))
        por_ord: dict[int, list[dict[str, Any]]] = {}
        todas_classes: list[str] = []
        for ln in brutas:
            por_ord.setdefault(int(ln["ord"]), []).append(ln)
            if ln.get("chave") and ln.get("classe"):
                todas_classes.append(str(ln["classe"]))
        if todas_classes:
            self.autorizar_lote(todas_classes)

        digest: str | None = None
        for ln in brutas:
            if "digest" in ln:
                val = ln.get("digest")
                digest = str(val) if val is not None else None
                break

        filtradas: list[dict[str, Any]] = []
        negados: set[int] = set()
        for ord_n, grupo in sorted(por_ord.items()):
            com_chave = [ln for ln in grupo if ln.get("chave")]
            if not com_chave:
                filtradas.extend(grupo)
                continue
            autorizadas = [ln for ln in com_chave if self.autorizar(str(ln["classe"]))]
            if not autorizadas:
                negados.add(ord_n)
                base = dict(com_chave[0])
                filtradas.append(
                    {
                        "ord": ord_n,
                        "norm": base.get("norm") or "",
                        "passo": None,
                        "chave": None,
                        "classe": None,
                        "e_classe": None,
                        "rotulo": None,
                        "definicao": None,
                    }
                )
            else:
                filtradas.extend(autorizadas)
        return ResultadoNome(filtradas, frozenset(negados), digest=digest)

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
        f = ficha_da_chave(self._con, chave)
        if f is None:
            return None
        if not self.autorizar(f.classe):
            raise Recusa(
                4,
                "acesso-negado",
                onde="chave",
                recebido=chave,
                regra=_REGRA_AUT,
                cura=f"acesso negado para ler fichas da classe {f.classe}",
                proximo="busca consultar --classe shape",
            )
        return f

    def resolver_alvo(self, f: Ficha, raiz: Path) -> Alvo:
        return resolver(self._con, f, raiz)

    def ficha_inteira(self, f: Ficha, *, com_ligacoes: bool = True) -> dict[str, Any]:
        return ficha_inteira(self._con, f, com_ligacoes=com_ligacoes)

    def ler_ficha(self, chave: str, *, com_ligacoes: bool = True) -> dict[str, Any]:
        f = ficha_da_chave(self._con, chave)
        if f is None:
            return {}
        self.exigir_autorizacao(f.classe)
        return ficha_inteira(self._con, f, com_ligacoes=com_ligacoes)

    def uuid_da_classe(self, slug: str) -> str | None:
        linhas = self._con.consultar(SQL_UUID_DA_CLASSE, slug)
        return str(linhas[0]["uuid"]) if linhas else None

    def contar_instancias(self, classe_slug: str) -> int | None:
        """Conta instâncias gravadas de `classe_slug`, respeitando autorização da classe."""
        if not self.autorizar(classe_slug):
            return None
        if hasattr(self._con, "contar_instancias"):
            return int(self._con.contar_instancias(classe_slug))
        linhas = self._con.consultar(SQL_CONTAR_INSTANCIAS, classe_slug)
        if not linhas or "total" not in linhas[0]:
            return None
        return int(linhas[0]["total"])

    def filhas_da_classe_brutas(self, classe_uuid: str) -> list[tuple[str, str]]:
        linhas = self._con.consultar(SQL_FILHAS_DA_CLASSE, classe_uuid)
        return [(str(ln["uuid"]), str(ln["classe"])) for ln in linhas]

    def filhas_da_classe(self, classe_uuid: str) -> list[tuple[str, str]]:
        pares = self.filhas_da_classe_brutas(classe_uuid)
        self.autorizar_lote([slug for _, slug in pares])
        return [(uid, slug) for uid, slug in pares if self.autorizar(slug)]

    def classes_disponiveis(self) -> list[str]:
        linhas = self._con.consultar(SQL_CLASSES_DISPONIVEIS)
        slugs = [str(ln["classe"]) for ln in linhas]
        self.autorizar_lote(slugs)
        return [s for s in slugs if self.autorizar(s)]

    def candidatos_proximos(self, tokens: Sequence[str]) -> list[dict[str, Any]]:
        """Devolve classes e fichas candidatas autorizadas para ordenação por proximidade (DT 1554)."""
        lista_tokens = [str(t) for t in tokens if str(t).strip()]
        if hasattr(self._con, "candidatos_proximos"):
            brutas = list(self._con.candidatos_proximos(lista_tokens))
        else:
            brutas = self._con.consultar(_sql_arquivo("catalogo_proximidade.sql"), lista_tokens)
        if not brutas:
            return []
        slugs_aut: list[str] = []
        for ln in brutas:
            cls = str(ln.get("classe") or "")
            if cls:
                slugs_aut.append(cls)
            if ln.get("e_classe") and ln.get("chave"):
                slugs_aut.append(str(ln["chave"]))
        if slugs_aut:
            self.autorizar_lote(slugs_aut)
        autorizadas: list[dict[str, Any]] = []
        for ln in brutas:
            cls = str(ln.get("classe") or "")
            chave = str(ln.get("chave") or "")
            if not chave or not cls:
                continue
            if ln.get("e_classe"):
                if self.autorizar(cls) and self.autorizar(chave):
                    autorizadas.append(ln)
            elif self.autorizar(cls):
                autorizadas.append(ln)
        return autorizadas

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
