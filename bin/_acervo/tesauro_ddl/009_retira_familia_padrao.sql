-- 009_retira_familia_padrao.sql
-- Banco: acervo (PostgreSQL 18.7, contêiner rag-extractor-pg)
-- Retira a família padrao de tesauro.familia, por ordem do dono (2026-12-08, ref: #4392):
-- norma, especificação e lei viraram obra com lastro padroniza ou institui, e a família
-- ficou sem conceito.
-- Pré-condição: nenhum conceito em tesauro.conceito com familia = 'padrao'
-- (a chave estrangeira conceito_familia_fkey recusa o DELETE se sobrar algum).
-- Sem BEGIN/COMMIT internos.
-- Reversão:
--   INSERT INTO tesauro.familia (chave, pergunta, definicao) VALUES ('padrao',
--     'Isto é um padrão de indústria, norma ou padrão de jurisprudência?',
--     'Conceito que nomeia norma técnica instituída, guia de referência formal ou padrão consolidado em jurisprudência.');

DELETE FROM tesauro.familia WHERE chave = 'padrao';
