-- =====================================================================
-- contracts/db_schema.sql  ·  v1.0  ·  Agent 00 (FROZEN CONTRACT)
-- أي تعديل يتطلب PR منفصل بموافقة Agent 00.
-- PostgreSQL 16+  ·  امتداد pgvector مطلوب
-- ملاحظة: يحتوي على نموذج موحّد "single database" لتسهيل التطوير،
--         مع حدود Service/Module واضحة لكل وكيل (معلّمة بالتعليقات).
-- =====================================================================

CREATE EXTENSION IF NOT EXISTS pgcrypto;      -- gen_random_uuid, digest
-- pgvector: صورة الإنتاج هي pgvector/pgvector:pg16 (القيمة الافتراضية = 1).
-- للتحقق المحلي على PostgreSQL عادي:  psql -v HAS_PGVECTOR=0 ...
\if :{?HAS_PGVECTOR}
\else
\set HAS_PGVECTOR 1
\endif
\if :HAS_PGVECTOR
CREATE EXTENSION IF NOT EXISTS vector;        -- pgvector (بديل/موازٍ لـ Qdrant)
\endif

-- ============================ 0) التعدادات ============================
CREATE TYPE sovereignty_tier AS ENUM ('air_gapped', 'egypt_sovereign', 'global_cloud');
CREATE TYPE provider_status  AS ENUM ('draft', 'active', 'disabled', 'failed');
CREATE TYPE task_profile     AS ENUM ('chat_fast', 'chat_reasoning', 'vision_ocr', 'embedding', 'rerank');
CREATE TYPE doc_status       AS ENUM ('pending', 'processing', 'indexed', 'failed', 'quarantined');
CREATE TYPE hitl_state       AS ENUM ('requested', 'approved', 'rejected', 'expired');
CREATE TYPE message_role     AS ENUM ('user', 'assistant', 'tool', 'system');

-- ترتيب مستويات السيادة (يُستخدم في مقارنات السياسة داخل Gateway)
CREATE OR REPLACE FUNCTION tier_rank(t sovereignty_tier) RETURNS int
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE t WHEN 'air_gapped' THEN 0 WHEN 'egypt_sovereign' THEN 1 ELSE 2 END;
$$;

-- ============================ 1) المستأجرون والصلاحيات ================
-- Owner: Agent 01 (يُغذّى من Keycloak) — القراءة للجميع عبر JWT claims.
CREATE TABLE tenants (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  slug          TEXT NOT NULL UNIQUE,
  name_ar       TEXT NOT NULL,
  max_tier      sovereignty_tier NOT NULL DEFAULT 'egypt_sovereign', -- أقصى مستوى مسموح للمستأجر
  monthly_budget_egp NUMERIC(14,2) NOT NULL DEFAULT 0,               -- 0 = بلا سقف
  is_active     BOOLEAN NOT NULL DEFAULT TRUE,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE departments (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  code        TEXT NOT NULL,            -- يُطابق department_id في الـ JWT
  name_ar     TEXT NOT NULL,
  parent_id   UUID REFERENCES departments(id),
  UNIQUE (tenant_id, code)
);

CREATE TABLE app_users (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  subject     TEXT NOT NULL,            -- Keycloak sub (لا إيميل شخصي في السجلات)
  dept_id     UUID REFERENCES departments(id),
  roles       TEXT[] NOT NULL DEFAULT '{}',   -- employee | dept_admin | tenant_admin | auditor
  is_active   BOOLEAN NOT NULL DEFAULT TRUE,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, subject)
);

-- ACL: ما يُسمح للمستخدم/الإدارة برؤيته من فئات مستندات
CREATE TABLE acl_policies (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  dept_id     UUID REFERENCES departments(id),   -- NULL = سياسة على مستوى المستأجر
  resource_tag TEXT NOT NULL,                    -- مثل 'hr', 'legal:contracts', 'finance:2024'
  allow_roles TEXT[] NOT NULL DEFAULT '{}',
  deny_roles  TEXT[] NOT NULL DEFAULT '{}',
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ============================ 2) بوابة المزوّدين (Agent 02) ============
CREATE TABLE llm_providers (
  id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        UUID REFERENCES tenants(id) ON DELETE CASCADE,  -- NULL = مشترك/عام
  slug             TEXT NOT NULL,
  display_name     TEXT NOT NULL,
  base_url         TEXT NOT NULL,                  -- https فقط، أو http داخلي في air_gapped
  api_key_ct       BYTEA,                          -- AES-256-GCM ciphertext (لا نص صريح أبداً)
  api_key_nonce    BYTEA,
  api_key_tag      BYTEA,
  key_fingerprint  TEXT,                           -- SHA-256 للتحقق دون فك التشفير
  sovereignty_tier sovereignty_tier NOT NULL,
  extra_body       JSONB NOT NULL DEFAULT '{}'::jsonb,
  allowed_hosts    TEXT[] NOT NULL DEFAULT '{}',   -- SSRF allowlist صريحة
  status           provider_status NOT NULL DEFAULT 'draft',
  last_check_at    TIMESTAMPTZ,
  last_check_error TEXT,
  created_by       UUID REFERENCES app_users(id),
  created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, slug)
);

-- النماذج المكتشفة تلقائياً عبر GET /v1/models + فحص القدرات
CREATE TABLE provider_models (
  id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  provider_id    UUID NOT NULL REFERENCES llm_providers(id) ON DELETE CASCADE,
  model_name     TEXT NOT NULL,               -- كما يعيده المزوّد
  supports_tools BOOLEAN NOT NULL DEFAULT FALSE,
  supports_vision BOOLEAN NOT NULL DEFAULT FALSE,
  supports_json  BOOLEAN NOT NULL DEFAULT FALSE,
  context_window INT,
  dim            INT,                          -- لنماذج التضمين فقط
  raw_meta       JSONB NOT NULL DEFAULT '{}'::jsonb,
  UNIQUE (provider_id, model_name)
);

-- ربط المهام المنطقية بالنماذج + أولويات الـ Fallback
CREATE TABLE model_routes (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id     UUID REFERENCES tenants(id) ON DELETE CASCADE,
  task_profile  task_profile NOT NULL,
  priority      INT NOT NULL DEFAULT 0,        -- 0 = أساسي، 1..n = بدائل
  provider_id   UUID NOT NULL REFERENCES llm_providers(id) ON DELETE CASCADE,
  model_name    TEXT NOT NULL,
  min_tier      sovereignty_tier NOT NULL DEFAULT 'global_cloud',
  is_enabled    BOOLEAN NOT NULL DEFAULT TRUE,
  cost_in_per_1k  NUMERIC(12,6) NOT NULL DEFAULT 0,   -- بالجنيه
  cost_out_per_1k NUMERIC(12,6) NOT NULL DEFAULT 0,
  UNIQUE (tenant_id, task_profile, priority)
);

-- ============================ 3) المستندات والـ RAG (Agent 03) =========
CREATE TABLE collections (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id     UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  name_ar       TEXT NOT NULL,
  resource_tag  TEXT NOT NULL,                 -- يُطابق acl_policies.resource_tag
  dept_id       UUID REFERENCES departments(id),
  embedding_model_id TEXT NOT NULL,            -- مثال: 'embeddinggemma-300m' / 'bge-m3'
  embedding_dim INT NOT NULL,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE documents (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id     UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  collection_id UUID NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
  filename      TEXT NOT NULL,
  mime_type     TEXT NOT NULL,
  sha256        TEXT NOT NULL,
  pages         INT,
  status        doc_status NOT NULL DEFAULT 'pending',
  error         TEXT,
  pii_redacted  BOOLEAN NOT NULL DEFAULT FALSE,
  uploaded_by   UUID REFERENCES app_users(id),
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, sha256)
);

CREATE TABLE chunks (
  id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  document_id    UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  tenant_id      UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  ordinal        INT NOT NULL,
  page           INT,
  section_path   TEXT,                 -- مثل: "المادة 12 > البند 3"
  content        TEXT NOT NULL,
  content_norm   TEXT NOT NULL,        -- بعد Arabic Normalization (للبحث النصي)
  acl_tags       TEXT[] NOT NULL,      -- تُستخدم كفلتر إلزامي قبل الاسترجاع
  embedding      vector(1024),         -- ⚠️ عمود اختياري (انظر بلوك \if أدناه)
  tsv            tsvector,
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (document_id, ordinal)
);

\if :HAS_PGVECTOR
-- (العمود embedding أعلاه مطلوب لـ pgvector؛ يُحذف تلقائياً عند HAS_PGVECTOR=0)
\else
ALTER TABLE chunks DROP COLUMN embedding;
\endif

-- ملاحظة Agent 03: إذا تغيّر بُعد النموذج، أنشئ جدول/فهرس منفصل لكل بُعد
-- (chunks_1024, chunks_768) بدلاً من ALTER TYPE — العقد يسمح بذلك.
CREATE INDEX chunks_tsv_idx ON chunks USING GIN (tsv);
CREATE INDEX chunks_acl_idx ON chunks USING GIN (acl_tags);
CREATE INDEX chunks_tenant_idx ON chunks (tenant_id);

-- ============================ 4) المحادثات والوكلاء (Agent 04) =========
CREATE TABLE conversations (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  user_id     UUID NOT NULL REFERENCES app_users(id),
  title       TEXT,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE messages (
  id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  conversation_id UUID NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  role            message_role NOT NULL,
  content         TEXT NOT NULL,
  citations       JSONB NOT NULL DEFAULT '[]'::jsonb,  -- [{chunk_id, document_id, page, snippet}]
  tool_calls      JSONB NOT NULL DEFAULT '[]'::jsonb,
  model_used      TEXT,
  provider_id     UUID REFERENCES llm_providers(id),
  cost_egp        NUMERIC(12,6) DEFAULT 0,
  latency_ms      INT,
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX messages_conv_idx ON messages (conversation_id, created_at);

-- بوابة الموافقة البشرية (HITL) لكل إجراء تعديلي أو خارجي
CREATE TABLE hitl_requests (
  id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  conversation_id UUID REFERENCES conversations(id) ON DELETE CASCADE,
  action_type     TEXT NOT NULL,          -- export | email | write_sql | external_api
  payload         JSONB NOT NULL,
  requested_by    UUID REFERENCES app_users(id),
  decided_by      UUID REFERENCES app_users(id),
  state           hitl_state NOT NULL DEFAULT 'requested',
  decision_note   TEXT,
  expires_at      TIMESTAMPTZ NOT NULL DEFAULT now() + interval '24 hours',
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ============================ 5) سجل التدقيق (Agent 06) ===============
-- سلسلة تجزئة: كل سجل يحتوي SHA-256 للسجل السابق. لا UPDATE ولا DELETE.
CREATE TABLE audit_log (
  seq             BIGSERIAL PRIMARY KEY,
  tenant_id       UUID,
  user_id         UUID,
  action          TEXT NOT NULL,          -- provider.create | chat.completion | route.denied ...
  provider_id     UUID,
  model_name      TEXT,
  sovereignty_tier sovereignty_tier,
  doc_ids         UUID[] NOT NULL DEFAULT '{}',
  cost_egp        NUMERIC(12,6) NOT NULL DEFAULT 0,
  payload_digest  TEXT NOT NULL,          -- SHA-256 للـ payload (لا نُخزّن المحتوى الحساس)
  prev_hash       TEXT NOT NULL,
  entry_hash      TEXT NOT NULL,          -- SHA-256(prev_hash || canonical_json(record))
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT audit_chain_link CHECK (length(entry_hash) = 64 AND length(prev_hash) = 64)
);
CREATE INDEX audit_tenant_idx ON audit_log (tenant_id, created_at);
CREATE INDEX audit_action_idx ON audit_log (action, created_at);

-- منع التلاعب على مستوى قاعدة البيانات
CREATE OR REPLACE FUNCTION audit_no_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'audit_log is append-only (hash-chained). Operation % refused.', TG_OP;
END;
$$;
CREATE TRIGGER audit_log_no_update BEFORE UPDATE OR DELETE ON audit_log
  FOR EACH ROW EXECUTE FUNCTION audit_no_mutation();

-- ذيل السلسلة (لتسريع الإلحاق ومنع race conditions)
CREATE TABLE audit_chain_head (
  id              SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  last_seq        BIGINT NOT NULL DEFAULT 0,
  last_hash       TEXT NOT NULL DEFAULT repeat('0', 64),
  updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO audit_chain_head (id) VALUES (1);

-- ============================ 6) Golden Set (Agent 06) ================
CREATE TABLE golden_questions (
  id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id      UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  question_ar    TEXT NOT NULL,
  expected_answer TEXT NOT NULL,
  expected_numbers JSONB NOT NULL DEFAULT '[]'::jsonb,  -- قيم رقمية يجب أن تظهر حرفياً
  expected_doc_ids UUID[] NOT NULL DEFAULT '{}',
  category       TEXT NOT NULL,     -- contract | regulation | finance | table
  min_retrieval_score NUMERIC(4,3) DEFAULT 0.85,
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE golden_runs (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  provider_id   UUID REFERENCES llm_providers(id),
  started_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at   TIMESTAMPTZ,
  retrieval_hit_rate NUMERIC(5,2),
  numeric_accuracy   NUMERIC(5,2),
  details       JSONB NOT NULL DEFAULT '{}'::jsonb
);

-- ============================ 7) عرض مساعد للقراءة ====================
-- Agent 04: أداة SQL الحتمية تقرأ من هذا العرض فقط (Read-Only Role).
CREATE VIEW v_chunk_search AS
SELECT c.id, c.tenant_id, c.document_id, c.page, c.section_path,
       c.content, c.content_norm, c.acl_tags, c.tsv,
       d.filename, d.collection_id, d.status
FROM chunks c JOIN documents d ON d.id = c.document_id
WHERE d.status = 'indexed';

COMMENT ON VIEW v_chunk_search IS 'قراءة فقط — لا تُستخدم إلا مع فلتر acl_tags إلزامي';
