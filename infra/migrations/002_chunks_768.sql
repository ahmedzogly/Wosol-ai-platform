-- WP-1 (WO-2026-V1-FINAL): دعم متجهات 768 (SovereignEG/embeddinggemma-300m) بجانب 1024.
-- العقد نفسه يجيز ذلك نصاً (contracts/db_schema.sql سطر 178: "أنشئ جدول/فهرس منفصل لكل بُعد").
-- لا يُعدّل عمود chunks.embedding القائم إطلاقاً.
CREATE TABLE IF NOT EXISTS chunks_768 (
  chunk_id        UUID PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
  document_id     UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  embedding       vector(768) NOT NULL,
  embedding_model_id TEXT NOT NULL DEFAULT 'embeddinggemma-300m',
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT chunks_768_model_chk CHECK (embedding_model_id = 'embeddinggemma-300m')
);

CREATE INDEX IF NOT EXISTS chunks_768_hnsw_idx
  ON chunks_768 USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64);
CREATE INDEX IF NOT EXISTS chunks_768_tenant_idx ON chunks_768 (tenant_id);
CREATE INDEX IF NOT EXISTS chunks_768_document_idx ON chunks_768 (document_id);
