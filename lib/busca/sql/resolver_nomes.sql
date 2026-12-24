-- resolver_nomes — que fichas cada termo nomeia, e por que passo.
-- Fonte: platafirma-casa@referencias/instancias/verbo/busca.md, seção «resolver_nomes».
-- Roda no retrato do leitor, pelo papel analise_leitura, com o parâmetro ligado.
-- $1 text[]  o termo inteiro e os cortes, na ordem em que o verbo os gerou
WITH pedido AS MATERIALIZED (
  SELECT ord, casa.normalizar(cru) AS norm
    FROM unnest($1::text[]) WITH ORDINALITY AS t(cru, ord)
),
pedido_valido AS (
  SELECT ord, norm
    FROM pedido
   WHERE norm <> ''
),
nomes(ord, passo, ficha) AS (
  SELECT q.ord, 1, f.uuid                                    -- tabela de nomes, só o que vale
    FROM pedido_valido q
    JOIN casa.nome n  ON n.termo_norm = q.norm AND n.terminou IS NULL
    JOIN casa.ficha f ON f.chave_humana = n.chave
  UNION ALL
  SELECT q.ord, 2, s.uuid                                    -- rótulo da classe (shape_rotulo_norm_idx)
    FROM pedido_valido q
    JOIN casa.shape s ON casa.normalizar(s.rotulo) = q.norm
  UNION ALL
  SELECT q.ord, 2, d.ficha                                   -- rótulo da ficha em dado
    FROM casa.propriedade p
    JOIN casa.restricao r ON r.propriedade = p.id
    JOIN casa.dado d      ON d.restricao = r.id
    JOIN pedido_valido q  ON casa.normalizar(d.valor #>> '{}') = q.norm
   WHERE p.slug = 'rotulo'
  UNION ALL
  SELECT q.ord, 3, s.uuid                                    -- variantes da classe
    FROM casa.shape s
   CROSS JOIN LATERAL unnest(s.variantes) v(v)
    JOIN pedido_valido q ON casa.normalizar(v.v) = q.norm
  UNION ALL
  SELECT q.ord, 3, d.ficha                                   -- variantes da ficha em dado
    FROM casa.propriedade p
    JOIN casa.restricao r ON r.propriedade = p.id
    JOIN casa.dado d      ON d.restricao = r.id
   CROSS JOIN LATERAL jsonb_array_elements_text(
           CASE
             WHEN jsonb_typeof(d.valor) = 'array' THEN d.valor
             ELSE jsonb_build_array(d.valor)
           END) v(value)
    JOIN pedido_valido q ON casa.normalizar(v.value) = q.norm
   WHERE p.slug = 'variantes'
  UNION ALL
  SELECT q.ord, 4, f.uuid                                    -- slug da chave (ficha_slug_norm_idx)
    FROM pedido_valido q
    JOIN casa.ficha f ON casa.normalizar(regexp_replace(f.chave_humana, '^[^:]*:', '')) = q.norm
),
apelidos(ord, cadeia, executa) AS (                         -- apelido de passo, só para o termo que nada acima achou
  SELECT q.ord, d.ficha, d.valor ->> 'quem-executa'
    FROM casa.propriedade p
    JOIN casa.restricao r ON r.propriedade = p.id
    JOIN casa.dado d      ON d.restricao = r.id
    JOIN pedido_valido q  ON casa.normalizar(d.valor ->> 'apelido') = q.norm
   WHERE p.slug = 'passos'
     AND NOT EXISTS (SELECT 1 FROM nomes n WHERE n.ord = q.ord)
),
nomes_e_apelidos(ord, passo, ficha) AS (
  SELECT ord, passo, ficha FROM nomes
  UNION ALL
  SELECT a.ord, 5, a.cadeia FROM apelidos a                  -- a cadeia que usa o apelido
  UNION ALL
  SELECT a.ord, 5, f.uuid                                    -- a peça que executa o passo
    FROM apelidos a
    JOIN casa.ficha f ON f.chave_humana = a.executa
),
achadas AS (            -- cada ficha uma vez por termo, com o primeiro passo que a achou
  SELECT DISTINCT ON (n.ord, n.ficha) n.ord, n.passo, n.ficha
    FROM nomes_e_apelidos n
   ORDER BY n.ord, n.ficha, n.passo
),
universo AS (
  SELECT 'v1:' || encode(sha256(convert_to(
           coalesce(jsonb_agg(u.chave_humana ORDER BY u.chave_humana COLLATE "C")::text, '[]'),
           'UTF8')), 'hex') AS digest
    FROM casa.ficha u
)
SELECT q.ord, q.norm, a.passo,
       f.chave_humana AS chave,
       c.slug         AS classe,
       (c.slug = 'shape') AS e_classe,
       coalesce(s.rotulo, dic.rotulo) AS rotulo,
       coalesce(
         nullif(btrim(s.definicao), ''),
         nullif(btrim(dic.definicao), ''),
         nullif(btrim(ref.resumo), ''),
         nullif(btrim(c.resumo), ''),
         nullif(btrim(c.definicao), '')
       ) AS definicao,
       u.digest       AS digest
  FROM pedido q
  CROSS JOIN universo u
  LEFT JOIN achadas a ON a.ord = q.ord
  LEFT JOIN casa.ficha f        ON f.uuid = a.ficha
  LEFT JOIN casa.shape c        ON c.uuid = f.classe
  LEFT JOIN casa.shape s        ON s.uuid = f.uuid
  LEFT JOIN casa.dicionario dic ON dic.uuid = f.uuid
  LEFT JOIN casa.referencia ref ON ref.ficha = f.uuid
 ORDER BY q.ord, a.passo, f.chave_humana;
