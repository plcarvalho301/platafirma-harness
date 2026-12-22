"""esteira_release — predicados do gabarito da release (RL1 a RL6, card #4503).

Implementa os seis detectores mecânicos nomeados em `gabarito:release`:
- RL1: REVISAO_FORA_DA_MAIN
- RL2: ARVORE_SEM_TRES_SINS
- RL3: PARTE_SEM_DIGEST_OU_HASH
- RL4: STACK_SEM_VOLTA_OU_CONFINAMENTO
- RL5: MIGRACAO_SEM_SIM_DO_DONO
- RL6: STACK_SEM_TESTE (com suporte à catraca para stack sem primeira ficha)
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from .esteira import (
    AchadoEsteira,
    ContextoGuarda,
    Indeterminado,
    LeitorFicharioEsteira,
    PredicadoEsteira,
    RetornoPredicado,
)

_GUARDAS_OBRIGATORIAS = ("admissao", "sincronizacao", "subida")
_ACENTOS = str.maketrans("áàâãéêíóôõúçÁÀÂÃÉÊÍÓÔÕÚÇ", "aaaaeeioooucAAAAEEIOOOUC")
_TIPOS_TESTE_FALLBACK = frozenset({"caminho-que-funciona", "falha-desenhada"})
_PASTAS_FORA = frozenset(
    {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache", "build", "dist"}
)
_EXTS_CODIGO = frozenset({".py", ".sh", ".bash", ".js", ".ts", ".tsx", ".sql"})

_RE_SECAO_FAMILIAS = re.compile(
    r"^##\s+Fam[ií]lias\s+sujeitas\s+aos\s+tr[eê]s\s+vereditos\s+da\s+esteira\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_RE_PROXIMA_SECAO = re.compile(r"^##\s+", re.MULTILINE)
_RE_FAMILIA_ITEM = re.compile(r"^\s*-\s*`([a-z0-9][a-z0-9_-]*)`")
_RE_DIGEST_SHA256 = re.compile(r"^(?:sha256:)?[0-9a-f]{64}$")

_RE_DROP_COL = re.compile(
    r"\bALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?([a-zA-Z_][\w.\"]*)\s+DROP\s+(?:COLUMN\s+)?(?:IF\s+EXISTS\s+)?([a-zA-Z_][\w\"]*)",
    re.IGNORECASE,
)
_RE_DROP_TABLE = re.compile(r"\bDROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?([a-zA-Z_][\w.\"]*)", re.IGNORECASE)
_RE_RENAME_COL = re.compile(
    r"\bALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?([a-zA-Z_][\w.\"]*)\s+RENAME\s+(?:COLUMN\s+)?([a-zA-Z_][\w\"]*)\s+TO\s+([a-zA-Z_][\w\"]*)",
    re.IGNORECASE,
)
_RE_RENAME_TABLE = re.compile(
    r"\bALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?([a-zA-Z_][\w.\"]*)\s+RENAME\s+TO\s+([a-zA-Z_][\w.\"]*)",
    re.IGNORECASE,
)
_RE_ADD_COL = re.compile(
    r"^\s*ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?[a-zA-Z_][\w.\"]*\s+ADD\s+(?:COLUMN\s+)?(?:IF\s+NOT\s+EXISTS\s+)?(.+)$",
    re.IGNORECASE | re.DOTALL,
)
_RE_CREATE_TABLE = re.compile(r"^\s*CREATE\s+TABLE\b", re.IGNORECASE)
_RE_CREATE_INDEX = re.compile(r"^\s*CREATE\s+(?:UNIQUE\s+)?INDEX\b", re.IGNORECASE)
_RE_COMMENT_ON = re.compile(r"^\s*COMMENT\s+ON\b", re.IGNORECASE)
_RE_COMENTARIO_SQL = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
_RE_DATA_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MIN_PARTES_RELEASE = 2


def _norm(texto: str) -> str:
    return texto.strip().translate(_ACENTOS).lower()


def familias_da_esteira(corpo_gabarito: str) -> frozenset[str]:
    """Lê a lista de famílias sujeitas aos três vereditos direto do corpo do gabarito."""
    match = _RE_SECAO_FAMILIAS.search(corpo_gabarito)
    if not match:
        return frozenset()
    resto = corpo_gabarito[match.end() :]
    proxima = _RE_PROXIMA_SECAO.search(resto)
    secao = resto[: proxima.start()] if proxima else resto
    familias = [m.group(1) for ln in secao.splitlines() if (m := _RE_FAMILIA_ITEM.match(ln))]
    return frozenset(familias)


def _stack_do_contexto(ctx: ContextoGuarda) -> str:
    alvo = ctx.alvo.strip()
    if alvo.startswith("release:"):
        partes = alvo.split(":")
        return f"stack:{partes[1]}" if len(partes) >= _MIN_PARTES_RELEASE and partes[1] else ""
    if alvo.startswith("stack:"):
        return alvo
    return f"stack:{alvo}" if alvo else ""


# ------------------------------------------------------------------ RL1


def revisao_fora_da_main(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """RL1: o `sha` da release não pertence à linhagem da `main` do repositório da família."""
    if ctx.git is None or not ctx.sha:
        return Indeterminado("git ou sha da release indisponível")
    ref_main = ctx.sha_main or "main"
    if not ctx.git.e_ancestral(ctx.sha, ref_main):
        return [
            AchadoEsteira(
                ctx.alvo or ctx.sha[:12],
                1,
                f"revisão {ctx.sha[:12]} não pertence à linhagem de '{ref_main}'",
            )
        ]
    return []


# ------------------------------------------------------------------ RL2


def _guarda_do_registro(reg: Mapping[str, Any]) -> str:
    bruto = _norm(str(reg.get("guarda") or reg.get("regua") or reg.get("quesito") or ""))
    for nome in _GUARDAS_OBRIGATORIAS:
        if nome in bruto:
            return nome
    return bruto


def _veredito_vale(veredito: Mapping[str, Any], hoje: date) -> bool:
    resultado = _norm(str(veredito.get("resultado") or ""))
    if resultado == "sim":
        return True
    if resultado in ("nao-sei", "nao-sei-na-catraca"):
        marca = bool(veredito.get("marca_catraca")) or resultado == "nao-sei-na-catraca"
        data_raw = str(veredito.get("data_fim") or "").strip()
        if not marca or not _RE_DATA_ISO.fullmatch(data_raw):
            return False
        return hoje <= date.fromisoformat(data_raw)
    return False


def _escape_vale(decisao: Mapping[str, Any], guarda: str) -> bool:
    tipo = _norm(str(decisao.get("tipo") or decisao.get("decisao") or decisao.get("resultado") or ""))
    if tipo not in ("escape", "escape-do-dono"):
        return False
    alvo_guarda = _guarda_do_registro(decisao)
    return not alvo_guarda or alvo_guarda == guarda


def arvore_sem_tres_sins(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """RL2: em família listada no gabarito, exige passe (ou escape) na admissão, sincronização e subida."""
    if ctx.familia not in familias_da_esteira(ctx.corpo_gabarito):
        return []
    if ctx.fichario is None or not ctx.sha:
        return Indeterminado("fichário ou revisão indisponíveis")

    vereditos = list(ctx.fichario.vereditos(ctx.familia, ctx.sha))
    decisoes = list(ctx.fichario.decisoes_do_dono(ctx.familia, ctx.sha))

    achados: list[AchadoEsteira] = []
    alvo = ctx.alvo or f"{ctx.familia}@{ctx.sha[:12]}"
    for guarda in _GUARDAS_OBRIGATORIAS:
        tem_passe = any(_guarda_do_registro(v) == guarda and _veredito_vale(v, ctx.hoje) for v in vereditos)
        tem_escape = any(_escape_vale(d, guarda) for d in decisoes)
        if not tem_passe and not tem_escape:
            achados.append(
                AchadoEsteira(
                    alvo,
                    1,
                    f"falta passe favorável ou escape do dono na guarda '{guarda}'",
                )
            )
    return achados


# ------------------------------------------------------------------ RL3


def _checar_pipeline_compilado(arq: Path, rel: str) -> list[AchadoEsteira]:
    try:
        dados = yaml.safe_load(arq.read_text(encoding="utf-8", errors="replace"))
    except (OSError, yaml.YAMLError) as exc:
        return [AchadoEsteira(rel, 1, f"artefato de pipeline inválido: {exc}")]
    proc = dados.get("procedencia") if isinstance(dados, Mapping) else None
    digest = str(proc.get("digest") or "").strip() if isinstance(proc, Mapping) else ""
    if not _RE_DIGEST_SHA256.fullmatch(digest):
        return [AchadoEsteira(rel, 1, "artefato compilado de pipeline sem procedencia.digest válido")]
    return []


def _checar_registro_verbo(arq: Path, rel: str) -> list[AchadoEsteira]:
    try:
        dados = yaml.safe_load(arq.read_text(encoding="utf-8", errors="replace"))
    except (OSError, yaml.YAMLError) as exc:
        return [AchadoEsteira(rel, 1, f"registro de verbo inválido: {exc}")]
    if not isinstance(dados, Mapping) or not dados:
        return [AchadoEsteira(rel, 1, "registro de verbo vazio ou fora de estrutura de mapeamento")]
    return []


def _checar_arquivo_rl3(arq: Path, rel: str) -> list[AchadoEsteira]:
    nome = arq.name
    if rel.startswith("registro/pipelines/") and "/fontes/" not in rel and nome.endswith((".yaml", ".yml")):
        return _checar_pipeline_compilado(arq, rel)
    if rel.startswith("registro/verbos/") and nome.endswith((".yaml", ".yml")):
        return _checar_registro_verbo(arq, rel)
    return []


def parte_sem_digest_ou_hash(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """RL3: artefato compilado de pipeline sem digest ou registro de verbo inválido."""
    if ctx.raiz is None:
        return Indeterminado("árvore da release indisponível")

    achados: list[AchadoEsteira] = []
    for dirpath, dirs, nomes in os.walk(ctx.raiz):
        dirs[:] = sorted(d for d in dirs if d not in _PASTAS_FORA)
        pasta = Path(dirpath)
        for nome in sorted(nomes):
            arq = pasta / nome
            rel = arq.relative_to(ctx.raiz).as_posix()
            achados.extend(_checar_arquivo_rl3(arq, rel))
    return achados


# ------------------------------------------------------------------ RL4


def _stack_declara_volta(ficha: Mapping[str, Any]) -> bool:
    dados = ficha.get("dados") if isinstance(ficha.get("dados"), Mapping) else {}
    for chave in ("volta", "procedimento-de-volta", "reversao"):
        val = dados.get(chave) or ficha.get(chave)
        if isinstance(val, str) and val.strip():
            return True
        if isinstance(val, (list, tuple)) and any(str(x).strip() for x in val):
            return True

    texto = str(ficha.get("texto") or ficha.get("corpo") or ficha.get("documento") or "")
    if texto:
        norm = _norm(texto)
        if "revert" in norm and ("volta" in norm or "main" in norm or "promocao" in norm):
            return True
    return False


def _checar_links_confinados(raiz: Path) -> list[AchadoEsteira]:
    raiz_res = raiz.resolve()
    achados: list[AchadoEsteira] = []
    for dirpath, dirs, nomes in os.walk(raiz, followlinks=False):
        pasta = Path(dirpath)
        for nome in [*sorted(dirs), *sorted(nomes)]:
            if nome == ".git":
                continue
            entrada = pasta / nome
            if not entrada.is_symlink():
                continue
            destino = Path(os.path.realpath(entrada))
            if not destino.is_relative_to(raiz_res):
                rel = entrada.relative_to(raiz).as_posix()
                achados.append(
                    AchadoEsteira(
                        rel,
                        1,
                        f"link simbólico escapa da raiz servida (-> {destino})",
                    )
                )
        dirs[:] = [d for d in dirs if d != ".git" and not (pasta / d).is_symlink()]
    return achados


def stack_sem_volta_ou_confinamento(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """RL4: stack sem volta por `revert` na ficha ou link simbólico escapando da raiz servida."""
    if ctx.fichario is None or ctx.raiz is None:
        return Indeterminado("fichário ou árvore da release indisponíveis")

    achados: list[AchadoEsteira] = []
    stack_chave = _stack_do_contexto(ctx)
    if not stack_chave:
        achados.append(AchadoEsteira(ctx.alvo or "stack", 1, "stack não identificada no alvo da release"))
    else:
        ficha_stack = ctx.fichario.ficha(stack_chave)
        if ficha_stack is None:
            achados.append(AchadoEsteira(stack_chave, 1, f"ficha da stack '{stack_chave}' não encontrada no catálogo"))
        elif not _stack_declara_volta(ficha_stack):
            achados.append(
                AchadoEsteira(
                    stack_chave,
                    1,
                    f"stack '{stack_chave}' sem procedimento de volta por revert descrito",
                )
            )

    achados.extend(_checar_links_confinados(ctx.raiz))
    return achados


# ------------------------------------------------------------------ RL5


_CAMINHO_REGISTRO_MIGRACOES = Path(__file__).resolve().parents[2] / "registro" / "migracoes.json"


def _caminho_registro_migracoes(ctx: ContextoGuarda) -> Path:
    if ctx.familia == "platafirma-harness" and ctx.raiz is not None:
        candidato = ctx.raiz / "registro" / "migracoes.json"
        if candidato.is_file():
            return candidato
    return _CAMINHO_REGISTRO_MIGRACOES


def _carregar_pastas_migracao(
    familia: str = "",
    *,
    caminho_registro: Path | None = None,
) -> tuple[str, ...]:
    caminho = caminho_registro or _CAMINHO_REGISTRO_MIGRACOES
    dados = json.loads(caminho.read_text(encoding="utf-8"))
    bancos = dados.get("bancos") if isinstance(dados, Mapping) else None
    if not isinstance(bancos, Mapping):
        raise ValueError("registro/migracoes.json sem objeto 'bancos'")
    alvo_familia = familia.strip()
    pastas: set[str] = set()
    for entrada in bancos.values():
        if not isinstance(entrada, Mapping):
            continue
        fam_banco = str(entrada.get("familia") or "").strip()
        if alvo_familia and fam_banco != alvo_familia:
            continue
        pasta = _norm(str(entrada.get("pasta") or "")).strip("/")
        if pasta:
            pastas.add(pasta)
    return tuple(sorted(pastas))


def _pastas_migracao_padrao(familia: str = "") -> tuple[str, ...]:
    try:
        return _carregar_pastas_migracao(familia)
    except (OSError, ValueError):
        return ()


def _eh_arquivo_migracao(
    rel: str,
    pastas_declaradas: Sequence[str] | None = None,
    *,
    familia: str = "",
) -> bool:
    norm = _norm(rel).lstrip("./")
    if not norm.endswith((".sql", ".py")):
        return False
    if any(tok in norm for tok in ("migra", "alembic/versions", "schema/")):
        return True
    pastas = _pastas_migracao_padrao(familia) if pastas_declaradas is None else pastas_declaradas
    return any(prefixo and norm.startswith(f"{prefixo}/") for prefixo in (_norm(p).strip("/") for p in pastas))


def _tem_sim_do_dono_migracao(decisoes: Sequence[Mapping[str, Any]]) -> bool:
    for dec in decisoes:
        res = _norm(str(dec.get("resultado") or dec.get("decisao") or ""))
        tipo = _norm(str(dec.get("tipo") or dec.get("assunto") or dec.get("escopo") or ""))
        if res == "sim" and (not tipo or "migra" in tipo or "schema" in tipo):
            return True
    return False


def _codigo_anterior_cita(ctx: ContextoGuarda, ident: str, arquivos_codigo: Sequence[str]) -> str | None:
    if ctx.git is None or not ctx.sha_anterior:
        return None
    padrao = re.compile(rf"\b{re.escape(ident.strip('\"').split('.')[-1])}\b")
    for rel in arquivos_codigo:
        texto = ctx.git.conteudo(ctx.sha_anterior, rel)
        if texto and padrao.search(texto):
            return rel
    return None


def _listar_arquivos_codigo(
    raiz: Path | None,
    alterados: Sequence[str],
    pastas_declaradas: Sequence[str] | None = None,
) -> list[str]:
    candidatos: set[str] = {p for p in alterados if not _eh_arquivo_migracao(p, pastas_declaradas)}
    if raiz is not None:
        for dirpath, dirs, nomes in os.walk(raiz):
            dirs[:] = [d for d in dirs if d not in _PASTAS_FORA]
            pasta = Path(dirpath)
            for nome in nomes:
                arq = pasta / nome
                rel = arq.relative_to(raiz).as_posix()
                if arq.suffix.lower() in _EXTS_CODIGO and not _eh_arquivo_migracao(rel, pastas_declaradas):
                    candidatos.add(rel)
    return sorted(candidatos)


def _sentenca_aditiva(sentenca: str) -> bool:
    if _RE_CREATE_TABLE.match(sentenca) or _RE_CREATE_INDEX.match(sentenca) or _RE_COMMENT_ON.match(sentenca):
        return True
    m_add = _RE_ADD_COL.match(sentenca)
    if m_add:
        corpo = m_add.group(1).upper()
        return "NOT NULL" not in corpo or "DEFAULT" in corpo
    return False


def _objetos_removidos_ou_renomeados(sentenca: str) -> list[str]:
    alvos: list[str] = []
    for regex, grupo in (
        (_RE_DROP_COL, 2),
        (_RE_DROP_TABLE, 1),
        (_RE_RENAME_COL, 2),
        (_RE_RENAME_TABLE, 1),
    ):
        for m in regex.finditer(sentenca):
            alvos.append(m.group(grupo).strip('"'))
    return alvos


def _avaliar_migracao_sql(
    ctx: ContextoGuarda,
    mig: str,
    conteudo: str,
    arquivos_codigo: Sequence[str],
) -> tuple[list[AchadoEsteira], bool]:
    """Classifica DDL por expansão-contração: devolve (achados_incompativeis, indeterminado)."""
    limpo = _RE_COMENTARIO_SQL.sub("", conteudo)
    sentencas = [s.strip() for s in limpo.split(";") if s.strip()]
    achados: list[AchadoEsteira] = []
    indeterminado = False

    for sentenca in sentencas:
        removidos = _objetos_removidos_ou_renomeados(sentenca)
        if removidos:
            citou_algum = False
            for ident in removidos:
                arq_ref = _codigo_anterior_cita(ctx, ident, arquivos_codigo)
                if arq_ref:
                    citou_algum = True
                    achados.append(
                        AchadoEsteira(
                            mig,
                            1,
                            f"migração remove ou renomeia '{ident}' citado pelo código anterior ({arq_ref})",
                        )
                    )
            if not citou_algum:
                indeterminado = True
            continue
        if not _sentenca_aditiva(sentenca):
            indeterminado = True

    return achados, indeterminado


def migracao_sem_sim_do_dono(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """RL5: migração de schema sem `sim` do dono gravado ou incompatível com o código anterior."""
    if ctx.git is None or ctx.fichario is None or not ctx.sha:
        return Indeterminado("git, fichário ou revisão indisponíveis")
    if not ctx.sha_anterior:
        return []

    try:
        pastas_declaradas = _carregar_pastas_migracao(
            ctx.familia,
            caminho_registro=_caminho_registro_migracoes(ctx),
        )
    except (OSError, ValueError) as exc:
        return Indeterminado(f"registro/migracoes.json indisponível: {exc}")

    alterados = [Path(p).as_posix() for p in ctx.git.arquivos_alterados(ctx.sha_anterior, ctx.sha)]
    migracoes = [p for p in alterados if _eh_arquivo_migracao(p, pastas_declaradas)]
    if not migracoes:
        return []

    decisoes = ctx.fichario.decisoes_do_dono(ctx.familia, ctx.sha)
    tem_sim = _tem_sim_do_dono_migracao(decisoes)
    arquivos_codigo = _listar_arquivos_codigo(ctx.raiz, alterados, pastas_declaradas)

    achados: list[AchadoEsteira | Indeterminado] = []
    for mig in migracoes:
        if not tem_sim:
            achados.append(AchadoEsteira(mig, 1, "migração de schema sem sim prévio do dono gravado"))
        conteudo = ctx.git.conteudo(ctx.sha, mig)
        if conteudo is None:
            achados.append(Indeterminado(f"conteúdo da migração '{mig}' indisponível em {ctx.sha}"))
            continue
        incomp, indet = _avaliar_migracao_sql(ctx, mig, conteudo, arquivos_codigo)
        achados.extend(incomp)
        if indet and not incomp:
            achados.append(Indeterminado(f"migração '{mig}' não é estritamente aditiva"))

    return achados


# ------------------------------------------------------------------ RL6


def tipos_validos_do_dicionario(fichario: LeitorFicharioEsteira) -> frozenset[str]:
    """Lê os slugs vigentes de `dicionario:tipo-de-teste` no fichário."""
    ficha_dic = fichario.ficha("dicionario:tipo-de-teste")
    if not isinstance(ficha_dic, Mapping):
        return _TIPOS_TESTE_FALLBACK
    dados = ficha_dic.get("dados") if isinstance(ficha_dic.get("dados"), Mapping) else {}
    valores = dados.get("valores") or dados.get("verbetes") or ficha_dic.get("valores") or []
    if isinstance(valores, (list, tuple, set)):
        lidos: set[str] = set()
        for item in valores:
            bruto = item.get("slug") if isinstance(item, Mapping) else item
            slug = _norm(str(bruto or ""))
            if slug:
                lidos.add(slug)
        if lidos:
            return frozenset(lidos)
    return _TIPOS_TESTE_FALLBACK


def _tipos_da_ficha_teste(
    ficha: Mapping[str, Any],
    validos: frozenset[str] | None = None,
) -> set[str]:
    dados = ficha.get("dados") if isinstance(ficha.get("dados"), Mapping) else {}
    bruto = dados.get("tipo-de-teste") or ficha.get("tipo-de-teste") or ficha.get("tipo") or []
    if isinstance(bruto, str):
        itens = {_norm(bruto)} if bruto.strip() else set()
    elif isinstance(bruto, (list, tuple, set)):
        itens = {_norm(str(x)) for x in bruto if str(x).strip()}
    else:
        itens = set()
    return itens & validos if validos is not None else itens


def _sobres_da_ficha_teste(ficha: Mapping[str, Any]) -> set[str]:
    ligs = ficha.get("ligacoes") if isinstance(ficha.get("ligacoes"), Mapping) else {}
    saida = ligs.get("saida") if isinstance(ligs.get("saida"), Mapping) else {}
    bruto = saida.get("trata-de") or saida.get("sobre") or ficha.get("sobre") or []
    if isinstance(bruto, str):
        return {bruto.strip()} if bruto.strip() else set()
    if isinstance(bruto, (list, tuple, set)):
        return {str(x).strip() for x in bruto if str(x).strip()}
    return set()


def _esta_retirada(ficha: Mapping[str, Any]) -> bool:
    return bool(ficha.get("retirada")) or _norm(str(ficha.get("situacao") or "")) == "retirada"


def stack_sem_teste(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """RL6: stack de família listada no gabarito sem ficha de teste vigente."""
    if ctx.familia not in familias_da_esteira(ctx.corpo_gabarito):
        return []
    if ctx.fichario is None:
        return Indeterminado("fichário indisponível")

    stack_chave = _stack_do_contexto(ctx)
    if not stack_chave:
        return Indeterminado("stack não identificada no alvo")

    validos = tipos_validos_do_dicionario(ctx.fichario)
    fichas = ctx.fichario.fichas_de_teste(ctx.familia)
    tem_vigente = False
    ja_teve_retirada = False

    for ficha in fichas:
        if stack_chave not in _sobres_da_ficha_teste(ficha):
            continue
        if not _tipos_da_ficha_teste(ficha, validos):
            continue
        if _esta_retirada(ficha):
            ja_teve_retirada = True
        else:
            tem_vigente = True

    if tem_vigente:
        return []

    rotulo_tipos = " ou ".join(sorted(validos))
    if ja_teve_retirada:
        return [
            AchadoEsteira(
                stack_chave,
                1,
                f"stack '{stack_chave}' perdeu ficha de teste ({rotulo_tipos}; fora da catraca)",
                na_catraca=False,
            )
        ]
    return [
        AchadoEsteira(
            stack_chave,
            1,
            f"stack '{stack_chave}' ainda sem primeira ficha de teste ({rotulo_tipos})",
            na_catraca=True,
        )
    ]


PREDICADOS_RELEASE: dict[str, PredicadoEsteira] = {
    "REVISAO_FORA_DA_MAIN": revisao_fora_da_main,
    "ARVORE_SEM_TRES_SINS": arvore_sem_tres_sins,
    "PARTE_SEM_DIGEST_OU_HASH": parte_sem_digest_ou_hash,
    "STACK_SEM_VOLTA_OU_CONFINAMENTO": stack_sem_volta_ou_confinamento,
    "MIGRACAO_SEM_SIM_DO_DONO": migracao_sem_sim_do_dono,
    "STACK_SEM_TESTE": stack_sem_teste,
}
