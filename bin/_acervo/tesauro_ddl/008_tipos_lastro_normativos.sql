-- 008_tipos_lastro_normativos.sql
-- Banco: acervo (PostgreSQL 18.7, contêiner rag-extractor-pg)
-- Inclui os tipos de lastro padroniza e institui em tesauro.tipo_lastro, por ordem
-- do dono (2026-12-08, ref: #4392): norma, especificação e lei deixam de ser conceito
-- e passam a lastrear o conceito de que tratam.
-- Compatível com código anterior e novo (acréscimo idempotente de linhas).
-- Sem BEGIN/COMMIT internos.
-- Reversão: DELETE FROM tesauro.tipo_lastro WHERE chave IN ('padroniza', 'institui');

INSERT INTO tesauro.tipo_lastro (chave, o_que_registra, definicao) VALUES
    ('padroniza',
     'A obra fixa como o conceito se cumpre, com conformidade verificável por adesão.',
     'Norma técnica, especificação ou guia que estabelece requisitos do conceito; quem adere pode estar conforme ou não conforme.'),
    ('institui',
     'A obra cria o conceito ou fixa seu sentido com força obrigatória.',
     'Lei, ato normativo ou decisão de tribunal que institui o conceito ou o regime em que ele vale, obrigando sem depender de adesão.')
ON CONFLICT (chave) DO UPDATE
SET o_que_registra = EXCLUDED.o_que_registra,
    definicao = EXCLUDED.definicao;
