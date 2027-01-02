-- analise_leitura — a role com que o verbo dados lê vistas declaradas dos Postgres da casa (2027.0021).
-- Provisionamento base de menor privilégio para bancos de projecoes/current/bancos.json:
--   ops migrar banco:<slug>
-- Idempotente. Fixa NOBYPASSRLS NOINHERIT, revoga pg_read_all_data e pg_read_all_stats e garante
-- transação só de leitura por padrão. O acesso às vistas declaradas (ex.: esquema `vista` ou
-- `casa_leitura`) é concedido explicitamente pela migração de vistas de cada banco.
-- Não tem senha: entra só pelo socket local do contêiner (docker exec), como a sonda de saúde.
-- Rollback: DROP OWNED BY analise_leitura; DROP ROLE analise_leitura;
SET LOCAL lock_timeout = '5s';
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'analise_leitura') THEN
    CREATE ROLE analise_leitura;
  END IF;
END $$;
ALTER ROLE analise_leitura LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION
  NOBYPASSRLS NOINHERIT CONNECTION LIMIT 4 PASSWORD NULL;
ALTER ROLE analise_leitura SET default_transaction_read_only = on;
ALTER ROLE analise_leitura SET statement_timeout = '120s';
ALTER ROLE analise_leitura SET lock_timeout = '2s';
ALTER ROLE analise_leitura SET idle_in_transaction_session_timeout = '30s';
ALTER ROLE analise_leitura SET work_mem = '16MB';
ALTER ROLE analise_leitura SET temp_file_limit = '512MB';
ALTER ROLE analise_leitura SET max_parallel_workers_per_gather = 0;
REVOKE pg_read_all_data FROM analise_leitura;
REVOKE pg_read_all_stats FROM analise_leitura;
DO $$ BEGIN
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO analise_leitura', current_database());
END $$;
COMMENT ON ROLE analise_leitura IS 'Leitura do verbo dados: consulta exclusivamente vistas declaradas, sem escrita, sem senha, só socket local (2027.0021).';
DO $$
DECLARE
  r pg_roles;
  membros int;
BEGIN
  SELECT * INTO r FROM pg_roles WHERE rolname = 'analise_leitura';
  IF NOT FOUND OR r.rolsuper OR r.rolcreatedb OR r.rolcreaterole OR r.rolreplication
     OR NOT r.rolcanlogin OR r.rolbypassrls OR r.rolinherit THEN
    RAISE EXCEPTION 'analise_leitura: atributo fora do contrato de menor privilégio';
  END IF;
  SELECT count(*) INTO membros
    FROM pg_auth_members
   WHERE member = r.oid;
  IF membros <> 0 THEN
    RAISE EXCEPTION 'analise_leitura: ainda pertence a % papel(is)', membros;
  END IF;
  RAISE NOTICE 'analise_leitura aceite em %: menor privilégio (NOBYPASSRLS NOINHERIT), sem papéis amplos, só socket local', current_database();
END $$;
