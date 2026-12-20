-- WP-6: OCR metadata columns on documents (non-breaking, idempotent).
-- Never modifies frozen contracts/db_schema.sql.

ALTER TABLE documents
    ADD COLUMN IF NOT EXISTS ocr_used BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS ocr_confidence NUMERIC(5,4),
    ADD COLUMN IF NOT EXISTS ocr_engine TEXT,
    ADD COLUMN IF NOT EXISTS quality_warnings JSONB NOT NULL DEFAULT '[]'::jsonb;

CREATE INDEX IF NOT EXISTS ix_documents_tenant_ocr_used
    ON documents (tenant_id, ocr_used)
    WHERE ocr_used = TRUE;
