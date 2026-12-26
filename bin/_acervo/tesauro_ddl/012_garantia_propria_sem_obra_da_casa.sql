-- 012_garantia_propria_sem_obra_da_casa.sql
-- Banco: acervo (PostgreSQL 18.7, contêiner rag-extractor-pg)
-- Acusa o conceito de garantia própria a que falta a obra que a casa escreve para formulá-lo
-- (ponto T18 de checklist:tesauro). Só acrescenta uma vista de leitura.
-- Sem BEGIN/COMMIT internos. Desfazer: DROP VIEW tesauro.conf_propria_sem_obra.

SET LOCAL lock_timeout = '5s';

CREATE OR REPLACE VIEW tesauro.conf_propria_sem_obra AS
SELECT
    ce.codigo AS conceito,
    ce.nome_preferido,
    ce.estado
FROM tesauro.conceito_estado ce
WHERE EXISTS (
    SELECT 1
      FROM tesauro.evidencia ev
     WHERE ev.conceito = ce.codigo
       AND ev.garantia = 'propria'
)
  AND NOT EXISTS (
    SELECT 1
      FROM tesauro.evidencia ev
     WHERE ev.conceito = ce.codigo
       AND ev.garantia = 'propria'
       AND ev.obra IS NOT NULL
);

COMMENT ON VIEW tesauro.conf_propria_sem_obra IS
    'Conceitos com evidência de garantia própria em que nenhuma dessas evidências aponta obra.';
