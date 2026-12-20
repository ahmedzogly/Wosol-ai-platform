"""
backend/db/connection.py  ·  Agent 02/03 (WP-1)
==============================================
طبقة الاتصال بـ PostgreSQL — نفس الواجهة للاختبار والإنتاج.

• DSN صريح من `DATABASE_DSN` أو `DB_DSN`؛ لا يوجد DSN محلي افتراضي.
• في الإنتاج: psycopg_pool (min 2 / max 20) مع مهلة.
• في الاختبار: اتصال واحد لكل اختبار + معاملة تُلغى عند الفشل.
• كل مستودع يستقبل `ConnFactory` ⇒ لا imports صريحة للشبكة داخل الوحدات.
"""
from __future__ import annotations

import contextlib
import os
from contextlib import AbstractContextManager
from typing import Any, Callable, Protocol

try:  # psycopg3
    import psycopg
    from psycopg.rows import dict_row
except ImportError as exc:  # pragma: no cover
    raise SystemExit("psycopg3 is required: pip install 'psycopg[binary,pool]'") from exc


def _resolve_dsn(dsn: str | None) -> str:
    value = dsn or os.getenv("DATABASE_DSN") or os.getenv("DB_DSN")
    if not value:
        raise RuntimeError("DATABASE_DSN or DB_DSN is required; refusing an implicit database")
    return value


class ConnectionFactory(Protocol):
    def connection(self) -> AbstractContextManager[Any]: ...

    def transaction(self) -> AbstractContextManager[Any]: ...


class PoolFactory:
    """إنتاج: pool + معاملات صريحة."""

    def __init__(self, dsn: str | None = None, *, min_size: int = 2, max_size: int = 20) -> None:
        from psycopg_pool import ConnectionPool

        self.dsn = _resolve_dsn(dsn)
        self._pool = ConnectionPool(conninfo=self.dsn, min_size=min_size, max_size=max_size,
                                    kwargs={"row_factory": dict_row}, open=True)

    @contextlib.contextmanager
    def connection(self):
        with self._pool.connection() as conn:
            yield conn

    @contextlib.contextmanager
    def transaction(self):
        with self._pool.connection() as conn:
            with conn.transaction():
                yield conn

    def close(self) -> None:
        self._pool.close()


class DirectFactory:
    """تطوير/اختبار: اتصال لكل استخدام (بلا pool) — أخف على الذاكرة."""

    def __init__(self, dsn: str | None = None) -> None:
        self.dsn = _resolve_dsn(dsn)

    @contextlib.contextmanager
    def connection(self):
        with psycopg.connect(self.dsn, row_factory=dict_row) as conn:
            yield conn

    @contextlib.contextmanager
    def transaction(self):
        with psycopg.connect(self.dsn, row_factory=dict_row) as conn:
            with conn.transaction():
                yield conn

    def close(self) -> None:  # توافق الواجهة
        return None


def make_factory(pool: bool | None = None) -> ConnectionFactory:
    use_pool = os.getenv("DB_POOL", "0") == "1" if pool is None else pool
    return PoolFactory() if use_pool else DirectFactory()


def fetch_all(cur_params: dict[str, Any] | None = None) -> Callable[..., list[dict]]:
    """مساعد صغير: ينفّذ استعلاماً ويعيد قائمة قواميس."""
    def run(conn, sql: str, params: dict[str, Any] | None = None) -> list[dict]:
        with conn.cursor() as cur:
            cur.execute(sql, params or cur_params or {})
            return cur.fetchall() if cur.description else []
    return run


def ensure_tenant(factory: ConnectionFactory, tenant_id: str, *, slug: str | None = None,
                  name_ar: str = "مستأجر تجريبي", max_tier: str = "egypt_sovereign") -> str:
    """يضمن وجود المستأجر (مطلوب لقيود المفاتيح الأجنبية في اختبارات التكامل)."""
    with factory.transaction() as conn, conn.cursor() as cur:
        cur.execute("SELECT id FROM tenants WHERE id = %s", (tenant_id,))
        if cur.fetchone():
            return tenant_id
        cur.execute(
            "INSERT INTO tenants (id, slug, name_ar, max_tier) VALUES (%s,%s,%s,%s) RETURNING id",
            (tenant_id, slug or f"tenant-{tenant_id[:8]}", name_ar, max_tier))
        return cur.fetchone()["id"]
