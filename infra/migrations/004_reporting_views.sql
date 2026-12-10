-- WP-3: عروض قراءة مُعتمدة لأداة SQL Read-Only (لا جداول تطبيقية مباشرة).
CREATE OR REPLACE VIEW v_documents_public AS
  SELECT d.id, d.tenant_id, d.filename, d.pages, d.status,
         d.effective_date, d.lifecycle, c.resource_tag
  FROM documents d
  JOIN collections c ON c.id = d.collection_id;

CREATE OR REPLACE VIEW v_costs_by_day AS
  SELECT tenant_id,
         date_trunc('day', created_at)::date AS day,
         count(*) AS entries,
         sum(cost_egp) AS total_egp,
         coalesce(model_name, '(none)') AS model_name
  FROM audit_log
  GROUP BY tenant_id, date_trunc('day', created_at), model_name;

GRANT SELECT ON v_documents_public, v_costs_by_day TO PUBLIC;
