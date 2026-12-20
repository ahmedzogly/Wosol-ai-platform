-- WP-7: ordering & integrity metadata on conversations and messages (idempotent).
-- Never modifies frozen contracts/db_schema.sql.

ALTER TABLE conversations
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();

CREATE INDEX IF NOT EXISTS ix_conversations_tenant_user_updated
    ON conversations (tenant_id, user_id, updated_at DESC, created_at DESC);

ALTER TABLE messages
    ADD COLUMN IF NOT EXISTS seq BIGSERIAL,
    ADD COLUMN IF NOT EXISTS content_sha256 TEXT;

CREATE INDEX IF NOT EXISTS ix_messages_conv_seq
    ON messages (conversation_id, seq ASC);
