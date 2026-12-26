-- 011_leitura_do_tesauro_pela_busca.sql
-- Banco: acervo (PostgreSQL 18.7, contêiner rag-extractor-pg)
-- O serviço de busca (role busca) lê o tesauro por tesauro.ler_conceitos, que roda com os direitos de quem chama:
-- a role precisa de USAGE no schema e de SELECT nas tabelas e vistas por baixo. O padrão cobre a tabela que nascer
-- depois, porque a função quebraria inteira por causa dela.
-- Desfazer: REVOKE dos três na ordem inversa.

SET LOCAL lock_timeout = '5s';

GRANT USAGE ON SCHEMA tesauro TO busca;
GRANT SELECT ON ALL TABLES IN SCHEMA tesauro TO busca;
ALTER DEFAULT PRIVILEGES IN SCHEMA tesauro GRANT SELECT ON TABLES TO busca;
