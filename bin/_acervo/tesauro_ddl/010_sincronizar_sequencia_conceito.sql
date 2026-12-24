-- 010_sincronizar_sequencia_conceito.sql
-- Sincroniza tesauro.conceito_codigo_seq com o maior código já gravado em tesauro.conceito ou tesauro.evento.

DO $$
DECLARE
    v_max bigint;
BEGIN
    SELECT GREATEST(
        COALESCE((SELECT max(substring(codigo FROM 2)::bigint) FROM tesauro.conceito), 0),
        COALESCE((SELECT max(substring(conceito FROM 2)::bigint) FROM tesauro.evento WHERE conceito ~ '^c[0-9]{5,}$'), 0)
    ) INTO v_max;

    IF v_max > 0 THEN
        PERFORM setval('tesauro.conceito_codigo_seq', v_max, true);
    ELSE
        PERFORM setval('tesauro.conceito_codigo_seq', 1, false);
    END IF;
END;
$$;
