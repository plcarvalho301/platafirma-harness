"""Atos de leitura e escrita transacional de conceitos, rótulos, papéis, ligações, lastro, evidência e verbete."""
from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_RAIZ = Path(__file__).resolve().parents[2]
_LIB = _RAIZ / "lib"
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

from cliente_io.recusa import Recusa

from tesauro_novo_db import (
    SAIDA_FORMA,
    SAIDA_REGRA,
    OpcoesExecucao,
    executar_json,
)

REGRA_TESAURO = "verbo:acervo §tesauro"
_RE_CODIGO = re.compile(r"^c[0-9]{5,}$")
_RE_LINGUA = re.compile(r"^[A-Za-z]{2}$")
_PAPEIS_SECAO = frozenset({"vizinho", "caso", "livre"})
_PARTES_SECAO_MIN = 3
_PAR_CONCEITOS = 2

LISTAS_ORGANIZADORAS: dict[str, tuple[str, str]] = {
    "raia": ("tesauro.raia", "chave"),
    "papel": ("tesauro.papel", "raia, degrau"),
    "familia": ("tesauro.familia", "chave"),
    "natureza": ("tesauro.natureza", "chave"),
    "estatuto": ("tesauro.estatuto", "chave"),
    "garantia": ("tesauro.garantia", "chave"),
    "tipo_ligacao": ("tesauro.tipo_ligacao", "chave"),
    "tipo_lastro": ("tesauro.tipo_lastro", "chave"),
    "candidata_raiz": ("tesauro.candidata_raiz", "raia, ordem"),
}
_CAMADAS_CANDIDATA_RAIZ = frozenset({"nucleo", "subnivel", "terciaria", "fora"})

_SQL_TROCAR_CANDIDATA_RAIZ = """
DO $$
DECLARE
    v_p jsonb;
    v_id bigint;
    v_camada text;
    v_antes tesauro.candidata_raiz%ROWTYPE;
    v_depois tesauro.candidata_raiz%ROWTYPE;
    v_ver bigint;
BEGIN
    SELECT p INTO v_p FROM _pf_in LIMIT 1;
    v_id := (v_p->>'id')::bigint;
    v_camada := v_p->>'camada';

    SELECT * INTO v_antes FROM tesauro.candidata_raiz WHERE id = v_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'PF_NAO_ENCONTRADO:candidata_raiz % não existe', v_id
            USING ERRCODE = 'P0002';
    END IF;

    UPDATE tesauro.candidata_raiz
       SET camada = v_camada,
           nota = CASE WHEN v_p ? 'nota' THEN v_p->>'nota' ELSE nota END
     WHERE id = v_id
    RETURNING * INTO v_depois;

    INSERT INTO tesauro.evento (sujeito, cadeira, ato, conceito, saiu_de_ativo, antes, depois)
    VALUES (
        v_p->>'sujeito',
        v_p->>'cadeira',
        'editar',
        NULL,
        false,
        to_jsonb(v_antes),
        to_jsonb(v_depois)
    )
    RETURNING versao_publicacao INTO v_ver;

    INSERT INTO _pf_out (r) VALUES (jsonb_build_object(
        'id', v_depois.id,
        'nome', v_depois.nome,
        'camada', v_depois.camada,
        'versao_publicacao', v_ver,
        'candidata_raiz', to_jsonb(v_depois)
    ));
END;
$$;
SELECT r::text FROM _pf_out LIMIT 1;
"""

_SQL_LER_CONCEITO = """
WITH params AS (
    SELECT convert_from(decode(:'pf_payload', 'base64'), 'UTF8')::jsonb AS p
),
achado AS (
    SELECT lc.codigo, lc.versao, lc.estado, lc.documento
      FROM params,
           tesauro.ler_conceitos(COALESCE((params.p->>'incluir_rascunho')::boolean, false)) lc
     WHERE lc.codigo = params.p->>'codigo'
),
rascunho AS (
    SELECT ce.estado
      FROM params
      JOIN tesauro.conceito_estado ce ON ce.codigo = params.p->>'codigo'
)
SELECT jsonb_build_object(
    'encontrado', EXISTS (SELECT 1 FROM achado),
    'existe_em_rascunho', EXISTS (SELECT 1 FROM rascunho WHERE estado = 'rascunho'),
    'conceito', (SELECT documento FROM achado LIMIT 1)
)::text;
"""

_SQL_LISTAR_CONCEITOS = """
WITH params AS (
    SELECT convert_from(decode(:'pf_payload', 'base64'), 'UTF8')::jsonb AS p
),
base AS (
    SELECT lc.codigo, lc.versao, lc.estado, lc.documento
      FROM params,
           tesauro.ler_conceitos(COALESCE((params.p->>'incluir_rascunho')::boolean, false)) lc
     WHERE (params.p->>'estado' IS NULL OR lc.estado = params.p->>'estado')
       AND (params.p->>'familia' IS NULL OR lc.documento->'ficha'->>'familia' = params.p->>'familia')
       AND (
           params.p->>'comunidade' IS NULL
           OR lower(COALESCE(lc.documento->'ficha'->>'comunidade', ''))
              LIKE '%' || lower(params.p->>'comunidade') || '%'
       )
       AND (
           params.p->>'termo' IS NULL
           OR lower(COALESCE(lc.documento->'ficha'->>'nome_preferido', ''))
              LIKE '%' || lower(params.p->>'termo') || '%'
           OR EXISTS (
               SELECT 1
                 FROM jsonb_array_elements(COALESCE(lc.documento->'nomes', '[]'::jsonb)) n
                WHERE lower(COALESCE(n->>'forma', '')) LIKE '%' || lower(params.p->>'termo') || '%'
           )
       )
       AND (
           params.p->>'papel' IS NULL
           OR EXISTS (
               SELECT 1
                 FROM jsonb_array_elements(COALESCE(lc.documento->'papeis', '[]'::jsonb)) pp
                WHERE pp->>'papel' = params.p->>'papel'
           )
       )
       AND (
           params.p->>'raia' IS NULL
           OR EXISTS (
               SELECT 1
                 FROM jsonb_array_elements(COALESCE(lc.documento->'papeis', '[]'::jsonb)) pp
                WHERE pp->>'raia' = params.p->>'raia'
           )
       )
     ORDER BY lc.codigo
)
SELECT jsonb_build_object(
    'total', (SELECT count(*) FROM base),
    'itens', COALESCE((SELECT jsonb_agg(documento ORDER BY codigo) FROM base), '[]'::jsonb)
)::text;
"""

_SQL_LER_MUDANCAS = """
WITH params AS (
    SELECT convert_from(decode(:'pf_payload', 'base64'), 'UTF8')::jsonb AS p
),
base AS (
    SELECT m.versao_publicacao, m.seq, m.em, m.sujeito, m.cadeira, m.ato,
           m.conceito, m.estado_atual, m.saiu_de_ativo, m.antes, m.depois
      FROM params,
           tesauro.ler_mudancas(
               COALESCE((params.p->>'desde')::bigint, 0),
               COALESCE((params.p->>'incluir_rascunho')::boolean, false)
           ) m
     ORDER BY m.versao_publicacao ASC
     LIMIT COALESCE((SELECT (p->>'limite')::integer FROM params), 200)
)
SELECT jsonb_build_object(
    'total', (SELECT count(*) FROM base),
    'ultima_versao', COALESCE((SELECT max(versao_publicacao) FROM base), 0),
    'itens', COALESCE((SELECT jsonb_agg(to_jsonb(base) ORDER BY versao_publicacao) FROM base), '[]'::jsonb)
)::text;
"""

_SQL_RESUMO_LISTAS = """
SELECT jsonb_build_object(
    'listas', jsonb_build_array(
        jsonb_build_object('nome', 'raia', 'total', (SELECT count(*) FROM tesauro.raia)),
        jsonb_build_object('nome', 'papel', 'total', (SELECT count(*) FROM tesauro.papel)),
        jsonb_build_object('nome', 'familia', 'total', (SELECT count(*) FROM tesauro.familia)),
        jsonb_build_object('nome', 'natureza', 'total', (SELECT count(*) FROM tesauro.natureza)),
        jsonb_build_object('nome', 'estatuto', 'total', (SELECT count(*) FROM tesauro.estatuto)),
        jsonb_build_object('nome', 'garantia', 'total', (SELECT count(*) FROM tesauro.garantia)),
        jsonb_build_object('nome', 'tipo_ligacao', 'total', (SELECT count(*) FROM tesauro.tipo_ligacao)),
        jsonb_build_object('nome', 'tipo_lastro', 'total', (SELECT count(*) FROM tesauro.tipo_lastro)),
        jsonb_build_object('nome', 'candidata_raiz', 'total', (SELECT count(*) FROM tesauro.candidata_raiz))
    )
)::text;
"""

_SQL_CRIAR_CONCEITO = """
DO $$
DECLARE
    v_p jsonb;
    v_cod text;
    v_var jsonb;
    v_doc jsonb;
    v_ver bigint;
    v_max_usado bigint;
    v_seq_atual bigint;
    v_ensaio boolean;
BEGIN
    SELECT p INTO v_p FROM _pf_in LIMIT 1;
    v_ensaio := COALESCE((v_p->>'ensaio')::boolean, false);

    IF v_p->>'codigo' IS NOT NULL THEN
        INSERT INTO tesauro.conceito (
            codigo, comunidade, pergunta_competencia, familia, natureza, estatuto, nota_historica
        ) VALUES (
            v_p->>'codigo',
            v_p->>'comunidade',
            v_p->>'pergunta_competencia',
            v_p->>'familia',
            v_p->>'natureza',
            v_p->>'estatuto',
            v_p->>'nota_historica'
        )
        RETURNING codigo INTO v_cod;

        IF NOT v_ensaio THEN
            SELECT CASE WHEN is_called THEN last_value ELSE last_value - 1 END
              INTO v_seq_atual
              FROM tesauro.conceito_codigo_seq;
            PERFORM setval(
                'tesauro.conceito_codigo_seq',
                GREATEST(COALESCE(v_seq_atual, 0), substring(v_cod FROM 2)::bigint),
                true
            );
        END IF;
    ELSE
        SELECT GREATEST(
            COALESCE((SELECT max(substring(codigo FROM 2)::bigint) FROM tesauro.conceito), 0),
            COALESCE((SELECT max(substring(conceito FROM 2)::bigint) FROM tesauro.evento WHERE conceito ~ '^c[0-9]{5,}$'), 0)
        ) INTO v_max_usado;
        SELECT CASE WHEN is_called THEN last_value ELSE last_value - 1 END
          INTO v_seq_atual
          FROM tesauro.conceito_codigo_seq;
        IF v_ensaio THEN
            INSERT INTO tesauro.conceito (
                codigo, comunidade, pergunta_competencia, familia, natureza, estatuto, nota_historica
            ) VALUES (
                'c' || lpad((GREATEST(v_max_usado, COALESCE(v_seq_atual, 0)) + 1)::text, 5, '0'),
                v_p->>'comunidade',
                v_p->>'pergunta_competencia',
                v_p->>'familia',
                v_p->>'natureza',
                v_p->>'estatuto',
                v_p->>'nota_historica'
            )
            RETURNING codigo INTO v_cod;
        ELSE
            IF v_max_usado > COALESCE(v_seq_atual, 0) THEN
                PERFORM setval('tesauro.conceito_codigo_seq', v_max_usado, true);
            END IF;

            INSERT INTO tesauro.conceito (
                comunidade, pergunta_competencia, familia, natureza, estatuto, nota_historica
            ) VALUES (
                v_p->>'comunidade',
                v_p->>'pergunta_competencia',
                v_p->>'familia',
                v_p->>'natureza',
                v_p->>'estatuto',
                v_p->>'nota_historica'
            )
            RETURNING codigo INTO v_cod;
        END IF;
    END IF;

    INSERT INTO tesauro.rotulo (conceito, forma, lingua, tipo, garantia)
    VALUES (
        v_cod,
        v_p->>'preferido',
        lower(v_p->>'lingua'),
        'preferido',
        v_p->>'garantia_nome'
    );

    FOR v_var IN SELECT value FROM jsonb_array_elements(COALESCE(v_p->'variantes', '[]'::jsonb))
    LOOP
        INSERT INTO tesauro.rotulo (conceito, forma, lingua, tipo, garantia)
        VALUES (
            v_cod,
            v_var->>'forma',
            lower(COALESCE(v_var->>'lingua', v_p->>'lingua', 'pt')),
            'variante',
            v_var->>'garantia'
        );
    END LOOP;

    SELECT documento INTO v_doc FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;

    INSERT INTO tesauro.evento (sujeito, cadeira, ato, conceito, saiu_de_ativo, antes, depois)
    VALUES (v_p->>'sujeito', v_p->>'cadeira', 'criar', v_cod, false, NULL, v_doc)
    RETURNING versao_publicacao INTO v_ver;

    SELECT documento INTO v_doc FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;

    INSERT INTO _pf_out (r) VALUES (jsonb_build_object(
        'codigo', v_cod,
        'estado', v_doc->>'estado',
        'versao_publicacao', v_ver,
        'saiu_de_ativo', false,
        'conceito', v_doc
    ));
END;
$$;
SELECT r::text FROM _pf_out LIMIT 1;
"""

_SQL_TROCAR_CONCEITO = """
DO $$
DECLARE
    v_p jsonb;
    v_cod text;
    v_campos jsonb;
    v_estado_antes text;
    v_estado_depois text;
    v_antes jsonb;
    v_depois jsonb;
    v_saiu boolean;
    v_ver bigint;
BEGIN
    SELECT p INTO v_p FROM _pf_in LIMIT 1;
    v_cod := v_p->>'codigo';
    v_campos := v_p->'campos';

    SELECT estado INTO v_estado_antes FROM tesauro.conceito_estado WHERE codigo = v_cod;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'PF_NAO_ENCONTRADO:conceito % não existe no banco novo', v_cod
            USING ERRCODE = 'P0002';
    END IF;

    SELECT documento INTO v_antes FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;

    UPDATE tesauro.conceito
       SET comunidade = CASE WHEN v_campos ? 'comunidade' THEN v_campos->>'comunidade' ELSE comunidade END,
           pergunta_competencia = CASE WHEN v_campos ? 'pergunta_competencia' THEN v_campos->>'pergunta_competencia' ELSE pergunta_competencia END,
           familia = CASE WHEN v_campos ? 'familia' THEN v_campos->>'familia' ELSE familia END,
           natureza = CASE WHEN v_campos ? 'natureza' THEN v_campos->>'natureza' ELSE natureza END,
           estatuto = CASE WHEN v_campos ? 'estatuto' THEN v_campos->>'estatuto' ELSE estatuto END,
           nota_historica = CASE WHEN v_campos ? 'nota_historica' THEN v_campos->>'nota_historica' ELSE nota_historica END,
           atualizado_em = now()
     WHERE codigo = v_cod;

    SELECT estado INTO v_estado_depois FROM tesauro.conceito_estado WHERE codigo = v_cod;
    SELECT documento INTO v_depois FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;
    v_saiu := (v_estado_antes = 'ativo' AND COALESCE(v_estado_depois, 'rascunho') <> 'ativo');

    INSERT INTO tesauro.evento (sujeito, cadeira, ato, conceito, saiu_de_ativo, antes, depois)
    VALUES (v_p->>'sujeito', v_p->>'cadeira', 'editar', v_cod, v_saiu, v_antes, v_depois)
    RETURNING versao_publicacao INTO v_ver;

    SELECT documento INTO v_depois FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;

    INSERT INTO _pf_out (r) VALUES (jsonb_build_object(
        'codigo', v_cod,
        'estado', v_estado_depois,
        'versao_publicacao', v_ver,
        'saiu_de_ativo', v_saiu,
        'conceito', v_depois
    ));
END;
$$;
SELECT r::text FROM _pf_out LIMIT 1;
"""

_SQL_RENOMEAR_CONCEITO = """
DO $$
DECLARE
    v_p jsonb;
    v_cod text;
    v_novo text;
    v_lingua text;
    v_gar text;
    v_estado_antes text;
    v_estado_depois text;
    v_antes jsonb;
    v_depois jsonb;
    v_antigo_id bigint;
    v_antigo_forma text;
    v_antigo_lingua text;
    v_var_id bigint;
    v_nota_atual text;
    v_nota_nova text;
    v_saiu boolean;
    v_ver bigint;
BEGIN
    SELECT p INTO v_p FROM _pf_in LIMIT 1;
    v_cod := v_p->>'codigo';
    v_novo := btrim(v_p->>'preferido');
    v_lingua := lower(btrim(v_p->>'lingua'));
    v_gar := v_p->>'garantia_nome';

    SELECT estado INTO v_estado_antes FROM tesauro.conceito_estado WHERE codigo = v_cod;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'PF_NAO_ENCONTRADO:conceito % não existe no banco novo', v_cod
            USING ERRCODE = 'P0002';
    END IF;

    SELECT documento INTO v_antes FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;

    SELECT id, forma, lingua
      INTO v_antigo_id, v_antigo_forma, v_antigo_lingua
      FROM tesauro.rotulo
     WHERE conceito = v_cod AND tipo = 'preferido'
     LIMIT 1;

    IF v_antigo_id IS NOT NULL
       AND lower(btrim(v_antigo_forma)) = lower(v_novo)
       AND lower(btrim(v_antigo_lingua)) = v_lingua THEN
        RAISE EXCEPTION 'PF_REGRA:conceito % já usa "%" (%) como nome preferido', v_cod, v_novo, v_lingua
            USING ERRCODE = 'P0001';
    END IF;

    IF v_antigo_id IS NOT NULL THEN
        UPDATE tesauro.rotulo SET tipo = 'variante' WHERE id = v_antigo_id;
    END IF;

    SELECT id INTO v_var_id
      FROM tesauro.rotulo
     WHERE conceito = v_cod
       AND lower(btrim(forma)) = lower(v_novo)
       AND lower(btrim(lingua)) = v_lingua
     LIMIT 1;

    IF v_var_id IS NOT NULL THEN
        UPDATE tesauro.rotulo
           SET forma = v_novo,
               tipo = 'preferido',
               garantia = COALESCE(v_gar, garantia)
         WHERE id = v_var_id;
    ELSE
        INSERT INTO tesauro.rotulo (conceito, forma, lingua, tipo, garantia)
        VALUES (v_cod, v_novo, v_lingua, 'preferido', v_gar);
    END IF;

    SELECT nota_historica INTO v_nota_atual FROM tesauro.conceito WHERE codigo = v_cod;
    IF v_p->>'nota_historica' IS NOT NULL AND btrim(v_p->>'nota_historica') <> '' THEN
        v_nota_nova := btrim(v_p->>'nota_historica');
    ELSE
        v_nota_nova := CASE
            WHEN v_antigo_forma IS NULL THEN
                COALESCE(v_nota_atual, '')
            WHEN v_nota_atual IS NULL OR btrim(v_nota_atual) = '' THEN
                format('Renomeado de "%s" para "%s".', v_antigo_forma, v_novo)
            ELSE
                v_nota_atual || E'\n' || format('Renomeado de "%s" para "%s".', v_antigo_forma, v_novo)
        END;
    END IF;

    UPDATE tesauro.conceito
       SET nota_historica = NULLIF(btrim(v_nota_nova), ''),
           atualizado_em = now()
     WHERE codigo = v_cod;

    SELECT estado INTO v_estado_depois FROM tesauro.conceito_estado WHERE codigo = v_cod;
    SELECT documento INTO v_depois FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;
    v_saiu := (v_estado_antes = 'ativo' AND COALESCE(v_estado_depois, 'rascunho') <> 'ativo');

    INSERT INTO tesauro.evento (sujeito, cadeira, ato, conceito, saiu_de_ativo, antes, depois)
    VALUES (v_p->>'sujeito', v_p->>'cadeira', 'nomear', v_cod, v_saiu, v_antes, v_depois)
    RETURNING versao_publicacao INTO v_ver;

    SELECT documento INTO v_depois FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;

    INSERT INTO _pf_out (r) VALUES (jsonb_build_object(
        'codigo', v_cod,
        'estado', v_estado_depois,
        'nome_anterior', v_antigo_forma,
        'nome_preferido', v_novo,
        'versao_publicacao', v_ver,
        'saiu_de_ativo', v_saiu,
        'conceito', v_depois
    ));
END;
$$;
SELECT r::text FROM _pf_out LIMIT 1;
"""

_SQL_APAGAR_CONCEITO = """
DO $$
DECLARE
    v_p jsonb;
    v_cod text;
    v_estado_antes text;
    v_antes jsonb;
    v_saiu boolean;
    v_ver bigint;
BEGIN
    SELECT p INTO v_p FROM _pf_in LIMIT 1;
    v_cod := v_p->>'codigo';

    SELECT estado INTO v_estado_antes FROM tesauro.conceito_estado WHERE codigo = v_cod;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'PF_NAO_ENCONTRADO:conceito % não existe no banco novo', v_cod
            USING ERRCODE = 'P0002';
    END IF;

    SELECT documento INTO v_antes FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;
    v_saiu := (v_estado_antes = 'ativo');

    DELETE FROM tesauro.conceito WHERE codigo = v_cod;

    INSERT INTO tesauro.evento (sujeito, cadeira, ato, conceito, saiu_de_ativo, antes, depois)
    VALUES (
        v_p->>'sujeito',
        v_p->>'cadeira',
        'apagar',
        v_cod,
        v_saiu,
        v_antes,
        jsonb_build_object('motivo', v_p->>'motivo')
    )
    RETURNING versao_publicacao INTO v_ver;

    INSERT INTO _pf_out (r) VALUES (jsonb_build_object(
        'codigo', v_cod,
        'apagado', true,
        'estado_anterior', v_estado_antes,
        'saiu_de_ativo', v_saiu,
        'versao_publicacao', v_ver,
        'motivo', v_p->>'motivo'
    ));
END;
$$;
SELECT r::text FROM _pf_out LIMIT 1;
"""

_SQL_ROTULO = """
DO $$
DECLARE
    v_p jsonb;
    v_cod text;
    v_op text;
    v_estado_antes text;
    v_estado_depois text;
    v_antes jsonb;
    v_depois jsonb;
    v_saiu boolean;
    v_ver bigint;
    v_n int;
    v_ato text;
BEGIN
    SELECT p INTO v_p FROM _pf_in LIMIT 1;
    v_cod := v_p->>'codigo';
    v_op := v_p->>'operacao';

    SELECT estado INTO v_estado_antes FROM tesauro.conceito_estado WHERE codigo = v_cod;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'PF_NAO_ENCONTRADO:conceito % não existe no banco novo', v_cod
            USING ERRCODE = 'P0002';
    END IF;
    SELECT documento INTO v_antes FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;

    IF v_op = 'definir' THEN
        INSERT INTO tesauro.rotulo (conceito, forma, lingua, tipo, garantia)
        VALUES (
            v_cod,
            v_p->>'forma',
            lower(v_p->>'lingua'),
            COALESCE(v_p->>'tipo', 'variante'),
            v_p->>'garantia'
        );
        v_ato := 'nomear';
    ELSE
        DELETE FROM tesauro.rotulo
         WHERE conceito = v_cod
           AND lower(btrim(forma)) = lower(btrim(v_p->>'forma'))
           AND lower(btrim(lingua)) = lower(btrim(v_p->>'lingua'));
        GET DIAGNOSTICS v_n = ROW_COUNT;
        IF v_n = 0 THEN
            RAISE EXCEPTION 'PF_NAO_ENCONTRADO:rótulo "%" (%) não encontrado em %',
                v_p->>'forma', v_p->>'lingua', v_cod
                USING ERRCODE = 'P0002';
        END IF;
        v_ato := 'desnomear';
    END IF;

    UPDATE tesauro.conceito SET atualizado_em = now() WHERE codigo = v_cod;
    SELECT estado INTO v_estado_depois FROM tesauro.conceito_estado WHERE codigo = v_cod;
    SELECT documento INTO v_depois FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;
    v_saiu := (v_estado_antes = 'ativo' AND COALESCE(v_estado_depois, 'rascunho') <> 'ativo');

    INSERT INTO tesauro.evento (sujeito, cadeira, ato, conceito, saiu_de_ativo, antes, depois)
    VALUES (v_p->>'sujeito', v_p->>'cadeira', v_ato, v_cod, v_saiu, v_antes, v_depois)
    RETURNING versao_publicacao INTO v_ver;

    SELECT documento INTO v_depois FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;
    INSERT INTO _pf_out (r) VALUES (jsonb_build_object(
        'codigo', v_cod,
        'ato', v_ato,
        'estado', v_estado_depois,
        'versao_publicacao', v_ver,
        'saiu_de_ativo', v_saiu,
        'conceito', v_depois
    ));
END;
$$;
SELECT r::text FROM _pf_out LIMIT 1;
"""

_SQL_PAPEL = """
DO $$
DECLARE
    v_p jsonb;
    v_cod text;
    v_op text;
    v_estado_antes text;
    v_estado_depois text;
    v_antes jsonb;
    v_depois jsonb;
    v_saiu boolean;
    v_ver bigint;
    v_n int;
    v_ato text;
BEGIN
    SELECT p INTO v_p FROM _pf_in LIMIT 1;
    v_cod := v_p->>'codigo';
    v_op := v_p->>'operacao';

    SELECT estado INTO v_estado_antes FROM tesauro.conceito_estado WHERE codigo = v_cod;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'PF_NAO_ENCONTRADO:conceito % não existe no banco novo', v_cod
            USING ERRCODE = 'P0002';
    END IF;
    SELECT documento INTO v_antes FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;

    IF v_op = 'definir' THEN
        INSERT INTO tesauro.exercicio (conceito, papel, camada)
        VALUES (v_cod, v_p->>'papel', v_p->>'camada')
        ON CONFLICT (conceito, papel) DO UPDATE SET camada = EXCLUDED.camada;
        v_ato := 'exercer';
    ELSE
        DELETE FROM tesauro.exercicio WHERE conceito = v_cod AND papel = v_p->>'papel';
        GET DIAGNOSTICS v_n = ROW_COUNT;
        IF v_n = 0 THEN
            RAISE EXCEPTION 'PF_NAO_ENCONTRADO:papel "%" não exercido por %', v_p->>'papel', v_cod
                USING ERRCODE = 'P0002';
        END IF;
        v_ato := 'desexercer';
    END IF;

    UPDATE tesauro.conceito SET atualizado_em = now() WHERE codigo = v_cod;
    SELECT estado INTO v_estado_depois FROM tesauro.conceito_estado WHERE codigo = v_cod;
    SELECT documento INTO v_depois FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;
    v_saiu := (v_estado_antes = 'ativo' AND COALESCE(v_estado_depois, 'rascunho') <> 'ativo');

    INSERT INTO tesauro.evento (sujeito, cadeira, ato, conceito, saiu_de_ativo, antes, depois)
    VALUES (v_p->>'sujeito', v_p->>'cadeira', v_ato, v_cod, v_saiu, v_antes, v_depois)
    RETURNING versao_publicacao INTO v_ver;

    SELECT documento INTO v_depois FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;
    INSERT INTO _pf_out (r) VALUES (jsonb_build_object(
        'codigo', v_cod,
        'ato', v_ato,
        'estado', v_estado_depois,
        'versao_publicacao', v_ver,
        'saiu_de_ativo', v_saiu,
        'conceito', v_depois
    ));
END;
$$;
SELECT r::text FROM _pf_out LIMIT 1;
"""

_SQL_LIGACAO = """
DO $$
DECLARE
    v_p jsonb;
    v_op text;
    v_tipo text;
    v_orig text;
    v_dest text;
    v_orig_ref text;
    v_simetrica boolean;
    v_estado_antes text;
    v_estado_depois text;
    v_antes jsonb;
    v_depois jsonb;
    v_saiu boolean;
    v_ver bigint;
    v_n int;
    v_ato text;
BEGIN
    SELECT p INTO v_p FROM _pf_in LIMIT 1;
    v_op := v_p->>'operacao';
    v_tipo := v_p->>'tipo';
    v_orig := v_p->>'origem';
    v_dest := v_p->>'destino';
    v_orig_ref := v_orig;

    IF NOT EXISTS (SELECT 1 FROM tesauro.conceito WHERE codigo = v_orig) THEN
        RAISE EXCEPTION 'PF_NAO_ENCONTRADO:conceito % não existe no banco novo', v_orig
            USING ERRCODE = 'P0002';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM tesauro.conceito WHERE codigo = v_dest) THEN
        RAISE EXCEPTION 'PF_NAO_ENCONTRADO:conceito % não existe no banco novo', v_dest
            USING ERRCODE = 'P0002';
    END IF;

    SELECT simetrica INTO v_simetrica FROM tesauro.tipo_ligacao WHERE chave = v_tipo;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'PF_REGRA:tipo de ligação "%" não existe na lista tipo_ligacao', v_tipo
            USING ERRCODE = 'P0001';
    END IF;

    IF v_simetrica AND v_orig > v_dest THEN
        v_orig := v_p->>'destino';
        v_dest := v_p->>'origem';
    END IF;

    SELECT estado INTO v_estado_antes FROM tesauro.conceito_estado WHERE codigo = v_orig_ref;
    SELECT documento INTO v_antes FROM tesauro.ler_conceitos(true) WHERE codigo = v_orig_ref;

    IF v_op = 'ligar' THEN
        IF EXISTS (
            SELECT 1 FROM tesauro.ligacao
             WHERE tipo = v_tipo AND origem = v_orig AND destino = v_dest
        ) THEN
            RAISE EXCEPTION 'PF_LIGACAO_EXISTE:%|%|%', v_tipo, v_orig, v_dest
                USING ERRCODE = 'P0001';
        END IF;
        INSERT INTO tesauro.ligacao (tipo, origem, destino, frase)
        VALUES (v_tipo, v_orig, v_dest, v_p->>'frase');
        v_ato := 'ligar';
    ELSE
        DELETE FROM tesauro.ligacao
         WHERE tipo = v_tipo AND origem = v_orig AND destino = v_dest;
        GET DIAGNOSTICS v_n = ROW_COUNT;
        IF v_n = 0 THEN
            RAISE EXCEPTION 'PF_NAO_ENCONTRADO:ligação % entre % e % não encontrada', v_tipo, v_orig, v_dest
                USING ERRCODE = 'P0002';
        END IF;
        v_ato := 'desligar';
    END IF;

    UPDATE tesauro.conceito SET atualizado_em = now() WHERE codigo IN (v_orig, v_dest);
    SELECT estado INTO v_estado_depois FROM tesauro.conceito_estado WHERE codigo = v_orig_ref;
    SELECT documento INTO v_depois FROM tesauro.ler_conceitos(true) WHERE codigo = v_orig_ref;
    v_saiu := (v_estado_antes = 'ativo' AND COALESCE(v_estado_depois, 'rascunho') <> 'ativo');

    INSERT INTO tesauro.evento (sujeito, cadeira, ato, conceito, saiu_de_ativo, antes, depois)
    VALUES (v_p->>'sujeito', v_p->>'cadeira', v_ato, v_orig_ref, v_saiu, v_antes, v_depois)
    RETURNING versao_publicacao INTO v_ver;

    INSERT INTO _pf_out (r) VALUES (jsonb_build_object(
        'ato', v_ato,
        'tipo', v_tipo,
        'origem', v_orig,
        'destino', v_dest,
        'frase', v_p->>'frase',
        'versao_publicacao', v_ver,
        'saiu_de_ativo', v_saiu
    ));
END;
$$;
SELECT r::text FROM _pf_out LIMIT 1;
"""

_SQL_LASTRO = """
DO $$
DECLARE
    v_p jsonb;
    v_cod text;
    v_op text;
    v_estado_antes text;
    v_estado_depois text;
    v_antes jsonb;
    v_depois jsonb;
    v_saiu boolean;
    v_ver bigint;
    v_n int;
    v_ato text;
BEGIN
    SELECT p INTO v_p FROM _pf_in LIMIT 1;
    v_cod := v_p->>'codigo';
    v_op := v_p->>'operacao';

    SELECT estado INTO v_estado_antes FROM tesauro.conceito_estado WHERE codigo = v_cod;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'PF_NAO_ENCONTRADO:conceito % não existe no banco novo', v_cod
            USING ERRCODE = 'P0002';
    END IF;
    SELECT documento INTO v_antes FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;

    IF v_op = 'definir' THEN
        INSERT INTO tesauro.lastro (
            conceito, obra, tipo, frase, secao, rotulo_na_obra, definicao_na_obra, eh_origem
        ) VALUES (
            v_cod,
            v_p->>'obra',
            v_p->>'tipo',
            v_p->>'frase',
            v_p->>'secao',
            v_p->>'rotulo_na_obra',
            v_p->>'definicao_na_obra',
            COALESCE((v_p->>'eh_origem')::boolean, false)
        )
        ON CONFLICT (conceito, obra, tipo) DO UPDATE
           SET frase = EXCLUDED.frase,
               secao = EXCLUDED.secao,
               rotulo_na_obra = EXCLUDED.rotulo_na_obra,
               definicao_na_obra = EXCLUDED.definicao_na_obra,
               eh_origem = EXCLUDED.eh_origem;
        v_ato := 'lastrear';
    ELSE
        DELETE FROM tesauro.lastro
         WHERE conceito = v_cod
           AND obra = v_p->>'obra'
           AND (v_p->>'tipo' IS NULL OR tipo = v_p->>'tipo');
        GET DIAGNOSTICS v_n = ROW_COUNT;
        IF v_n = 0 THEN
            RAISE EXCEPTION 'PF_NAO_ENCONTRADO:lastro da obra % em % não encontrado', v_p->>'obra', v_cod
                USING ERRCODE = 'P0002';
        END IF;
        v_ato := 'deslastrear';
    END IF;

    UPDATE tesauro.conceito SET atualizado_em = now() WHERE codigo = v_cod;
    SELECT estado INTO v_estado_depois FROM tesauro.conceito_estado WHERE codigo = v_cod;
    SELECT documento INTO v_depois FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;
    v_saiu := (v_estado_antes = 'ativo' AND COALESCE(v_estado_depois, 'rascunho') <> 'ativo');

    INSERT INTO tesauro.evento (sujeito, cadeira, ato, conceito, saiu_de_ativo, antes, depois)
    VALUES (v_p->>'sujeito', v_p->>'cadeira', v_ato, v_cod, v_saiu, v_antes, v_depois)
    RETURNING versao_publicacao INTO v_ver;

    SELECT documento INTO v_depois FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;
    INSERT INTO _pf_out (r) VALUES (jsonb_build_object(
        'codigo', v_cod,
        'ato', v_ato,
        'estado', v_estado_depois,
        'versao_publicacao', v_ver,
        'saiu_de_ativo', v_saiu,
        'conceito', v_depois
    ));
END;
$$;
SELECT r::text FROM _pf_out LIMIT 1;
"""

_SQL_EVIDENCIA = """
DO $$
DECLARE
    v_p jsonb;
    v_cod text;
    v_op text;
    v_estado_antes text;
    v_estado_depois text;
    v_antes jsonb;
    v_depois jsonb;
    v_saiu boolean;
    v_ver bigint;
    v_ev_id bigint;
    v_n int;
    v_ato text;
BEGIN
    SELECT p INTO v_p FROM _pf_in LIMIT 1;
    v_cod := v_p->>'codigo';
    v_op := v_p->>'operacao';

    SELECT estado INTO v_estado_antes FROM tesauro.conceito_estado WHERE codigo = v_cod;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'PF_NAO_ENCONTRADO:conceito % não existe no banco novo', v_cod
            USING ERRCODE = 'P0002';
    END IF;
    SELECT documento INTO v_antes FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;

    IF v_op = 'definir' THEN
        INSERT INTO tesauro.evidencia (conceito, garantia, obra, endereco, evento, texto)
        VALUES (
            v_cod,
            v_p->>'garantia',
            v_p->>'obra',
            v_p->>'endereco',
            v_p->>'evento',
            v_p->>'texto'
        )
        RETURNING id INTO v_ev_id;
        v_ato := 'evidenciar';
    ELSE
        IF v_p->>'id' IS NOT NULL THEN
            DELETE FROM tesauro.evidencia
             WHERE conceito = v_cod AND id = (v_p->>'id')::bigint;
        ELSE
            DELETE FROM tesauro.evidencia
             WHERE conceito = v_cod
               AND garantia = v_p->>'garantia'
               AND (v_p->>'obra' IS NULL OR obra = v_p->>'obra');
        END IF;
        GET DIAGNOSTICS v_n = ROW_COUNT;
        IF v_n = 0 THEN
            RAISE EXCEPTION 'PF_NAO_ENCONTRADO:evidência não encontrada em %', v_cod
                USING ERRCODE = 'P0002';
        END IF;
        v_ato := 'desevidenciar';
    END IF;

    UPDATE tesauro.conceito SET atualizado_em = now() WHERE codigo = v_cod;
    SELECT estado INTO v_estado_depois FROM tesauro.conceito_estado WHERE codigo = v_cod;
    SELECT documento INTO v_depois FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;
    v_saiu := (v_estado_antes = 'ativo' AND COALESCE(v_estado_depois, 'rascunho') <> 'ativo');

    INSERT INTO tesauro.evento (sujeito, cadeira, ato, conceito, saiu_de_ativo, antes, depois)
    VALUES (v_p->>'sujeito', v_p->>'cadeira', v_ato, v_cod, v_saiu, v_antes, v_depois)
    RETURNING versao_publicacao INTO v_ver;

    SELECT documento INTO v_depois FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;
    INSERT INTO _pf_out (r) VALUES (jsonb_build_object(
        'codigo', v_cod,
        'ato', v_ato,
        'evidencia_id', v_ev_id,
        'estado', v_estado_depois,
        'versao_publicacao', v_ver,
        'saiu_de_ativo', v_saiu,
        'conceito', v_depois
    ));
END;
$$;
SELECT r::text FROM _pf_out LIMIT 1;
"""

_SQL_VERBETE = """
DO $$
DECLARE
    v_p jsonb;
    v_cod text;
    v_pref text;
    v_estado_antes text;
    v_estado_depois text;
    v_antes jsonb;
    v_depois jsonb;
    v_saiu boolean;
    v_ver bigint;
    v_secao jsonb;
    v_ordem smallint;
    v_titulo text;
BEGIN
    SELECT p INTO v_p FROM _pf_in LIMIT 1;
    v_cod := v_p->>'codigo';

    SELECT estado, nome_preferido
      INTO v_estado_antes, v_pref
      FROM tesauro.conceito_estado
     WHERE codigo = v_cod;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'PF_NAO_ENCONTRADO:conceito % não existe no banco novo', v_cod
            USING ERRCODE = 'P0002';
    END IF;
    SELECT documento INTO v_antes FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;

    INSERT INTO tesauro.verbete (conceito, abertura)
    VALUES (v_cod, v_p->>'abertura')
    ON CONFLICT (conceito) DO UPDATE SET abertura = EXCLUDED.abertura;

    IF v_p->'secoes' IS NOT NULL AND jsonb_typeof(v_p->'secoes') = 'array' THEN
        DELETE FROM tesauro.verbete_secao WHERE conceito = v_cod;
        v_ordem := 0;
        FOR v_secao IN SELECT value FROM jsonb_array_elements(v_p->'secoes')
        LOOP
            v_ordem := COALESCE((v_secao->>'ordem')::smallint, v_ordem + 1);
            v_titulo := v_secao->>'titulo';
            IF v_titulo = '__AUTO_VIZINHO__' THEN
                v_titulo := format('O que parece %s e não é?', COALESCE(v_pref, v_cod));
            END IF;
            INSERT INTO tesauro.verbete_secao (conceito, ordem, titulo, papel, corpo)
            VALUES (v_cod, v_ordem, v_titulo, v_secao->>'papel', v_secao->>'corpo');
        END LOOP;
    END IF;

    UPDATE tesauro.conceito SET atualizado_em = now() WHERE codigo = v_cod;
    SELECT estado INTO v_estado_depois FROM tesauro.conceito_estado WHERE codigo = v_cod;
    SELECT documento INTO v_depois FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;
    v_saiu := (v_estado_antes = 'ativo' AND COALESCE(v_estado_depois, 'rascunho') <> 'ativo');

    INSERT INTO tesauro.evento (sujeito, cadeira, ato, conceito, saiu_de_ativo, antes, depois)
    VALUES (v_p->>'sujeito', v_p->>'cadeira', 'escrever', v_cod, v_saiu, v_antes, v_depois)
    RETURNING versao_publicacao INTO v_ver;

    SELECT documento INTO v_depois FROM tesauro.ler_conceitos(true) WHERE codigo = v_cod;
    INSERT INTO _pf_out (r) VALUES (jsonb_build_object(
        'codigo', v_cod,
        'ato', 'escrever',
        'estado', v_estado_depois,
        'versao_publicacao', v_ver,
        'saiu_de_ativo', v_saiu,
        'conceito', v_depois
    ));
END;
$$;
SELECT r::text FROM _pf_out LIMIT 1;
"""


@dataclass(frozen=True, slots=True)
class ContextoAutor:
    """Identidade de sujeito e cadeira exigida nas mutações do tesauro."""

    sujeito: str
    cadeira: str | None


@dataclass(frozen=True, slots=True)
class FlagsAnalisadas:
    """Resultado do parser genérico de argumentos CLI."""

    posicionais: tuple[str, ...]
    valores: Mapping[str, str]
    multiplos: Mapping[str, tuple[str, ...]]
    booleanos: frozenset[str]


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


def _registrar_opcao_com_igual(
    tok: str,
    flags_bool: frozenset[str],
    flags_multi: frozenset[str],
    vals: dict[str, str],
    mult: dict[str, list[str]],
    bools: set[str],
) -> None:
    nome, valor = tok.split("=", 1)
    if nome in flags_bool:
        if valor.lower() in {"1", "true", "sim"}:
            bools.add(nome)
    elif nome in flags_multi:
        mult[nome].append(valor)
    else:
        vals[nome] = valor


def analisar_args(
    args: Sequence[str],
    *,
    flags_bool: frozenset[str] = frozenset(),
    flags_multi: frozenset[str] = frozenset(),
    onde: str = "acervo tesauro",
) -> FlagsAnalisadas:
    """Analisa argumentos posicionais e flags `--nome valor` em stdlib pura."""
    pos: list[str] = []
    vals: dict[str, str] = {}
    mult: dict[str, list[str]] = {k: [] for k in flags_multi}
    bools: set[str] = set()
    i = 0
    total = len(args)
    while i < total:
        tok = args[i]
        if tok == "--":
            pos.extend(args[i + 1 :])
            break
        if not tok.startswith("--"):
            pos.append(tok)
            i += 1
            continue
        if "=" in tok:
            _registrar_opcao_com_igual(tok, flags_bool, flags_multi, vals, mult, bools)
            i += 1
            continue
        if tok in flags_bool:
            bools.add(tok)
            i += 1
            continue
        if i + 1 >= total:
            raise _recusar_forma(onde, tok, f"falta o valor da opção {tok}", f"{onde} --help")
        valor = args[i + 1]
        if tok in flags_multi:
            mult[tok].append(valor)
        else:
            vals[tok] = valor
        i += 2
    return FlagsAnalisadas(
        posicionais=tuple(pos),
        valores=vals,
        multiplos={k: tuple(v) for k, v in mult.items()},
        booleanos=frozenset(bools),
    )


def resolver_autor(
    flags: FlagsAnalisadas,
    *,
    env: Mapping[str, str] | None = None,
    onde: str = "acervo tesauro",
) -> ContextoAutor:
    """Resolve sujeito e cadeira a partir de flags ou de PF_SUJEITO / PF_CADEIRA."""
    amb = os.environ if env is None else env
    suj = (flags.valores.get("--sujeito") or amb.get("PF_SUJEITO") or "").strip()
    cad = (flags.valores.get("--cadeira") or amb.get("PF_CADEIRA") or "").strip()
    if not suj and not cad:
        raise _recusar_forma(
            onde,
            "",
            "escrita no tesauro exige sujeito ou cadeira (PF_SUJEITO / PF_CADEIRA ou --sujeito / --cadeira)",
            f"{onde} --help",
        )
    return ContextoAutor(sujeito=suj or cad, cadeira=cad or None)


def validar_codigo(codigo: str, onde: str) -> str:
    """Confere o padrão `c00001` de código de conceito."""
    limpo = (codigo or "").strip()
    if not _RE_CODIGO.fullmatch(limpo):
        raise _recusar_forma(
            onde,
            limpo,
            f"código de conceito '{limpo}' fora do padrão c00001",
            "acervo listar tesauro conceito --incluir-rascunho",
        )
    return limpo


def validar_lingua(lingua: str, onde: str) -> str:
    """Confere o código de língua ISO 639-1 com duas letras."""
    limpa = (lingua or "").strip().lower()
    if not _RE_LINGUA.fullmatch(limpa):
        raise _recusar_forma(
            onde,
            lingua,
            f"língua '{lingua}' inválida; informe código ISO 639-1 de duas letras (ex.: pt, en)",
            f"{onde} --help",
        )
    return limpa


def _exigir_valor(flags: FlagsAnalisadas, nomes: tuple[str, ...], rotulo: str, onde: str) -> str:
    for nome in nomes:
        bruto = (flags.valores.get(nome) or "").strip()
        if bruto:
            return bruto
    raise _recusar_forma(onde, "", f"opção obrigatória ausente: {rotulo} ({' ou '.join(nomes)})", f"{onde} --help")


def _valor_opcional(flags: FlagsAnalisadas, *nomes: str) -> str | None:
    for nome in nomes:
        if nome in flags.valores:
            limpo = flags.valores[nome].strip()
            return limpo or None
    return None


def _parse_inteiro(bruto: str | None, padrao: int, nome: str, onde: str) -> int:
    if bruto is None:
        return padrao
    try:
        return int(bruto)
    except ValueError as exc:
        raise _recusar_forma(onde, bruto, f"{nome} exige número inteiro", f"{onde} --help") from exc


def _com_marca_ensaio(res: Mapping[str, Any] | None, *, ensaio: bool) -> dict[str, Any]:
    saida = dict(res or {})
    if ensaio:
        saida["ensaio"] = True
    return saida


def _ler_conceito(args: Sequence[str], env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = "acervo ler tesauro conceito"
    fl = analisar_args(args, flags_bool=frozenset({"--incluir-rascunho", "--json"}), onde=onde)
    if not fl.posicionais:
        raise _recusar_forma(onde, "", "informe o código do conceito (ex.: c00001)", "acervo listar tesauro conceito")
    codigo = validar_codigo(fl.posicionais[0], onde)
    res = executar_json(
        "acervo",
        _SQL_LER_CONCEITO,
        {"codigo": codigo, "incluir_rascunho": "--incluir-rascunho" in fl.booleanos},
        opcoes=OpcoesExecucao(escrita=False, onde=onde, recebido=codigo),
        env=env,
    )
    if not res or not res.get("encontrado"):
        em_rascunho = bool(res and res.get("existe_em_rascunho"))
        cura = (
            f"conceito {codigo} está em rascunho; repita com --incluir-rascunho para lê-lo"
            if em_rascunho
            else f"conceito {codigo} não encontrado no banco novo"
        )
        proximo = (
            f"acervo ler tesauro conceito {codigo} --incluir-rascunho"
            if em_rascunho
            else "acervo listar tesauro conceito --incluir-rascunho"
        )
        raise Recusa(
            saida=SAIDA_REGRA,
            codigo="nao-encontrado",
            onde=onde,
            recebido=codigo,
            regra="distribuicao:tesauro-leitura",
            cura=cura,
            proximo=proximo,
        )
    return dict(res["conceito"])


def _listar_conceitos(args: Sequence[str], env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = "acervo listar tesauro conceito"
    fl = analisar_args(args, flags_bool=frozenset({"--incluir-rascunho", "--json"}), onde=onde)
    params = {
        "incluir_rascunho": "--incluir-rascunho" in fl.booleanos,
        "termo": _valor_opcional(fl, "--termo"),
        "comunidade": _valor_opcional(fl, "--comunidade"),
        "familia": _valor_opcional(fl, "--familia"),
        "papel": _valor_opcional(fl, "--papel"),
        "raia": _valor_opcional(fl, "--raia"),
        "estado": _valor_opcional(fl, "--estado"),
    }
    res = executar_json(
        "acervo",
        _SQL_LISTAR_CONCEITOS,
        params,
        opcoes=OpcoesExecucao(escrita=False, onde=onde),
        env=env,
    )
    return dict(res or {"total": 0, "itens": []})


def _ler_mudancas(args: Sequence[str], env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = "acervo ler tesauro mudancas"
    fl = analisar_args(args, flags_bool=frozenset({"--incluir-rascunho", "--json"}), onde=onde)
    desde = _parse_inteiro(_valor_opcional(fl, "--desde"), 0, "--desde", onde)
    limite = _parse_inteiro(_valor_opcional(fl, "--limite"), 200, "--limite", onde)
    res = executar_json(
        "acervo",
        _SQL_LER_MUDANCAS,
        {"desde": desde, "incluir_rascunho": "--incluir-rascunho" in fl.booleanos, "limite": limite},
        opcoes=OpcoesExecucao(escrita=False, onde=onde),
        env=env,
    )
    return dict(res or {"total": 0, "ultima_versao": 0, "itens": []})


def _ler_lista(args: Sequence[str], env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = "acervo listar tesauro lista"
    fl = analisar_args(args, flags_bool=frozenset({"--json"}), onde=onde)
    if not fl.posicionais:
        res = executar_json(
            "acervo",
            _SQL_RESUMO_LISTAS,
            {},
            opcoes=OpcoesExecucao(escrita=False, onde=onde),
            env=env,
        )
        return dict(res or {"listas": []})
    nome = fl.posicionais[0].strip().lower()
    if nome not in LISTAS_ORGANIZADORAS:
        validas = ", ".join(sorted(LISTAS_ORGANIZADORAS))
        raise _recusar_forma(onde, nome, f"lista '{nome}' desconhecida; válidas: {validas}", onde)
    tabela, ordem = LISTAS_ORGANIZADORAS[nome]
    filtros: list[str] = []
    params: dict[str, Any] = {}
    raia = _valor_opcional(fl, "--raia")
    camada = _valor_opcional(fl, "--camada")
    if nome in {"papel", "candidata_raiz"} and raia:
        filtros.append("raia = params.p->>'raia'")
        params["raia"] = raia
    if nome == "candidata_raiz" and camada:
        filtros.append("camada = params.p->>'camada'")
        params["camada"] = camada
    where = f"WHERE {' AND '.join(filtros)}" if filtros else ""
    sql = (
        "WITH params AS (SELECT convert_from(decode(:'pf_payload', 'base64'), 'UTF8')::jsonb AS p), "
        f"base AS (SELECT t.* FROM params, {tabela} t {where} ORDER BY {ordem}) "
        f"SELECT jsonb_build_object('lista', '{nome}', 'total', (SELECT count(*) FROM base), "
        "'itens', COALESCE((SELECT jsonb_agg(to_jsonb(base)) FROM base), '[]'::jsonb))::text;"
    )
    res = executar_json("acervo", sql, params, opcoes=OpcoesExecucao(escrita=False, onde=onde, recebido=nome), env=env)
    return dict(res or {"lista": nome, "total": 0, "itens": []})


def _criar_conceito(args: Sequence[str], *, ensaio: bool, env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = "acervo criar tesauro conceito"
    fl = analisar_args(args, flags_bool=frozenset({"--json"}), flags_multi=frozenset({"--variante"}), onde=onde)
    autor = resolver_autor(fl, env=env, onde=onde)
    preferido = _exigir_valor(fl, ("--preferido", "--rotulo"), "nome preferido", onde)
    comunidade = _exigir_valor(fl, ("--comunidade",), "comunidade", onde)
    pergunta = _exigir_valor(fl, ("--pergunta", "--pergunta-competencia"), "pergunta de competência", onde)
    lingua = validar_lingua(_valor_opcional(fl, "--lingua") or "pt", onde)
    codigo = _valor_opcional(fl, "--codigo")
    if codigo is not None:
        codigo = validar_codigo(codigo, onde)

    garantia_nome = _valor_opcional(fl, "--garantia-nome")
    variantes = [
        {"forma": item.strip(), "lingua": lingua, "garantia": garantia_nome}
        for item in fl.multiplos.get("--variante", ())
        if item.strip()
    ]
    payload = {
        "sujeito": autor.sujeito,
        "cadeira": autor.cadeira,
        "ensaio": ensaio,
        "codigo": codigo,
        "preferido": preferido,
        "lingua": lingua,
        "garantia_nome": garantia_nome,
        "comunidade": comunidade,
        "pergunta_competencia": pergunta,
        "familia": _valor_opcional(fl, "--familia"),
        "natureza": _valor_opcional(fl, "--natureza"),
        "estatuto": _valor_opcional(fl, "--estatuto"),
        "nota_historica": _valor_opcional(fl, "--nota-historica"),
        "variantes": variantes,
    }
    res = executar_json(
        "acervo",
        _SQL_CRIAR_CONCEITO,
        payload,
        opcoes=OpcoesExecucao(escrita=True, ensaio=ensaio, onde=onde, recebido=preferido),
        env=env,
    )
    return _com_marca_ensaio(res, ensaio=ensaio)


def _trocar_conceito(args: Sequence[str], *, ensaio: bool, env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = "acervo trocar tesauro conceito"
    fl = analisar_args(args, flags_bool=frozenset({"--json"}), onde=onde)
    autor = resolver_autor(fl, env=env, onde=onde)
    if not fl.posicionais:
        raise _recusar_forma(onde, "", "informe o código do conceito a alterar", onde)
    codigo = validar_codigo(fl.posicionais[0], onde)
    mapa_flags = {
        "--comunidade": "comunidade",
        "--pergunta": "pergunta_competencia",
        "--pergunta-competencia": "pergunta_competencia",
        "--familia": "familia",
        "--natureza": "natureza",
        "--estatuto": "estatuto",
        "--nota-historica": "nota_historica",
    }
    campos = {col: (fl.valores[flag].strip() or None) for flag, col in mapa_flags.items() if flag in fl.valores}
    if not campos:
        raise _recusar_forma(
            onde,
            codigo,
            "informe ao menos um campo a alterar (--comunidade, --pergunta, --familia, --natureza, --estatuto ou --nota-historica)",
            onde,
        )
    res = executar_json(
        "acervo",
        _SQL_TROCAR_CONCEITO,
        {"sujeito": autor.sujeito, "cadeira": autor.cadeira, "codigo": codigo, "campos": campos},
        opcoes=OpcoesExecucao(escrita=True, ensaio=ensaio, onde=onde, recebido=codigo),
        env=env,
    )
    return _com_marca_ensaio(res, ensaio=ensaio)


def _renomear_conceito(args: Sequence[str], *, ensaio: bool, env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = "acervo renomear tesauro conceito"
    fl = analisar_args(args, flags_bool=frozenset({"--json"}), onde=onde)
    autor = resolver_autor(fl, env=env, onde=onde)
    if not fl.posicionais:
        raise _recusar_forma(onde, "", "informe o código do conceito a renomear", onde)
    codigo = validar_codigo(fl.posicionais[0], onde)
    preferido = _exigir_valor(fl, ("--preferido", "--para", "--rotulo"), "novo nome preferido", onde)
    lingua = validar_lingua(_valor_opcional(fl, "--lingua") or "pt", onde)
    res = executar_json(
        "acervo",
        _SQL_RENOMEAR_CONCEITO,
        {
            "sujeito": autor.sujeito,
            "cadeira": autor.cadeira,
            "codigo": codigo,
            "preferido": preferido,
            "lingua": lingua,
            "garantia_nome": _valor_opcional(fl, "--garantia-nome"),
            "nota_historica": _valor_opcional(fl, "--nota-historica"),
        },
        opcoes=OpcoesExecucao(escrita=True, ensaio=ensaio, onde=onde, recebido=codigo),
        env=env,
    )
    return _com_marca_ensaio(res, ensaio=ensaio)


def _apagar_conceito(args: Sequence[str], *, ensaio: bool, env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = "acervo apagar tesauro conceito"
    fl = analisar_args(args, flags_bool=frozenset({"--json"}), onde=onde)
    autor = resolver_autor(fl, env=env, onde=onde)
    if not fl.posicionais:
        raise _recusar_forma(onde, "", "informe o código do conceito a apagar", onde)
    codigo = validar_codigo(fl.posicionais[0], onde)
    motivo = _exigir_valor(fl, ("--motivo",), "motivo do apagamento", onde)
    res = executar_json(
        "acervo",
        _SQL_APAGAR_CONCEITO,
        {"sujeito": autor.sujeito, "cadeira": autor.cadeira, "codigo": codigo, "motivo": motivo},
        opcoes=OpcoesExecucao(escrita=True, ensaio=ensaio, onde=onde, recebido=codigo),
        env=env,
    )
    return _com_marca_ensaio(res, ensaio=ensaio)


def _mutar_rotulo(operacao: str, args: Sequence[str], *, ensaio: bool, env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = f"acervo {'definir' if operacao == 'definir' else 'retirar'} tesauro rotulo"
    fl = analisar_args(args, flags_bool=frozenset({"--json"}), onde=onde)
    autor = resolver_autor(fl, env=env, onde=onde)
    if not fl.posicionais:
        raise _recusar_forma(onde, "", "informe o código do conceito", onde)
    codigo = validar_codigo(fl.posicionais[0], onde)
    forma = _exigir_valor(fl, ("--forma", "--rotulo"), "forma do rótulo", onde)
    lingua = validar_lingua(_valor_opcional(fl, "--lingua") or "pt", onde)
    tipo = _valor_opcional(fl, "--tipo") or "variante"
    if operacao == "definir" and tipo not in {"preferido", "variante"}:
        raise _recusar_forma(onde, tipo, "tipo de rótulo deve ser 'preferido' ou 'variante'", onde)
    res = executar_json(
        "acervo",
        _SQL_ROTULO,
        {
            "operacao": operacao,
            "sujeito": autor.sujeito,
            "cadeira": autor.cadeira,
            "codigo": codigo,
            "forma": forma,
            "lingua": lingua,
            "tipo": tipo,
            "garantia": _valor_opcional(fl, "--garantia"),
        },
        opcoes=OpcoesExecucao(escrita=True, ensaio=ensaio, onde=onde, recebido=f"{codigo}:{forma}"),
        env=env,
    )
    return _com_marca_ensaio(res, ensaio=ensaio)


def _mutar_papel(operacao: str, args: Sequence[str], *, ensaio: bool, env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = f"acervo {'definir' if operacao == 'definir' else 'retirar'} tesauro papel"
    fl = analisar_args(args, flags_bool=frozenset({"--json"}), onde=onde)
    autor = resolver_autor(fl, env=env, onde=onde)
    if not fl.posicionais:
        raise _recusar_forma(onde, "", "informe o código do conceito", onde)
    codigo = validar_codigo(fl.posicionais[0], onde)
    papel = _exigir_valor(fl, ("--papel",), "papel na escada", onde)
    res = executar_json(
        "acervo",
        _SQL_PAPEL,
        {
            "operacao": operacao,
            "sujeito": autor.sujeito,
            "cadeira": autor.cadeira,
            "codigo": codigo,
            "papel": papel,
            "camada": _valor_opcional(fl, "--camada"),
        },
        opcoes=OpcoesExecucao(escrita=True, ensaio=ensaio, onde=onde, recebido=f"{codigo}:{papel}"),
        env=env,
    )
    return _com_marca_ensaio(res, ensaio=ensaio)


def _mutar_ligacao(operacao: str, args: Sequence[str], *, ensaio: bool, env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = f"acervo {'relacionar' if operacao == 'ligar' else 'desrelacionar'} tesauro"
    fl = analisar_args(args, flags_bool=frozenset({"--json"}), onde=onde)
    autor = resolver_autor(fl, env=env, onde=onde)
    if len(fl.posicionais) < _PAR_CONCEITOS:
        raise _recusar_forma(
            onde,
            " ".join(fl.posicionais),
            "informe origem e destino (ex.: c00001 c00002 --tipo generica)",
            onde,
        )
    origem = validar_codigo(fl.posicionais[0], onde)
    destino = validar_codigo(fl.posicionais[1], onde)
    tipo = _exigir_valor(fl, ("--tipo",), "tipo da ligação", onde)
    res = executar_json(
        "acervo",
        _SQL_LIGACAO,
        {
            "operacao": operacao,
            "sujeito": autor.sujeito,
            "cadeira": autor.cadeira,
            "origem": origem,
            "destino": destino,
            "tipo": tipo,
            "frase": _valor_opcional(fl, "--frase"),
        },
        opcoes=OpcoesExecucao(escrita=True, ensaio=ensaio, onde=onde, recebido=f"{origem}->{destino}:{tipo}"),
        env=env,
    )
    return _com_marca_ensaio(res, ensaio=ensaio)


def _mutar_lastro(operacao: str, args: Sequence[str], *, ensaio: bool, env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = f"acervo {'definir' if operacao == 'definir' else 'retirar'} tesauro lastro"
    fl = analisar_args(args, flags_bool=frozenset({"--origem", "--eh-origem", "--json"}), onde=onde)
    autor = resolver_autor(fl, env=env, onde=onde)
    if not fl.posicionais:
        raise _recusar_forma(onde, "", "informe o código do conceito", onde)
    codigo = validar_codigo(fl.posicionais[0], onde)
    obra = _exigir_valor(fl, ("--obra",), "UUID da obra", onde)
    tipo = _exigir_valor(fl, ("--tipo",), "tipo do lastro", onde) if operacao == "definir" else _valor_opcional(fl, "--tipo")
    frase = _exigir_valor(fl, ("--frase",), "frase do lastro", onde) if operacao == "definir" else None
    res = executar_json(
        "acervo",
        _SQL_LASTRO,
        {
            "operacao": operacao,
            "sujeito": autor.sujeito,
            "cadeira": autor.cadeira,
            "codigo": codigo,
            "obra": obra,
            "tipo": tipo,
            "frase": frase,
            "secao": _valor_opcional(fl, "--secao"),
            "rotulo_na_obra": _valor_opcional(fl, "--rotulo-na-obra"),
            "definicao_na_obra": _valor_opcional(fl, "--definicao-na-obra"),
            "eh_origem": bool({"--origem", "--eh-origem"} & fl.booleanos),
        },
        opcoes=OpcoesExecucao(escrita=True, ensaio=ensaio, onde=onde, recebido=f"{codigo}:{obra}"),
        env=env,
    )
    return _com_marca_ensaio(res, ensaio=ensaio)


def _mutar_evidencia(operacao: str, args: Sequence[str], *, ensaio: bool, env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = f"acervo {'definir' if operacao == 'definir' else 'retirar'} tesauro evidencia"
    fl = analisar_args(args, flags_bool=frozenset({"--json"}), onde=onde)
    autor = resolver_autor(fl, env=env, onde=onde)
    if not fl.posicionais:
        raise _recusar_forma(onde, "", "informe o código do conceito", onde)
    codigo = validar_codigo(fl.posicionais[0], onde)
    ev_id = _valor_opcional(fl, "--id")
    if operacao == "definir":
        garantia = _exigir_valor(fl, ("--garantia",), "garantia", onde)
        texto = _exigir_valor(fl, ("--texto",), "texto da evidência", onde)
    else:
        garantia = _valor_opcional(fl, "--garantia")
        texto = None
        if ev_id is None and garantia is None:
            raise _recusar_forma(onde, codigo, "informe --id ou --garantia para retirar evidência", onde)
    if ev_id is not None:
        _parse_inteiro(ev_id, 0, "--id", onde)
    res = executar_json(
        "acervo",
        _SQL_EVIDENCIA,
        {
            "operacao": operacao,
            "sujeito": autor.sujeito,
            "cadeira": autor.cadeira,
            "codigo": codigo,
            "id": ev_id,
            "garantia": garantia,
            "obra": _valor_opcional(fl, "--obra"),
            "endereco": _valor_opcional(fl, "--endereco"),
            "evento": _valor_opcional(fl, "--evento"),
            "texto": texto,
        },
        opcoes=OpcoesExecucao(escrita=True, ensaio=ensaio, onde=onde, recebido=codigo),
        env=env,
    )
    return _com_marca_ensaio(res, ensaio=ensaio)


def _parse_secoes_json(bruto_json: str, onde: str) -> list[dict[str, str]]:
    try:
        texto = Path(bruto_json[1:]).read_text(encoding="utf-8") if bruto_json.startswith("@") else bruto_json
        itens = json.loads(texto)
    except (OSError, json.JSONDecodeError) as exc:
        raise _recusar_forma(onde, bruto_json[:80], f"--secoes-json inválido: {exc}", onde) from exc
    if not isinstance(itens, list):
        raise _recusar_forma(onde, bruto_json[:80], "--secoes-json deve ser uma lista JSON", onde)
    secoes: list[dict[str, str]] = []
    for item in itens:
        if not isinstance(item, dict):
            raise _recusar_forma(onde, str(item)[:80], "cada seção em --secoes-json deve ser um objeto", onde)
        papel = str(item.get("papel") or "").strip()
        titulo = str(item.get("titulo") or "").strip()
        corpo = str(item.get("corpo") or "").strip()
        if papel not in _PAPEIS_SECAO or not titulo or not corpo:
            raise _recusar_forma(onde, papel, "seção exige papel (vizinho|caso|livre), titulo e corpo", onde)
        secoes.append({"papel": papel, "titulo": titulo, "corpo": corpo})
    return secoes


def _carregar_secoes_verbete(fl: FlagsAnalisadas, onde: str) -> list[dict[str, str]] | None:
    secoes: list[dict[str, str]] = []
    bruto_json = _valor_opcional(fl, "--secoes-json")
    if bruto_json is not None:
        secoes.extend(_parse_secoes_json(bruto_json, onde))
    vizinho = _valor_opcional(fl, "--vizinho")
    if vizinho is not None:
        titulo_viz = _valor_opcional(fl, "--vizinho-titulo") or "__AUTO_VIZINHO__"
        secoes.append({"papel": "vizinho", "titulo": titulo_viz, "corpo": vizinho})
    caso = _valor_opcional(fl, "--caso")
    if caso is not None:
        secoes.append({"papel": "caso", "titulo": "Um caso", "corpo": caso})
    for bruto in fl.multiplos.get("--secao", ()):
        partes = bruto.split("::", _PARTES_SECAO_MIN - 1)
        if len(partes) < _PARTES_SECAO_MIN:
            raise _recusar_forma(onde, bruto, "use --secao papel::titulo::corpo", onde)
        papel, titulo, corpo = (p.strip() for p in partes)
        if papel not in _PAPEIS_SECAO or not titulo or not corpo:
            raise _recusar_forma(onde, bruto, "papel da seção deve ser vizinho, caso ou livre, com título e corpo", onde)
        secoes.append({"papel": papel, "titulo": titulo, "corpo": corpo})
    return secoes or None


def _escrever_verbete(args: Sequence[str], *, ensaio: bool, env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = "acervo escrever tesauro verbete"
    fl = analisar_args(args, flags_bool=frozenset({"--json"}), flags_multi=frozenset({"--secao"}), onde=onde)
    autor = resolver_autor(fl, env=env, onde=onde)
    if not fl.posicionais:
        raise _recusar_forma(onde, "", "informe o código do conceito", onde)
    codigo = validar_codigo(fl.posicionais[0], onde)
    abertura = _exigir_valor(fl, ("--abertura",), "abertura do verbete", onde)
    secoes = _carregar_secoes_verbete(fl, onde)
    res = executar_json(
        "acervo",
        _SQL_VERBETE,
        {
            "sujeito": autor.sujeito,
            "cadeira": autor.cadeira,
            "codigo": codigo,
            "abertura": abertura,
            "secoes": secoes,
        },
        opcoes=OpcoesExecucao(escrita=True, ensaio=ensaio, onde=onde, recebido=codigo),
        env=env,
    )
    return _com_marca_ensaio(res, ensaio=ensaio)


def _trocar_candidata_raiz(args: Sequence[str], *, ensaio: bool, env: Mapping[str, str] | None) -> dict[str, Any]:
    onde = "acervo trocar tesauro candidata_raiz"
    fl = analisar_args(args, flags_bool=frozenset({"--json"}), onde=onde)
    autor = resolver_autor(fl, env=env, onde=onde)
    if not fl.posicionais:
        raise _recusar_forma(onde, "", "informe o id da candidata_raiz a alterar", onde)
    bruto_id = fl.posicionais[0].strip()
    if not bruto_id.isdigit() or int(bruto_id) <= 0:
        raise _recusar_forma(onde, bruto_id, "id de candidata_raiz deve ser inteiro positivo", onde)
    cand_id = int(bruto_id)
    camada = _exigir_valor(fl, ("--camada",), "camada (nucleo|subnivel|terciaria|fora)", onde).lower()
    if camada not in _CAMADAS_CANDIDATA_RAIZ:
        validas = ", ".join(sorted(_CAMADAS_CANDIDATA_RAIZ))
        raise _recusar_forma(onde, camada, f"camada inválida; use: {validas}", onde)
    payload: dict[str, Any] = {
        "sujeito": autor.sujeito,
        "cadeira": autor.cadeira,
        "id": cand_id,
        "camada": camada,
    }
    if "--nota" in fl.valores:
        payload["nota"] = fl.valores["--nota"].strip() or None
    res = executar_json(
        "acervo",
        _SQL_TROCAR_CANDIDATA_RAIZ,
        payload,
        opcoes=OpcoesExecucao(escrita=True, ensaio=ensaio, onde=onde, recebido=str(cand_id)),
        env=env,
    )
    return _com_marca_ensaio(res, ensaio=ensaio)


def _normalizar_entidade(raw: str) -> str:
    mapa = {
        "conceitos": "conceito",
        "rotulos": "rotulo",
        "papeis": "papel",
        "ligacoes": "ligacao",
        "lastros": "lastro",
        "evidencias": "evidencia",
        "listas": "lista",
        "mudanca": "mudancas",
        "candidata-raiz": "candidata_raiz",
        "candidatas_raiz": "candidata_raiz",
        "candidatas-raiz": "candidata_raiz",
    }
    limpo = raw.strip().lower()
    return mapa.get(limpo, limpo)


_HandlerLeitura = Callable[[Sequence[str], Mapping[str, str] | None], dict[str, Any]]
_HandlerEscrita = Callable[[Sequence[str], bool, Mapping[str, str] | None], dict[str, Any]]

_LEITURAS: dict[tuple[str, str], _HandlerLeitura] = {
    ("ler", "conceito"): _ler_conceito,
    ("ler", "mudancas"): _ler_mudancas,
    ("ler", "lista"): _ler_lista,
    ("listar", "conceito"): _listar_conceitos,
    ("listar", "mudancas"): _ler_mudancas,
    ("listar", "lista"): _ler_lista,
}

_ESCRITAS: dict[tuple[str, str], _HandlerEscrita] = {
    ("criar", "conceito"): lambda a, e, env: _criar_conceito(a, ensaio=e, env=env),
    ("criar", "rotulo"): lambda a, e, env: _mutar_rotulo("definir", a, ensaio=e, env=env),
    ("criar", "papel"): lambda a, e, env: _mutar_papel("definir", a, ensaio=e, env=env),
    ("criar", "lastro"): lambda a, e, env: _mutar_lastro("definir", a, ensaio=e, env=env),
    ("criar", "evidencia"): lambda a, e, env: _mutar_evidencia("definir", a, ensaio=e, env=env),
    ("definir", "conceito"): lambda a, e, env: _criar_conceito(a, ensaio=e, env=env),
    ("definir", "rotulo"): lambda a, e, env: _mutar_rotulo("definir", a, ensaio=e, env=env),
    ("definir", "papel"): lambda a, e, env: _mutar_papel("definir", a, ensaio=e, env=env),
    ("definir", "lastro"): lambda a, e, env: _mutar_lastro("definir", a, ensaio=e, env=env),
    ("definir", "evidencia"): lambda a, e, env: _mutar_evidencia("definir", a, ensaio=e, env=env),
    ("retirar", "rotulo"): lambda a, e, env: _mutar_rotulo("retirar", a, ensaio=e, env=env),
    ("retirar", "papel"): lambda a, e, env: _mutar_papel("retirar", a, ensaio=e, env=env),
    ("retirar", "lastro"): lambda a, e, env: _mutar_lastro("retirar", a, ensaio=e, env=env),
    ("retirar", "evidencia"): lambda a, e, env: _mutar_evidencia("retirar", a, ensaio=e, env=env),
    ("apagar", "conceito"): lambda a, e, env: _apagar_conceito(a, ensaio=e, env=env),
    ("apagar", "rotulo"): lambda a, e, env: _mutar_rotulo("retirar", a, ensaio=e, env=env),
    ("apagar", "papel"): lambda a, e, env: _mutar_papel("retirar", a, ensaio=e, env=env),
    ("apagar", "lastro"): lambda a, e, env: _mutar_lastro("retirar", a, ensaio=e, env=env),
    ("apagar", "evidencia"): lambda a, e, env: _mutar_evidencia("retirar", a, ensaio=e, env=env),
    ("trocar", "conceito"): lambda a, e, env: _trocar_conceito(a, ensaio=e, env=env),
    ("trocar", "candidata_raiz"): lambda a, e, env: _trocar_candidata_raiz(a, ensaio=e, env=env),
    ("renomear", "conceito"): lambda a, e, env: _renomear_conceito(a, ensaio=e, env=env),
    ("escrever", "verbete"): lambda a, e, env: _escrever_verbete(a, ensaio=e, env=env),
}

_ENSAIOS_PERMITIDOS = frozenset(
    {"criar", "trocar", "renomear", "escrever", "definir", "retirar", "relacionar", "desrelacionar", "apagar"}
)


def executar_ato_conceito(
    ato: str,
    args: Sequence[str],
    *,
    ensaio: bool = False,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Despacha um ato da partição tesauro sobre conceitos, partes do conceito, mudanças ou listas."""
    onde = f"acervo {ato} tesauro"
    if ato == "ensaiar":
        if not args:
            raise _recusar_forma(onde, "", "informe o ato de escrita a ensaiar após ensaiar tesauro", onde)
        subato = args[0].strip().lower()
        if subato not in _ENSAIOS_PERMITIDOS:
            raise _recusar_forma(onde, subato, f"ensaiar aceita: {', '.join(sorted(_ENSAIOS_PERMITIDOS))}", onde)
        return executar_ato_conceito(subato, args[1:], ensaio=True, env=env)

    if ato in {"relacionar", "desrelacionar"}:
        op = "ligar" if ato == "relacionar" else "desligar"
        resto = args[1:] if args and _normalizar_entidade(args[0]) in {"ligacao", "conceito"} else args
        return _mutar_ligacao(op, resto, ensaio=ensaio, env=env)

    if not args:
        raise _recusar_forma(onde, "", f"informe a entidade alvo em {onde} <entidade> ...", onde)

    entidade = _normalizar_entidade(args[0])
    resto = args[1:]

    handler_leitura = _LEITURAS.get((ato, entidade))
    if handler_leitura is not None:
        return handler_leitura(resto, env)

    handler_escrita = _ESCRITAS.get((ato, entidade))
    if handler_escrita is not None:
        return handler_escrita(resto, ensaio, env)

    raise _recusar_forma(
        onde,
        entidade,
        f"entidade '{entidade}' inválida para acervo {ato} tesauro",
        f"acervo {ato} --help",
    )
