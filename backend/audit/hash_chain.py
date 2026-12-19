"""
backend/audit/hash_chain.py  ·  Agent 06 (Compliance, Audit & QA)
=================================================================
سجل تدقيق متسلسل التجزئة — append-only، قابل للتحقق علنياً.

entry_hash = SHA-256( prev_hash || canonical_json(record_without_hashes) )

• canonical_json = json.dumps(sort_keys=True, separators=(',',':'), ensure_ascii=False)
  لضمان تماثل البايتات بين لغات/خدمات مختلفة.
• التخزين في PostgreSQL عبر جدول audit_log + audit_chain_head (انظر contracts/db_schema.sql).
• هذه الوحدة لا تحتوي أي منطق لغوي ولا تكتب محتوى المستندات — فقط payload_digest.

قابل للاختبار: pytest backend/tests/audit/test_hash_chain.py
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

GENESIS_HASH = "0" * 64


def canonical_json(record: dict[str, Any]) -> str:
    """تمثيل قانوني وحيد للسجل — أساس كل التجزئات."""
    return json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_hex(data: str | bytes) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def payload_digest(payload: Any) -> str:
    """بصمة المحتوى بلا تخزينه — تحمي الخصوصية وتُثبت عدم التلاعب."""
    if isinstance(payload, (dict, list)):
        data = canonical_json({"p": payload})
    else:
        data = str(payload)
    return sha256_hex(data)


@dataclass(frozen=True)
class AuditRecord:
    seq: int
    action: str
    tenant_id: str | None = None
    user_id: str | None = None
    provider_id: str | None = None
    model_name: str | None = None
    sovereignty_tier: str | None = None
    doc_ids: tuple[str, ...] = field(default_factory=tuple)
    cost_egp: float = 0.0
    payload_digest: str = ""
    created_at: str = ""

    def body(self) -> dict[str, Any]:
        """الحقول الداخلة في التجزئة (بدون prev_hash/entry_hash)."""
        d = asdict(self)
        d["doc_ids"] = list(d["doc_ids"])
        return d


def compute_entry_hash(prev_hash: str, record_body: dict[str, Any]) -> str:
    if len(prev_hash) != 64:
        raise ValueError("prev_hash must be a 64-char sha256 hex digest")
    return sha256_hex(prev_hash + canonical_json(record_body))


@dataclass
class AppendResult:
    seq: int
    prev_hash: str
    entry_hash: str


class HashChainedLedger:
    """نسخة مرجعية في الذاكرة تُستخدم للاختبارات ولتوثيق السلوك.

    في الإنتاج: نفس الحساب يُنفّذ داخل transaction في PostgreSQL مع قفل
    `SELECT ... FOR UPDATE` على audit_chain_head لمنع race conditions.
    """

    def __init__(self) -> None:
        self._records: list[AuditRecord] = []
        self._hashes: list[str] = []
        self._last_hash: str = GENESIS_HASH

    # -- كتابة -------------------------------------------------------------
    def append(self, **fields: Any) -> AppendResult:
        seq = len(self._records) + 1
        fields.setdefault("created_at", datetime.now(timezone.utc).isoformat(timespec="seconds"))
        if fields.get("payload_digest") is None:
            fields["payload_digest"] = ""
        rec = AuditRecord(seq=seq, **fields)
        entry_hash = compute_entry_hash(self._last_hash, rec.body())
        self._records.append(rec)
        self._hashes.append(entry_hash)
        prev, self._last_hash = self._last_hash, entry_hash
        return AppendResult(seq=seq, prev_hash=prev, entry_hash=entry_hash)

    # -- قراءة -------------------------------------------------------------
    @property
    def head_hash(self) -> str:
        return self._last_hash

    def entries(self) -> Iterable[tuple[AuditRecord, str]]:
        return zip(self._records, self._hashes)

    def to_rows(self, limit: int | None = None) -> list[dict[str, Any]]:
        """الشكل المطابق لجدول audit_log (ASC بدون limit، وDESC عند تحديد limit لمطابقة PgLedger)."""
        rows: list[dict[str, Any]] = []
        prev = GENESIS_HASH
        for rec, h in self.entries():
            row = rec.body()
            row.update({"prev_hash": prev, "entry_hash": h})
            rows.append(row)
            prev = h
        if limit is not None:
            return list(reversed(rows))[:limit]
        return rows

    # -- تحقق --------------------------------------------------------------
    def verify(self) -> tuple[bool, int, int | None]:
        """يعيد (valid, entries_checked, first_broken_seq)."""
        prev = GENESIS_HASH
        for rec, stored in self.entries():
            expected = compute_entry_hash(prev, rec.body())
            if expected != stored:
                return False, rec.seq - 1, rec.seq
            prev = stored
        return True, len(self._records), None


def verify_rows(rows: list[dict[str, Any]]) -> tuple[bool, int, int | None]:
    """تحقق مستقل من صفوف PostgreSQL (لا يعتمد على كائن الذاكرة).

    الاستخدام: SELECT * FROM audit_log ORDER BY seq; ثم verify_rows(rows)
    في سكربت مستقل يملكه المدقق (auditor) — لا يثق في التطبيق نفسه.
    """
    prev = GENESIS_HASH
    checked = 0
    for row in rows:
        body = {k: v for k, v in row.items() if k not in ("prev_hash", "entry_hash")}
        if list(body.get("doc_ids") or []) != list(row.get("doc_ids") or []):
            body["doc_ids"] = list(row.get("doc_ids") or [])
        if row.get("prev_hash") != prev:
            return False, checked, int(row.get("seq", -1))
        if compute_entry_hash(prev, body) != row.get("entry_hash"):
            return False, checked, int(row.get("seq", -1))
        prev = row["entry_hash"]
        checked += 1
    return True, checked, None
