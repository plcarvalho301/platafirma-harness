-- catalogo_da_classe — o que as classes do plano declaram (propriedades, dicionários e estados).
-- Fonte: platafirma-casa@referencias/instancias/verbo/busca.md, seção «catalogo_da_classe».
-- $1 uuid[]  as classes do plano
WITH restricoes AS (
  SELECT s.uuid AS shape_uuid, s.slug AS classe,
         p.slug AS propriedade, p.id AS propriedade_id,
         r.id AS restricao, r.tipo_de_valor, r.sentido, r.dicionario
    FROM casa.shape s
    JOIN casa.restricao r   ON r.shape = s.uuid AND r.tipo_de_valor <> 'secao'
    JOIN casa.propriedade p ON p.id = r.propriedade
   WHERE s.uuid = ANY ($1::uuid[])
),
valores_por_dic AS (
  SELECT v.dicionario,
         jsonb_agg(jsonb_build_object('slug', v.slug, 'rotulo', v.rotulo)
                   ORDER BY v.ordem, v.slug) AS valores
    FROM casa.valor v
   WHERE v.dicionario IN (SELECT DISTINCT r.dicionario FROM restricoes r WHERE r.dicionario IS NOT NULL)
   GROUP BY v.dicionario
),
estados_por_shape AS (
  SELECT e.shape,
         jsonb_agg(e.slug ORDER BY e.slug) AS estados
    FROM casa.estado e
   WHERE e.shape = ANY ($1::uuid[])
   GROUP BY e.shape
)
SELECT r.classe, r.propriedade, r.propriedade_id,
       r.restricao, r.tipo_de_valor, r.sentido, r.dicionario,
       vd.valores,
       es.estados
  FROM restricoes r
  LEFT JOIN valores_por_dic vd   ON vd.dicionario = r.dicionario
  LEFT JOIN estados_por_shape es ON es.shape = r.shape_uuid
 ORDER BY r.classe, r.propriedade, r.sentido;
