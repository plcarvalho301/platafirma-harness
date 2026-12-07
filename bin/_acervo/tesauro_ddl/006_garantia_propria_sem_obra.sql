-- 006_garantia_propria_sem_obra.sql
-- Banco: acervo (PostgreSQL 18.7, contêiner rag-extractor-pg)
-- Dispensa obra obrigatória em tesauro.lastro para ativação e conferência
-- (tesauro.conceito_estado e tesauro.conf_sem_obra) quando o conceito declara
-- garantia própria (tesauro.evidencia.garantia = 'propria').
-- Determinação do dono no fechamento das passadas piloto (#4810, 2026-12-07).
-- Sem BEGIN/COMMIT internos. Reversível restaurando as definições de 004 e 005.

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
         AND (
             EXISTS (
                 SELECT 1
                   FROM tesauro.lastro la
                  WHERE la.conceito = c.codigo
             )
             OR EXISTS (
                 SELECT 1
                   FROM tesauro.evidencia ev
                  WHERE ev.conceito = c.codigo
                    AND ev.garantia = 'propria'
             )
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
    'Estado derivado do conceito (ativo ou rascunho) pelo predicado completo de 2026.4392.r7 (dispensando lastro obrigatório quando garantia = propria), sem coluna gravada.';

CREATE OR REPLACE VIEW tesauro.conf_sem_obra AS
SELECT
    ce.codigo AS conceito,
    ce.estado
FROM tesauro.conceito_estado ce
WHERE NOT EXISTS (
    SELECT 1
      FROM tesauro.lastro la
     WHERE la.conceito = ce.codigo
)
  AND NOT EXISTS (
    SELECT 1
      FROM tesauro.evidencia ev
     WHERE ev.conceito = ce.codigo
       AND ev.garantia = 'propria'
);

COMMENT ON VIEW tesauro.conf_sem_obra IS
    'Conceitos sem obra em tesauro.lastro, exceto os que declaram garantia própria (evidencia.garantia = propria).';
