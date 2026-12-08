-- valores_da_propriedade — os valores que existem para a propriedade quando o total é zero.
-- Fonte: platafirma-casa@referencias/instancias/verbo/busca.md, seção «valores_da_propriedade».
-- $1 text    a fonte da propriedade: dado, shape ou dicionario
-- $2 uuid[]  as restrições da propriedade nas classes do plano, na fonte dado
-- $3 text    a coluna, nas fontes shape e dicionario, da lista fixa do leitor
-- $4 uuid[]  as classes do plano
WITH brutos AS (
  SELECT coalesce(d.valor_de_dicionario, d.valor #>> '{}') AS valor,
         count(*) AS fichas,
         false AS resolver_ficha
    FROM casa.dado d
   WHERE $1::text = 'dado' AND d.terminou IS NULL AND d.restricao = ANY ($2::uuid[])
   GROUP BY 1
  UNION ALL
  SELECT to_jsonb(s) ->> NULLIF($3, '') AS valor,                           -- coluna de casa.shape
         count(*) AS fichas,
         true AS resolver_ficha
    FROM casa.shape s
    JOIN casa.ficha f ON f.uuid = s.uuid AND f.classe = ANY ($4::uuid[])
   WHERE $1::text = 'shape'
   GROUP BY 1
  UNION ALL
  SELECT to_jsonb(c) ->> NULLIF($3, '') AS valor,                           -- coluna de casa.dicionario
         count(*) AS fichas,
         true AS resolver_ficha
    FROM casa.dicionario c
    JOIN casa.ficha f ON f.uuid = c.uuid AND f.classe = ANY ($4::uuid[])
   WHERE $1::text = 'dicionario'
   GROUP BY 1
)
SELECT coalesce(fa.chave_humana, b.valor) AS valor,
       sum(b.fichas)::bigint AS fichas
  FROM brutos b
  LEFT JOIN casa.ficha fa
    ON b.resolver_ficha
   AND fa.uuid = CASE
         WHEN b.valor ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
         THEN b.valor::uuid
       END
 WHERE b.valor IS NOT NULL
 GROUP BY 1
 ORDER BY 1
 LIMIT 50;
