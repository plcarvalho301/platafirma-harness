-- universo_modulo — lê módulo e universo_fechado das classes do plano pelo Retrato.
-- Fonte: story #4383 · interface-de-verbo:busca §Obrigações · migração 184.
-- $1 uuid[]  as classes do plano
SELECT s.uuid::text AS uuid,
       s.slug AS classe,
       s.modulo AS modulo,
       v.universo_fechado AS universo_fechado
  FROM casa.shape s
  LEFT JOIN casa.dicionario d ON d.slug = 'modulo'
  LEFT JOIN casa.valor v ON v.dicionario = d.uuid AND v.slug = s.modulo
 WHERE s.uuid = ANY ($1::uuid[])
 ORDER BY s.slug;
