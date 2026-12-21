"""
backend/db/repositories.py  ·  Agent 02 + Agent 03 (WP-1)
=========================================================
مستودعات PostgreSQL الحقيقية التي تُطابق عقود `contracts/db_schema.sql`.

كل مستودع يطبّق نفس الواجهة المستخدمة في الذاكرة، لذا يبقى باقي النظام بلا تغيير.
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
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
            existing_id = None
            if tenant_id is not None:
                cur.execute("SELECT id FROM llm_providers WHERE tenant_id = %s AND slug = %s",
                            (tenant_id, slug))
                row = cur.fetchone()
                if row:
                    existing_id = str(row["id"])
            target_id = existing_id or provider_id
            cur.execute(sql, {"id": target_id, "tenant_id": tenant_id, "slug": slug,
                              "name": display_name, "url": base_url, "ct": sealed_ct,
                              "nonce": sealed_nonce, "tag": sealed_tag, "fp": key_fingerprint,
                              "tier": sovereignty_tier, "hosts": list(allowed_hosts),
                              "extra": json.dumps(extra_body or {}), "status": status})
            return str(cur.fetchone()["id"])

    def list_all(self) -> list[dict[str, Any]]:
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM llm_providers ORDER BY created_at")
            return cur.fetchall()

    def all_models(self) -> dict[str, list[dict[str, Any]]]:
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM provider_models ORDER BY model_name")
            grouped: dict[str, list[dict[str, Any]]] = {}
            for row in cur.fetchall():
                grouped.setdefault(str(row["provider_id"]), []).append(row)
            return grouped

    def all_routes(self) -> list[dict[str, Any]]:
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM model_routes ORDER BY task_profile, priority")
            return cur.fetchall()

    def set_tenant_budget(self, tenant_id: str, cap_egp: float) -> None:
        with self.f.transaction() as conn, conn.cursor() as cur:
            cur.execute("UPDATE tenants SET monthly_budget_egp = %s WHERE id = %s",
                        (float(cap_egp), tenant_id))

    def tenant_budgets(self) -> dict[str, float]:
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT id, monthly_budget_egp FROM tenants")
            return {str(r["id"]): float(r["monthly_budget_egp"] or 0.0) for r in cur.fetchall()}

    def tenant_max_tier(self, tenant_id: str) -> str | None:
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT max_tier FROM tenants WHERE id = %s AND is_active", (tenant_id,))
            row = cur.fetchone()
            return str(row["max_tier"]) if row else None

    def tenant_max_tiers(self) -> dict[str, str]:
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT id, max_tier FROM tenants WHERE is_active")
            return {str(row["id"]): str(row["max_tier"]) for row in cur.fetchall()}

    def all_month_spend(self) -> dict[str, float]:
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("""SELECT tenant_id, COALESCE(SUM(cost_egp), 0) AS s
                           FROM audit_log
                           WHERE tenant_id IS NOT NULL
                             AND created_at >= date_trunc('month', now())
                           GROUP BY tenant_id""")
            return {str(r["tenant_id"]): float(r["s"] or 0.0) for r in cur.fetchall()}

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
                WHERE r.tenant_id IS NULL OR r.tenant_id = %s
                ORDER BY r.task_profile, r.priority""", (tenant_id,))
            return cur.fetchall()

    # ---------------- الميزانية ----------------
    def spend(self, tenant_id: str, cost_egp: float, provider_id: str | None,
              model_name: str | None, task_profile: str | None = None) -> float:
        """يسجّل تسوية الاستهلاك دون انتحال حدث استدعاء بوابة النموذج."""
        from audit.hash_chain import payload_digest
        from db.audit_repo import AuditRepo
        AuditRepo(self.f).append(
            action="budget.spend.recorded", tenant_id=tenant_id, provider_id=provider_id,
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


class BudgetRepo:
    """PostgreSQL-backed monthly budget reservations with short row locks."""

    def __init__(self, factory) -> None:
        self.f = factory

    @staticmethod
    def month_key() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m")

    @staticmethod
    def _ensure_counter(cur, tenant_id: str, month_key: str) -> None:
        cur.execute("""
            INSERT INTO tenant_monthly_budgets (tenant_id, month_key, spent_egp)
            SELECT t.id, %s,
                   COALESCE((SELECT SUM(a.cost_egp) FROM audit_log a
                             WHERE a.tenant_id = t.id
                               AND a.created_at >= ((%s || '-01')::timestamp AT TIME ZONE 'UTC')
                               AND a.created_at < (((%s || '-01')::timestamp AT TIME ZONE 'UTC') + INTERVAL '1 month')), 0)
            FROM tenants t WHERE t.id = %s
            ON CONFLICT (tenant_id, month_key) DO NOTHING
        """, (month_key, month_key, month_key, tenant_id))

    @staticmethod
    def _lock_counter(cur, tenant_id: str, month_key: str) -> tuple[Any, Decimal, float]:
        lock_started = time.perf_counter()
        cur.execute("""
            SELECT spent_egp, warning_emitted
              FROM tenant_monthly_budgets
             WHERE tenant_id = %s AND month_key = %s
             FOR UPDATE
        """, (tenant_id, month_key))
        counter = cur.fetchone()
        if counter is None:
            BudgetRepo._ensure_counter(cur, tenant_id, month_key)
            cur.execute("""
                SELECT spent_egp, warning_emitted
                  FROM tenant_monthly_budgets
                 WHERE tenant_id = %s AND month_key = %s
                 FOR UPDATE
            """, (tenant_id, month_key))
            counter = cur.fetchone()
        lock_wait_ms = (time.perf_counter() - lock_started) * 1000
        cur.execute("SELECT monthly_budget_egp FROM tenants WHERE id = %s", (tenant_id,))
        tenant = cur.fetchone()
        if tenant is None:
            raise ValueError(f"budget tenant does not exist: {tenant_id}")
        if counter is None:
            raise RuntimeError("monthly budget counter was not created")
        return counter, Decimal(str(tenant["monthly_budget_egp"] or 0)), lock_wait_ms

    @staticmethod
    def _claim_warning(cur, tenant_id: str, month_key: str, spent: Decimal,
                       cap: Decimal, warning_emitted: bool) -> bool:
        if cap <= 0 or warning_emitted or spent < cap * Decimal("0.8"):
            return False
        cur.execute("""
            UPDATE tenant_monthly_budgets
               SET warning_emitted = TRUE, updated_at = now()
             WHERE tenant_id = %s AND month_key = %s AND warning_emitted = FALSE
        """, (tenant_id, month_key))
        return cur.rowcount == 1

    def reserve(self, tenant_id: str, month_key: str, estimated_cost_egp: float) -> dict[str, Any]:
        amount = Decimal(str(max(0.0, estimated_cost_egp)))
        with self.f.transaction() as conn, conn.cursor() as cur:
            counter, cap, lock_wait_ms = self._lock_counter(cur, tenant_id, month_key)

            cur.execute("""
                UPDATE budget_reservations SET status = 'expired'
                 WHERE tenant_id = %s AND month_key = %s
                   AND status = 'reserved' AND expires_at <= now()
            """, (tenant_id, month_key))
            cur.execute("""
                SELECT COALESCE(SUM(reserved_egp), 0) AS reserved
                  FROM budget_reservations
                 WHERE tenant_id = %s AND month_key = %s
                   AND status = 'reserved' AND expires_at > now()
            """, (tenant_id, month_key))
            active_reserved = Decimal(str(cur.fetchone()["reserved"] or 0))
            spent = Decimal(str(counter["spent_egp"] or 0))
            warning_event = self._claim_warning(
                cur, tenant_id, month_key, spent, cap, bool(counter["warning_emitted"]))
            blocked = cap > 0 and spent + active_reserved + amount >= cap
            reservation_id = None
            if not blocked:
                cur.execute("""
                    INSERT INTO budget_reservations
                        (tenant_id, month_key, reserved_egp, status)
                    VALUES (%s, %s, %s, 'reserved')
                    RETURNING id
                """, (tenant_id, month_key, amount))
                reservation_id = str(cur.fetchone()["id"])
            return {"reservation_id": reservation_id, "blocked": blocked,
                    "warning_event": warning_event, "lock_wait_ms": lock_wait_ms}

    def settle(self, reservation_id: str, tenant_id: str, month_key: str,
               actual_cost_egp: float) -> dict[str, Any]:
        actual = Decimal(str(max(0.0, actual_cost_egp)))
        with self.f.transaction() as conn, conn.cursor() as cur:
            counter, cap, _lock_wait_ms = self._lock_counter(cur, tenant_id, month_key)
            cur.execute("""
                SELECT status, actual_egp FROM budget_reservations
                 WHERE id = %s AND tenant_id = %s AND month_key = %s
                 FOR UPDATE
            """, (reservation_id, tenant_id, month_key))
            reservation = cur.fetchone()
            if reservation is None:
                raise ValueError("budget reservation or monthly counter does not exist")
            if reservation["status"] == "settled":
                return {"spent_egp": float(counter["spent_egp"]), "cap_egp": float(cap),
                        "warning_event": False, "already_settled": True}
            if reservation["status"] == "released":
                raise ValueError("cannot settle a released budget reservation")

            cur.execute("""
                UPDATE tenant_monthly_budgets
                   SET spent_egp = spent_egp + %s, updated_at = now()
                 WHERE tenant_id = %s AND month_key = %s
                 RETURNING spent_egp
            """, (actual, tenant_id, month_key))
            spent = Decimal(str(cur.fetchone()["spent_egp"]))
            cur.execute("""
                UPDATE budget_reservations
                   SET status = 'settled', actual_egp = %s, settled_at = now()
                 WHERE id = %s
            """, (actual, reservation_id))
            warning_event = self._claim_warning(
                cur, tenant_id, month_key, spent, cap, bool(counter["warning_emitted"]))
            return {"spent_egp": float(spent), "cap_egp": float(cap),
                    "warning_event": warning_event, "already_settled": False}

    def release(self, reservation_id: str, tenant_id: str, month_key: str) -> bool:
        with self.f.transaction() as conn, conn.cursor() as cur:
            self._lock_counter(cur, tenant_id, month_key)
            cur.execute("""
                UPDATE budget_reservations
                   SET status = CASE WHEN expires_at <= now() THEN 'expired' ELSE 'released' END
                 WHERE id = %s AND tenant_id = %s AND month_key = %s AND status = 'reserved'
            """, (reservation_id, tenant_id, month_key))
            return cur.rowcount == 1

    def status(self, tenant_id: str, month_key: str) -> dict[str, Any]:
        with self.f.transaction() as conn, conn.cursor() as cur:
            counter, cap, _lock_wait_ms = self._lock_counter(cur, tenant_id, month_key)
            cur.execute("""
                UPDATE budget_reservations SET status = 'expired'
                 WHERE tenant_id = %s AND month_key = %s
                   AND status = 'reserved' AND expires_at <= now()
            """, (tenant_id, month_key))
            cur.execute("""
                SELECT COALESCE(SUM(reserved_egp), 0) AS reserved
                  FROM budget_reservations
                 WHERE tenant_id = %s AND month_key = %s
                   AND status = 'reserved' AND expires_at > now()
            """, (tenant_id, month_key))
            spent = Decimal(str(counter["spent_egp"] or 0))
            reserved = Decimal(str(cur.fetchone()["reserved"] or 0))
            warning_event = self._claim_warning(
                cur, tenant_id, month_key, spent, cap, bool(counter["warning_emitted"]))
            blocked = cap > 0 and spent + reserved >= cap
            return {"spent_egp": float(spent), "reserved_egp": float(reserved),
                    "cap_egp": float(cap),
                    "remaining_egp": None if cap <= 0 else float(max(cap - spent - reserved, 0)),
                    "is_blocked": blocked,
                    "warning": cap > 0 and spent >= cap * Decimal("0.8"),
                    "utilization_pct": None if cap <= 0 else round(float(spent / cap * 100), 2),
                    "warning_event": warning_event}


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
                return str(row["id"])
            cur.execute("""
                INSERT INTO collections (tenant_id, name_ar, resource_tag, dept_id,
                                         embedding_model_id, embedding_dim)
                VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
                (tenant_id, name_ar, resource_tag, dept_id, embedding_model_id, embedding_dim))
            return str(cur.fetchone()["id"])

    def set_external_id(self, doc_id: str, external_id: str, *, tenant_id: str) -> None:
        """يحفظ المعرّف الخارجي (doc-hr-demo) بجانب UUID الداخلي.

        يحتاج عموداً إضافياً `external_id TEXT` — يُضاف عبر migration غير كاسر
        (انظر infra/migrations/001_documents_external_id.sql)، لا يمس أي عمود عقد.
        """
        with self.f.transaction() as conn, conn.cursor() as cur:
            cur.execute("UPDATE documents SET external_id = %s WHERE id = %s AND tenant_id = %s",
                        (external_id, doc_id, tenant_id))
            if cur.rowcount != 1:
                raise LookupError("document not found for tenant")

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
                    error = NULL,
                    filename = EXCLUDED.filename,
                    mime_type = EXCLUDED.mime_type,
                    collection_id = EXCLUDED.collection_id,
                    pages = EXCLUDED.pages,
                    pii_redacted = EXCLUDED.pii_redacted
                RETURNING id""",
                (doc_id, tenant_id, collection_id, filename, mime_type, sha256, pages, pii_redacted))
            # 🔴 مهم: عند تكرار نفس المحتوى (sha256) يُعاد استخدام الصف القائم،
            # فالمعرّف الفعلي هو ما تعيده القاعدة لا ما طلبناه — وإلا كُتبت المقاطع
            # تحت معرّف غير موجود (ForeignKeyViolation).
            return str(cur.fetchone()["id"])

    def set_document_status(self, doc_id: str, status: str, error: str | None = None) -> None:
        with self.f.transaction() as conn, conn.cursor() as cur:
            cur.execute("UPDATE documents SET status=%s, error=%s WHERE id=%s", (status, error, doc_id))

    def update_ocr_meta(
        self,
        doc_id: str,
        *,
        tenant_id: str,
        ocr_used: bool,
        ocr_confidence: float | None = None,
        ocr_engine: str | None = None,
        quality_warnings: Sequence[str] = (),
    ) -> None:
        with self.f.transaction() as conn, conn.cursor() as cur:
            cur.execute(
                """UPDATE documents
                      SET ocr_used = %s,
                          ocr_confidence = %s,
                          ocr_engine = %s,
                          quality_warnings = %s::jsonb
                    WHERE id = %s AND tenant_id = %s""",
                (
                    bool(ocr_used),
                    None if ocr_confidence is None else round(float(ocr_confidence), 4),
                    ocr_engine,
                    json.dumps(list(quality_warnings), ensure_ascii=False),
                    doc_id,
                    tenant_id,
                ),
            )

    def get_document(self, doc_id: str) -> dict[str, Any] | None:
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM documents WHERE id=%s", (doc_id,))
            return cur.fetchone()

    def list_accessible_documents(self, *, tenant_id: str,
                                  allowed_tags: Sequence[str]) -> list[dict[str, Any]]:
        """Metadata-only active indexed documents matching tenant + Pre-Retrieval ACL."""
        if not allowed_tags:
            return []
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("""
                SELECT d.id, d.filename, d.mime_type, d.pages, d.status,
                       d.effective_date, d.lifecycle, d.created_at,
                       COUNT(DISTINCT c.id)::int AS chunks,
                       array_agg(DISTINCT doc_tag.tag ORDER BY doc_tag.tag) AS acl_tags
                FROM documents d
                JOIN chunks c ON c.document_id = d.id AND c.tenant_id = d.tenant_id
                CROSS JOIN LATERAL unnest(c.acl_tags) AS doc_tag(tag)
                WHERE d.tenant_id = %s
                  AND d.status = 'indexed'
                  AND d.lifecycle = 'active'
                  AND (d.effective_date IS NULL OR d.effective_date <= CURRENT_DATE)
                  AND c.acl_tags && %s::text[]
                GROUP BY d.id
                ORDER BY d.created_at DESC, d.filename
            """, (tenant_id, list(allowed_tags)))
            return cur.fetchall()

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


# ===========================================================================
# 3) سياسات الصلاحيات والاعتماد البشري (Agent 03 / Agent 04)
# ===========================================================================
def _subject_uuid(tenant_id: str, subject: str) -> str:
    import uuid
    try:
        return str(uuid.UUID(str(subject)))
    except (ValueError, AttributeError, TypeError):
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"sovereign:user:{tenant_id}:{subject}"))


def _normalize_dept_code(code: str | None) -> str | None:
    if not code:
        return None
    low = code.strip().lower()
    aliases = {"hr": "dept-hr", "legal": "dept-legal", "fin": "dept-finance", "finance": "dept-finance"}
    if low in aliases:
        return aliases[low]
    return low if low.startswith("dept-") else f"dept-{low}"


class AclPolicyRepo:
    def __init__(self, factory: ConnectionFactory) -> None:
        self.f = factory

    def list_for_tenant(self, tenant_id: str) -> list[Any]:
        from rag.acl import ACLPolicy, PUBLIC_TAG

        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("""
                SELECT p.resource_tag, p.allow_roles, p.deny_roles, d.code AS dept_code
                FROM acl_policies p
                LEFT JOIN departments d ON d.id = p.dept_id
                WHERE p.tenant_id = %s
                ORDER BY p.created_at ASC""", (tenant_id,))
            rows = cur.fetchall()
        out = [
            ACLPolicy(
                resource_tag=r["resource_tag"],
                allow_roles=tuple(r["allow_roles"] or ()),
                deny_roles=tuple(r["deny_roles"] or ()),
                dept_id=_normalize_dept_code(r["dept_code"]),
            )
            for r in rows
        ]
        if not any(p.resource_tag == PUBLIC_TAG for p in out):
            out.append(ACLPolicy(resource_tag=PUBLIC_TAG))
        return out

    def ensure_defaults(self, tenant_id: str, defaults: Sequence[Any]) -> list[Any]:
        with self.f.transaction() as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*) AS n FROM acl_policies WHERE tenant_id = %s", (tenant_id,))
            if cur.fetchone()["n"] == 0:
                for p in defaults:
                    dept_uuid = None
                    if p.dept_id:
                        short = p.dept_id[5:] if p.dept_id.startswith("dept-") else p.dept_id
                        cur.execute("""
                            SELECT id FROM departments
                            WHERE tenant_id = %s AND lower(code) IN (%s, %s)
                            LIMIT 1""", (tenant_id, p.dept_id.lower(), short.lower()))
                        drow = cur.fetchone()
                        if drow:
                            dept_uuid = drow["id"]
                        else:
                            cur.execute("""
                                INSERT INTO departments (tenant_id, code, name_ar)
                                VALUES (%s, %s, %s)
                                ON CONFLICT (tenant_id, code) DO UPDATE SET code = EXCLUDED.code
                                RETURNING id""", (tenant_id, p.dept_id, p.dept_id))
                            dept_uuid = cur.fetchone()["id"]
                    cur.execute("""
                        INSERT INTO acl_policies (tenant_id, dept_id, resource_tag, allow_roles, deny_roles)
                        VALUES (%s, %s, %s, %s, %s)""",
                        (tenant_id, dept_uuid, p.resource_tag, list(p.allow_roles), list(p.deny_roles)))
        return self.list_for_tenant(tenant_id)


class HitlRepo:
    def __init__(self, factory: ConnectionFactory) -> None:
        self.f = factory

    @staticmethod
    def _ensure_user(cur, tenant_id: str, subject: str | None) -> str | None:
        if not subject:
            return None
        uid = _subject_uuid(tenant_id, subject)
        cur.execute("""
            INSERT INTO app_users (id, tenant_id, subject, roles)
            VALUES (%s, %s, %s, '{}')
            ON CONFLICT (tenant_id, subject) DO UPDATE SET subject = EXCLUDED.subject
            RETURNING id""", (uid, tenant_id, subject))
        return str(cur.fetchone()["id"])

    def save(self, req: Any, *, ttl_s: int = 86_400) -> None:
        import datetime as _dt
        from agents.hitl import HitlState

        db_state = {
            HitlState.PENDING: "requested",
            HitlState.APPROVED: "approved",
            HitlState.REJECTED: "rejected",
            HitlState.EXPIRED: "expired",
            HitlState.CONSUMED: "approved",
        }[req.state]
        payload = {
            "arguments": req.arguments,
            "reason": req.reason,
            "requested_by": req.requested_by,
            "decided_by": req.decided_by,
            "decided_at": req.decided_at,
            "executed_at": req.executed_at,
            "_consumed": req.state is HitlState.CONSUMED,
        }
        created_dt = _dt.datetime.fromtimestamp(req.created_at, tz=_dt.timezone.utc)
        expires_dt = _dt.datetime.fromtimestamp(req.created_at + max(ttl_s, 0), tz=_dt.timezone.utc)
        with self.f.transaction() as conn, conn.cursor() as cur:
            req_uid = self._ensure_user(cur, req.tenant_id, req.requested_by)
            dec_uid = self._ensure_user(cur, req.tenant_id, req.decided_by)
            cur.execute("""
                INSERT INTO hitl_requests (id, tenant_id, action_type, payload, requested_by,
                                           decided_by, state, decision_note, expires_at, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    payload = EXCLUDED.payload,
                    decided_by = EXCLUDED.decided_by,
                    state = EXCLUDED.state,
                    decision_note = EXCLUDED.decision_note""",
                (req.id, req.tenant_id, req.tool, json.dumps(payload, ensure_ascii=False),
                 req_uid, dec_uid, db_state, req.decision_note, expires_dt, created_dt))

    def _row_to_request(self, r: dict[str, Any]) -> Any:
        from agents.hitl import ApprovalRequest, HitlState

        payload = dict(r.get("payload") or {})
        db_state = r["state"]
        is_consumed = bool(r.get("consumed_at") is not None or payload.get("_consumed"))
        if db_state == "approved" and is_consumed:
            state = HitlState.CONSUMED
        else:
            state = {
                "requested": HitlState.PENDING,
                "approved": HitlState.APPROVED,
                "rejected": HitlState.REJECTED,
                "expired": HitlState.EXPIRED,
            }.get(db_state, HitlState.PENDING)
        executed_at = (
            r["consumed_at"].timestamp() if r.get("consumed_at") is not None
            else payload.get("executed_at")
        )
        return ApprovalRequest(
            id=str(r["id"]),
            tool=r["action_type"],
            arguments=dict(payload.get("arguments") or {}),
            requested_by=str(payload.get("requested_by") or r.get("req_subject") or r.get("requested_by") or "unknown"),
            tenant_id=str(r["tenant_id"]),
            reason=str(payload.get("reason") or ""),
            state=state,
            created_at=r["created_at"].timestamp() if r.get("created_at") else 0.0,
            decided_at=payload.get("decided_at"),
            decided_by=payload.get("decided_by") or r.get("dec_subject"),
            decision_note=str(r.get("decision_note") or ""),
            executed_at=executed_at,
        )

    def get_one(self, request_id: str) -> Any | None:
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("""
                SELECT r.*, u1.subject AS req_subject, u2.subject AS dec_subject
                FROM hitl_requests r
                LEFT JOIN app_users u1 ON u1.id = r.requested_by
                LEFT JOIN app_users u2 ON u2.id = r.decided_by
                WHERE r.id = %s""", (request_id,))
            row = cur.fetchone()
        return self._row_to_request(row) if row else None

    def list_pending(self, tenant_id: str | None = None) -> list[Any]:
        with self.f.connection() as conn, conn.cursor() as cur:
            if tenant_id is None:
                cur.execute("""
                    SELECT r.*, u1.subject AS req_subject, u2.subject AS dec_subject
                    FROM hitl_requests r
                    LEFT JOIN app_users u1 ON u1.id = r.requested_by
                    LEFT JOIN app_users u2 ON u2.id = r.decided_by
                    WHERE r.state = 'requested' AND r.consumed_at IS NULL AND r.expires_at > now()
                    ORDER BY r.created_at ASC""")
            else:
                cur.execute("""
                    SELECT r.*, u1.subject AS req_subject, u2.subject AS dec_subject
                    FROM hitl_requests r
                    LEFT JOIN app_users u1 ON u1.id = r.requested_by
                    LEFT JOIN app_users u2 ON u2.id = r.decided_by
                    WHERE r.tenant_id = %s AND r.state = 'requested'
                      AND r.consumed_at IS NULL AND r.expires_at > now()
                    ORDER BY r.created_at ASC""", (tenant_id,))
            rows = cur.fetchall()
        return [self._row_to_request(r) for r in rows]

    def decide_atomic(
        self,
        request_id: str,
        *,
        approver: str,
        approve: bool,
        note: str,
        allow_self_approval: bool,
    ) -> Any:
        from agents.hitl import HitlError

        target_state = "approved" if approve else "rejected"
        now_ts = time.time()
        with self.f.transaction() as conn, conn.cursor() as cur:
            cur.execute("""
                SELECT r.*, u1.subject AS req_subject, u2.subject AS dec_subject
                FROM hitl_requests r
                LEFT JOIN app_users u1 ON u1.id = r.requested_by
                LEFT JOIN app_users u2 ON u2.id = r.decided_by
                WHERE r.id = %s
                FOR UPDATE OF r""", (request_id,))
            current = cur.fetchone()
            if current is None:
                raise HitlError("طلب الموافقة غير موجود.")
            if current["state"] != "requested":
                raise HitlError(f"لا يمكن البت في طلب بحالة {current['state']}.")
            if current["expires_at"] is not None and current["expires_at"] <= datetime.now(timezone.utc):
                cur.execute("UPDATE hitl_requests SET state = 'expired' WHERE id = %s", (request_id,))
                raise HitlError("انتهت صلاحية طلب الموافقة.")
            payload = dict(current.get("payload") or {})
            requested_by = str(payload.get("requested_by") or current.get("req_subject") or current.get("requested_by") or "")
            if not allow_self_approval and approver == requested_by:
                raise HitlError("لا يُسمح بالموافقة الذاتية (فصل المهام).")
            dec_uid = self._ensure_user(cur, str(current["tenant_id"]), approver)
            payload["decided_by"] = approver
            payload["decided_at"] = now_ts
            cur.execute("""
                UPDATE hitl_requests
                   SET state = %s,
                       decided_by = %s,
                       decision_note = %s,
                       payload = %s
                 WHERE id = %s AND state = 'requested'
                 RETURNING *""",
                (target_state, dec_uid, note, json.dumps(payload, ensure_ascii=False), request_id))
            updated = cur.fetchone()
            updated["req_subject"] = current.get("req_subject")
            updated["dec_subject"] = approver
        return self._row_to_request(updated)

    def consume_atomic(self, request_id: str, *, actor: str) -> Any:
        """Atomically claim a single approved HITL request in PostgreSQL (zero double-execution)."""
        from agents.hitl import HitlError

        with self.f.transaction() as conn, conn.cursor() as cur:
            cur.execute("""
                SELECT tenant_id, state, consumed_at, expires_at, payload
                  FROM hitl_requests
                 WHERE id = %s""", (request_id,))
            meta = cur.fetchone()
            if meta is None:
                raise HitlError("طلب الموافقة غير موجود.")
            actor_uid = self._ensure_user(cur, str(meta["tenant_id"]), actor)
            cur.execute("""
                UPDATE hitl_requests
                   SET consumed_at = now(),
                       consumed_by = %s,
                       payload = jsonb_set(
                           jsonb_set(COALESCE(payload, '{}'::jsonb), '{_consumed}', 'true'::jsonb),
                           '{executed_at}', to_jsonb(extract(epoch FROM now()))
                       )
                 WHERE id = %s
                   AND state = 'approved'
                   AND consumed_at IS NULL
                   AND COALESCE((payload->>'_consumed')::boolean, FALSE) = FALSE
                   AND expires_at > now()
                RETURNING *""", (actor_uid, request_id))
            consumed = cur.fetchone()
            if consumed is None:
                # Re-read under conflict to emit an exact Arabic rejection reason.
                cur.execute("SELECT state, consumed_at, expires_at, payload FROM hitl_requests WHERE id = %s",
                            (request_id,))
                latest = cur.fetchone()
                if latest is None:
                    raise HitlError("طلب الموافقة غير موجود.")
                latest_payload = dict(latest.get("payload") or {})
                if latest.get("consumed_at") is not None or latest_payload.get("_consumed"):
                    raise HitlError("تم استهلاك هذه الموافقة مسبقاً (استخدام لمرة واحدة فقط).")
                if latest["state"] == "expired" or (
                    latest.get("expires_at") is not None and latest["expires_at"] <= datetime.now(timezone.utc)
                ):
                    raise HitlError("انتهت صلاحية طلب الموافقة ولا يمكن تنفيذه.")
                raise HitlError(f"لا يمكن التنفيذ؛ حالة الطلب الحالية ({latest['state']}) وليست معتمدة.")
        return self._row_to_request(consumed)

    def load_all(self) -> list[Any]:
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("""
                SELECT r.*, u1.subject AS req_subject, u2.subject AS dec_subject
                FROM hitl_requests r
                LEFT JOIN app_users u1 ON u1.id = r.requested_by
                LEFT JOIN app_users u2 ON u2.id = r.decided_by
                ORDER BY r.created_at ASC""")
            rows = cur.fetchall()
        return [self._row_to_request(r) for r in rows]


# ===========================================================================
# 4) المحادثات والرسائل (Agent 04 — WP-7)
# ===========================================================================
class ConversationRepo:
    """Tenant + user isolated persistence over `conversations` and `messages`."""

    def __init__(self, factory: ConnectionFactory) -> None:
        self.f = factory

    @staticmethod
    def _parse_uuid(value: str | None) -> str | None:
        if not value:
            return None
        try:
            return str(uuid.UUID(str(value)))
        except (ValueError, AttributeError, TypeError):
            return None

    @staticmethod
    def _content_hash(content: str) -> str:
        return hashlib.sha256((content or "").encode("utf-8")).hexdigest()

    @staticmethod
    def _ensure_user(cur, tenant_id: str, subject: str) -> str:
        uid = _subject_uuid(tenant_id, subject)
        cur.execute("""
            INSERT INTO app_users (id, tenant_id, subject, roles)
            VALUES (%s, %s, %s, '{}')
            ON CONFLICT (tenant_id, subject) DO UPDATE SET subject = EXCLUDED.subject
            RETURNING id""", (uid, tenant_id, subject))
        return str(cur.fetchone()["id"])

    def ensure_conversation(
        self,
        tenant_id: str,
        user_subject: str,
        *,
        conversation_id: str | None = None,
        title: str | None = None,
    ) -> str:
        """Create a new conversation or validate strict (tenant_id, user_id) ownership."""
        clean_title = (title or "").strip()[:120] or None
        with self.f.transaction() as conn, conn.cursor() as cur:
            user_uid = self._ensure_user(cur, tenant_id, user_subject)
            if conversation_id:
                conv_uuid = self._parse_uuid(conversation_id)
                if conv_uuid is None:
                    raise LookupError("المحادثة غير موجودة أو غير مصرح بالوصول إليها.")
                cur.execute("""
                    SELECT id FROM conversations
                     WHERE id = %s AND tenant_id = %s AND user_id = %s""",
                    (conv_uuid, tenant_id, user_uid))
                if cur.fetchone() is None:
                    raise LookupError("المحادثة غير موجودة أو غير مصرح بالوصول إليها.")
                return conv_uuid
            cur.execute("""
                INSERT INTO conversations (tenant_id, user_id, title)
                VALUES (%s, %s, %s)
                RETURNING id""", (tenant_id, user_uid, clean_title))
            return str(cur.fetchone()["id"])

    def append_message(
        self,
        conversation_id: str,
        tenant_id: str,
        user_subject: str,
        *,
        role: str,
        content: str,
        citations: Sequence[dict[str, Any]] = (),
        tool_calls: Sequence[dict[str, Any]] = (),
        model_used: str | None = None,
        provider_id: str | None = None,
        cost_egp: float = 0.0,
        latency_ms: int | None = None,
    ) -> dict[str, Any]:
        if role not in ("user", "assistant", "tool", "system"):
            raise ValueError(f"unsupported message role: {role!r}")
        conv_uuid = self._parse_uuid(conversation_id)
        if conv_uuid is None:
            raise LookupError("المحادثة غير موجودة أو غير مصرح بالوصول إليها.")
        digest = self._content_hash(content)
        with self.f.transaction() as conn, conn.cursor() as cur:
            user_uid = self._ensure_user(cur, tenant_id, user_subject)
            cur.execute("""
                SELECT id, title FROM conversations
                 WHERE id = %s AND tenant_id = %s AND user_id = %s
                 FOR UPDATE""", (conv_uuid, tenant_id, user_uid))
            conv = cur.fetchone()
            if conv is None:
                raise LookupError("المحادثة غير موجودة أو غير مصرح بالوصول إليها.")
            valid_provider_id = None
            parsed_pid = self._parse_uuid(provider_id)
            if parsed_pid is not None:
                cur.execute("SELECT id FROM llm_providers WHERE id = %s", (parsed_pid,))
                if cur.fetchone() is not None:
                    valid_provider_id = parsed_pid
            cur.execute("""
                INSERT INTO messages (
                    conversation_id, role, content, citations, tool_calls,
                    model_used, provider_id, cost_egp, latency_ms, content_sha256
                )
                VALUES (%s, %s::message_role, %s, %s::jsonb, %s::jsonb,
                        %s, %s, %s, %s, %s)
                RETURNING id, conversation_id, seq, role, content, citations,
                          tool_calls, model_used, provider_id, cost_egp,
                          latency_ms, content_sha256, created_at""",
                (
                    conv_uuid, role, content,
                    json.dumps(list(citations), ensure_ascii=False),
                    json.dumps(list(tool_calls), ensure_ascii=False),
                    model_used, valid_provider_id,
                    float(cost_egp or 0.0),
                    None if latency_ms is None else int(latency_ms),
                    digest,
                ))
            row = cur.fetchone()
            new_title = conv["title"]
            if not new_title and role == "user":
                new_title = content.strip()[:120] or "محادثة"
            cur.execute("""
                UPDATE conversations
                   SET updated_at = now(), title = %s
                 WHERE id = %s""", (new_title, conv_uuid))
        return self._format_message(row)

    @classmethod
    def _format_message(cls, row: dict[str, Any]) -> dict[str, Any]:
        content = str(row["content"] or "")
        return {
            "id": str(row["id"]),
            "conversation_id": str(row["conversation_id"]),
            "seq": int(row["seq"]) if row.get("seq") is not None else 0,
            "role": str(row["role"]),
            "content": content,
            "citations": list(row.get("citations") or []),
            "tool_calls": list(row.get("tool_calls") or []),
            "model_used": row.get("model_used"),
            "provider_id": str(row["provider_id"]) if row.get("provider_id") else None,
            "cost_egp": float(row.get("cost_egp") or 0.0),
            "latency_ms": row.get("latency_ms"),
            "content_sha256": row.get("content_sha256") or cls._content_hash(content),
            "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        }

    def list_conversations(
        self,
        tenant_id: str,
        user_subject: str,
        *,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 200))
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("""
                SELECT c.id, c.title, c.created_at, c.updated_at,
                       COUNT(m.id)::int AS message_count,
                       COALESCE(SUM(CASE WHEN m.role = 'assistant' THEN m.cost_egp ELSE 0 END), 0) AS total_cost_egp
                  FROM conversations c
                  JOIN app_users u ON u.id = c.user_id
                  LEFT JOIN messages m ON m.conversation_id = c.id
                 WHERE c.tenant_id = %s AND u.tenant_id = %s AND u.subject = %s
                 GROUP BY c.id
                 ORDER BY c.updated_at DESC, c.created_at DESC
                 LIMIT %s""", (tenant_id, tenant_id, user_subject, safe_limit))
            rows = cur.fetchall()
        return [{
            "id": str(r["id"]),
            "title": r["title"] or "محادثة بدون عنوان",
            "message_count": int(r["message_count"] or 0),
            "total_cost_egp": float(r["total_cost_egp"] or 0.0),
            "created_at": r["created_at"].isoformat() if r.get("created_at") else None,
            "updated_at": r["updated_at"].isoformat() if r.get("updated_at") else None,
        } for r in rows]

    def get_conversation(
        self,
        conversation_id: str,
        tenant_id: str,
        user_subject: str,
    ) -> dict[str, Any] | None:
        conv_uuid = self._parse_uuid(conversation_id)
        if conv_uuid is None:
            return None
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("""
                SELECT c.id, c.title, c.created_at, c.updated_at
                  FROM conversations c
                  JOIN app_users u ON u.id = c.user_id
                 WHERE c.id = %s AND c.tenant_id = %s
                   AND u.tenant_id = %s AND u.subject = %s""",
                (conv_uuid, tenant_id, tenant_id, user_subject))
            conv = cur.fetchone()
            if conv is None:
                return None
            cur.execute("""
                SELECT id, conversation_id, seq, role, content, citations,
                       tool_calls, model_used, provider_id, cost_egp,
                       latency_ms, content_sha256, created_at
                  FROM messages
                 WHERE conversation_id = %s
                 ORDER BY seq ASC, created_at ASC, id ASC""", (conv_uuid,))
            messages = [self._format_message(r) for r in cur.fetchall()]
        total_cost = sum(m["cost_egp"] for m in messages if m["role"] == "assistant")
        return {
            "id": str(conv["id"]),
            "title": conv["title"] or "محادثة بدون عنوان",
            "total_cost_egp": float(total_cost),
            "created_at": conv["created_at"].isoformat() if conv.get("created_at") else None,
            "updated_at": conv["updated_at"].isoformat() if conv.get("updated_at") else None,
            "messages": messages,
        }

    def get_message(
        self,
        message_id: str,
        tenant_id: str,
        user_subject: str,
    ) -> dict[str, Any] | None:
        msg_uuid = self._parse_uuid(message_id)
        if msg_uuid is None:
            return None
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("""
                SELECT m.id, m.conversation_id, m.seq, m.role, m.content, m.citations,
                       m.tool_calls, m.model_used, m.provider_id, m.cost_egp,
                       m.latency_ms, m.content_sha256, m.created_at
                  FROM messages m
                  JOIN conversations c ON c.id = m.conversation_id
                  JOIN app_users u ON u.id = c.user_id
                 WHERE m.id = %s AND c.tenant_id = %s
                   AND u.tenant_id = %s AND u.subject = %s""",
                (msg_uuid, tenant_id, tenant_id, user_subject))
            row = cur.fetchone()
        return self._format_message(row) if row else None
