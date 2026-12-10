"""
backend/db/audit_repo.py  ·  Agent 06 + Agent 02 (WP-1 · ثغرة سباق التزامن)
===========================================================================
سجل تدقيق PostgreSQL حقيقي: سلسلة تجزئة لكل مستأجر، وقراءة/حساب/إدراج داخل
معاملة واحدة محمية بقفل استشاري معاملاتي (advisory xact lock) خاص بالمستأجر.

لماذا يُغلق هذا الـ Race؟
  بدون القفل: عمليتان تقرآن نفس `prev_hash` ⇒ سلسلتان متفرعتان ⇒ `verify` يفشل.
  مع `pg_advisory_xact_lock(hashtext('audit_chain:' || tenant))`:
    - القفل يُحرَّر تلقائياً عند COMMIT/ROLLBACK (لا تسريب أقفال).
    - سلسلة واحدة متسلسلة لكل مستأجر، ومستأجرون مختلفون لا يتنافسون إطلاقاً.

ملاحظة معمارية: القفل **per-tenant** وليس global — مقايضة واعية بين التزامن والعزل
(انظر docs/RFC-001-per-tenant-audit-chain.md).
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Sequence

from audit.hash_chain import GENESIS_HASH, canonical_json, compute_entry_hash, payload_digest

from .connection import ConnectionFactory


def _as_text(value):
    """psycopg يعيد BYTEA كـ bytes؛ نحوّلها إلى str عند القراءة.

    ملاحظة WP-1: السلسلة تُخزَّن كنص (TEXT) في العقد، وأي bytes قادمة من صف قديم
    تُفكّ بـ ascii لتظل المقارنة الحتمية سليمة.
    """
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", errors="replace")
    return value


def _field(row: dict, key: str):
    """يقرأ حقل bytes (من صف قديم) أو نصاً، ويحوّله دائماً إلى str."""
    return _as_text(row.get(key))

LOCK_RETRY_ATTEMPTS = 5
LOCK_RETRY_BASE_DELAY = 0.02


def body_for_hash(*, action, tenant_id, user_id, provider_id, model_name,
                  sovereignty_tier, doc_ids, cost_egp, payload_digest) -> dict[str, Any]:
    """**مصدر الحقيقة الوحيد** لشكل السجل الداخل في التجزئة.

    أي اختلاف بين الإلحاق والتحقق = سلسلة "مكسورة" وهمياً، ولهذا تُستخدم
    هذه الدالة في الاثنين (كانت الثغرة: نسختان متشابهتان لكن غير متطابقتين).
    """
    tier = getattr(sovereignty_tier, "value", sovereignty_tier)
    return {
        # كل المعرّفات تُسلسَل كنصوص — يضمن تماثل البايتات بين الإلحاق والتحقق
        # وبين التطبيقات المختلفة (UUID/bytes/None) — أساس سلامة السلسلة.
        "action": str(action),
        "tenant_id": None if tenant_id is None else str(tenant_id),
        "user_id": None if user_id is None else str(user_id),
        "provider_id": None if provider_id is None else str(provider_id),
        "model_name": None if model_name is None else str(model_name),
        "sovereignty_tier": None if tier is None else str(tier),
        "doc_ids": [str(d) for d in doc_ids],
        "cost_egp": float(cost_egp),
        "payload_digest": payload_digest or "",
    }


@dataclass
class AppendOutcome:
    seq: int
    prev_hash: str
    entry_hash: str


class AuditRepo:
    def __init__(self, factory: ConnectionFactory) -> None:
        self.f = factory

    # ------------------------------------------------------------------ write
    def append(self, *, action: str, tenant_id: str | None = None, user_id: str | None = None,
               provider_id: str | None = None, model_name: str | None = None,
               sovereignty_tier: str | None = None, doc_ids: Sequence[str] = (),
               cost_egp: float = 0.0, payload_digest: str = "") -> AppendOutcome:
        """إلحاق سجل واحد — ذرّي بالكامل تجاه التزامن لنفس المستأجر."""
        tenant_key = tenant_id or "__global__"
        body = body_for_hash(action=action, tenant_id=tenant_id, user_id=user_id,
                             provider_id=provider_id, model_name=model_name,
                             sovereignty_tier=sovereignty_tier, doc_ids=doc_ids,
                             cost_egp=cost_egp, payload_digest=payload_digest)
        with self.f.transaction() as conn, conn.cursor() as cur:
            # 1) قفل استشاري معاملاتي لكل مستأجر (يُحرَّر عند نهاية المعاملة)
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"audit_chain:{tenant_key}",))
            # 2) آخر تجزئة لنفس المستأجر
            cur.execute("""SELECT entry_hash FROM audit_log
                           WHERE tenant_id IS NOT DISTINCT FROM %s
                           ORDER BY seq DESC LIMIT 1 FOR UPDATE""", (tenant_id,))
            row = cur.fetchone()
            prev = _as_text(row["entry_hash"]) if row else GENESIS_HASH
            # 3) الحساب
            entry_hash = compute_entry_hash(prev, body)
            # 4) الإدراج داخل نفس المعاملة
            cur.execute("""
                INSERT INTO audit_log (tenant_id, user_id, action, provider_id, model_name,
                                       sovereignty_tier, doc_ids, cost_egp, payload_digest,
                                       prev_hash, entry_hash)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING seq""",
                (tenant_id, user_id, action, provider_id, model_name, sovereignty_tier,
                 list(doc_ids), float(cost_egp), payload_digest, prev, entry_hash))
            seq = cur.fetchone()["seq"]
        return AppendOutcome(seq=seq, prev_hash=prev, entry_hash=entry_hash)

    def append_with_retry(self, **kwargs: Any) -> AppendOutcome:
        """إعادة محاولة محدودة عند deadlock/serialization (رغم أن القفل يمنعها عملياً)."""
        last: Exception | None = None
        for attempt in range(LOCK_RETRY_ATTEMPTS):
            try:
                return self.append(**kwargs)
            except Exception as exc:  # noqa: BLE001 - نُعيد فقط أخطاء الـ deadlock
                if not _is_retryable(exc):
                    raise
                last = exc
                time.sleep(LOCK_RETRY_BASE_DELAY * (2 ** attempt))
        raise RuntimeError(f"audit append failed after {LOCK_RETRY_ATTEMPTS} attempts") from last

    # ------------------------------------------------------------------ read
    def entries(self, *, tenant_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        with self.f.connection() as conn, conn.cursor() as cur:
            if tenant_id is None:
                cur.execute("SELECT * FROM audit_log ORDER BY seq DESC LIMIT %s", (limit,))
            else:
                cur.execute("""SELECT * FROM audit_log WHERE tenant_id IS NOT DISTINCT FROM %s
                               ORDER BY seq DESC LIMIT %s""", (tenant_id, limit))
            return cur.fetchall()

    def chain_snapshot(self, *, tenant_id: str | None = None) -> list[dict[str, Any]]:
        """كل صفوف السلسلة بالترتيب (للتحقق المستقل من المدقق)."""
        with self.f.connection() as conn, conn.cursor() as cur:
            if tenant_id is None:
                cur.execute("SELECT * FROM audit_log ORDER BY seq ASC")
            else:
                cur.execute("""SELECT * FROM audit_log WHERE tenant_id IS NOT DISTINCT FROM %s
                               ORDER BY seq ASC""", (tenant_id,))
            return cur.fetchall()

    def verify(self, *, tenant_id: str | None = None) -> dict[str, Any]:
        """التحقق.

        سلسلة مستقلة لكل مستأجر (بداية GENESIS لكل مستأجر — RFC-001)، لذلك
        التحقق بلا `tenant_id` يعني **كل مستأجر على حدة** ثم تجميع النتيجة.
        (كان الخلط بين سلاسل المستأجرين يُنتج "كسراً" وهمياً عند seq=2.)
        """
        if tenant_id is None:
            tenants = self._distinct_tenants()
            if len(tenants) <= 1:
                return self._verify_chain(tenants[0] if tenants else None)
            reports = [self._verify_chain(t) for t in tenants]
            broken = [r for r in reports if not r["valid"]]
            return {"valid": not broken,
                    "entries_checked": sum(r["entries_checked"] for r in reports),
                    "first_broken_seq": broken[0]["first_broken_seq"] if broken else None,
                    "tenant_id": None}
        return self._verify_chain(tenant_id)

    def _distinct_tenants(self) -> list[Any]:
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT DISTINCT tenant_id FROM audit_log")
            return [r["tenant_id"] for r in cur.fetchall()]

    def _verify_chain(self, tenant_id: Any) -> dict[str, Any]:
        rows = self.chain_snapshot(tenant_id=tenant_id)
        prev = GENESIS_HASH
        for i, row in enumerate(rows, start=1):
            body = body_for_hash(
                action=_field(row, "action"), tenant_id=_field(row, "tenant_id"),
                user_id=_field(row, "user_id"), provider_id=_field(row, "provider_id"),
                model_name=_field(row, "model_name"), sovereignty_tier=row["sovereignty_tier"],
                doc_ids=[_as_text(d) for d in (row["doc_ids"] or [])],
                cost_egp=row["cost_egp"], payload_digest=_field(row, "payload_digest"),
            )
            expected = compute_entry_hash(prev, body)
            stored_prev, stored_hash = _as_text(row["prev_hash"]), _as_text(row["entry_hash"])
            if stored_prev != prev or expected != stored_hash:
                return {"valid": False, "entries_checked": i - 1,
                        "first_broken_seq": row["seq"], "tenant_id": tenant_id,
                        "expected_hash": expected, "stored_hash": stored_hash}
            prev = stored_hash
        return {"valid": True, "entries_checked": len(rows), "first_broken_seq": None,
                "tenant_id": tenant_id}

    def verify_all_tenants(self) -> dict[str, Any]:
        """تحقق شامل: كل مستأجر على حدة + الحالة العامة."""
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT DISTINCT tenant_id FROM audit_log")
            tenants = [r["tenant_id"] for r in cur.fetchall()]
        reports = {str(t): self.verify(tenant_id=t) for t in tenants}
        return {
            "valid": all(r["valid"] for r in reports.values()),
            "per_tenant": reports,
            "tenants_checked": len(reports),
            "entries_checked": sum(r["entries_checked"] for r in reports.values()),
        }


def _is_retryable(exc: Exception) -> bool:
    text = str(exc).lower()
    return "deadlock" in text or "could not serialize" in text or "lock timeout" in text


def canonical_body_for_hash(row: dict[str, Any]) -> str:
    """يُستخدم في الاختبارات للمقارنة المباشرة."""
    return canonical_json({k: v for k, v in row.items()
                           if k not in ("seq", "prev_hash", "entry_hash", "created_at")})


def digest(obj: Any) -> str:
    return payload_digest(obj)
