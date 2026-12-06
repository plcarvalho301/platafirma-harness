-- 005_vistas_conferencia.sql
-- Banco: acervo (PostgreSQL 18.7, contêiner rag-extractor-pg)
-- Onze vistas de conferência internas ao esquema tesauro (resultado vazio = conforme).
-- Todas leem ativos e rascunhos por padrão; conferências cruzadas com rag_extractor ficam na aplicação (#4807).
-- Sem BEGIN/COMMIT internos.

-- 1. conf_ciclo: ligação genérica que volta ao próprio conceito
CREATE OR REPLACE VIEW tesauro.conf_ciclo AS
WITH RECURSIVE caminhada(origem, no_atual, caminho_arr) AS (
    SELECT l.origem,
           l.destino AS no_atual,
           ARRAY[l.origem, l.destino] AS caminho_arr
      FROM tesauro.ligacao l
     WHERE l.tipo = 'generica'
    UNION ALL
    SELECT c.origem,
           l.destino AS no_atual,
           c.caminho_arr || l.destino AS caminho_arr
      FROM caminhada c
      JOIN tesauro.ligacao l
        ON l.origem = c.no_atual
       AND l.tipo = 'generica'
     WHERE NOT c.em_ciclo
) CYCLE no_atual SET em_ciclo USING ciclo_path
SELECT DISTINCT
    c.origem AS conceito,
    c.caminho_arr AS caminho
FROM caminhada c
WHERE c.em_ciclo
   OR c.no_atual = c.origem;

-- 2. conf_cadeia_rascunho: conceito ativo cuja subida pela genérica atravessa um rascunho
CREATE OR REPLACE VIEW tesauro.conf_cadeia_rascunho AS
WITH RECURSIVE subida(raiz, no_atual, profundidade, caminho_arr) AS (
    SELECT ce.codigo AS raiz,
           ce.codigo AS no_atual,
           0 AS profundidade,
           ARRAY[ce.codigo] AS caminho_arr
      FROM tesauro.conceito_estado ce
     WHERE ce.estado = 'ativo'
    UNION ALL
    SELECT s.raiz,
           l.destino AS no_atual,
           s.profundidade + 1 AS profundidade,
           s.caminho_arr || l.destino AS caminho_arr
      FROM subida s
      JOIN tesauro.ligacao l
        ON l.origem = s.no_atual
       AND l.tipo = 'generica'
     WHERE NOT s.em_ciclo
) CYCLE no_atual SET em_ciclo USING ciclo_path
SELECT
    s.raiz AS conceito,
    s.no_atual AS ancestral_rascunho,
    s.profundidade,
    s.caminho_arr AS caminho
FROM subida s
JOIN tesauro.conceito_estado ce_anc
  ON ce_anc.codigo = s.no_atual
WHERE s.profundidade > 0
  AND NOT s.em_ciclo
  AND ce_anc.estado = 'rascunho';

-- 3. conf_pai_redundante: pai direto já alcançável pela subida de outro pai
CREATE OR REPLACE VIEW tesauro.conf_pai_redundante AS
WITH RECURSIVE subida(raiz, no_atual, profundidade) AS (
    SELECT l.origem AS raiz,
           l.destino AS no_atual,
           1 AS profundidade
      FROM tesauro.ligacao l
     WHERE l.tipo = 'generica'
    UNION ALL
    SELECT s.raiz,
           l.destino AS no_atual,
           s.profundidade + 1 AS profundidade
      FROM subida s
      JOIN tesauro.ligacao l
        ON l.origem = s.no_atual
       AND l.tipo = 'generica'
     WHERE NOT s.em_ciclo
) CYCLE no_atual SET em_ciclo USING ciclo_path
SELECT DISTINCT
    l_dir.origem AS conceito,
    l_dir.destino AS pai_redundante,
    l_outro.destino AS via_outro_pai
FROM tesauro.ligacao l_dir
JOIN tesauro.ligacao l_outro
  ON l_outro.origem = l_dir.origem
 AND l_outro.tipo = 'generica'
 AND l_outro.destino <> l_dir.destino
JOIN subida s
  ON s.raiz = l_outro.destino
 AND s.no_atual = l_dir.destino
 AND NOT s.em_ciclo
WHERE l_dir.tipo = 'generica';

-- 4. conf_orfao: conceito cuja subida pela genérica não alcança nenhum conceito que exerce papel
CREATE OR REPLACE VIEW tesauro.conf_orfao AS
WITH RECURSIVE subida(raiz, no_atual) AS (
    SELECT c.codigo AS raiz,
           c.codigo AS no_atual
      FROM tesauro.conceito c
    UNION ALL
    SELECT s.raiz,
           l.destino AS no_atual
      FROM subida s
      JOIN tesauro.ligacao l
        ON l.origem = s.no_atual
       AND l.tipo = 'generica'
     WHERE NOT s.em_ciclo
) CYCLE no_atual SET em_ciclo USING ciclo_path
SELECT
    ce.codigo AS conceito,
    ce.estado
FROM tesauro.conceito_estado ce
WHERE NOT EXISTS (
    SELECT 1
      FROM subida s
      JOIN tesauro.exercicio ex
        ON ex.conceito = s.no_atual
     WHERE s.raiz = ce.codigo
       AND NOT s.em_ciclo
);

-- 5. conf_degrau: papel de degrau 2 ou 3 sem ancestral no degrau anterior da mesma raia
CREATE OR REPLACE VIEW tesauro.conf_degrau AS
WITH RECURSIVE subida(raiz, no_atual, profundidade) AS (
    SELECT c.codigo AS raiz,
           c.codigo AS no_atual,
           0 AS profundidade
      FROM tesauro.conceito c
    UNION ALL
    SELECT s.raiz,
           l.destino AS no_atual,
           s.profundidade + 1 AS profundidade
      FROM subida s
      JOIN tesauro.ligacao l
        ON l.origem = s.no_atual
       AND l.tipo = 'generica'
     WHERE NOT s.em_ciclo
) CYCLE no_atual SET em_ciclo USING ciclo_path
SELECT
    ex.conceito,
    ex.papel,
    p.raia,
    p.degrau,
    (p.degrau - 1)::smallint AS degrau_esperado
FROM tesauro.exercicio ex
JOIN tesauro.papel p
  ON p.chave = ex.papel
WHERE p.degrau > 1
  AND NOT EXISTS (
      SELECT 1
        FROM subida s
        JOIN tesauro.exercicio ex_anc
          ON ex_anc.conceito = s.no_atual
        JOIN tesauro.papel p_anc
          ON p_anc.chave = ex_anc.papel
       WHERE s.raiz = ex.conceito
         AND s.profundidade > 0
         AND NOT s.em_ciclo
         AND p_anc.raia = p.raia
         AND p_anc.degrau = p.degrau - 1
  );

-- 6. conf_ligacao: lateral ou disjunta sem frase, genérica com frase ou simétrica fora de ordem/duplicada
CREATE OR REPLACE VIEW tesauro.conf_ligacao AS
SELECT
    l.id AS ligacao_id,
    l.tipo,
    l.origem,
    l.destino,
    'frase_ausente'::text AS motivo
FROM tesauro.ligacao l
JOIN tesauro.tipo_ligacao tl ON tl.chave = l.tipo
WHERE tl.exige_frase
  AND (l.frase IS NULL OR btrim(l.frase) = '')
UNION ALL
SELECT
    l.id AS ligacao_id,
    l.tipo,
    l.origem,
    l.destino,
    'frase_indevida'::text AS motivo
FROM tesauro.ligacao l
JOIN tesauro.tipo_ligacao tl ON tl.chave = l.tipo
WHERE NOT tl.exige_frase
  AND l.frase IS NOT NULL
  AND btrim(l.frase) <> ''
UNION ALL
SELECT
    l.id AS ligacao_id,
    l.tipo,
    l.origem,
    l.destino,
    'simetrica_fora_ordem'::text AS motivo
FROM tesauro.ligacao l
JOIN tesauro.tipo_ligacao tl ON tl.chave = l.tipo
WHERE tl.simetrica
  AND NOT (l.origem < l.destino)
UNION ALL
SELECT
    l1.id AS ligacao_id,
    l1.tipo,
    l1.origem,
    l1.destino,
    'simetrica_duplicada'::text AS motivo
FROM tesauro.ligacao l1
JOIN tesauro.tipo_ligacao tl ON tl.chave = l1.tipo
JOIN tesauro.ligacao l2
  ON l2.tipo = l1.tipo
 AND l2.origem = l1.destino
 AND l2.destino = l1.origem
WHERE tl.simetrica
  AND l1.id < l2.id;

-- 7. conf_nome: conceito sem preferido ou mesma forma normalizada e língua em dois conceitos sem disjunta
CREATE OR REPLACE VIEW tesauro.conf_nome AS
SELECT
    c.codigo AS conceito,
    NULL::text AS outro_conceito,
    NULL::text AS forma,
    NULL::text AS lingua,
    'sem_preferido'::text AS motivo
FROM tesauro.conceito c
WHERE NOT EXISTS (
    SELECT 1
      FROM tesauro.rotulo r
     WHERE r.conceito = c.codigo
       AND r.tipo = 'preferido'
)
UNION ALL
SELECT DISTINCT
    r1.conceito,
    r2.conceito AS outro_conceito,
    lower(btrim(r1.forma)) AS forma,
    lower(btrim(r1.lingua)) AS lingua,
    'homonimo_sem_disjunta'::text AS motivo
FROM tesauro.rotulo r1
JOIN tesauro.rotulo r2
  ON r1.conceito < r2.conceito
 AND lower(btrim(r1.forma)) = lower(btrim(r2.forma))
 AND lower(btrim(r1.lingua)) = lower(btrim(r2.lingua))
WHERE NOT EXISTS (
    SELECT 1
      FROM tesauro.ligacao l
     WHERE l.tipo = 'disjunta'
       AND l.origem = LEAST(r1.conceito, r2.conceito)
       AND l.destino = GREATEST(r1.conceito, r2.conceito)
);

-- 8. conf_ativo: conceito com verbete mas faltando atributo escalar, preferido, seção mínima ou garantia
CREATE OR REPLACE VIEW tesauro.conf_ativo AS
SELECT
    c.codigo AS conceito,
    ARRAY_REMOVE(ARRAY[
        CASE WHEN c.familia IS NULL THEN 'familia' END,
        CASE WHEN c.natureza IS NULL THEN 'natureza' END,
        CASE WHEN c.estatuto IS NULL THEN 'estatuto' END,
        CASE WHEN NOT EXISTS (
            SELECT 1 FROM tesauro.rotulo r
             WHERE r.conceito = c.codigo AND r.tipo = 'preferido'
        ) THEN 'preferido' END,
        CASE WHEN NOT EXISTS (
            SELECT 1 FROM tesauro.verbete_secao vs
             WHERE vs.conceito = c.codigo AND vs.papel = 'vizinho' AND btrim(vs.corpo) <> ''
        ) THEN 'secao_vizinho' END,
        CASE WHEN NOT EXISTS (
            SELECT 1 FROM tesauro.verbete_secao vs
             WHERE vs.conceito = c.codigo AND vs.papel = 'caso' AND btrim(vs.corpo) <> ''
        ) THEN 'secao_caso' END,
        CASE WHEN NOT EXISTS (
            SELECT 1 FROM tesauro.evidencia ev
             WHERE ev.conceito = c.codigo
        ) THEN 'evidencia' END
    ], NULL) AS faltando
FROM tesauro.conceito c
JOIN tesauro.verbete v
  ON v.conceito = c.codigo
 AND btrim(v.abertura) <> ''
WHERE c.familia IS NULL
   OR c.natureza IS NULL
   OR c.estatuto IS NULL
   OR NOT EXISTS (
       SELECT 1 FROM tesauro.rotulo r
        WHERE r.conceito = c.codigo AND r.tipo = 'preferido'
   )
   OR NOT EXISTS (
       SELECT 1 FROM tesauro.verbete_secao vs
        WHERE vs.conceito = c.codigo AND vs.papel = 'vizinho' AND btrim(vs.corpo) <> ''
   )
   OR NOT EXISTS (
       SELECT 1 FROM tesauro.verbete_secao vs
        WHERE vs.conceito = c.codigo AND vs.papel = 'caso' AND btrim(vs.corpo) <> ''
   )
   OR NOT EXISTS (
       SELECT 1 FROM tesauro.evidencia ev
        WHERE ev.conceito = c.codigo
   );

-- 9. conf_sem_obra: conceito sem lastro
CREATE OR REPLACE VIEW tesauro.conf_sem_obra AS
SELECT
    ce.codigo AS conceito,
    ce.estado
FROM tesauro.conceito_estado ce
WHERE NOT EXISTS (
    SELECT 1
      FROM tesauro.lastro la
     WHERE la.conceito = ce.codigo
);

-- 10. conf_codigo: código presente em conceito após evento apagar anterior
CREATE OR REPLACE VIEW tesauro.conf_codigo AS
SELECT
    c.codigo AS conceito,
    e.versao_publicacao AS versao_apagar,
    e.em AS apagado_em
FROM tesauro.conceito c
JOIN tesauro.evento e
  ON e.conceito = c.codigo
 AND e.ato = 'apagar';

-- 11. conf_candidato: candidato ainda com destino aberto
CREATE OR REPLACE VIEW tesauro.conf_candidato AS
SELECT
    ca.id,
    ca.termo,
    ca.origem,
    ca.obra,
    ca.criado_em
FROM tesauro.candidato ca
WHERE ca.destino = 'aberto';
