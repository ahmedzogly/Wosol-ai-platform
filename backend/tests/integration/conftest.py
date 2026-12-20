"""تهيئة تكامل حقيقية: PostgreSQL 16 + pgvector على قاعدة sovereign_test فقط."""
from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[3]
if not (ROOT / "infra" / "migrations").is_dir():
    ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend" if (ROOT / "backend").is_dir() else ROOT
sys.path.insert(0, str(BACKEND))

WP4_TEST_DSN = os.getenv("WP4_TEST_DATABASE_DSN")
WP5_TEST_DSN = os.getenv("WP5_TEST_DATABASE_DSN")
WP7_TEST_DSN = os.getenv("WP7_TEST_DATABASE_DSN")
DSN = WP7_TEST_DSN or WP5_TEST_DSN or WP4_TEST_DSN or os.getenv("DATABASE_DSN") or os.getenv("DB_DSN")
requires_pg = pytest.mark.integration


def _is_isolated_loopback(dsn_value: str) -> bool:
    parsed = urlsplit(dsn_value)
    if parsed.scheme not in {"postgres", "postgresql"} or parsed.path.lstrip("/") != "sovereign_test":
        return False
    if WP4_TEST_DSN is not None and parsed.hostname == "127.0.0.1" and parsed.port == 55432:
        return True
    if WP5_TEST_DSN is not None and parsed.hostname == "127.0.0.1" and parsed.port == 55433:
        return True
    if WP7_TEST_DSN is not None and parsed.hostname == "127.0.0.1" and parsed.port == 55434:
        return True
    return False


@pytest.fixture(scope="session")
def dsn() -> str:
    if not DSN:
        raise RuntimeError("غير منفّذ — السبب الدقيق: DATABASE_DSN/DB_DSN غير مضبوط لقاعدة Docker sovereign_test")
    parsed = urlsplit(DSN)
    common = (parsed.scheme in {"postgres", "postgresql"}
              and parsed.path.lstrip("/") == "sovereign_test")
    service_dsn = parsed.hostname == "postgres" and parsed.port in (None, 5432)
    isolated_loopback_dsn = _is_isolated_loopback(DSN)
    if not common or not (service_dsn or isolated_loopback_dsn):
        raise RuntimeError(
            "رفض الاختبار: يلزم postgres/sovereign_test أو WP4/WP5 isolated loopback DSN "
            "على 127.0.0.1:55432 أو 127.0.0.1:55433 للحاوية المعزولة")
    return DSN


@pytest.fixture(scope="session", autouse=True)
def fresh_database(dsn):
    """يتحقق من PostgreSQL 16 الحقيقي ويعيد تهيئة بيانات sovereign_test فقط."""
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(dsn, row_factory=dict_row, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("SELECT current_database() AS db, current_setting('server_version_num')::int AS version")
        server = cur.fetchone()
        if server["db"] != "sovereign_test":
            raise RuntimeError("رفض الاختبار: الاتصال لم يصل إلى قاعدة sovereign_test")
        if server["version"] < 160000 or server["version"] >= 170000:
            raise RuntimeError(f"يتطلب الاختبار PostgreSQL 16؛ الإصدار الفعلي={server['version']}")
        cur.execute("SELECT to_regclass('public.audit_log') AS audit_log")
        if cur.fetchone()["audit_log"] is None:
            if not _is_isolated_loopback(dsn):
                raise RuntimeError(
                    "مخطط sovereign_test غير مهيأ؛ أرفض إنشاء مخطط على أي قاعدة غير حاوية الاختبار المعزولة")
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
            contract = (ROOT / "contracts" / "db_schema.sql").read_text(encoding="utf-8")
            contract_sql = "\n".join(
                line for line in contract.splitlines()
                if not line.lstrip().startswith("\\")
                and "DROP COLUMN embedding" not in line
            )
            cur.execute(contract_sql, prepare=False)

        cur.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        if cur.fetchone() is None:
            raise RuntimeError("قاعدة sovereign_test لا تحتوي امتداد pgvector")

        for migration in sorted((ROOT / "infra" / "migrations").glob("*.sql")):
            cur.execute(migration.read_text(encoding="utf-8"), prepare=False)

        cur.execute("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")
        tables = [row["tablename"] for row in cur.fetchall()]
        cur.execute("ALTER TABLE audit_log DISABLE TRIGGER USER")
        for table in tables:
            cur.execute(f'TRUNCATE TABLE "{table}" RESTART IDENTITY CASCADE')
        cur.execute("ALTER TABLE audit_log ENABLE TRIGGER USER")
    yield


@pytest.fixture()
def factory(dsn):
    from db.connection import DirectFactory
    return DirectFactory(dsn)


@pytest.fixture()
def tenant_id() -> str:
    return str(uuid.uuid4())
