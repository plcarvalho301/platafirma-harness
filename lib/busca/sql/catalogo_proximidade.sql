-- catalogo_proximidade — classes e fichas candidatas para ordenação por proximidade (DT 1554).
-- Roda no retrato do leitor, pelo papel analise_leitura, com parâmetro ligado.
-- $1 text[]  tokens significativos do termo (normalizados no banco via casa.normalizar)
WITH tokens AS (
  SELECT DISTINCT x.t AS tok
    FROM unnest($1::text[]) AS u(cru),
         LATERAL (SELECT casa.normalizar(u.cru) AS t) x
   WHERE length(x.t) >= 2
),
nomes_por_ficha AS (
  SELECT src.ficha,
         array_agg(DISTINCT src.nm) FILTER (WHERE src.nm <> '') AS nomes_norm
    FROM (
      SELECT f1.uuid AS ficha, n.termo_norm AS nm
        FROM casa.nome n
        JOIN casa.ficha f1 ON f1.chave_humana = n.chave
       WHERE n.terminou IS NULL
      UNION ALL
      SELECT v.ficha AS ficha, v.norm AS nm
        FROM casa_leitura.nome_da_ficha v
    ) src
   GROUP BY src.ficha
),
classes_todas AS (
  SELECT s.slug AS chave,
         'shape'::text AS classe,
         true AS e_classe,
         s.rotulo AS rotulo,
         coalesce(nf.nomes_norm, ARRAY[casa.normalizar(s.slug)]) AS nomes_norm,
         casa.normalizar(coalesce(s.definicao, '') || ' ' || coalesce(s.resumo, '')) AS texto_norm
    FROM casa.shape s
    LEFT JOIN nomes_por_ficha nf ON nf.ficha = s.uuid
),
instancias_casadas AS (
  SELECT f.chave_humana AS chave,
         c.slug AS classe,
         false AS e_classe,
         dic.rotulo AS rotulo,
         coalesce(nf.nomes_norm, ARRAY[casa.normalizar(regexp_replace(f.chave_humana, '^[^:]*:', ''))]) AS nomes_norm,
         casa.normalizar(coalesce(dic.definicao, '') || ' ' || coalesce(ref.resumo, '')) AS texto_norm
    FROM casa.ficha f
    JOIN casa.shape c ON c.uuid = f.classe
    LEFT JOIN casa.dicionario dic ON dic.uuid = f.uuid
    LEFT JOIN casa.referencia ref ON ref.ficha = f.uuid
    LEFT JOIN nomes_por_ficha nf ON nf.ficha = f.uuid
   WHERE c.slug <> 'shape'
     AND EXISTS (
       SELECT 1 FROM tokens tk
        WHERE EXISTS (
                SELECT 1 FROM unnest(coalesce(nf.nomes_norm, ARRAY[]::text[])) AS nm
                 WHERE nm LIKE '%' || tk.tok || '%'
              )
           OR casa.normalizar(coalesce(dic.definicao, '') || ' ' || coalesce(ref.resumo, ''))
                LIKE '%' || tk.tok || '%'
     )
   ORDER BY f.chave_humana
   LIMIT 200
)
SELECT chave, classe, e_classe, rotulo, nomes_norm, texto_norm
  FROM classes_todas
UNION ALL
SELECT chave, classe, e_classe, rotulo, nomes_norm, texto_norm
  FROM instancias_casadas;
