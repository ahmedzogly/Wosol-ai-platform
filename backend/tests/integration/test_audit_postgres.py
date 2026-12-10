"""AC-1: سجل التدقيق على PostgreSQL حقيقي — سلسلة لكل مستأجر + منع التعديل + إجهاد التزامن.

كل الاختبارات هنا تتطلب PostgreSQL فعلياً (pytest.mark.integration).
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from db.audit_repo import AuditRepo  # noqa: E402
from tests.integration.conftest import requires_pg  # noqa: E402

pytestmark = [pytest.mark.integration, requires_pg]


def _clean(factory) -> None:
    with factory.transaction() as conn, conn.cursor() as cur:
        cur.execute("TRUNCATE audit_log")


def test_append_links_hashes_per_tenant(factory):
    _clean(factory)
    t1, t2 = str(uuid.uuid4()), str(uuid.uuid4())
    repo = AuditRepo(factory)
    a1 = repo.append(action="provider.create", tenant_id=t1, payload_digest="a")
    a2 = repo.append(action="chat.completion", tenant_id=t1, cost_egp=1.25, payload_digest="b")
    b1 = repo.append(action="provider.create", tenant_id=t2, payload_digest="c")

    assert a2.prev_hash == a1.entry_hash          # نفس المستأجر: مترابطة
    assert b1.prev_hash == "0" * 64               # مستأجر آخر: بداية سلسلة مستقلة
    assert b1.seq > a2.seq                        # التسلسل عام على مستوى الجدول

    assert repo.verify(tenant_id=t1)["valid"] is True
    assert repo.verify(tenant_id=t2)["valid"] is True
    assert repo.verify_all_tenants()["valid"] is True


def test_database_trigger_blocks_update_and_delete(factory):
    _clean(factory)
    repo = AuditRepo(factory)
    repo.append(action="x", tenant_id=None, payload_digest="d")

    import psycopg
    with pytest.raises(psycopg.errors.RaiseException) as exc:
        with factory.transaction() as conn, conn.cursor() as cur:
            cur.execute("UPDATE audit_log SET cost_egp = 999 WHERE seq = (SELECT max(seq) FROM audit_log)")
    assert "append-only" in str(exc.value)

    with pytest.raises(psycopg.errors.RaiseException):
        with factory.transaction() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM audit_log")


def test_verify_detects_manual_tampering_even_from_superuser(factory):
    _clean(factory)
    repo = AuditRepo(factory)
    t = str(uuid.uuid4())
    repo.append(action="a", tenant_id=t, payload_digest="1")
    repo.append(action="b", tenant_id=t, payload_digest="2")
    # كسر الـ trigger يتطلب تعطيله صراحة (كما يفعل المهاجم بصلاحيات عليا)
    with factory.transaction() as conn, conn.cursor() as cur:
        cur.execute("ALTER TABLE audit_log DISABLE TRIGGER ALL")
        cur.execute("UPDATE audit_log SET cost_egp = 999999.5 WHERE action = 'a'")
        cur.execute("ALTER TABLE audit_log ENABLE TRIGGER ALL")
    result = repo.verify(tenant_id=t)
    assert result["valid"] is False
    assert result["first_broken_seq"] is not None


# ---------------------------------------------------------------------------
# AC-1 · إجهاد التزامن: 50 عملية متوازية × 3 مستأجرين
# ---------------------------------------------------------------------------
CONCURRENT_WRITES_PER_TENANT = 50
TENANTS = 3


async def _writer(factory, tenant: str, n: int, results: list, errors: list) -> None:
    repo = AuditRepo(factory)

    async def one(i: int):
        try:
            from db.audit_repo import _is_retryable  # noqa: F401
            outcome = await asyncio.to_thread(
                repo.append, action=f"stress.{i}", tenant_id=tenant,
                payload_digest=f"{tenant}:{i}", cost_egp=0.01,
            )
            results.append((tenant, outcome.seq))
        except Exception as exc:  # noqa: BLE001
            errors.append((tenant, type(exc).__name__, str(exc)[:200]))

    await asyncio.gather(*(one(i) for i in range(n)))


def test_concurrency_stress_no_forked_chain(factory):
    """50 عملية كتابة متوازية لكل مستأجر (3 مستأجرين = 150 كتابة) بلا تفرّع أو deadlock."""
    _clean(factory)
    results: list[tuple[str, int]] = []
    errors: list[tuple[str, str, str]] = []
    tenants = [str(uuid.uuid4()) for _ in range(TENANTS)]

    async def run():
        await asyncio.gather(*(
            _writer(factory, t, CONCURRENT_WRITES_PER_TENANT, results, errors) for t in tenants
        ))

    asyncio.run(run())

    assert errors == [], f"أخطاء أثناء الإجهاد: {errors[:3]}"
    assert len(results) == TENANTS * CONCURRENT_WRITES_PER_TENANT

    repo = AuditRepo(factory)
    for t in tenants:
        rows = repo.chain_snapshot(tenant_id=t)
        assert len(rows) == CONCURRENT_WRITES_PER_TENANT
        report = repo.verify(tenant_id=t)
        assert report["valid"] is True, f"سلسلة مكسورة للمستأجر {t}: {report}"
        assert report["entries_checked"] == CONCURRENT_WRITES_PER_TENANT

    overall = repo.verify_all_tenants()
    assert overall["valid"] is True
    assert overall["tenants_checked"] == TENANTS


def test_sequential_chain_is_dense_without_gaps(factory):
    """لا فجوات في سلسلة كل مستأجر (prev_hash لكل صف = entry_hash للسابق)."""
    _clean(factory)
    repo = AuditRepo(factory)
    t = str(uuid.uuid4())
    for i in range(10):
        repo.append(action=f"seq.{i}", tenant_id=t, payload_digest=str(i))
    rows = repo.chain_snapshot(tenant_id=t)
    for prev, cur in zip(rows, rows[1:]):
        assert cur["prev_hash"] == prev["entry_hash"]
