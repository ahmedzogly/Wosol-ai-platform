"""
backend/agents/tools/sql_ro.py  ·  Agent-04 (WP-3)
==================================================
أداة استعلام SQL **للقراءة فقط** على عروض (views) معتمدة.

طبقات الدفاع (كلها مطلوبة — لا واحدة تكفي):
  1. **قائمة بيضاء للعروض:** أي جدول/عرض غير مسجّل ⇒ رفض قبل الاتصال بالقاعدة.
  2. **محلل جُمَل:** `SELECT` واحد فقط، بلا `;` إضافية، بلا تعليقات، بلا DDL/DML،
     وبلا دوال خطرة (`pg_read_file`, `dblink`, `COPY`, `SET`, ...).
  3. **منع الوصول للجداول الحسّاسة** بالاسم (audit_log, app_users, llm_providers ...).
  4. **`LIMIT` إجباري** (يُضاف إن غاب، ويُقيَّد بحدّه الأقصى إن تجاوزه).
  5. **`statement_timeout`** على مستوى المعاملة + دور قراءة فقط في القاعدة.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

FORBIDDEN_KEYWORDS = {
    "insert", "update", "delete", "drop", "alter", "create", "truncate", "grant",
    "revoke", "copy", "vacuum", "analyze", "reindex", "cluster", "refresh", "call",
    "do", "execute", "prepare", "deallocate", "listen", "notify", "load", "lock",
    "set", "reset", "begin", "commit", "rollback", "savepoint", "merge", "with",
}
FORBIDDEN_FUNCTIONS = {
    "pg_read_file", "pg_read_binary_file", "pg_ls_dir", "pg_stat_file", "pg_sleep",
    "dblink", "dblink_exec", "lo_import", "lo_export", "pg_execute_server_program",
    "query_to_xml", "current_setting", "set_config", "pg_terminate_backend",
}
FORBIDDEN_TABLES = {
    "audit_log", "app_users", "llm_providers", "provider_models", "model_routes",
    "pg_shadow", "pg_authid", "pg_user", "information_schema", "pg_catalog",
    "conversations", "messages", "tenants", "api_keys",
}


class SqlRejected(PermissionError):
    """الاستعلام مرفوض — يُترجم إلى 400 بسبب واضح بلا تسريب بنية القاعدة."""

    code = "SQL_REJECTED"


@dataclass(frozen=True)
class SqlResult:
    columns: list[str]
    rows: list[tuple]
    truncated: bool
    elapsed_ms: int

    def as_dicts(self) -> list[dict[str, Any]]:
        return [dict(zip(self.columns, r)) for r in self.rows]


class ReadOnlySql:
    def __init__(self, factory, *, allowed_views: Sequence[str] | Iterable[str],
                 max_rows: int = 500, timeout_ms: int = 3_000) -> None:
        self.f = factory
        self.allowed = {v.lower() for v in allowed_views}
        if not self.allowed:
            raise ValueError("allowed_views must not be empty (fail-closed)")
        self.max_rows = max_rows
        self.timeout_ms = timeout_ms

    # ------------------------- التحقق الساكن -------------------------
    def validate(self, sql: str) -> str:
        text = " ".join(sql.strip().split())
        if not text:
            raise SqlRejected("empty statement")
        if ";" in text.rstrip(";"):
            raise SqlRejected("multiple statements are forbidden")
        text = text.rstrip(";").strip()
        if "--" in text or "/*" in text:
            raise SqlRejected("comments are forbidden")
        lowered = text.lower()
        if not lowered.startswith("select"):
            raise SqlRejected("only SELECT statements are allowed")
        tokens = set(re.findall(r"[a-z_][a-z0-9_]*", lowered))
        bad = tokens & FORBIDDEN_KEYWORDS
        if bad:
            raise SqlRejected(f"forbidden keyword(s): {', '.join(sorted(bad))}")
        bad_fn = tokens & FORBIDDEN_FUNCTIONS
        if bad_fn:
            raise SqlRejected(f"forbidden function(s): {', '.join(sorted(bad_fn))}")
        bad_tbl = tokens & FORBIDDEN_TABLES
        if bad_tbl:
            raise SqlRejected(f"table not allowed: {', '.join(sorted(bad_tbl))}")
        if not (tokens & self.allowed):
            raise SqlRejected(
                "query must read from an approved view: " + ", ".join(sorted(self.allowed)))
        for match in re.finditer(r"\b(?:from|join)\s+([a-z_][a-z0-9_.]*)", lowered):
            target = match.group(1)
            if "." in target or target not in self.allowed:
                raise SqlRejected(
                    "query must read only from approved views: " + ", ".join(sorted(self.allowed)))
        return self._enforce_limit(text)

    def _enforce_limit(self, text: str) -> str:
        m = re.search(r"\blimit\s+(\d+)\b", text, re.IGNORECASE)
        if m is None:
            return f"{text} LIMIT {self.max_rows}"
        if int(m.group(1)) > self.max_rows:
            return re.sub(r"\blimit\s+\d+\b", f"LIMIT {self.max_rows}", text, flags=re.IGNORECASE)
        return text

    # ------------------------- التنفيذ -------------------------
    def run(self, sql: str, *, tenant_id: str | None = None) -> SqlResult:
        safe = self.validate(sql)
        exec_sql = safe
        exec_params: list[str] | None = None
        if tenant_id is not None:
            tokens = set(re.findall(r"[a-z_][a-z0-9_]*", safe.lower()))
            refs = sorted(tokens & self.allowed)
            ctes = ", ".join(
                f"{view} AS (SELECT * FROM public.{view} WHERE tenant_id = %s::uuid)"
                for view in refs
            )
            exec_sql = f"WITH {ctes} {safe}"
            exec_params = [tenant_id] * len(refs)

        import time
        t0 = time.perf_counter()
        with self.f.transaction() as conn, conn.cursor() as cur:
            # حماية على مستوى القاعدة + دور القراءة فقط إن وُجد
            # SET لا يقبل معاملات مربوطة ⇒ قيمة عددية مُتحقَّقة صراحةً
            cur.execute(f"SET LOCAL statement_timeout = {int(self.timeout_ms)}")
            cur.execute("SET LOCAL transaction_read_only = on")
            if exec_params is not None:
                cur.execute(exec_sql, exec_params)
            else:
                cur.execute(exec_sql)
            rows = cur.fetchall() or []
            columns = [d.name for d in (cur.description or [])]
            data = [tuple(r.values() if isinstance(r, dict) else r) for r in rows]
        elapsed = int((time.perf_counter() - t0) * 1000)
        truncated = len(data) >= self.max_rows
        return SqlResult(columns=columns, rows=data[: self.max_rows],
                         truncated=truncated, elapsed_ms=elapsed)
