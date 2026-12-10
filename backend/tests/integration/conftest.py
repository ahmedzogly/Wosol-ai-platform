"""تهيئة اختبارات التكامل: قاعدة PostgreSQL حقيقية فقط — لا InMemory ولا SQLite.

قاعدة صارمة (WO-2026-RC2A §AC-1): إذا لم يوجد DATABASE_DSN صالح لـ PostgreSQL،
تُتخطى اختبارات التكامل بـ `pytest.skip` صريحة (لا تُحسب كنجاح).
"""
from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

DSN = os.getenv("DATABASE_DSN", "postgresql://postgres@127.0.0.1:55432/sovereign_test")
os.environ.setdefault("DATABASE_DSN", DSN)


def _psql_bin() -> str:
    return os.getenv("PG_BIN", "/home/user/.cache/pgsrv/bin")


def _pg_up() -> bool:
    try:
        subprocess.run([os.path.join(_psql_bin(), "pg_isready"), "-h", "127.0.0.1", "-p", "55432"],
                       check=True, capture_output=True, timeout=5)
        return True
    except Exception:  # noqa: BLE001
        return False


PG_AVAILABLE = _pg_up()
requires_pg = pytest.mark.skipif(not PG_AVAILABLE, reason="PostgreSQL not available on 127.0.0.1:55432")


@pytest.fixture(scope="session")
def dsn() -> str:
    if not PG_AVAILABLE:
        pytest.skip("PostgreSQL not available")
    return DSN


@pytest.fixture(scope="session", autouse=True)
def fresh_database(dsn):
    """يهيّئ قاعدة الاختبار **بلا حذفها** (الحذف كان يقتل اتصالات التطبيق).

    الخطوات: تأكيد وجود المخطط (إن غاب)، تطبيق الترحيلات، ثم تفريغ البيانات
    مع تعطيل مؤقت لمُشغّل "المنع من الحذف" على audit_log (بيانات اختبار فقط).
    """
    if not PG_AVAILABLE:
        yield
        return

    import psycopg
    from psycopg.rows import dict_row

    # حماية: لا نُفرّغ قاعدة تشغيل حقيقية بالخطأ (كان يمسح بيانات عرض `sovereign`)
    dbname = dsn.rsplit("/", 1)[1].split("?")[0]
    if not dbname.endswith("_test") and os.getenv("ALLOW_TRUNCATE_NON_TEST") != "1":
        raise RuntimeError(
            f"DATABASE_DSN points to {dbname!r}, not a *_test database. "
            "Tests truncate tables — set DATABASE_DSN=.../*_test or "
            "ALLOW_TRUNCATE_NON_TEST=1 explicitly.")

    bin_ = _psql_bin()
    with psycopg.connect(dsn, row_factory=dict_row, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_type WHERE typname = 'sovereignty_tier'")
        if cur.fetchone() is None:
            conn.close()
            subprocess.run([f"{bin_}/psql", dsn, "-q", "-v", "ON_ERROR_STOP=1",
                            "-f", str(ROOT / "contracts" / "db_schema.sql")],
                           check=True, capture_output=True)
            conn = psycopg.connect(dsn, row_factory=dict_row, autocommit=True)
            cur = conn.cursor()
        for mig in sorted((ROOT / "infra" / "migrations").glob("*.sql")):
            conn.close()
            subprocess.run([f"{bin_}/psql", dsn, "-q", "-v", "ON_ERROR_STOP=1", "-f", str(mig)],
                           check=True, capture_output=True)
            conn = psycopg.connect(dsn, row_factory=dict_row, autocommit=True)
            cur = conn.cursor()

        cur.execute("""SELECT tablename FROM pg_tables
                       WHERE schemaname = 'public' ORDER BY tablename""")
        tables = [r["tablename"] for r in cur.fetchall()]
        cur.execute("ALTER TABLE audit_log DISABLE TRIGGER USER")
        for t in tables:
            cur.execute(f'TRUNCATE TABLE "{t}" RESTART IDENTITY CASCADE')
        cur.execute("ALTER TABLE audit_log ENABLE TRIGGER USER")
    yield
    # لا نحذف القاعدة بعد الجلسة: التقرير قد يحتاج قراءتها


@pytest.fixture()
def factory(dsn):
    from db.connection import DirectFactory
    return DirectFactory(dsn)


@pytest.fixture()
def tenant_id() -> str:
    return str(uuid.uuid4())
