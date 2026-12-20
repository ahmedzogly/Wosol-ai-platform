"""AC-1: سجل التدقيق على PostgreSQL حقيقي — سلسلة لكل مستأجر + منع التعديل + إجهاد التزامن.

كل الاختبارات هنا تتطلب PostgreSQL فعلياً (pytest.mark.integration).
"""
from __future__ import annotations

import json
import sys
import uuid
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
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
# AC-P2-05 · 200 كتابة من أربع عمليات، مع عدة اتصالات متزامنة لكل عملية
# ---------------------------------------------------------------------------
AUDIT_WRITES_PER_PROCESS = 50
AUDIT_PROCESSES = 4
AUDIT_THREADS_PER_PROCESS = 8


def _audit_process_writer(dsn: str, tenant: str, process_id: int, count: int):
    from db.audit_repo import AuditRepo
    from db.connection import DirectFactory

    repo = AuditRepo(DirectFactory(dsn))

    def one(i: int):
        outcome = repo.append(
            action=f"stress.p{process_id}.{i}", tenant_id=tenant,
            payload_digest=f"{tenant}:{process_id}:{i}", cost_egp=0.01,
        )
        return outcome.seq

    with ThreadPoolExecutor(max_workers=AUDIT_THREADS_PER_PROCESS) as pool:
        return list(pool.map(one, range(count)))


def test_concurrency_stress_no_forked_chain(factory, dsn):
    """200 إلحاق متزامناً من أربع عمليات وثماني اتصالات لكل عملية بلا deadlock."""
    _clean(factory)
    tenant = str(uuid.uuid4())
    with ProcessPoolExecutor(max_workers=AUDIT_PROCESSES) as pool:
        futures = [pool.submit(_audit_process_writer, dsn, tenant, worker,
                               AUDIT_WRITES_PER_PROCESS)
                   for worker in range(AUDIT_PROCESSES)]
        sequences = [seq for future in futures for seq in future.result(timeout=120)]

    expected = AUDIT_PROCESSES * AUDIT_WRITES_PER_PROCESS
    assert len(sequences) == expected
    assert len(set(sequences)) == expected

    repo = AuditRepo(factory)
    rows = repo.chain_snapshot(tenant_id=tenant)
    report = repo.verify(tenant_id=tenant)
    assert len(rows) == expected
    assert report["valid"] is True, f"سلسلة مكسورة للمستأجر {tenant}: {report}"
    assert report["entries_checked"] >= 200
    assert report["first_broken_seq"] is None
    literal_report = {key: report[key] for key in
                      ("valid", "entries_checked", "first_broken_seq")}
    print("AUDIT_200_VERIFY=" + json.dumps(literal_report, separators=(",", ":")))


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
