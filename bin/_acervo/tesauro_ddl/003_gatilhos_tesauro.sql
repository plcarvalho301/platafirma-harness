-- 003_gatilhos_tesauro.sql
-- Banco: acervo (PostgreSQL 18.7, contêiner rag-extractor-pg)
-- Gatilhos de integridade:
--   1. tesauro.ligacao: frase obrigatória/vedada por tipo_ligacao, ordem canônica em simétricas e corte de ciclo na genérica com CYCLE.
--   2. tesauro.conceito: impede reuso de código já gravado em tesauro.evento.
--   3. tesauro.evento (BEFORE INSERT): atribui versao_publicacao monotônica serializada por tesauro.publicacao.
--   4. tesauro.evento (BEFORE UPDATE OR DELETE): bloqueia alteração ou remoção do log de eventos.
-- Sem BEGIN/COMMIT internos.

CREATE OR REPLACE FUNCTION tesauro.trg_ligacao_invariantes()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
    v_categoria text;
    v_simetrica boolean;
    v_exige_frase boolean;
    v_fecha_ciclo boolean;
BEGIN
    SELECT tl.categoria, tl.simetrica, tl.exige_frase
      INTO v_categoria, v_simetrica, v_exige_frase
      FROM tesauro.tipo_ligacao tl
     WHERE tl.chave = NEW.tipo;

    IF NOT FOUND THEN
        RETURN NEW;
    END IF;

    IF v_exige_frase AND (NEW.frase IS NULL OR btrim(NEW.frase) = '') THEN
        RAISE EXCEPTION 'ligação do tipo % exige frase não vazia', NEW.tipo
            USING ERRCODE = 'check_violation';
    END IF;

    IF NOT v_exige_frase AND NEW.frase IS NOT NULL AND btrim(NEW.frase) <> '' THEN
        RAISE EXCEPTION 'ligação do tipo % não admite frase preenchida', NEW.tipo
            USING ERRCODE = 'check_violation';
    END IF;

    IF v_simetrica AND NOT (NEW.origem < NEW.destino) THEN
        RAISE EXCEPTION 'ligação simétrica do tipo % exige origem < destino (% vs %)',
            NEW.tipo, NEW.origem, NEW.destino
            USING ERRCODE = 'check_violation';
    END IF;

    IF v_categoria = 'pai' THEN
        PERFORM pg_advisory_xact_lock(hashtextextended('tesauro.ligacao.generica', 0));

        WITH RECURSIVE subida(no_atual) AS (
            SELECT NEW.destino
            UNION ALL
            SELECT l.destino
              FROM tesauro.ligacao l
              JOIN subida s ON s.no_atual = l.origem
             WHERE l.tipo = NEW.tipo
               AND (TG_OP = 'INSERT' OR l.id <> NEW.id)
        ) CYCLE no_atual SET em_ciclo USING caminho
        SELECT EXISTS (
            SELECT 1 FROM subida WHERE no_atual = NEW.origem
        )
        INTO v_fecha_ciclo;

        IF v_fecha_ciclo THEN
            RAISE EXCEPTION 'ligação genérica fecha ciclo: % -> %', NEW.origem, NEW.destino
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS ligacao_invariantes_trg ON tesauro.ligacao;
CREATE TRIGGER ligacao_invariantes_trg
    BEFORE INSERT OR UPDATE ON tesauro.ligacao
    FOR EACH ROW
    EXECUTE FUNCTION tesauro.trg_ligacao_invariantes();

CREATE OR REPLACE FUNCTION tesauro.trg_conceito_codigo_nao_reusado()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF EXISTS (
        SELECT 1
          FROM tesauro.evento e
         WHERE e.conceito = NEW.codigo
    ) THEN
        RAISE EXCEPTION 'código de conceito % já existe no registro de eventos e não pode ser reusado', NEW.codigo
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS conceito_codigo_nao_reusado_trg ON tesauro.conceito;
CREATE TRIGGER conceito_codigo_nao_reusado_trg
    BEFORE INSERT ON tesauro.conceito
    FOR EACH ROW
    EXECUTE FUNCTION tesauro.trg_conceito_codigo_nao_reusado();

CREATE OR REPLACE FUNCTION tesauro.trg_evento_versao_publicacao()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
    v_versao bigint;
BEGIN
    UPDATE tesauro.publicacao
       SET versao = versao + 1
     WHERE id = 1
    RETURNING versao INTO v_versao;

    IF v_versao IS NULL THEN
        INSERT INTO tesauro.publicacao (id, versao)
        VALUES (1, 1)
        ON CONFLICT (id) DO UPDATE SET versao = tesauro.publicacao.versao + 1
        RETURNING versao INTO v_versao;
    END IF;

    NEW.versao_publicacao := v_versao;
    IF NEW.em IS NULL THEN
        NEW.em := now();
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS evento_versao_publicacao_trg ON tesauro.evento;
CREATE TRIGGER evento_versao_publicacao_trg
    BEFORE INSERT ON tesauro.evento
    FOR EACH ROW
    EXECUTE FUNCTION tesauro.trg_evento_versao_publicacao();

CREATE OR REPLACE FUNCTION tesauro.trg_evento_imutavel()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'tesauro.evento é somente de acréscimo e recusa %', TG_OP
        USING ERRCODE = 'check_violation';
END;
$$;

DROP TRIGGER IF EXISTS evento_imutavel_trg ON tesauro.evento;
CREATE TRIGGER evento_imutavel_trg
    BEFORE UPDATE OR DELETE ON tesauro.evento
    FOR EACH ROW
    EXECUTE FUNCTION tesauro.trg_evento_imutavel();
