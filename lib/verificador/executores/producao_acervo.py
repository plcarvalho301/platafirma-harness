"""producao_acervo — verificadores de produção do acervo e de cópias (story #4761).

Porta os predicados vigentes de `acervo` (§11 predicados 7 e 9, aviso de sem espelho,
pendência §4.2 item 6 e I13) e `copia` (declarações `copia-de:` em `rag/acervo`,
`motor/motor` e espelhos no balde) sem importar `bin/_release/conferir/` e sem criar
checagem nova. Indisponibilidade de Postgres, balde ou conversor servido devolve
saída 5 (`indeterminavel` ou `ErroVerificacaoParcial`), nunca `conforme`.
"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from cliente_io.recusa import Recusa

from ..agregador import agregar_vereditos
from ..emissao import resolver_versao_servico_real
from ..tipos import (
    SERVICO_ACERVO,
    AlvoColhido,
    AlvoVerificado,
    AmbienteVerificacao,
    Apontamento,
    ErroVerificacaoParcial,
    NaoJulgado,
    PedidoVerificacao,
    QuesitoResolvido,
    ReguaCasada,
    ReguaFicha,
    ResultadoJulgamento,
    VereditoEmitido,
    VereditoItem,
)

_REGRA_ACERVO = "ato:verificar §Como o veredito se forma?"
_ROLE_LEITURA = "analise_leitura"
_PGOPTIONS_RO = "-c default_transaction_read_only=on"
_METRICAS_BLOQUEANTES = ("perda", "insercao", "duplicacao")
_MARCACAO_INDEXADA = "transcrita e indexada"
_TIPO_PDF = "pdf"
_MOSTRAR = 5
_VERSAO_FORMATO_BANCOS = 1
_TETO_LISTAGEM = 1000
_HEX = "0123456789abcdef"
_FAIXAS_BALDE = [f"espelho/{c}" for c in _HEX] + [a + b for a in _HEX for b in _HEX]
_RE_UUID = re.compile(r"^[0-9a-f-]{36}$")
_RE_ESPELHO_DIR = re.compile(r"espelho/([0-9a-f]{64})/([0-9a-f]{64})/[^/]+$")
_RE_SOB_ESPELHO = re.compile(r"(?:^|/)espelho/")
_RE_OBJETO_NO_BALDE = re.compile(r"^(?:acervo|pessoal)/[0-9a-f]{64}$")

_PREFIXO_COPIA = "copia-de:"
_SEPARADOR_COPIA = " | "
_CAMPOS_COPIA = (
    "familia",
    "fonte",
    "chave",
    "atributos",
    "repoe",
    "modo",
    "reproduzivel",
    "metodo",
    "insumos",
    "migracao",
)
_SO_SE_REPRODUZIVEL = frozenset({"metodo", "insumos"})
_MODOS_COPIA = frozenset({"materializada", "sob-demanda"})
_SIM_NAO = frozenset({"sim", "nao"})
_PREFIXOS_FOSSIL = ("_backup_", "_mig_", "_fusao_", "_osint")
_FAMILIA_ESPELHO = ("impressao", "texto")
_SUBSTRATOS_COPIA = ("banco", "indice", "balde")
_ONDE_COPIA: Mapping[str, tuple[str, str]] = {
    "banco": ("rag", "acervo"),
    "indice": ("motor", "motor"),
}

_SQL_SERVINDO = """
select coalesce(json_agg(json_build_object(
         'id', i.id::text,
         'tipo', i.metodo -> 'conversao' ->> 'tipo',
         'espelho', i.espelho is not null,
         'fidelidade', i.espelho -> 'sinais' -> 'fidelidade',
         'tem_fidelidade', coalesce((i.espelho -> 'sinais') ? 'fidelidade', false),
         'regua', i.espelho -> 'veredito' ->> 'regua')), '[]'::json)
  from acervo.impressao i where i.estado = 'servindo'
"""

_SQL_TEM_MARCACAO = """
select json_build_object('tem', exists (select 1 from information_schema.columns
 where table_schema = 'acervo' and table_name = 'obra' and column_name = 'marcacao'))
"""

_INDEXADA_POR_COLUNA = f"(o.marcacao = '{_MARCACAO_INDEXADA}')"
_INDEXADA_POR_ESTOQUE = (
    "exists (select 1 from acervo.impressao s where s.obra_id = i.obra_id and s.estado = 'servindo')"
)

_SQL_SELADAS = """
select coalesce(json_agg(json_build_object(
         'id', i.id::text, 'obra', i.obra_id::text, 'titulo', o.titulo,
         'elegiveis', (select count(*) from acervo.trecho t where t.impressao_id = i.id and t.elegivel),
         'indexada', {indexada})), '[]'::json)
  from acervo.impressao i join acervo.obra o on o.id = i.obra_id
 where i.estado = 'em_construcao' and i.espelho is not null
   and exists (select 1 from acervo.trecho t where t.impressao_id = i.id)
"""

_SQL_INDICES = """
select coalesce(json_agg(json_build_object('impressao', x.imp, 'vetores', x.vetores,
                                           'faceta', x.faceta)), '[]'::json)
  from (select i.impressao_id::text as imp,
               max(case when i.granularidade = 'trecho'
                        then (select count(*) from motor.vetor v where v.indice_id = i.id)
                        else 0 end) as vetores,
               bool_or(i.remissao = 'faceta'
                       and exists (select 1 from motor.vetor v where v.indice_id = i.id)) as faceta
          from motor.indice i
         where i.impressao_id = any(array[{ids}]::uuid[])
           and i.estado in ('em_construcao', 'servindo')
         group by i.impressao_id) x
"""

_SQL_I13_RAG = """
select json_build_object(
  'obra', (select coalesce(json_agg(i.id::text), '[]'::json) from acervo.impressao i
            join acervo.obra o on o.id = i.obra_id
           where i.estado = 'aposentada' and o.reparo_em is null),
  'casa', (select coalesce(json_agg(ci.id::text), '[]'::json) from acervo.casa_impressao ci
            join acervo.casa c on c.id = ci.casa_id
           where ci.estado = 'aposentada' and c.retirada_em is null),
  'existentes', (select coalesce(json_agg(x.id), '[]'::json) from (
                   select id::text from acervo.impressao
                   union all select id::text from acervo.casa_impressao) x(id)))
"""

_SQL_I13_MOTOR = """
select coalesce(json_agg(distinct coalesce(i.impressao_id, i.alvo_impressao_id)::text), '[]'::json)
  from motor.indice i
"""

_SQL_TABELAS = """
select coalesce(json_agg(json_build_object(
         'schema', n.nspname, 'tabela', c.relname,
         'comentario', obj_description(c.oid, 'pg_class'),
         'colunas', (select coalesce(json_agg(a.attname order by a.attnum), '[]'::json)
                       from pg_attribute a
                      where a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped))
       order by c.relname), '[]'::json)
  from pg_class c join pg_namespace n on n.oid = c.relnamespace
 where n.nspname = '{schema}' and c.relkind in ('r', 'p', 'm') and not c.relispartition
"""


class _FonteIndisponivel(Exception):
    """Dependência de leitura (Postgres, balde ou conversor servido) indisponível."""


def _harness_raiz() -> Path:
    env_h = (os.environ.get("PF_HARNESS_DIR") or "").strip()
    if env_h and Path(env_h).is_dir():
        return Path(env_h).resolve()
    return Path(__file__).resolve().parents[3]


def _acervo_bin() -> str:
    local = _harness_raiz() / "bin" / "acervo"
    return str(local) if local.is_file() else "acervo"


def _caminho_projecao_bancos() -> Path:
    override = (os.environ.get("PF_REGISTRO_BANCOS") or "").strip()
    if override:
        return Path(override)
    proj = (os.environ.get("PF_PROJECOES_DIR") or "").strip()
    if proj:
        return Path(proj) / "current" / "bancos.json"
    rel = (os.environ.get("PF_RELEASE_RAIZ") or "/opt/platafirma").strip()
    return Path(rel) / "projecoes" / "current" / "bancos.json"


def _carregar_bancos() -> dict[str, tuple[str, str, str]]:
    out: dict[str, tuple[str, str, str]] = {
        "rag": ("rag-extractor-pg", _ROLE_LEITURA, "rag_extractor"),
        "motor": ("motor-pg", _ROLE_LEITURA, "motor"),
    }
    arq = _caminho_projecao_bancos()
    if not arq.is_file():
        return out
    try:
        bruto = json.loads(arq.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return out
    if not isinstance(bruto, Mapping):
        return out
    proc = bruto.get("procedencia")
    if isinstance(proc, Mapping) and proc.get("versao_formato") != _VERSAO_FORMATO_BANCOS:
        raise _FonteIndisponivel(f"versao_formato desconhecida em {arq}")
    dados = bruto.get("bancos") if isinstance(bruto.get("bancos"), Mapping) else bruto
    if isinstance(dados, Mapping):
        for slug, info in dados.items():
            if str(slug).startswith("_") or not isinstance(info, Mapping):
                continue
            ctr = str(info.get("conteiner") or "").strip()
            base = str(info.get("base") or "").strip()
            if ctr and base:
                out[str(slug)] = (ctr, _ROLE_LEITURA, base)
    return out


def _psql_json(
    banco: str,
    sql: str,
    bancos: Mapping[str, tuple[str, str, str]],
    *,
    prazo_s: float = 120.0,
) -> Any:
    if banco not in bancos:
        raise _FonteIndisponivel(f"banco desconhecido na projeção: {banco}")
    ctr, usr, base = bancos[banco]
    env = dict(os.environ)
    env.setdefault("DOCKER_HOST", f"unix:///run/user/{os.getuid()}/docker.sock")
    timeout_s = max(1.0, min(120.0, float(prazo_s)))
    stmt_ms = max(1000, int(timeout_s * 1000))
    try:
        proc = subprocess.run(
            [
                "docker",
                "exec",
                "-e",
                f"PGOPTIONS={_PGOPTIONS_RO} -c statement_timeout={stmt_ms}",
                "-i",
                ctr,
                "psql",
                "-X",
                "-U",
                usr,
                "-d",
                base,
                "-tA",
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                sql,
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout_s,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise _FonteIndisponivel(f"{ctr}: {exc}") from exc
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or f"psql saiu {proc.returncode}").strip().splitlines()
        raise _FonteIndisponivel(f"{ctr}: {msg[0] if msg else proc.returncode}")
    texto = proc.stdout.strip()
    if not texto:
        return None
    try:
        return json.loads(texto)
    except ValueError as exc:
        raise _FonteIndisponivel(f"{ctr}: resposta não é JSON ({texto[:80]!r})") from exc


def _extrair_valor_ast(no: ast.AST, vistos: Mapping[str, Any]) -> Any:
    if isinstance(no, ast.Constant) and isinstance(no.value, int | str):
        return no.value
    if isinstance(no, ast.Name) and no.id in vistos:
        return vistos[no.id]
    if (
        isinstance(no, ast.Call)
        and isinstance(no.func, ast.Name)
        and no.func.id in ("frozenset", "set")
        and len(no.args) == 1
    ):
        no = no.args[0]
    if isinstance(no, ast.Set | ast.Tuple | ast.List):
        itens = [_extrair_valor_ast(e, vistos) for e in no.elts]
        if all(isinstance(i, str) for i in itens):
            return frozenset(itens)
    return None


def _ler_constantes_ast(caminho: Path) -> dict[str, Any]:
    arvore = ast.parse(caminho.read_text(encoding="utf-8"), filename=str(caminho))
    vistos: dict[str, Any] = {}
    for no in arvore.body:
        if isinstance(no, ast.Assign) and len(no.targets) == 1 and isinstance(no.targets[0], ast.Name):
            nome, expr = no.targets[0].id, no.value
        elif isinstance(no, ast.AnnAssign) and isinstance(no.target, ast.Name) and no.value is not None:
            nome, expr = no.target.id, no.value
        else:
            continue
        val = _extrair_valor_ast(expr, vistos)
        if val is not None:
            vistos[nome] = val
    return vistos


def _ler_regua_servida() -> tuple[int, frozenset[str], frozenset[str]]:
    rel = (os.environ.get("PF_RELEASE_RAIZ") or "/opt/platafirma").strip()
    raiz = Path(
        (os.environ.get("PF_CONVERSOR_SERVIDO") or "").strip()
        or str(Path(rel) / "platafirma-conhecimento" / "current" / "conversor" / "conversor")
    )
    try:
        regua = _ler_constantes_ast(raiz / "regua.py")
        contrato = _ler_constantes_ast(raiz / "contrato.py")
    except (OSError, SyntaxError) as exc:
        raise _FonteIndisponivel(f"não li a régua servida em {raiz}: {exc}") from exc
    versao = regua.get("VERSAO_REGUA")
    corpo = regua.get("PAPEL_DE_CORPO")
    classe_a = contrato.get("CLASSE_A_TIPOS")
    if not isinstance(versao, int) or not isinstance(corpo, frozenset) or not isinstance(classe_a, frozenset):
        raise _FonteIndisponivel(
            f"régua servida em {raiz} sem VERSAO_REGUA, PAPEL_DE_CORPO ou CLASSE_A_TIPOS legíveis"
        )
    return versao, corpo, classe_a


def _plano_espelhos_orfaos(*, prazo_s: float = 180.0) -> list[str]:
    try:
        proc = subprocess.run(
            [_acervo_bin(), "apagar", "biblioteca", "espelho", "--json"],
            capture_output=True,
            text=True,
            timeout=max(1.0, min(180.0, float(prazo_s))),
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise _FonteIndisponivel(f"balde: {exc}") from exc
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or f"saiu {proc.returncode}").strip().splitlines()
        raise _FonteIndisponivel(f"balde: {msg[0] if msg else proc.returncode}")
    try:
        plano = json.loads(proc.stdout)
    except ValueError as exc:
        raise _FonteIndisponivel(f"balde: resposta não é JSON ({proc.stdout[:80]!r})") from exc
    if not isinstance(plano, Mapping) or "n" not in plano:
        raise _FonteIndisponivel("balde: plano seco veio sem a contagem (n)")
    listados = [f"{it.get('hex')}/{it.get('digest')}" for it in (plano.get("itens") or [])]
    sobra = max(0, int(plano["n"]) - len(listados))
    return listados + [f"(endereço não listado #{i + 1})" for i in range(sobra)]


def _listar_balde_rest(colecao: str, prefixo: str | None) -> list[dict[str, Any]]:
    raiz = str(_harness_raiz())
    if raiz not in sys.path:
        sys.path.insert(0, raiz)
    try:
        from recuperacao.adaptadores import motor_acervo_rest
        from recuperacao.adaptadores.base import (
            FonteIndisponivel as FonteRestIndisponivel,
        )
    except ImportError as exc:
        raise _FonteIndisponivel(f"balde {colecao}: adaptador REST indisponível ({exc})") from exc
    try:
        return list(motor_acervo_rest.baldes_objetos(colecao, prefixo).get("itens") or [])
    except FonteRestIndisponivel as exc:
        raise _FonteIndisponivel(f"balde {colecao}: {exc}") from exc


def _itens_colecao_balde(colecao: str) -> list[dict[str, Any]]:
    inteiro = _listar_balde_rest(colecao, None)
    if len(inteiro) < _TETO_LISTAGEM:
        return inteiro
    itens: list[dict[str, Any]] = []
    for faixa in _FAIXAS_BALDE:
        parte = _listar_balde_rest(colecao, faixa)
        if len(parte) >= _TETO_LISTAGEM:
            raise _FonteIndisponivel(
                f"balde {colecao}: faixa {faixa!r} atingiu teto ({_TETO_LISTAGEM})"
            )
        itens.extend(parte)
    return itens


_TAM_ID_LONGO = 24


def _resumo_lista(ids: Sequence[str]) -> str:
    mostra = ", ".join(i[:8] if len(i) > _TAM_ID_LONGO else i for i in ids[:_MOSTRAR])
    return mostra + (f" +{len(ids) - _MOSTRAR}" if len(ids) > _MOSTRAR else "")


def _montar_item_acervo(
    alvo_chave: str,
    apontamentos: Sequence[Apontamento],
    regua_casada: ReguaCasada,
) -> VereditoItem:
    tem_bloq = any(a.severidade == "bloqueante" for a in apontamentos)
    return VereditoItem(
        alvo=alvo_chave,
        resultado="nao" if tem_bloq else "sim",
        constatacao="divergente" if tem_bloq else "conforme",
        apontamentos=tuple(apontamentos),
        modo="enquadrou",
        quesito=", ".join(regua_casada.chaves),
        motor=SERVICO_ACERVO,
        versao_servico=resolver_versao_servico_real(),
        versao_regua="+".join(f"{r.chave}@{r.versao}" for r in regua_casada.reguas),
    )


def _classe_impressao(linha: Mapping[str, Any], classe_a: frozenset[str]) -> str | None:
    fid = linha.get("fidelidade") if isinstance(linha.get("fidelidade"), Mapping) else {}
    if fid.get("classe") in ("A", "B", "C"):
        return str(fid["classe"])
    tipo = linha.get("tipo")
    if isinstance(tipo, str) and tipo in classe_a:
        return "A"
    return "B" if tipo == _TIPO_PDF else None


def _bloqueio_classe_a(
    fid: Mapping[str, Any],
    corpo: frozenset[str],
) -> tuple[str, str, int | float] | None:
    for metrica in _METRICAS_BLOQUEANTES:
        por_papel = fid.get(metrica)
        if not isinstance(por_papel, Mapping):
            continue
        for papel, valor in sorted(por_papel.items()):
            if papel in corpo and isinstance(valor, int | float) and valor > 0:
                return metrica, str(papel), valor
    return None


def _avaliar_predicado_7(
    servindo: Sequence[Mapping[str, Any]],
    corpo: frozenset[str],
    classe_a: frozenset[str],
) -> Apontamento | None:
    com = [ln for ln in servindo if ln.get("espelho")]
    sem_fid = [str(ln["id"]) for ln in com if not ln.get("tem_fidelidade")]
    bloqueadas: list[tuple[str, tuple[str, str, int | float]]] = []
    for ln in com:
        fid = ln.get("fidelidade")
        if not isinstance(fid, Mapping) or _classe_impressao(ln, classe_a) != "A":
            continue
        achado = _bloqueio_classe_a(fid, corpo)
        if achado:
            bloqueadas.append((str(ln["id"]), achado))
    partes: list[str] = []
    if sem_fid:
        partes.append(f"{len(sem_fid)} sem sinais.fidelidade ({_resumo_lista(sem_fid)})")
    if bloqueadas:
        ex = "; ".join(f"{i[:8]} {m}={v} em {p}" for i, (m, p, v) in bloqueadas[:_MOSTRAR])
        suf = " …" if len(bloqueadas) > _MOSTRAR else ""
        partes.append(
            f"{len(bloqueadas)} de classe A com perda, inserção ou duplicação em papel de corpo ({ex}{suf})"
        )
    if not partes:
        return None
    return Apontamento(
        item="AC7",
        alvo="acervo:*",
        lugar="acervo.impressao",
        exigencia=f"§11 predicado 7 (de {len(com)} servindo com espelho): {' · '.join(partes)}",
        severidade="bloqueante",
        cura="reextrair as impressões afetadas (§9)",
    )


def _avaliar_predicado_9(
    servindo: Sequence[Mapping[str, Any]],
    versao: int,
) -> Apontamento | None:
    com = [ln for ln in servindo if ln.get("espelho")]
    sem: list[str] = []
    velhas: list[str] = []
    for ln in com:
        regua_val = ln.get("regua")
        if regua_val in (None, ""):
            sem.append(str(ln["id"]))
            continue
        try:
            if int(regua_val) < versao:
                velhas.append(str(ln["id"]))
        except (TypeError, ValueError):
            sem.append(str(ln["id"]))
    partes: list[str] = []
    if sem:
        partes.append(f"{len(sem)} sem veredito ({_resumo_lista(sem)})")
    if velhas:
        partes.append(f"{len(velhas)} julgadas por régua anterior à {versao} ({_resumo_lista(velhas)})")
    if not partes:
        return None
    return Apontamento(
        item="AC9",
        alvo="acervo:*",
        lugar="acervo.impressao",
        exigencia=f"§11 predicado 9 (de {len(com)} servindo com espelho): {' · '.join(partes)}",
        severidade="bloqueante",
        cura="acervo curar biblioteca --rejulgar --lote --apply",
    )


def _avaliar_pendencia_motor(
    ler: Callable[[str, str], Any],
) -> Apontamento | None:
    tem_col = bool((ler("rag", _SQL_TEM_MARCACAO) or {}).get("tem"))
    sql = _SQL_SELADAS.format(indexada=_INDEXADA_POR_COLUNA if tem_col else _INDEXADA_POR_ESTOQUE)
    seladas = ler("rag", sql) or []
    ids = [str(s["id"]) for s in seladas if s.get("indexada") and _RE_UUID.match(str(s.get("id") or ""))]
    indices = ler("motor", _SQL_INDICES.format(ids=", ".join(f"'{i}'" for i in ids))) if ids else []
    por_imp = {x.get("impressao"): x for x in (indices or []) if isinstance(x, Mapping)}

    pendentes = []
    for sel in seladas:
        if not sel.get("indexada"):
            continue
        info = por_imp.get(sel.get("id")) or {}
        eleg = int(sel.get("elegiveis") or 0)
        if not (eleg > 0 and info.get("vetores") == eleg and bool(info.get("faceta"))):
            pendentes.append(sel)

    if not pendentes:
        return None
    regra = "coluna acervo.obra.marcacao" if tem_col else "regra do estoque"
    return Apontamento(
        item="AC4.2",
        alvo="acervo:*",
        lugar="motor.indice",
        exigencia=(
            f"pendência do motor (→ ia): {len(pendentes)} selada(s) de {len(seladas)} "
            f"sem índice aprovado ({regra})"
        ),
        severidade="aviso",
        cura="indexar as seladas pendentes no motor antes de promover",
    )


def _avaliar_i13(
    ler: Callable[[str, str], Any],
    orfaos_balde: Sequence[str],
) -> Apontamento | None:
    rag = ler("rag", _SQL_I13_RAG) or {}
    motor_ids = ler("motor", _SQL_I13_MOTOR) or []
    existentes = set(rag.get("existentes") or [])
    obra = list(rag.get("obra") or [])
    casa = list(rag.get("casa") or [])
    orfaos_motor = sorted(str(i) for i in motor_ids if i and str(i) not in existentes)
    partes: list[str] = []
    if obra:
        partes.append(f"{len(obra)} impressão(ões) aposentada(s) de obra viva ({_resumo_lista(obra)})")
    if casa:
        partes.append(f"{len(casa)} impressão(ões) aposentada(s) de casa viva ({_resumo_lista(casa)})")
    if orfaos_motor:
        partes.append(
            f"{len(orfaos_motor)} índice(s) do motor de impressão inexistente ({_resumo_lista(orfaos_motor)})"
        )
    if orfaos_balde:
        partes.append(f"{len(orfaos_balde)} espelho(s) no balde sem impressão que o reclame")
    if not partes:
        return None
    return Apontamento(
        item="I13",
        alvo="acervo:*",
        lugar="acervo/motor/balde",
        exigencia=f"I13 derivados anteriores após promoção: {' · '.join(partes)}",
        severidade="bloqueante",
        cura="acervo apagar biblioteca espelho --apply (e expurgo de derivados aposentados)",
    )


def _recusa_indisponivel(onde: str, recebido: str, detalhe: str, proximo: str) -> Recusa:
    return Recusa(
        5,
        "indeterminavel",
        onde=onde,
        recebido=recebido,
        regra=_REGRA_ACERVO,
        cura=f"dependência indisponível durante a verificação: {detalhe}",
        proximo=proximo,
    )


def _verificar_acervo(
    regua_casada: ReguaCasada,
    ler: Callable[[str, str], Any],
    *,
    prazo_restante: Callable[[], float] | None = None,
) -> list[VereditoItem]:
    try:
        versao, corpo, classe_a = _ler_regua_servida()
        servindo = ler("rag", _SQL_SERVINDO) or []
        ap_pend = _avaliar_pendencia_motor(ler)
        orfaos = _plano_espelhos_orfaos(
            prazo_s=prazo_restante() if prazo_restante is not None else 180.0
        )
        ap_i13 = _avaliar_i13(ler, orfaos)
    except _FonteIndisponivel as exc:
        raise _recusa_indisponivel("acervo", "acervo:*", str(exc), "acervo verificar acervo") from exc

    apontamentos: list[Apontamento] = []
    ap7 = _avaliar_predicado_7(servindo, corpo, classe_a)
    if ap7 is not None:
        apontamentos.append(ap7)
    ap9 = _avaliar_predicado_9(servindo, versao)
    if ap9 is not None:
        apontamentos.append(ap9)
    sem_espelho = sum(1 for ln in servindo if not ln.get("espelho"))
    if sem_espelho:
        apontamentos.append(
            Apontamento(
                item="AC1",
                alvo="acervo:*",
                lugar="acervo.impressao",
                exigencia=(
                    f"{sem_espelho} de {len(servindo)} servindo sem espelho "
                    "(§11 predicado 1: aviso até o lote inicial)"
                ),
                severidade="aviso",
                cura="espelhar impressões servindo no lote inicial",
            )
        )
    if ap_pend is not None:
        apontamentos.append(ap_pend)
    if ap_i13 is not None:
        apontamentos.append(ap_i13)

    return [_montar_item_acervo("acervo:*", apontamentos, regua_casada)]


def _linha_declaracao_copia(comentario: str | None) -> str | None:
    for linha in (comentario or "").splitlines():
        if linha.startswith(_PREFIXO_COPIA):
            return linha
    return None


def _parsear_declaracao_copia(linha: str) -> tuple[dict[str, str], list[str]]:
    campos: dict[str, str] = {}
    defeitos: list[str] = []
    for parte in linha[len(_PREFIXO_COPIA) :].strip().split(_SEPARADOR_COPIA):
        nome, igual, valor = parte.partition("=")
        nome, valor = nome.strip(), valor.strip()
        if not igual or not nome:
            defeitos.append(f"campo mal formado ({parte.strip()[:40]!r})")
        elif nome not in _CAMPOS_COPIA:
            defeitos.append(f"campo desconhecido ({nome})")
        elif nome in campos:
            defeitos.append(f"campo repetido ({nome})")
        else:
            campos[nome] = valor
    return campos, defeitos


def _defeitos_declaracao_copia(decl: Mapping[str, str], colunas: Sequence[str] | None) -> list[str]:
    out: list[str] = []
    repro = decl.get("reproduzivel")
    for campo in _CAMPOS_COPIA:
        if campo in _SO_SE_REPRODUZIVEL and repro != "sim":
            continue
        if not decl.get(campo):
            out.append(f"sem {campo}")
    if decl.get("modo") and decl["modo"] not in _MODOS_COPIA:
        out.append(f"modo fora da lista ({decl['modo']})")
    if repro and repro not in _SIM_NAO:
        out.append(f"reproduzivel fora da lista ({repro})")
    chave = decl.get("chave")
    if chave and colunas is not None and chave not in colunas:
        out.append(f"a coluna da chave ({chave}) não existe na tabela")
    return out


def _classificar_tabelas_copia(tabelas: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    declaradas: list[tuple[str, dict[str, str]]] = []
    defeituosas: list[tuple[str, list[str]]] = []
    nao: list[str] = []
    for tab in tabelas:
        nome = f"{tab['schema']}.{tab['tabela']}"
        linha = _linha_declaracao_copia(tab.get("comentario"))
        if linha is None:
            nao.append(nome)
            continue
        decl, forma = _parsear_declaracao_copia(linha)
        falhas = forma + _defeitos_declaracao_copia(decl, tab.get("colunas"))
        if falhas:
            defeituosas.append((nome, falhas))
        else:
            declaradas.append((nome, decl))
    return {"declaradas": declaradas, "defeituosas": defeituosas, "nao": nao}


def _item_copia_tabelas(
    substrato: str,
    classif: Mapping[str, Any],
    regua_casada: ReguaCasada,
) -> VereditoItem:
    alvo_chave = f"copia:{substrato}"
    partes: list[str] = []
    if classif["defeituosas"]:
        casos = [f"{n} ({'; '.join(f)})" for n, f in classif["defeituosas"]]
        partes.append(f"{len(casos)} declaração(ões) com defeito: {_resumo_lista(casos)}")
    if classif["nao"]:
        fosseis = [n for n in classif["nao"] if n.split(".", 1)[-1].startswith(_PREFIXOS_FOSSIL)]
        extra = f" — {len(fosseis)} com prefixo de fóssil" if fosseis else ""
        partes.append(f"{len(classif['nao'])} sem declaração: {_resumo_lista(classif['nao'])}{extra}")

    apontamentos: tuple[Apontamento, ...] = ()
    if partes:
        apontamentos = (
            Apontamento(
                item="COP1",
                alvo=alvo_chave,
                lugar=substrato,
                exigencia=" · ".join(partes),
                severidade="bloqueante",
                cura="a cadeira dona declara a tabela com COMMENT copia-de:",
            ),
        )
    return _montar_item_acervo(alvo_chave, apontamentos, regua_casada)


def _item_copia_balde(
    declaradas_banco: Sequence[tuple[str, Mapping[str, str]]],
    regua_casada: ReguaCasada,
    *,
    prazo_restante: Callable[[], float] | None = None,
) -> VereditoItem:
    espelhos: set[tuple[str, str]] = set()
    sem_chave: list[str] = []
    for colecao in ("firma", "pessoal"):
        for item in _itens_colecao_balde(colecao):
            chave = str(item.get("objeto") or "")
            achou = _RE_ESPELHO_DIR.search(chave)
            if achou:
                espelhos.add((achou.group(1), achou.group(2)))
            elif _RE_SOB_ESPELHO.search(chave):
                sem_chave.append(chave)
            elif _RE_OBJETO_NO_BALDE.match(chave):
                continue

    orfaos = _plano_espelhos_orfaos(
        prazo_s=prazo_restante() if prazo_restante is not None else 180.0
    )
    fam, attr = _FAMILIA_ESPELHO
    familia_ok = any(
        d.get("familia") == fam and attr in [x.strip() for x in (d.get("atributos") or "").split(",")]
        for _, d in declaradas_banco
    )
    partes: list[str] = []
    if not familia_ok:
        partes.append(
            f"nenhuma tabela do rag declara a família {fam} com o atributo {attr}: "
            f"os {len(espelhos)} espelho(s) ficam sem declaração"
        )
    if orfaos:
        partes.append(f"{len(orfaos)} espelho(s) que nenhuma impressão reclama: {_resumo_lista(orfaos)}")
    sem_chave_unicos = sorted(set(sem_chave))
    if sem_chave_unicos:
        partes.append(
            f"{len(sem_chave_unicos)} objeto(s) sob espelho/ sem sha e digest: {_resumo_lista(sem_chave_unicos)}"
        )

    apontamentos: tuple[Apontamento, ...] = ()
    if partes:
        apontamentos = (
            Apontamento(
                item="COP2",
                alvo="copia:balde",
                lugar="balde",
                exigencia=" · ".join(partes),
                severidade="bloqueante",
                cura="declare a família no rag ou remova órfãos com acervo apagar biblioteca espelho --apply",
            ),
        )
    return _montar_item_acervo("copia:balde", apontamentos, regua_casada)


def _substratos_pedidos_copia(alvos: Sequence[str]) -> list[str]:
    pedidos: list[str] = []
    for chave in alvos:
        sub = chave.split(":", 1)[1] if ":" in chave else "*"
        if sub == "*":
            for s in _SUBSTRATOS_COPIA:
                if s not in pedidos:
                    pedidos.append(s)
        elif sub not in pedidos:
            pedidos.append(sub)
    return pedidos


def _verificar_copia(
    pedido: PedidoVerificacao,
    regua_casada: ReguaCasada,
    ler: Callable[[str, str], Any],
    *,
    prazo_restante: Callable[[], float] | None = None,
) -> list[VereditoItem]:
    pedidos = _substratos_pedidos_copia(pedido.alvos)
    itens: list[VereditoItem] = []
    classif_banco: dict[str, Any] | None = None

    for sub in ("banco", "indice"):
        precisa = sub in pedidos or (sub == "banco" and "balde" in pedidos)
        if not precisa:
            continue
        banco_slug, schema = _ONDE_COPIA[sub]
        try:
            tabelas = ler(banco_slug, _SQL_TABELAS.format(schema=schema)) or []
        except _FonteIndisponivel as exc:
            recusa = _recusa_indisponivel(
                f"copia:{sub}", f"copia:{sub}", str(exc), f"acervo verificar copia:{sub}"
            )
            if itens:
                raise ErroVerificacaoParcial(recusa, itens) from exc
            raise recusa from exc
        classif = _classificar_tabelas_copia(tabelas)
        if sub == "banco":
            classif_banco = classif
        if sub in pedidos:
            itens.append(_item_copia_tabelas(sub, classif, regua_casada))

    if "balde" in pedidos:
        try:
            decl_banco = (classif_banco or {}).get("declaradas") or []
            itens.append(
                _item_copia_balde(decl_banco, regua_casada, prazo_restante=prazo_restante)
            )
        except _FonteIndisponivel as exc:
            recusa = _recusa_indisponivel(
                "copia:balde", "copia:balde", str(exc), "acervo verificar copia:balde"
            )
            if itens:
                raise ErroVerificacaoParcial(recusa, itens) from exc
            raise recusa from exc

    return itens


def executar_producao_acervo(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    regua_casada: ReguaCasada,
    *,
    ambiente: AmbienteVerificacao,
) -> VereditoEmitido:
    """Executa verificações de produção de `acervo` e `copia` sob saída 0 (ou 5 em indisponibilidade)."""
    try:
        bancos = _carregar_bancos()
    except _FonteIndisponivel as exc:
        raise _recusa_indisponivel(
            "bancos.json", pedido.alvos[0], str(exc), f"acervo verificar {classe_alvo}"
        ) from exc

    limite_mono = time.monotonic() + max(1.0, float(ambiente.prazo_s))

    def _restante() -> float:
        resta = limite_mono - time.monotonic()
        if resta <= 0.0:
            raise _FonteIndisponivel("prazo monotônico esgotado na verificação do acervo")
        return resta

    def _ler(banco: str, sql: str) -> Any:
        return _psql_json(banco, sql, bancos, prazo_s=_restante())

    if classe_alvo == "acervo":
        itens = _verificar_acervo(regua_casada, _ler, prazo_restante=_restante)
    elif classe_alvo == "copia":
        itens = _verificar_copia(pedido, regua_casada, _ler, prazo_restante=_restante)
    else:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="alvo",
            recebido=classe_alvo,
            regra=_REGRA_ACERVO,
            cura=f"executor de produção do acervo não suporta a classe '{classe_alvo}'",
        )

    alvos_verif = tuple(
        AlvoVerificado(
            chave=chave,
            classe=classe_alvo,
            slug=chave.split(":", 1)[1] if ":" in chave else chave,
            versao="producao",
        )
        for chave in pedido.alvos
    )
    return agregar_vereditos(regua_casada, alvos_verif, tuple(itens), ambiente)


class JulgadorProducaoAcervo:
    """Adaptador `JulgadorProtocol` para verificações de produção de acervo e cópia."""

    def __init__(self, ambiente: AmbienteVerificacao) -> None:
        self._ambiente = ambiente

    def julgar(self, quesito: QuesitoResolvido, alvo: AlvoColhido) -> ResultadoJulgamento:
        regua = ReguaFicha(
            chave=quesito.chave,
            forma=quesito.forma,
            sobre=quesito.trata_de,
            contra_o_que=quesito.contra_o_que,
            garantido_por=quesito.apoia_se_em or SERVICO_ACERVO,
            versao=quesito.versao,
            itens=quesito.itens,
        )
        rc = ReguaCasada(
            forma=quesito.forma,
            servico=quesito.apoia_se_em or SERVICO_ACERVO,
            reguas=(regua,),
            contra_o_que=quesito.contra_o_que,
        )
        pedido = PedidoVerificacao(alvos=(alvo.chave_canonica,), reguas=(quesito.chave,))
        emitido = executar_producao_acervo(pedido, alvo.classe, rc, ambiente=self._ambiente)
        abst = ("inconclusivo",) if emitido.resultado == "nao-sei" else ()
        return ResultadoJulgamento(
            servico=emitido.motor or SERVICO_ACERVO,
            versao_servico=resolver_versao_servico_real(),
            apontamentos=emitido.apontamentos,
            nao_julgados=tuple(NaoJulgado(item=nj) for nj in emitido.nao_julgados),
            abstencoes_bloqueantes=abst,
            modo="enquadrou",
            metodo="deterministico",
        )
