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
    """ينشئ قاعدة اختبار نظيفة من العقد كل جلسة (schema + seed)."""
    if not PG_AVAILABLE:
        yield
        return
    admin = dsn.rsplit("/", 1)[0] + "/postgres"
    dbname = dsn.rsplit("/", 1)[1]
    bin_ = _psql_bin()
    subprocess.run([f"{bin_}/psql", admin, "-q", "-c", f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'],
                   check=True, capture_output=True)
    subprocess.run([f"{bin_}/psql", admin, "-q", "-c", f'CREATE DATABASE "{dbname}"'],
                   check=True, capture_output=True)
    subprocess.run([f"{bin_}/psql", dsn, "-q", "-v", "ON_ERROR_STOP=1",
                    "-f", str(ROOT / "contracts" / "db_schema.sql")], check=True, capture_output=True)
    # ترحيلات غير كاسرة فوق العقد المجمّد (مثل documents.external_id)
    migrations = sorted((ROOT / "infra" / "migrations").glob("*.sql"))
    for mig in migrations:
        subprocess.run([f"{bin_}/psql", dsn, "-q", "-v", "ON_ERROR_STOP=1", "-f", str(mig)],
                       check=True, capture_output=True)
    yield
    # لا نحذف القاعدة بعد الجلسة: التقرير قد يحتاج قراءتها


@pytest.fixture()
def factory(dsn):
    from db.connection import DirectFactory
    return DirectFactory(dsn)


@pytest.fixture()
def tenant_id() -> str:
    return str(uuid.uuid4())
