"""
backend/db/repositories.py  ·  Agent 02 + Agent 03 (WP-1)
=========================================================
مستودعات PostgreSQL الحقيقية التي تُطابق عقود `contracts/db_schema.sql`.

كل مستودع يطبّق نفس الواجهة المستخدمة في الذاكرة، لذا يبقى باقي النظام بلا تغيير.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Sequence

from .connection import ConnectionFactory


# ===========================================================================
# 1) مزوّدون ومسارات (Agent 02)
# ===========================================================================
class ProviderRepo:
    def __init__(self, factory: ConnectionFactory) -> None:
        self.f = factory

    def upsert_provider(self, *, provider_id: str, tenant_id: str | None, slug: str,
                        display_name: str, base_url: str, sovereignty_tier: str,
                        sealed_ct: bytes | None, sealed_nonce: bytes | None,
                        sealed_tag: bytes | None, key_fingerprint: str | None,
                        allowed_hosts: Sequence[str] = (), extra_body: dict | None = None,
                        status: str = "draft") -> str:
        sql = """
        INSERT INTO llm_providers (id, tenant_id, slug, display_name, base_url, api_key_ct,
                                   api_key_nonce, api_key_tag, key_fingerprint, sovereignty_tier,
                                   allowed_hosts, extra_body, status)
        VALUES (%(id)s, %(tenant_id)s, %(slug)s, %(name)s, %(url)s, %(ct)s, %(nonce)s, %(tag)s,
                %(fp)s, %(tier)s, %(hosts)s, %(extra)s, %(status)s)
        ON CONFLICT (id) DO UPDATE SET
            display_name = EXCLUDED.display_name, base_url = EXCLUDED.base_url,
            api_key_ct = COALESCE(EXCLUDED.api_key_ct, llm_providers.api_key_ct),
            api_key_nonce = COALESCE(EXCLUDED.api_key_nonce, llm_providers.api_key_nonce),
            api_key_tag = COALESCE(EXCLUDED.api_key_tag, llm_providers.api_key_tag),
            key_fingerprint = COALESCE(EXCLUDED.key_fingerprint, llm_providers.key_fingerprint),
            sovereignty_tier = EXCLUDED.sovereignty_tier, allowed_hosts = EXCLUDED.allowed_hosts,
            extra_body = EXCLUDED.extra_body, status = EXCLUDED.status
        RETURNING id
        """
        with self.f.transaction() as conn, conn.cursor() as cur:
            cur.execute(sql, {"id": provider_id, "tenant_id": tenant_id, "slug": slug,
                              "name": display_name, "url": base_url, "ct": sealed_ct,
                              "nonce": sealed_nonce, "tag": sealed_tag, "fp": key_fingerprint,
                              "tier": sovereignty_tier, "hosts": list(allowed_hosts),
                              "extra": json.dumps(extra_body or {}), "status": status})
            return cur.fetchone()["id"]

    def get(self, provider_id: str) -> dict[str, Any] | None:
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM llm_providers WHERE id = %s", (provider_id,))
            return cur.fetchone()

    def list(self, tenant_id: str | None) -> list[dict[str, Any]]:
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM llm_providers WHERE tenant_id IS NULL OR tenant_id = %s ORDER BY created_at",
                (tenant_id,))
            return cur.fetchall()

    def set_status(self, provider_id: str, status: str, error: str | None = None) -> None:
        with self.f.transaction() as conn, conn.cursor() as cur:
            cur.execute("UPDATE llm_providers SET status=%s, last_check_at=now(), last_check_error=%s "
                        "WHERE id=%s", (status, error, provider_id))

    def replace_models(self, provider_id: str, models: Sequence[dict[str, Any]]) -> int:
        with self.f.transaction() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM provider_models WHERE provider_id=%s", (provider_id,))
            for m in models:
                cur.execute("""
                    INSERT INTO provider_models (provider_id, model_name, supports_tools,
                        supports_vision, supports_json, context_window, dim, raw_meta)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (provider_id, m["model_name"], bool(m.get("supports_tools")),
                     bool(m.get("supports_vision")), bool(m.get("supports_json")),
                     m.get("context_window"), m.get("dim"), json.dumps(m)))
            return len(models)

    # ---------------- المسارات ----------------
    def replace_routes(self, tenant_id: str | None, routes: Sequence[dict[str, Any]]) -> int:
        with self.f.transaction() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM model_routes WHERE tenant_id IS NOT DISTINCT FROM %s", (tenant_id,))
            for r in routes:
                cur.execute("""
                    INSERT INTO model_routes (tenant_id, task_profile, priority, provider_id,
                        model_name, min_tier, is_enabled, cost_in_per_1k, cost_out_per_1k)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (tenant_id, r["task_profile"], r["priority"], r["provider_id"],
                     r["model_name"], r["min_tier"], r.get("is_enabled", True),
                     r.get("cost_in_per_1k", 0), r.get("cost_out_per_1k", 0)))
            return len(routes)

    def routes(self, tenant_id: str | None) -> list[dict[str, Any]]:
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("""
                SELECT r.*, p.sovereignty_tier AS provider_tier, p.slug AS provider_slug,
                       p.status AS provider_status
                FROM model_routes r JOIN llm_providers p ON p.id = r.provider_id
                WHERE r.tenant_id IS NOT DISTINCT FROM %s
                ORDER BY r.task_profile, r.priority""", (tenant_id,))
            return cur.fetchall()

    # ---------------- الميزانية ----------------
    def spend(self, tenant_id: str, cost_egp: float, provider_id: str | None,
              model_name: str | None, task_profile: str | None = None) -> float:
        """يُسجّل الاستهلاك في سجل التدقيق (action=chat.completion) ويُعيد الإجمالي الشهري."""
        from audit.hash_chain import payload_digest
        from db.audit_repo import AuditRepo
        AuditRepo(self.f).append(
            action="chat.completion", tenant_id=tenant_id, provider_id=provider_id,
            model_name=model_name, cost_egp=cost_egp,
            payload_digest=payload_digest({"task_profile": task_profile}),
        )
        return self.month_spend(tenant_id)

    def month_spend(self, tenant_id: str) -> float:
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("""SELECT COALESCE(SUM(cost_egp),0) AS s FROM audit_log
                           WHERE tenant_id = %s AND created_at >= date_trunc('month', now())""",
                        (tenant_id,))
            return float(cur.fetchone()["s"])


# ===========================================================================
# 2) المستندات والمقاطع (Agent 03)
# ===========================================================================
@dataclass
class ChunkRow:
    document_id: str
    ordinal: int
    content: str
    content_norm: str
    page: int | None
    section_path: str | None
    acl_tags: tuple[str, ...]
    embedding: list[float] | None


class DocumentRepo:
    def __init__(self, factory: ConnectionFactory) -> None:
        self.f = factory

    # ------------- collections -------------
    def ensure_collection(self, *, tenant_id: str, name_ar: str, resource_tag: str,
                          embedding_model_id: str, embedding_dim: int,
                          dept_id: str | None = None) -> str:
        with self.f.transaction() as conn, conn.cursor() as cur:
            cur.execute("""
                SELECT id FROM collections WHERE tenant_id=%s AND resource_tag=%s
                  AND embedding_model_id=%s LIMIT 1""",
                (tenant_id, resource_tag, embedding_model_id))
            row = cur.fetchone()
            if row:
                return row["id"]
            cur.execute("""
                INSERT INTO collections (tenant_id, name_ar, resource_tag, dept_id,
                                         embedding_model_id, embedding_dim)
                VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
                (tenant_id, name_ar, resource_tag, dept_id, embedding_model_id, embedding_dim))
            return cur.fetchone()["id"]

    def set_external_id(self, doc_id: str, external_id: str) -> None:
        """يحفظ المعرّف الخارجي (doc-hr-demo) بجانب UUID الداخلي.

        يحتاج عموداً إضافياً `external_id TEXT` — يُضاف عبر migration غير كاسر
        (انظر infra/migrations/001_documents_external_id.sql)، لا يمس أي عمود عقد.
        """
        with self.f.transaction() as conn, conn.cursor() as cur:
            cur.execute("UPDATE documents SET external_id = %s WHERE id = %s",
                        (external_id, doc_id))

    def collection_meta(self, collection_id: str) -> dict[str, Any] | None:
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM collections WHERE id=%s", (collection_id,))
            return cur.fetchone()

    # ------------- documents -------------
    def create_document(self, *, doc_id: str, tenant_id: str, collection_id: str, filename: str,
                        mime_type: str, sha256: str, pages: int, pii_redacted: bool,
                        external_id: str | None = None) -> str:
        with self.f.transaction() as conn, conn.cursor() as cur:
            cur.execute("""
                INSERT INTO documents (id, tenant_id, collection_id, filename, mime_type, sha256,
                                       pages, status, pii_redacted)
                VALUES (%s,%s,%s,%s,%s,%s,%s,'processing',%s)
                ON CONFLICT (tenant_id, sha256) DO UPDATE SET
                    status = 'processing',
                    filename = EXCLUDED.filename,
                    collection_id = EXCLUDED.collection_id,
                    pages = EXCLUDED.pages
                RETURNING id""",
                (doc_id, tenant_id, collection_id, filename, mime_type, sha256, pages, pii_redacted))
            # 🔴 مهم: عند تكرار نفس المحتوى (sha256) يُعاد استخدام الصف القائم،
            # فالمعرّف الفعلي هو ما تعيده القاعدة لا ما طلبناه — وإلا كُتبت المقاطع
            # تحت معرّف غير موجود (ForeignKeyViolation).
            return cur.fetchone()["id"]

    def set_document_status(self, doc_id: str, status: str, error: str | None = None) -> None:
        with self.f.transaction() as conn, conn.cursor() as cur:
            cur.execute("UPDATE documents SET status=%s, error=%s WHERE id=%s", (status, error, doc_id))

    def get_document(self, doc_id: str) -> dict[str, Any] | None:
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM documents WHERE id=%s", (doc_id,))
            return cur.fetchone()

    # ------------- chunks -------------
    def insert_chunks(self, tenant_id: str, document_id: str, chunks: Sequence[ChunkRow],
                      embedding_dim: int) -> int:
        """يُدرج المقاطع مع المتجه داخل نفس المعاملة.

        قفل الأبعاد: يتحقق أن كل متجه بطول `embedding_dim` المسجّل للمجموعة.
        """
        with self.f.transaction() as conn, conn.cursor() as cur:
            for c in chunks:
                if c.embedding is not None and len(c.embedding) != embedding_dim:
                    raise ValueError(f"EMBEDDING_MODEL_MISMATCH: vector dim {len(c.embedding)} != {embedding_dim}")
                vec = _to_pgvector(c.embedding) if c.embedding is not None else None
                cur.execute("""
                    INSERT INTO chunks (document_id, tenant_id, ordinal, page, section_path,
                                        content, content_norm, acl_tags, embedding, tsv)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::vector,
                            to_tsvector('simple', %s))
                    ON CONFLICT (document_id, ordinal) DO UPDATE SET
                        content=EXCLUDED.content, content_norm=EXCLUDED.content_norm,
                        acl_tags=EXCLUDED.acl_tags, embedding=EXCLUDED.embedding""",
                    (document_id, tenant_id, c.ordinal, c.page, c.section_path, c.content,
                     c.content_norm, list(c.acl_tags), vec, c.content_norm))
            return len(chunks)

    def vector_search(self, *, tenant_id: str, allowed_tags: Sequence[str],
                      embedding: Sequence[float], embedding_dim: int, top_k: int = 8,
                      collection_ids: Sequence[str] | None = None) -> list[dict[str, Any]]:
        """بحث متجهي حقيقي في pgvector **مع فلتر ACL داخل الاستعلام نفسه**."""
        if not allowed_tags:
            return []          # fail-closed
        if len(embedding) != embedding_dim:
            raise ValueError("EMBEDDING_MODEL_MISMATCH")
        sql = """
            SELECT c.id AS chunk_id, c.document_id, c.page, c.section_path, c.content,
                   d.filename, d.collection_id,
                   1 - (c.embedding <=> %(vec)s::vector) AS dense_score
            FROM chunks c JOIN documents d ON d.id = c.document_id
            WHERE c.tenant_id = %(tenant)s
              AND d.status = 'indexed'
              AND c.acl_tags && %(tags)s::text[]
              AND c.embedding IS NOT NULL
        """
        params: dict[str, Any] = {"vec": _to_pgvector(embedding), "tenant": tenant_id,
                                  "tags": list(allowed_tags), "k": top_k}
        if collection_ids:
            sql += " AND d.collection_id = ANY(%(colls)s::uuid[])"
            params["colls"] = list(collection_ids)
        sql += " ORDER BY c.embedding <=> %(vec)s::vector LIMIT %(k)s"
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()

    def lexical_search(self, *, tenant_id: str, allowed_tags: Sequence[str], query_norm: str,
                       top_k: int = 20) -> list[dict[str, Any]]:
        if not allowed_tags or not query_norm.strip():
            return []
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("""
                SELECT c.id AS chunk_id, c.document_id, c.page, c.section_path, c.content,
                       d.filename,
                       ts_rank(c.tsv, plainto_tsquery('simple', %(q)s)) AS rank
                FROM chunks c JOIN documents d ON d.id = c.document_id
                WHERE c.tenant_id = %(tenant)s AND d.status='indexed'
                  AND c.acl_tags && %(tags)s::text[]
                  AND c.tsv @@ plainto_tsquery('simple', %(q)s)
                ORDER BY rank DESC LIMIT %(k)s""",
                {"q": query_norm, "tenant": tenant_id, "tags": list(allowed_tags), "k": top_k})
            return cur.fetchall()

    def stats(self, tenant_id: str) -> dict[str, Any]:
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("""SELECT count(*) AS chunks, count(DISTINCT document_id) AS docs
                           FROM chunks WHERE tenant_id=%s""", (tenant_id,))
            return cur.fetchone()


def _to_pgvector(vec: Sequence[float]) -> str:
    return "[" + ",".join(f"{float(x):.6f}" for x in vec) + "]"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
