-- 009_retira_familia_padrao.sql
-- Banco: acervo (PostgreSQL 18.7, contêiner rag-extractor-pg)
-- Retira a família padrao de tesauro.familia, por ordem do dono (2026-12-08, ref: #4392):
-- padronizar é ligação (tipo de lastro padroniza), e não família de conceito.
-- Aplicar depois que nenhum conceito declara familia = 'padrao'; a chave estrangeira
-- de tesauro.conceito recusa o DELETE enquanto houver algum.
-- Sem BEGIN/COMMIT internos.
-- Reversão: INSERT INTO tesauro.familia (chave, pergunta, definicao) VALUES ('padrao',
--   'Isto é um padrão de indústria, norma ou padrão de jurisprudência?',
--   'Conceito que nomeia norma técnica instituída, guia de referência formal ou padrão consolidado em jurisprudência.');

DELETE FROM tesauro.familia WHERE chave = 'padrao';
