"""WP-3: دورة HITL، أداة SQL للقراءة فقط، وتصدير Excel/PDF عربي سليم."""
from __future__ import annotations

import io
import os
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from agents.exporters import (ExportBundle, _html, _pdf_text, _truncate_at_word,
                              export, to_pdf, to_xlsx)  # noqa: E402
from agents.hitl import HitlError, HitlQueue, HitlState  # noqa: E402
from agents.tools.sql_ro import ReadOnlySql, SqlRejected  # noqa: E402

TENANT = "11111111-1111-1111-1111-111111111111"


# ===========================================================================
# 1) HITL
# ===========================================================================
class RecordingAudit:
    def __init__(self):
        self.rows = []

    def append(self, **kw):
        self.rows.append(kw)


def _queue(audit=None, **kw):
    return HitlQueue(audit=audit, **kw)


def test_request_starts_pending_and_is_audited():
    audit = RecordingAudit()
    q = _queue(audit)
    req = q.request(tool="send_email", arguments={"to": "cfo@example.local"},
                    requested_by="u-legal", tenant_id=TENANT, reason="إشعار غرامة")
    assert req.state is HitlState.PENDING
    assert audit.rows[-1]["action"] == "hitl.requested"


def test_approve_then_execute_once():
    q = _queue()
    req = q.request(tool="send_email", arguments={}, requested_by="u-legal", tenant_id=TENANT)
    q.approve(req.id, approver="u-admin", note="موافق")
    ran = []

    def runner(r):
        ran.append(r.id)
        return {"sent": True}

    assert q.execute(req.id, runner=runner, actor="u-legal") == {"sent": True}
    assert q.get(req.id).state is HitlState.CONSUMED
    # الموافقة لمرة واحدة: لا إعادة تشغيل
    with pytest.raises(HitlError):
        q.execute(req.id, runner=runner, actor="u-legal")
    assert len(ran) == 1


def test_execute_without_approval_is_refused():
    q = _queue()
    req = q.request(tool="wire_transfer", arguments={"amount": 250000},
                    requested_by="u-fin", tenant_id=TENANT)
    with pytest.raises(HitlError) as exc:
        q.execute(req.id, runner=lambda r: "never", actor="u-fin")
    assert "requires approval" in str(exc.value)


def test_rejected_request_cannot_execute():
    q = _queue()
    req = q.request(tool="send_email", arguments={}, requested_by="u-hr", tenant_id=TENANT)
    q.reject(req.id, approver="u-admin", note="غير مبرر")
    assert q.get(req.id).state is HitlState.REJECTED
    with pytest.raises(HitlError):
        q.execute(req.id, runner=lambda r: "x", actor="u-hr")


def test_self_approval_forbidden_by_default():
    q = _queue()
    req = q.request(tool="delete_document", arguments={}, requested_by="u-fin", tenant_id=TENANT)
    with pytest.raises(HitlError) as exc:
        q.approve(req.id, approver="u-fin")
    assert "self-approval" in str(exc.value)


def test_self_approval_allowed_only_when_explicit():
    q = _queue(allow_self_approval=True)
    req = q.request(tool="t", arguments={}, requested_by="u-fin", tenant_id=TENANT)
    assert q.approve(req.id, approver="u-fin").state is HitlState.APPROVED


def test_expired_request_cannot_be_approved():
    q = _queue(ttl_s=-1)
    req = q.request(tool="t", arguments={}, requested_by="a", tenant_id=TENANT)
    with pytest.raises(HitlError):
        q.approve(req.id, approver="b")
    assert q.pending() == []


def test_pending_is_tenant_scoped():
    q = _queue()
    q.request(tool="t", arguments={}, requested_by="a", tenant_id=TENANT)
    q.request(tool="t", arguments={}, requested_by="b", tenant_id="22222222-2222-2222-2222-222222222222")
    assert len(q.pending(tenant_id=TENANT)) == 1


def test_decision_records_approver_and_time():
    audit = RecordingAudit()
    q = _queue(audit)
    req = q.request(tool="t", arguments={}, requested_by="a", tenant_id=TENANT)
    q.approve(req.id, approver="mgr", note="ok")
    last = audit.rows[-1]
    assert last["action"] == "hitl.approved" and last["user_id"] == "mgr"
    assert q.get(req.id).decided_at is not None


# ===========================================================================
# 2) SQL Read-Only
# ===========================================================================
@pytest.fixture()
def sql_tool():
    class FakeCursor:
        description = []
        def __init__(self): self.executed = []
        def execute(self, q, p=None): self.executed.append((q, p)); self.description = []
        def fetchall(self): return []
        def __enter__(self): return self
        def __exit__(self, *a): return False

    class FakeConn:
        def cursor(self): return FakeCursor()
        def __enter__(self): return self
        def __exit__(self, *a): return False

    class FakeFactory:
        def transaction(self):
            return FakeConn()

    return ReadOnlySql(FakeFactory(), allowed_views=["v_documents_public", "v_costs_by_day"],
                       max_rows=100, timeout_ms=2000)


@pytest.mark.parametrize("sql", [
    "DELETE FROM documents",
    "UPDATE documents SET filename='x'",
    "DROP TABLE chunks",
    "INSERT INTO documents VALUES (1)",
    "SELECT * FROM documents; DROP TABLE chunks",
    "SELECT * FROM audit_log",
    "SELECT * FROM app_users",
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT * FROM v_documents_public -- bypass",
    "SELECT * FROM v_documents_public /* bypass */",
    "TRUNCATE documents",
    "SELECT * FROM v_documents_public; SELECT * FROM v_costs_by_day",
])
def test_dangerous_sql_rejected(sql_tool, sql):
    with pytest.raises(SqlRejected):
        sql_tool.validate(sql)


def test_non_whitelisted_view_rejected(sql_tool):
    with pytest.raises(SqlRejected) as exc:
        sql_tool.validate("SELECT * FROM chunks")
    assert "approved view" in str(exc.value)


def test_limit_is_injected_when_missing(sql_tool):
    assert sql_tool.validate("SELECT * FROM v_documents_public").endswith("LIMIT 100")


def test_oversized_limit_is_capped(sql_tool):
    assert "LIMIT 100" in sql_tool.validate("SELECT * FROM v_documents_public LIMIT 999999")


def test_smaller_limit_preserved(sql_tool):
    assert sql_tool.validate("SELECT * FROM v_costs_by_day LIMIT 5").endswith("LIMIT 5")


def test_run_sets_timeout_and_read_only():
    """يتحقق فعلياً من إرسال SET LOCAL قبل الاستعلام (لا اختبار شكلي)."""
    seen: list[str] = []

    class Cur:
        description = []

        def __init__(self, sink): self.sink = sink
        def execute(self, q, p=None):
            self.sink.append(q)
        def fetchall(self): return []
        def __enter__(self): return self
        def __exit__(self, *a): return False

    class Conn:
        def __init__(self, sink): self.sink = sink
        def cursor(self): return Cur(self.sink)
        def __enter__(self): return self
        def __exit__(self, *a): return False

    class Factory:
        def __init__(self, sink): self.sink = sink
        def transaction(self): return Conn(self.sink)

    tool = ReadOnlySql(Factory(seen), allowed_views=["v_documents_public"],
                       max_rows=50, timeout_ms=1500)
    tool.run("SELECT * FROM v_documents_public")
    assert any("statement_timeout" in q for q in seen), seen
    assert any("transaction_read_only" in q for q in seen), seen
    assert seen[-1].lower().startswith("select")


def test_run_scopes_queries_by_tenant_id():
    seen: list[tuple[str, object]] = []

    class Cur:
        description = []
        def execute(self, q, p=None): seen.append((q, p))
        def fetchall(self): return []
        def __enter__(self): return self
        def __exit__(self, *a): return False

    class Conn:
        def cursor(self): return Cur()
        def __enter__(self): return self
        def __exit__(self, *a): return False

    class Factory:
        def transaction(self): return Conn()

    tool = ReadOnlySql(Factory(), allowed_views=["v_documents_public", "v_costs_by_day"])
    tool.run("SELECT filename FROM v_documents_public", tenant_id=TENANT)
    sql_sent, params = seen[-1]
    assert sql_sent.startswith("WITH v_documents_public AS (SELECT * FROM public.v_documents_public WHERE tenant_id = %s::uuid)")
    assert params == [TENANT]


# ===========================================================================
# 3) التصدير
# ===========================================================================
def _bundle() -> ExportBundle:
    return ExportBundle(
        title="تقرير غرامة التأخير — عقد التوريد",
        tenant_id=TENANT, generated_by="u-fin",
        answer="الغرامة المستحقة 48,000.00 ج.م وفق البند السابع (1.5% أسبوعياً).",
        columns=["البند", "القيمة"],
        rows=[["قيمة العقد", "2,400,000 ج.م"], ["نسبة الجزاء", "1.5%"],
              ["الغرامة المستحقة", "48,000.00 ج.م"]],
        sources=[{"filename": "DOC-LEG-2025-01.txt", "page": 1,
                  "snippet": "البند السابع: جزاء مالي 1.5% أسبوعياً", "score": 0.91}],
        audit_seq=42, audit_hash="b" * 64, cost_egp=0.025)


def test_xlsx_is_valid_and_rtl():
    import openpyxl
    data = to_xlsx(_bundle())
    assert data[:2] == b"PK" and len(data) > 3000
    wb = openpyxl.load_workbook(io.BytesIO(data))
    assert wb.sheetnames == ["النتائج", "المصادر", "بيانات وصفية"]
    assert wb["النتائج"].sheet_view.rightToLeft is True
    assert "48,000.00" in str([c.value for c in wb["النتائج"]["B"]])
    meta_values = [wb["بيانات وصفية"].cell(row=r, column=2).value for r in range(1, 9)]
    assert 42 in meta_values and any("b" * 32 in str(v) for v in meta_values)


def test_xlsx_contains_sources_sheet_content():
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(to_xlsx(_bundle())))
    assert wb["المصادر"]["B2"].value == "DOC-LEG-2025-01.txt"


def test_exports_preserve_subcent_cost_and_truncate_only_at_word_boundaries():
    import openpyxl

    bundle = _bundle()
    bundle.cost_egp = 0.003515
    bundle.columns = ["#", "المستند", "الصفحة", "المقطع"]
    snippet = "كلمة " * 43 + "إرفاق الملف المرفق للمراجعة"
    bundle.rows = [[1, "sample.pdf", 1, snippet]]
    bundle.sources[0]["snippet"] = snippet

    table_excerpt = _truncate_at_word(snippet, 180)
    source_excerpt = _truncate_at_word(snippet, 220)
    assert table_excerpt.endswith("…") and "إرفاق الف" not in table_excerpt
    assert source_excerpt.endswith("…") and "إرفاق الف" not in source_excerpt

    workbook = openpyxl.load_workbook(io.BytesIO(to_xlsx(bundle)))
    assert workbook["بيانات وصفية"]["B7"].value == "0.003515"
    assert workbook["النتائج"]["D6"].value == table_excerpt
    assert workbook["المصادر"]["D2"].value == source_excerpt

    html = _html(bundle)
    assert _pdf_text("0.003515 ج.م") in html
    assert _pdf_text(table_excerpt) in html
    assert _pdf_text(source_excerpt) in html


def test_pdf_is_nonempty_and_has_arabic():
    from pypdf import PdfReader
    data, engine = to_pdf(_bundle())
    assert len(data) > 5000 and data[:4] == b"%PDF"
    assert engine in ("weasyprint", "reportlab+reshaper")
    text = "".join(p.extract_text() for p in PdfReader(io.BytesIO(data)).pages)
    assert re.search(r"[\u0600-\u06FF]", text), "PDF must contain real Arabic glyphs"
    assert "48,000.00" in text


def test_pdf_isolates_timestamp_and_separates_currency():
    html = _html(_bundle())
    assert 'التاريخ: <bdi dir="ltr" style="unicode-bidi:isolate">' in html
    assert "</bdi> UTC" in html
    assert "<bdi dir=\"ltr\"" in _pdf_text("22,244.45ج.م")
    assert "</bdi> ج.م" in _pdf_text("22,244.45ج.م")


def test_pdf_has_no_broken_glyph_boxes():
    """حروف مفقودة تُظهر كـ .notdef — نتحقق من نسبة الحروف العربية المقبولة."""
    from pypdf import PdfReader
    data, _ = to_pdf(_bundle())
    text = "".join(p.extract_text() for p in PdfReader(io.BytesIO(data)).pages)
    arabic = len(re.findall(r"[\u0600-\u06FF\uFB50-\uFEFF]", text))
    assert arabic > 40, f"too few Arabic glyphs ({arabic}) — font/shaping likely broken"


def test_export_unknown_format_rejected():
    with pytest.raises(ValueError):
        export(_bundle(), "docx")


def test_export_records_audit_event():
    audit = RecordingAudit()
    data, mime, filename = export(_bundle(), "xlsx", audit=audit)
    assert filename.endswith(".xlsx") and "spreadsheet" in mime
    assert audit.rows[-1]["action"] == "export.xlsx"
