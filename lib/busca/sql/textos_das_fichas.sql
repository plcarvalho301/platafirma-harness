-- Texto de cada campo das fichas, das classes e dos dicionários, para a procura por frase.
-- $1: classes que quem chama pode ler. A comparação é da biblioteca comparador_de_frases, nunca do SQL.
-- Ficam fora a ligação entre fichas, o valor de dicionário e o campo que não é texto.
SELECT f.chave_humana AS chave,
       c.slug AS classe,
       p.slug AS campo,
       jsonb_agg(d.valor ORDER BY d.id) AS valor
  FROM casa.dado d
  JOIN casa.ficha f ON f.uuid = d.ficha
  JOIN casa.shape c ON c.uuid = f.classe
  JOIN casa.restricao r ON r.id = d.restricao
  JOIN casa.propriedade p ON p.id = r.propriedade
 WHERE c.slug = ANY ($1::text[])
   AND jsonb_typeof(d.valor) IN ('string', 'array', 'object')
 GROUP BY f.chave_humana, c.slug, p.slug
UNION ALL
SELECT f.chave_humana, c.slug, e.campo, e.valor
  FROM casa.shape s
  JOIN casa.ficha f ON f.uuid = s.uuid
  JOIN casa.shape c ON c.uuid = f.classe
 CROSS JOIN LATERAL jsonb_each(to_jsonb(s)) AS e(campo, valor)
 WHERE c.slug = ANY ($1::text[])
   AND e.campo IN ('rotulo', 'definicao', 'criterio', 'porque', 'variantes', 'resumo')
   AND jsonb_typeof(e.valor) IN ('string', 'array')
UNION ALL
SELECT f.chave_humana, c.slug, e.campo, e.valor
  FROM casa.dicionario dc
  JOIN casa.ficha f ON f.uuid = dc.uuid
  JOIN casa.shape c ON c.uuid = f.classe
 CROSS JOIN LATERAL jsonb_each(to_jsonb(dc)) AS e(campo, valor)
 WHERE c.slug = ANY ($1::text[])
   AND e.campo IN ('rotulo', 'definicao', 'criterio', 'resumo')
   AND jsonb_typeof(e.valor) = 'string'
UNION ALL
SELECT f.chave_humana, c.slug, 'valores',
       jsonb_agg(jsonb_build_array(to_jsonb(v) -> 'rotulo', to_jsonb(v) -> 'definicao', to_jsonb(v) -> 'criterio')
                 ORDER BY v.ordem, v.slug)
  FROM casa.valor v
  JOIN casa.dicionario dc ON dc.uuid = v.dicionario
  JOIN casa.ficha f ON f.uuid = dc.uuid
  JOIN casa.shape c ON c.uuid = f.classe
 WHERE c.slug = ANY ($1::text[])
 GROUP BY f.chave_humana, c.slug
