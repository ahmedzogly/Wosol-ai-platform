-- WP-7.2: حوكمة إصدارات المستندات — تاريخ السريان والحالة (active/superseded).
-- إضافات غير كاسرة (ADD COLUMN) على جدول documents القائم في العقد.
DO $$ BEGIN
  CREATE TYPE doc_lifecycle AS ENUM ('active', 'superseded', 'archived');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

ALTER TABLE documents ADD COLUMN IF NOT EXISTS effective_date DATE;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS lifecycle doc_lifecycle NOT NULL DEFAULT 'active';
CREATE INDEX IF NOT EXISTS documents_lifecycle_idx ON documents (tenant_id, lifecycle);
