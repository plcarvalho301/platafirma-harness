"""Triagem de candidatos e carga inicial somente-leitura a partir do banco velho congelado."""
from __future__ import annotations

import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

_RAIZ = Path(__file__).resolve().parents[2]
_LIB = _RAIZ / "lib"
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

from cliente_io.recusa import Recusa

from tesauro_novo_conceito import (
    REGRA_TESAURO,
    FlagsAnalisadas,
    analisar_args,
    resolver_autor,
    validar_codigo,
)
from tesauro_novo_db import (
    SAIDA_FORMA,
    SAIDA_REGRA,
    OpcoesExecucao,
    executar_json,
)

ORIGENS_CANDIDATO = frozenset({"obra", "chapeu", "busca", "tesauro_velho"})
DESTINOS_ADMISSAO = frozenset({"conceito", "variante"})
FONTES_INGESTAO = frozenset({"tesauro_velho", "indicacoes", "ambos"})
_LIMITE_AMOSTRA = 20
_LIMITE_LISTA_PADRAO = 200

_SQL_LER_CANDIDATO = """
WITH params AS (
    SELECT convert_from(decode(:'pf_payload', 'base64'), 'UTF8')::jsonb AS p
)
SELECT COALESCE(
    (
        SELECT to_jsonb(c)
          FROM params
          JOIN tesauro.candidato c ON c.id = (params.p->>'id')::bigint
         LIMIT 1
    ),
    'null'::jsonb
)::text;
"""

_SQL_LISTAR_CANDIDATOS = """
WITH params AS (
    SELECT convert_from(decode(:'pf_payload', 'base64'), 'UTF8')::jsonb AS p
),
base AS (
    SELECT c.*
      FROM params, tesauro.candidato c
     WHERE (params.p->>'destino' IS NULL OR c.destino = params.p->>'destino')
       AND (params.p->>'origem' IS NULL OR c.origem = params.p->>'origem')
       AND (
           params.p->>'termo' IS NULL
           OR lower(c.termo) LIKE '%' || lower(params.p->>'termo') || '%'
       )
     ORDER BY c.id ASC
     LIMIT COALESCE((SELECT (p->>'limite')::integer FROM params), 200)
)
SELECT jsonb_build_object(
    'total', (SELECT count(*) FROM base),
    'itens', COALESCE((SELECT jsonb_agg(to_jsonb(base) ORDER BY id) FROM base), '[]'::jsonb)
)::text;
"""

_SQL_CRIAR_CANDIDATO = """
DO $$
DECLARE
    v_p jsonb;
    v_row tesauro.candidato%ROWTYPE;
    v_ver bigint;
BEGIN
    SELECT p INTO v_p FROM _pf_in LIMIT 1;

    INSERT INTO tesauro.candidato (
        termo, origem, obra, evento, necessidade, sessao_id, ordem_id, destino, justificativa
    ) VALUES (
        v_p->>'termo',
        v_p->>'origem',
        v_p->>'obra',
        v_p->>'evento',
        v_p->>'necessidade',
        v_p->>'sessao_id',
        v_p->>'ordem_id',
        'aberto',
        v_p->>'justificativa'
    )
    RETURNING * INTO v_row;

    INSERT INTO tesauro.evento (sujeito, cadeira, ato, conceito, saiu_de_ativo, antes, depois)
    VALUES (
        v_p->>'sujeito',
        v_p->>'cadeira',
        'candidatar',
        NULL,
        false,
        NULL,
        to_jsonb(v_row)
    )
    RETURNING versao_publicacao INTO v_ver;

    INSERT INTO _pf_out (r) VALUES (jsonb_build_object(
        'id', v_row.id,
        'versao_publicacao', v_ver,
        'candidato', to_jsonb(v_row)
    ));
END;
$$;
SELECT r::text FROM _pf_out LIMIT 1;
"""

_SQL_DESTINAR_CANDIDATO = """
DO $$
DECLARE
    v_p jsonb;
    v_id bigint;
    v_destino text;
    v_cod text;
    v_antes tesauro.candidato%ROWTYPE;
    v_depois tesauro.candidato%ROWTYPE;
    v_ver bigint;
BEGIN
    SELECT p INTO v_p FROM _pf_in LIMIT 1;
    v_id := (v_p->>'id')::bigint;
    v_destino := v_p->>'destino';
    v_cod := v_p->>'conceito';

    SELECT * INTO v_antes FROM tesauro.candidato WHERE id = v_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'PF_NAO_ENCONTRADO:candidato % não existe', v_id
            USING ERRCODE = 'P0002';
    END IF;

    IF v_cod IS NOT NULL AND NOT EXISTS (SELECT 1 FROM tesauro.conceito WHERE codigo = v_cod) THEN
        RAISE EXCEPTION 'PF_NAO_ENCONTRADO:conceito % não existe no banco novo', v_cod
            USING ERRCODE = 'P0002';
    END IF;

    UPDATE tesauro.candidato
       SET destino = v_destino,
           conceito = v_cod,
           justificativa = COALESCE(v_p->>'justificativa', justificativa)
     WHERE id = v_id
    RETURNING * INTO v_depois;

    INSERT INTO tesauro.evento (sujeito, cadeira, ato, conceito, saiu_de_ativo, antes, depois)
    VALUES (
        v_p->>'sujeito',
        v_p->>'cadeira',
        'destinar',
        v_cod,
        false,
        to_jsonb(v_antes),
        to_jsonb(v_depois)
    )
    RETURNING versao_publicacao INTO v_ver;

    INSERT INTO _pf_out (r) VALUES (jsonb_build_object(
        'id', v_depois.id,
        'destino', v_depois.destino,
        'conceito', v_depois.conceito,
        'versao_publicacao', v_ver,
        'candidato', to_jsonb(v_depois)
    ));
END;
$$;
SELECT r::text FROM _pf_out LIMIT 1;
"""

_SQL_CHAVES_EXISTENTES = """
SELECT COALESCE(
    jsonb_agg(jsonb_build_array(lower(btrim(termo)), origem, COALESCE(obra, ''))),
    '[]'::jsonb
)::text
FROM tesauro.candidato;
"""

_SQL_APAGAR_CANDIDATO = """
DO $$
DECLARE
    v_p jsonb;
    v_id bigint;
    v_antes tesauro.candidato%ROWTYPE;
    v_ver bigint;
BEGIN
    SELECT p INTO v_p FROM _pf_in LIMIT 1;
    v_id := (v_p->>'id')::bigint;

    SELECT * INTO v_antes FROM tesauro.candidato WHERE id = v_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'PF_NAO_ENCONTRADO:candidato % não existe', v_id
            USING ERRCODE = 'P0002';
    END IF;

    IF v_antes.conceito IS NOT NULL OR v_antes.destino IN ('conceito', 'variante') THEN
        RAISE EXCEPTION 'PF_REGRA:candidato % já destinado como % (conceito %); apenas candidatos abertos ou lacunas podem ser apagados',
            v_id, v_antes.destino, COALESCE(v_antes.conceito, '-')
            USING ERRCODE = '23514';
    END IF;

    DELETE FROM tesauro.candidato WHERE id = v_id;

    INSERT INTO tesauro.evento (sujeito, cadeira, ato, conceito, saiu_de_ativo, antes, depois)
    VALUES (
        v_p->>'sujeito',
        v_p->>'cadeira',
        'apagar',
        NULL,
        false,
        to_jsonb(v_antes),
        jsonb_build_object('motivo', v_p->>'motivo')
    )
    RETURNING versao_publicacao INTO v_ver;

    INSERT INTO _pf_out (r) VALUES (jsonb_build_object(
        'id', v_antes.id,
        'apagado', true,
        'versao_publicacao', v_ver,
        'candidato', to_jsonb(v_antes)
    ));
END;
$$;
SELECT r::text FROM _pf_out LIMIT 1;
"""

_SQL_LER_TESAURO_VELHO_RAG = """
WITH termos AS (
    SELECT DISTINCT btrim(c.rotulo) AS termo,
           'tesauro_velho'::text AS origem,
           NULL::text AS obra,
           'carga_tesauro_velho:' || c.slug AS evento,
           NULL::text AS justificativa
      FROM acervo.conceito c
     WHERE btrim(c.rotulo) <> ''
    UNION
    SELECT DISTINCT btrim(cr.rotulo) AS termo,
           'tesauro_velho'::text AS origem,
           NULL::text AS obra,
           'carga_tesauro_velho:' || c.slug AS evento,
           NULL::text AS justificativa
      FROM acervo.conceito_rotulo cr
      JOIN acervo.conceito c ON c.id = cr.conceito_id
     WHERE btrim(cr.rotulo) <> ''
)
SELECT COALESCE(
    jsonb_agg(to_jsonb(t) ORDER BY lower(t.termo), t.evento),
    '[]'::jsonb
)::text
FROM termos t;
"""

_SQL_LER_INDICACOES_RAG = """
SELECT COALESCE(
    jsonb_agg(
        jsonb_build_object(
            'termo', btrim(i.termo),
            'origem', 'obra',
            'obra', i.obra_id::text,
            'evento', 'indicacao_pendente:' || i.id::text,
            'justificativa', NULLIF(btrim(COALESCE(i.justificativa, '')), '')
        )
        ORDER BY i.criado_em, i.id
    ),
    '[]'::jsonb
)::text
FROM acervo.indicacao_conceito i
WHERE i.estado = 'pendente'
  AND btrim(i.termo) <> '';
"""

_SQL_INGERIR_LOTE = """
DO $$
DECLARE
    v_p jsonb;
    v_item jsonb;
    v_row tesauro.candidato%ROWTYPE;
    v_inseridos integer := 0;
    v_ignorados integer := 0;
    v_ultima_ver bigint := 0;
BEGIN
    SELECT p INTO v_p FROM _pf_in LIMIT 1;

    FOR v_item IN SELECT value FROM jsonb_array_elements(COALESCE(v_p->'itens', '[]'::jsonb))
    LOOP
        IF EXISTS (
            SELECT 1
              FROM tesauro.candidato ca
             WHERE lower(btrim(ca.termo)) = lower(btrim(v_item->>'termo'))
               AND ca.origem = v_item->>'origem'
               AND COALESCE(ca.obra, '') = COALESCE(v_item->>'obra', '')
        ) THEN
            v_ignorados := v_ignorados + 1;
            CONTINUE;
        END IF;

        INSERT INTO tesauro.candidato (termo, origem, obra, evento, destino, justificativa)
        VALUES (
            btrim(v_item->>'termo'),
            v_item->>'origem',
            v_item->>'obra',
            v_item->>'evento',
            'aberto',
            v_item->>'justificativa'
        )
        RETURNING * INTO v_row;

        INSERT INTO tesauro.evento (sujeito, cadeira, ato, conceito, saiu_de_ativo, antes, depois)
        VALUES (
            v_p->>'sujeito',
            v_p->>'cadeira',
            'candidatar',
            NULL,
            false,
            NULL,
            to_jsonb(v_row)
        )
        RETURNING versao_publicacao INTO v_ultima_ver;

        v_inseridos := v_inseridos + 1;
    END LOOP;

    INSERT INTO _pf_out (r) VALUES (jsonb_build_object(
        'apply', true,
        'inseridos', v_inseridos,
        'ignorados', v_ignorados,
        'ultima_versao_publicacao', v_ultima_ver
    ));
END;
$$;
SELECT r::text FROM _pf_out LIMIT 1;
"""


def _recusar_forma(onde: str, recebido: str, cura: str, proximo: str) -> Recusa:
    return Recusa(
        saida=SAIDA_FORMA,
        codigo="forma-invalida",
        onde=onde,
        recebido=recebido,
        regra=REGRA_TESAURO,
        cura=cura,
        proximo=proximo,
    )


def _valor(fl: FlagsAnalisadas, *nomes: str) -> str | None:
    for nome in nomes:
        if nome in fl.valores:
            limpo = fl.valores[nome].strip()
            return limpo or None
    return None


def _parse_id(bruto: str, onde: str) -> int:
    try:
        val = int(bruto.strip())
    except ValueError as exc:
        raise _recusar_forma(onde, bruto, "informe um id numérico de candidato", onde) from exc
    if val <= 0:
        raise _recusar_forma(onde, bruto, "id de candidato deve ser inteiro positivo", onde)
    return val


def _ler_candidato(args: Sequence[str], env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = "acervo ler tesauro candidato"
    fl = analisar_args(args, flags_bool=frozenset({"--json"}), onde=onde)
    if not fl.posicionais:
        raise _recusar_forma(onde, "", "informe o id do candidato", "acervo listar tesauro candidato")
    cand_id = _parse_id(fl.posicionais[0], onde)
    res = executar_json(
        "acervo",
        _SQL_LER_CANDIDATO,
        {"id": cand_id},
        opcoes=OpcoesExecucao(escrita=False, onde=onde, recebido=str(cand_id)),
        env=env,
    )
    if not res:
        raise Recusa(
            saida=SAIDA_REGRA,
            codigo="nao-encontrado",
            onde=onde,
            recebido=str(cand_id),
            regra=REGRA_TESAURO,
            cura=f"candidato {cand_id} não encontrado no banco novo",
            proximo="acervo listar tesauro candidato",
        )
    return dict(res)


def _listar_candidatos(args: Sequence[str], env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = "acervo listar tesauro candidato"
    fl = analisar_args(args, flags_bool=frozenset({"--json"}), onde=onde)
    origem = _valor(fl, "--origem")
    if origem is not None and origem not in ORIGENS_CANDIDATO:
        raise _recusar_forma(onde, origem, f"origem inválida; use: {', '.join(sorted(ORIGENS_CANDIDATO))}", onde)
    limite_raw = _valor(fl, "--limite")
    limite = _parse_id(limite_raw, onde) if limite_raw is not None else _LIMITE_LISTA_PADRAO
    res = executar_json(
        "acervo",
        _SQL_LISTAR_CANDIDATOS,
        {
            "destino": _valor(fl, "--destino"),
            "origem": origem,
            "termo": _valor(fl, "--termo"),
            "limite": limite,
        },
        opcoes=OpcoesExecucao(escrita=False, onde=onde),
        env=env,
    )
    return dict(res or {"total": 0, "itens": []})


def _criar_candidato(args: Sequence[str], *, ensaio: bool, env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = "acervo criar tesauro candidato"
    fl = analisar_args(args, flags_bool=frozenset({"--json"}), onde=onde)
    autor = resolver_autor(fl, env=env, onde=onde)
    termo = _valor(fl, "--termo") or (fl.posicionais[0].strip() if fl.posicionais else None)
    if not termo:
        raise _recusar_forma(onde, "", "informe --termo com o nome coletado", onde)
    origem = _valor(fl, "--origem")
    if origem not in ORIGENS_CANDIDATO:
        raise _recusar_forma(
            onde,
            origem or "",
            f"--origem obrigatória; use uma de: {', '.join(sorted(ORIGENS_CANDIDATO))}",
            onde,
        )
    evento = _valor(fl, "--evento")
    necessidade = _valor(fl, "--necessidade")
    sessao = _valor(fl, "--sessao", "--sessao-id")
    ordem = _valor(fl, "--ordem", "--ordem-id")
    if origem == "busca":
        faltando = [
            nome
            for nome, val in (
                ("--evento", evento),
                ("--necessidade", necessidade),
                ("--sessao", sessao),
                ("--ordem", ordem),
            )
            if not val
        ]
        if faltando:
            raise _recusar_forma(onde, origem, f"candidato de origem 'busca' exige: {', '.join(faltando)}", onde)

    res = executar_json(
        "acervo",
        _SQL_CRIAR_CANDIDATO,
        {
            "sujeito": autor.sujeito,
            "cadeira": autor.cadeira,
            "termo": termo,
            "origem": origem,
            "obra": _valor(fl, "--obra"),
            "evento": evento,
            "necessidade": necessidade,
            "sessao_id": sessao,
            "ordem_id": ordem,
            "justificativa": _valor(fl, "--justificativa", "--motivo"),
        },
        opcoes=OpcoesExecucao(escrita=True, ensaio=ensaio, onde=onde, recebido=termo),
        env=env,
    )
    saida = dict(res or {})
    if ensaio:
        saida["ensaio"] = True
    return saida


def _admitir_candidato(args: Sequence[str], *, ensaio: bool, env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = "acervo admitir tesauro candidato"
    fl = analisar_args(args, flags_bool=frozenset({"--json"}), onde=onde)
    autor = resolver_autor(fl, env=env, onde=onde)
    if not fl.posicionais:
        raise _recusar_forma(onde, "", "informe o id do candidato a admitir", onde)
    cand_id = _parse_id(fl.posicionais[0], onde)
    destino = _valor(fl, "--destino") or "conceito"
    if destino not in DESTINOS_ADMISSAO:
        raise _recusar_forma(onde, destino, "em admitir, --destino deve ser 'conceito' ou 'variante'", onde)
    conceito = _valor(fl, "--conceito")
    if not conceito:
        raise _recusar_forma(onde, str(cand_id), "admitir candidato exige --conceito <c00001>", onde)
    codigo = validar_codigo(conceito, onde)
    res = executar_json(
        "acervo",
        _SQL_DESTINAR_CANDIDATO,
        {
            "sujeito": autor.sujeito,
            "cadeira": autor.cadeira,
            "id": cand_id,
            "destino": destino,
            "conceito": codigo,
            "justificativa": _valor(fl, "--justificativa", "--motivo"),
        },
        opcoes=OpcoesExecucao(escrita=True, ensaio=ensaio, onde=onde, recebido=str(cand_id)),
        env=env,
    )
    saida = dict(res or {})
    if ensaio:
        saida["ensaio"] = True
    return saida


def _descartar_candidato(args: Sequence[str], *, ensaio: bool, env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = "acervo descartar tesauro candidato"
    fl = analisar_args(args, flags_bool=frozenset({"--json"}), onde=onde)
    autor = resolver_autor(fl, env=env, onde=onde)
    if not fl.posicionais:
        raise _recusar_forma(onde, "", "informe o id do candidato a descartar", onde)
    cand_id = _parse_id(fl.posicionais[0], onde)
    justificativa = _valor(fl, "--justificativa", "--motivo")
    if not justificativa:
        raise _recusar_forma(onde, str(cand_id), "descartar candidato exige --justificativa preenchida", onde)
    res = executar_json(
        "acervo",
        _SQL_DESTINAR_CANDIDATO,
        {
            "sujeito": autor.sujeito,
            "cadeira": autor.cadeira,
            "id": cand_id,
            "destino": "lacuna",
            "conceito": None,
            "justificativa": justificativa,
        },
        opcoes=OpcoesExecucao(escrita=True, ensaio=ensaio, onde=onde, recebido=str(cand_id)),
        env=env,
    )
    saida = dict(res or {})
    if ensaio:
        saida["ensaio"] = True
    return saida


def _coletar_candidatos_rag(fonte: str, onde: str, env: Mapping[str, str] | None) -> list[dict[str, Any]]:
    coletados: list[dict[str, Any]] = []
    if fonte in {"tesauro_velho", "ambos"}:
        itens = executar_json(
            "rag",
            _SQL_LER_TESAURO_VELHO_RAG,
            {},
            opcoes=OpcoesExecucao(escrita=False, onde=onde, recebido="rag:tesauro_velho"),
            env=env,
        )
        coletados.extend(itens or [])
    if fonte in {"indicacoes", "ambos"}:
        itens = executar_json(
            "rag",
            _SQL_LER_INDICACOES_RAG,
            {},
            opcoes=OpcoesExecucao(escrita=False, onde=onde, recebido="rag:indicacoes"),
            env=env,
        )
        coletados.extend(itens or [])
    return coletados


def _filtrar_candidatos_novos(
    coletados: Sequence[Mapping[str, Any]],
    existentes: set[tuple[str, str, str]],
) -> tuple[list[dict[str, Any]], int]:
    novos: list[dict[str, Any]] = []
    ja_existem = 0
    vistos = set(existentes)
    for item in coletados:
        termo = str(item.get("termo") or "").strip()
        origem = str(item.get("origem") or "").strip()
        obra = str(item.get("obra") or "").strip()
        chave = (termo.lower(), origem, obra)
        if not termo or chave in vistos:
            ja_existem += 1
            continue
        vistos.add(chave)
        novos.append(dict(item))
    return novos, ja_existem


def _ingerir_candidatos(args: Sequence[str], *, ensaio: bool, env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = "acervo ingerir tesauro candidatos"
    fl = analisar_args(args, flags_bool=frozenset({"--apply", "--json"}), onde=onde)
    fonte = (_valor(fl, "--fonte") or "ambos").lower()
    if fonte not in FONTES_INGESTAO:
        raise _recusar_forma(onde, fonte, f"--fonte inválida; use: {', '.join(sorted(FONTES_INGESTAO))}", onde)
    aplicar = "--apply" in fl.booleanos and not ensaio
    coletados = _coletar_candidatos_rag(fonte, onde, env)
    chaves_raw = executar_json(
        "acervo",
        _SQL_CHAVES_EXISTENTES,
        {},
        opcoes=OpcoesExecucao(escrita=False, onde=onde, recebido="acervo:candidato"),
        env=env,
    )
    existentes = {(str(a), str(b), str(c)) for a, b, c in (chaves_raw or [])}
    novos, ja_existem = _filtrar_candidatos_novos(coletados, existentes)

    if not aplicar:
        return {
            "apply": False,
            "fonte": fonte,
            "lidos_do_banco_velho": len(coletados),
            "ja_existentes": ja_existem,
            "a_inserir": len(novos),
            "amostra": novos[:_LIMITE_AMOSTRA],
        }

    autor = resolver_autor(fl, env=env, onde=onde)
    res = executar_json(
        "acervo",
        _SQL_INGERIR_LOTE,
        {"sujeito": autor.sujeito, "cadeira": autor.cadeira, "itens": novos},
        opcoes=OpcoesExecucao(escrita=True, ensaio=False, onde=onde, recebido=fonte),
        env=env,
    )
    return {
        "apply": True,
        "fonte": fonte,
        "lidos_do_banco_velho": len(coletados),
        "ja_existentes": ja_existem + int((res or {}).get("ignorados", 0)),
        "inseridos": int((res or {}).get("inseridos", 0)),
        "ultima_versao_publicacao": int((res or {}).get("ultima_versao_publicacao", 0)),
    }


def _apagar_candidato(args: Sequence[str], *, ensaio: bool, env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = "acervo apagar tesauro candidato"
    fl = analisar_args(args, flags_bool=frozenset({"--json"}), onde=onde)
    autor = resolver_autor(fl, env=env, onde=onde)
    if not fl.posicionais:
        raise _recusar_forma(onde, "", "informe o id do candidato a apagar", onde)
    cand_id = _parse_id(fl.posicionais[0], onde)
    motivo = _valor(fl, "--motivo", "--justificativa")
    if not motivo:
        raise _recusar_forma(onde, str(cand_id), "apagar candidato exige --motivo preenchido", onde)
    res = executar_json(
        "acervo",
        _SQL_APAGAR_CANDIDATO,
        {
            "sujeito": autor.sujeito,
            "cadeira": autor.cadeira,
            "id": cand_id,
            "motivo": motivo,
        },
        opcoes=OpcoesExecucao(escrita=True, ensaio=ensaio, onde=onde, recebido=str(cand_id)),
        env=env,
    )
    saida = dict(res or {})
    if ensaio:
        saida["ensaio"] = True
    return saida


_HandlerCandidato = Callable[[Sequence[str], bool, Mapping[str, str] | None], dict[str, Any]]

_DESPACHO_CANDIDATO: dict[str, _HandlerCandidato] = {
    "ler": lambda a, _e, env: _ler_candidato(a, env),
    "listar": lambda a, _e, env: _listar_candidatos(a, env),
    "criar": lambda a, e, env: _criar_candidato(a, ensaio=e, env=env),
    "admitir": lambda a, e, env: _admitir_candidato(a, ensaio=e, env=env),
    "descartar": lambda a, e, env: _descartar_candidato(a, ensaio=e, env=env),
    "apagar": lambda a, e, env: _apagar_candidato(a, ensaio=e, env=env),
    "ingerir": lambda a, e, env: _ingerir_candidatos(a, ensaio=e, env=env),
}


def executar_ato_candidato(
    ato: str,
    args: Sequence[str],
    *,
    ensaio: bool = False,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Despacha atos de triagem e carga inicial sobre candidatos do tesauro novo."""
    onde = f"acervo {ato} tesauro candidato"
    resto = list(args)
    if resto and resto[0].strip().lower() in {"candidato", "candidatos"}:
        resto = resto[1:]
    handler = _DESPACHO_CANDIDATO.get(ato)
    if handler is None:
        raise _recusar_forma(onde, ato, f"ato '{ato}' não suportado para candidato", onde)
    return handler(resto, ensaio, env)
