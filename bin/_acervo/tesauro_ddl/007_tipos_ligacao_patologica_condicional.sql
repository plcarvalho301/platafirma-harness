-- 007_tipos_ligacao_patologica_condicional.sql
-- Banco: acervo (PostgreSQL 18.7, contêiner rag-extractor-pg)
-- Inclui os tipos laterais patologica e condicional no dicionário aberto
-- tesauro.tipo_ligacao, por ordem do dono (2026-12-07, ref: #4392).
-- Compatível com código anterior e novo (acréscimo idempotente de linhas).
-- Sem BEGIN/COMMIT internos.
-- Reversão: DELETE FROM tesauro.tipo_ligacao WHERE chave IN ('patologica', 'condicional');

INSERT INTO tesauro.tipo_ligacao (chave, leitura, categoria, simetrica, exige_frase, definicao) VALUES
    ('patologica',
     'A é falha ou risco de B',
     'lateral',
     false,
     true,
     'Ligação dirigida em que o conceito de origem nomeia uma falha, degradação, risco ou antipadrão que atinge ou que é prevenido pelo conceito de destino.'),
    ('condicional',
     'A é condição ou restrição de B',
     'lateral',
     false,
     true,
     'Ligação dirigida em que o conceito de origem opera como pré-condição, exigência, critério ou restrição para que o conceito de destino aconteça ou valha.')
ON CONFLICT (chave) DO UPDATE
SET leitura = EXCLUDED.leitura,
    categoria = EXCLUDED.categoria,
    simetrica = EXCLUDED.simetrica,
    exige_frase = EXCLUDED.exige_frase,
    definicao = EXCLUDED.definicao;
