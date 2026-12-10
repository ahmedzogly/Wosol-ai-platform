-- migration غير كاسر: معرّف المستند الخارجي (كما يظهر للمستخدم/العقود) بجانب UUID الداخلي.
-- لا يُعدّل أي عمود قائم في contracts/db_schema.sql (العقود مجمّدة).
ALTER TABLE documents ADD COLUMN IF NOT EXISTS external_id TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS documents_tenant_external_id_uidx
  ON documents (tenant_id, external_id) WHERE external_id IS NOT NULL;
