-- 004_vistas_leitura.sql
-- Banco: acervo (PostgreSQL 18.7, contêiner rag-extractor-pg)
-- Visão de estado do conceito por predicado (tesauro.conceito_estado) e
-- funções estáveis de leitura ampla em JSON v1 (tesauro.ler_conceitos e tesauro.ler_mudancas).
-- Sem BEGIN/COMMIT internos e sem papel restrito de leitura (política 0007).

CREATE OR REPLACE VIEW tesauro.conceito_estado AS
SELECT
    c.codigo,
    CASE
        WHEN c.familia IS NOT NULL
         AND c.natureza IS NOT NULL
         AND c.estatuto IS NOT NULL
         AND pref.forma IS NOT NULL
         AND v.conceito IS NOT NULL
         AND EXISTS (
             SELECT 1
               FROM tesauro.verbete_secao vs
              WHERE vs.conceito = c.codigo
                AND vs.papel = 'vizinho'
                AND btrim(vs.corpo) <> ''
         )
         AND EXISTS (
             SELECT 1
               FROM tesauro.verbete_secao vs
              WHERE vs.conceito = c.codigo
                AND vs.papel = 'caso'
                AND btrim(vs.corpo) <> ''
         )
         AND EXISTS (
             SELECT 1
               FROM tesauro.evidencia ev
              WHERE ev.conceito = c.codigo
         )
         AND EXISTS (
             SELECT 1
               FROM tesauro.lastro la
              WHERE la.conceito = c.codigo
         )
        THEN 'ativo'
        ELSE 'rascunho'
    END AS estado,
    pref.forma AS nome_preferido,
    pref.lingua AS lingua_preferida,
    COALESCE(ev_max.versao, 0::bigint) AS versao
FROM tesauro.conceito c
LEFT JOIN LATERAL (
    SELECT r.forma, r.lingua
      FROM tesauro.rotulo r
     WHERE r.conceito = c.codigo
       AND r.tipo = 'preferido'
     LIMIT 1
) pref ON true
LEFT JOIN tesauro.verbete v
       ON v.conceito = c.codigo
      AND btrim(v.abertura) <> ''
LEFT JOIN LATERAL (
    SELECT max(e.versao_publicacao) AS versao
      FROM tesauro.evento e
     WHERE e.conceito = c.codigo
) ev_max ON true;

COMMENT ON VIEW tesauro.conceito_estado IS
    'Estado derivado do conceito (ativo ou rascunho) pelo predicado completo de 2026.4392.r7, sem coluna gravada.';

CREATE OR REPLACE FUNCTION tesauro.ler_conceitos(
    incluir_rascunho boolean DEFAULT false
)
RETURNS TABLE (
    codigo text,
    versao bigint,
    estado text,
    documento jsonb
)
LANGUAGE sql
STABLE
SECURITY INVOKER
AS $$
WITH RECURSIVE
visiveis AS (
    SELECT ce.codigo, ce.versao, ce.estado, ce.nome_preferido, ce.lingua_preferida
      FROM tesauro.conceito_estado ce
     WHERE incluir_rascunho OR ce.estado = 'ativo'
),
subida(raiz, no_atual, profundidade, caminho_arr) AS (
    SELECT v.codigo AS raiz,
           v.codigo AS no_atual,
           0 AS profundidade,
           ARRAY[v.codigo] AS caminho_arr
      FROM visiveis v
    UNION ALL
    SELECT s.raiz,
           l.destino AS no_atual,
           s.profundidade + 1 AS profundidade,
           s.caminho_arr || l.destino AS caminho_arr
      FROM subida s
      JOIN tesauro.ligacao l
        ON l.origem = s.no_atual
       AND l.tipo = 'generica'
      JOIN visiveis v2
        ON v2.codigo = l.destino
     WHERE NOT s.em_ciclo
) CYCLE no_atual SET em_ciclo USING ciclo_subida,
pais_agregados AS (
    SELECT
        s.raiz AS conceito,
        s.no_atual AS alvo,
        min(s.profundidade) AS profundidade,
        jsonb_agg(to_jsonb(s.caminho_arr) ORDER BY s.profundidade, s.caminho_arr) AS proveniencias
      FROM subida s
     WHERE s.profundidade > 0
       AND NOT s.em_ciclo
     GROUP BY s.raiz, s.no_atual
),
pais_json AS (
    SELECT
        p.conceito,
        jsonb_agg(
            jsonb_build_object(
                'codigo', p.alvo,
                'origem', p.conceito,
                'destino', p.alvo,
                'direcao', 'subida',
                'tipo', 'generica',
                'frase', NULL,
                'profundidade', p.profundidade,
                'proveniencias', p.proveniencias
            )
            ORDER BY p.profundidade, p.alvo
        ) AS itens
      FROM pais_agregados p
     GROUP BY p.conceito
),
descida(raiz, no_atual, profundidade, caminho_arr) AS (
    SELECT v.codigo AS raiz,
           v.codigo AS no_atual,
           0 AS profundidade,
           ARRAY[v.codigo] AS caminho_arr
      FROM visiveis v
    UNION ALL
    SELECT d.raiz,
           l.origem AS no_atual,
           d.profundidade + 1 AS profundidade,
           d.caminho_arr || l.origem AS caminho_arr
      FROM descida d
      JOIN tesauro.ligacao l
        ON l.destino = d.no_atual
       AND l.tipo = 'generica'
      JOIN visiveis v2
        ON v2.codigo = l.origem
     WHERE NOT d.em_ciclo
) CYCLE no_atual SET em_ciclo USING ciclo_descida,
filhos_agregados AS (
    SELECT
        d.raiz AS conceito,
        d.no_atual AS alvo,
        min(d.profundidade) AS profundidade,
        jsonb_agg(to_jsonb(d.caminho_arr) ORDER BY d.profundidade, d.caminho_arr) AS proveniencias
      FROM descida d
     WHERE d.profundidade > 0
       AND NOT d.em_ciclo
     GROUP BY d.raiz, d.no_atual
),
filhos_json AS (
    SELECT
        f.conceito,
        jsonb_agg(
            jsonb_build_object(
                'codigo', f.alvo,
                'origem', f.alvo,
                'destino', f.conceito,
                'direcao', 'descida',
                'tipo', 'generica',
                'frase', NULL,
                'profundidade', f.profundidade,
                'proveniencias', f.proveniencias
            )
            ORDER BY f.profundidade, f.alvo
        ) AS itens
      FROM filhos_agregados f
     GROUP BY f.conceito
),
laterais_expandidas AS (
    SELECT
        l.origem AS conceito,
        l.destino AS alvo,
        l.origem AS origem,
        l.destino AS destino,
        CASE WHEN tl.simetrica THEN 'simetrica' ELSE 'saida' END AS direcao,
        l.tipo,
        l.frase,
        ARRAY[l.origem, l.destino] AS caminho_arr
      FROM tesauro.ligacao l
      JOIN tesauro.tipo_ligacao tl
        ON tl.chave = l.tipo
       AND tl.categoria = 'lateral'
      JOIN visiveis v1 ON v1.codigo = l.origem
      JOIN visiveis v2 ON v2.codigo = l.destino
    UNION ALL
    SELECT
        l.destino AS conceito,
        l.origem AS alvo,
        CASE WHEN tl.simetrica THEN l.destino ELSE l.origem END AS origem,
        CASE WHEN tl.simetrica THEN l.origem ELSE l.destino END AS destino,
        CASE WHEN tl.simetrica THEN 'simetrica' ELSE 'entrada' END AS direcao,
        l.tipo,
        l.frase,
        ARRAY[l.destino, l.origem] AS caminho_arr
      FROM tesauro.ligacao l
      JOIN tesauro.tipo_ligacao tl
        ON tl.chave = l.tipo
       AND tl.categoria = 'lateral'
      JOIN visiveis v1 ON v1.codigo = l.origem
      JOIN visiveis v2 ON v2.codigo = l.destino
),
laterais_json AS (
    SELECT
        la.conceito,
        jsonb_agg(
            jsonb_build_object(
                'codigo', la.alvo,
                'origem', la.origem,
                'destino', la.destino,
                'direcao', la.direcao,
                'tipo', la.tipo,
                'frase', la.frase,
                'profundidade', 1,
                'proveniencias', jsonb_build_array(to_jsonb(la.caminho_arr))
            )
            ORDER BY la.tipo, la.direcao, la.alvo
        ) AS itens
      FROM laterais_expandidas la
     GROUP BY la.conceito
),
disjuntas_expandidas AS (
    SELECT l.origem AS conceito, l.destino AS alvo, l.frase
      FROM tesauro.ligacao l
      JOIN visiveis v1 ON v1.codigo = l.origem
      JOIN visiveis v2 ON v2.codigo = l.destino
     WHERE l.tipo = 'disjunta'
    UNION ALL
    SELECT l.destino AS conceito, l.origem AS alvo, l.frase
      FROM tesauro.ligacao l
      JOIN visiveis v1 ON v1.codigo = l.origem
      JOIN visiveis v2 ON v2.codigo = l.destino
     WHERE l.tipo = 'disjunta'
),
disjuntas_json AS (
    SELECT
        dj.conceito,
        jsonb_agg(
            jsonb_build_object(
                'codigo', dj.alvo,
                'frase', dj.frase
            )
            ORDER BY dj.alvo
        ) AS itens
      FROM disjuntas_expandidas dj
     GROUP BY dj.conceito
)
SELECT
    v.codigo,
    v.versao,
    v.estado,
    jsonb_build_object(
        'versao_contrato', 1,
        'codigo', v.codigo,
        'versao', v.versao,
        'estado', v.estado,
        'ficha', jsonb_build_object(
            'comunidade', c.comunidade,
            'pergunta_competencia', c.pergunta_competencia,
            'familia', c.familia,
            'natureza', c.natureza,
            'estatuto', c.estatuto,
            'nota_historica', c.nota_historica,
            'nome_preferido', v.nome_preferido,
            'lingua_preferida', v.lingua_preferida
        ),
        'nomes', COALESCE((
            SELECT jsonb_agg(
                jsonb_build_object(
                    'forma', r.forma,
                    'lingua', r.lingua,
                    'tipo', r.tipo,
                    'garantia', r.garantia
                )
                ORDER BY (r.tipo = 'preferido') DESC, r.lingua, lower(r.forma)
            )
              FROM tesauro.rotulo r
             WHERE r.conceito = v.codigo
        ), '[]'::jsonb),
        'pais', COALESCE(pj.itens, '[]'::jsonb),
        'filhos', COALESCE(fj.itens, '[]'::jsonb),
        'laterais', COALESCE(lj.itens, '[]'::jsonb),
        'disjuntas', COALESCE(dj.itens, '[]'::jsonb),
        'papeis', COALESCE((
            SELECT jsonb_agg(
                jsonb_build_object(
                    'papel', ex.papel,
                    'raia', p.raia,
                    'degrau', p.degrau,
                    'camada', ex.camada
                )
                ORDER BY p.raia, p.degrau, ex.papel
            )
              FROM tesauro.exercicio ex
              JOIN tesauro.papel p ON p.chave = ex.papel
             WHERE ex.conceito = v.codigo
        ), '[]'::jsonb),
        'garantias', COALESCE((
            SELECT jsonb_agg(
                jsonb_build_object(
                    'garantia', ev.garantia,
                    'obra', ev.obra,
                    'endereco', ev.endereco,
                    'evento', ev.evento,
                    'texto', ev.texto
                )
                ORDER BY ev.id
            )
              FROM tesauro.evidencia ev
             WHERE ev.conceito = v.codigo
        ), '[]'::jsonb),
        'lastro', COALESCE((
            SELECT jsonb_agg(
                jsonb_build_object(
                    'obra', la.obra,
                    'tipo', la.tipo,
                    'frase', la.frase,
                    'secao', la.secao,
                    'rotulo_na_obra', la.rotulo_na_obra,
                    'definicao_na_obra', la.definicao_na_obra,
                    'eh_origem', la.eh_origem
                )
                ORDER BY la.eh_origem DESC, la.obra, la.tipo
            )
              FROM tesauro.lastro la
             WHERE la.conceito = v.codigo
        ), '[]'::jsonb),
        'verbete', (
            SELECT jsonb_build_object(
                'abertura', vb.abertura,
                'secoes', COALESCE((
                    SELECT jsonb_agg(
                        jsonb_build_object(
                            'ordem', vs.ordem,
                            'titulo', vs.titulo,
                            'papel', vs.papel,
                            'corpo', vs.corpo
                        )
                        ORDER BY vs.ordem
                    )
                      FROM tesauro.verbete_secao vs
                     WHERE vs.conceito = vb.conceito
                ), '[]'::jsonb)
            )
              FROM tesauro.verbete vb
             WHERE vb.conceito = v.codigo
        )
    ) AS documento
FROM visiveis v
JOIN tesauro.conceito c ON c.codigo = v.codigo
LEFT JOIN pais_json pj ON pj.conceito = v.codigo
LEFT JOIN filhos_json fj ON fj.conceito = v.codigo
LEFT JOIN laterais_json lj ON lj.conceito = v.codigo
LEFT JOIN disjuntas_json dj ON dj.conceito = v.codigo
ORDER BY v.codigo;
$$;

COMMENT ON FUNCTION tesauro.ler_conceitos(boolean) IS
    'Distribuição de leitura do tesauro (contrato JSON v1): entrega conceitos inteiros sem rascunho por padrão, com corte de ciclo nativo (CYCLE).';

CREATE OR REPLACE FUNCTION tesauro.ler_mudancas(
    desde_versao bigint DEFAULT 0,
    incluir_rascunho boolean DEFAULT false
)
RETURNS TABLE (
    versao_publicacao bigint,
    seq bigint,
    em timestamptz,
    sujeito text,
    cadeira text,
    ato text,
    conceito text,
    estado_atual text,
    saiu_de_ativo boolean,
    antes jsonb,
    depois jsonb
)
LANGUAGE sql
STABLE
SECURITY INVOKER
AS $$
SELECT
    e.versao_publicacao,
    e.seq,
    e.em,
    e.sujeito,
    e.cadeira,
    e.ato,
    e.conceito,
    CASE
        WHEN e.conceito IS NULL THEN NULL
        WHEN ce.codigo IS NULL THEN 'apagado'
        ELSE ce.estado
    END AS estado_atual,
    e.saiu_de_ativo,
    e.antes,
    e.depois
FROM tesauro.evento e
LEFT JOIN tesauro.conceito_estado ce
       ON ce.codigo = e.conceito
WHERE e.versao_publicacao > desde_versao
  AND (
      incluir_rascunho
      OR ce.estado = 'ativo'
      OR e.saiu_de_ativo
      OR e.ato = 'apagar'
  )
ORDER BY e.versao_publicacao ASC;
$$;

COMMENT ON FUNCTION tesauro.ler_mudancas(bigint, boolean) IS
    'Fluxo incremental de mudanças por versao_publicacao; emite sempre saída de ativo e apagamento mesmo sem incluir rascunho (2026.4392.r23).';
