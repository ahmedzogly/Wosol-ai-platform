"""E2E: نقاط نهاية WP-3 الحقيقية (HITL، SQL قراءة فقط، تصدير Excel/PDF)."""
from __future__ import annotations

import io
import re

import pytest
from fastapi.testclient import TestClient

from app import app

ADMIN = {"x-demo-user": "auditor"}      # tenant_admin + auditor
USER = {"x-demo-user": "fin-user"}


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


# --------------------------------- HITL ----------------------------------
def test_hitl_full_cycle(client):
    created = client.post("/v1/hitl/requests", headers=USER, json={
        "tool": "send_email", "arguments": {"to": "cfo@example.local"},
        "reason": "إشعار غرامة تأخير"})
    assert created.status_code == 201
    req = created.json()
    assert req["state"] == "pending"

    listed = client.get("/v1/hitl/requests", headers=ADMIN).json()
    assert any(r["id"] == req["id"] for r in listed)

    approved = client.post(f"/v1/hitl/requests/{req['id']}/approve", headers=ADMIN,
                           json={"note": "موافق"})
    assert approved.status_code == 200
    assert approved.json()["state"] == "approved"
    assert approved.json()["decided_by"]


def test_hitl_self_approval_requires_approver_role(client):
    """مقدّم الطلب (بلا دور موافِق) لا يستطيع الموافقة على طلبه."""
    created = client.post("/v1/hitl/requests", headers=USER, json={"tool": "t"})
    req = created.json()
    r = client.post(f"/v1/hitl/requests/{req['id']}/approve", headers=USER, json={})
    assert r.status_code == 403


def test_hitl_approve_requires_role(client):
    created = client.post("/v1/hitl/requests", headers=USER, json={"tool": "t"})
    req = created.json()
    r = client.post(f"/v1/hitl/requests/{req['id']}/approve",
                    headers={"x-demo-user": "legal-user"}, json={})
    assert r.status_code == 403


def test_hitl_reject_flow(client):
    created = client.post("/v1/hitl/requests", headers=USER, json={"tool": "wire_transfer"})
    req = created.json()
    r = client.post(f"/v1/hitl/requests/{req['id']}/reject", headers=ADMIN,
                    json={"note": "غير مبرر"})
    assert r.status_code == 200 and r.json()["state"] == "rejected"


def test_hitl_decisions_are_in_audit_chain(client):
    created = client.post("/v1/hitl/requests", headers=USER, json={"tool": "audit_probe"})
    client.post(f"/v1/hitl/requests/{created.json()['id']}/approve", headers=ADMIN, json={})
    entries = client.get("/v1/audit/entries?limit=20", headers=ADMIN).json()
    actions = [e["action"] for e in entries]
    # الأحدث أولاً: قرارات الطلب الجديد في صدارة القائمة
    assert "hitl.requested" in actions and "hitl.approved" in actions
    assert entries[0]["action"] == "hitl.approved"
    assert client.get("/v1/audit/verify", headers=ADMIN).json()["valid"] is True


# ------------------------------ SQL Read-Only -----------------------------
def test_sql_select_on_view_succeeds(client):
    r = client.post("/v1/tools/sql", headers=ADMIN,
                    json={"sql": "SELECT filename, lifecycle FROM v_documents_public"})
    assert r.status_code == 200
    body = r.json()
    assert "columns" in body and isinstance(body["rows"], list)


@pytest.mark.parametrize("sql", [
    "DELETE FROM documents",
    "SELECT * FROM audit_log",
    "SELECT * FROM v_documents_public; DROP TABLE chunks",
])
def test_sql_dangerous_rejected_with_400(client, sql):
    r = client.post("/v1/tools/sql", headers=ADMIN, json={"sql": sql})
    assert r.status_code == 400
    assert r.json()["detail"]["code"] == "SQL_REJECTED"


# -------------------------------- التصدير --------------------------------
def test_export_xlsx_endpoint(client):
    r = client.post("/v1/export", headers=USER, json={
        "format": "xlsx", "title": "تقرير الغرامة", "answer": "الغرامة 48,000.00 ج.م",
        "columns": ["البند", "القيمة"], "rows": [["الغرامة", "48,000.00"]],
        "sources": [{"filename": "DOC-LEG-2025-01.txt", "page": 1, "snippet": "البند السابع"}]})
    assert r.status_code == 200
    assert r.content[:2] == b"PK"
    assert "spreadsheetml" in r.headers["content-type"]
    assert r.headers["x-audit-seq"]
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    assert wb["النتائج"].sheet_view.rightToLeft is True


def test_export_pdf_endpoint_has_arabic(client):
    r = client.post("/v1/export", headers=USER, json={
        "format": "pdf", "title": "تقرير عربي", "answer": "قيمة العقد 2,400,000 ج.م"})
    assert r.status_code == 200 and r.content[:4] == b"%PDF"
    from pypdf import PdfReader
    text = "".join(p.extract_text() for p in PdfReader(io.BytesIO(r.content)).pages)
    assert len(re.findall(r"[\u0600-\u06FF]", text)) > 10


def test_export_rejects_unknown_format(client):
    r = client.post("/v1/export", headers=USER, json={"format": "docx"})
    assert r.status_code == 422


def test_export_creates_audit_entry(client):
    before = client.get("/v1/audit/entries?limit=1", headers=ADMIN).json()[0]["seq"]
    client.post("/v1/export", headers=USER, json={"format": "xlsx", "answer": "x"})
    after = client.get("/v1/audit/entries?limit=1", headers=ADMIN).json()[0]
    assert after["seq"] > before
    assert after["action"].startswith("export.")


# ---------------------- رفع المستندات وحوكمتها (WP-7) ----------------------
ARABIC_DOC = ("المادة 5: لكل موظف 21 يوم إجازة سنوية مدفوعة.\n"
              "المادة 6: تُمنح إجازة وضع 90 يوماً وفقاً لقانون العمل المصري.\n").encode("utf-8")
HR = {"x-demo-user": "hr-admin"}


def _upload(client, filename="لائحة_جديدة.txt", data=None, tags="hr",
            effective="2026-01-01", status="active", headers=None):
    return client.post("/v1/documents", headers=headers or HR,
                       files={"file": (filename, io.BytesIO(data or ARABIC_DOC), "text/plain")},
                       data={"acl_tags": tags, "effective_date": effective, "status": status})


def test_upload_txt_indexes_with_governance(client):
    r = _upload(client)
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "indexed" and body["chunks"] >= 1
    assert body["effective_date"] == "2026-01-01" and body["lifecycle"] == "active"


def test_upload_rejects_unsupported_format(client):
    r = _upload(client, filename="صورة.png", data=b"\x89PNG" * 40)
    assert r.status_code == 400
    assert "صيغة غير مدعومة" in r.json()["detail"]["message"]


def test_upload_requires_acl_tags(client):
    r = _upload(client, tags="")
    assert r.status_code == 400 and r.json()["detail"]["code"] == "ACL_REQUIRED"


def test_upload_blocks_acl_escalation(client):
    r = _upload(client, tags="hr", headers={"x-demo-user": "legal-user"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "ACL_ESCALATION"


def test_upload_rejects_bad_date(client):
    r = _upload(client, effective="2026-13-45")
    assert r.status_code == 400 and r.json()["detail"]["code"] == "BAD_DATE"


def test_supersede_removes_document_from_default_search(client):
    created = _upload(client).json()
    hits_before = client.post("/v1/search", json={"query": "إجازة سنوية", "top_k": 20},
                              headers=HR).json()
    assert any(h["document_id"] == created["document_id"] for h in hits_before)
    r = client.post(f"/v1/documents/{created['document_id']}/supersede", headers=ADMIN)
    assert r.status_code == 200 and r.json()["lifecycle"] == "superseded"
    hits_after = client.post("/v1/search", json={"query": "إجازة سنوية", "top_k": 20},
                             headers=HR).json()
    assert all(h["document_id"] != created["document_id"] for h in hits_after)


def test_supersede_requires_admin(client):
    created = _upload(client).json()
    r = client.post(f"/v1/documents/{created['document_id']}/supersede", headers=USER)
    assert r.status_code == 403


def test_cors_headers_allow_configured_origin(client):
    r = client.options("/healthz", headers={
        "Origin": "http://localhost:8420",
        "Access-Control-Request-Method": "GET"})
    assert r.status_code in (200, 204)
    assert r.headers.get("access-control-allow-origin") in ("http://localhost:8420", "*")


# ---------------------- لوحة الإدارة والتتبّع (WP-4/WP-5) -------------------
NEW_PROVIDER = {"slug": "eg-cloud-x", "display_name": "SovereignEG",
                "base_url": "https://backend.sovereigneg.com/v1",
                "api_key": "sk-test-aaaaaaaaaaaa", "sovereignty_tier": "egypt_sovereign"}


def test_admin_can_create_update_disable_provider(client):
    created = client.post("/v1/admin/providers", headers=ADMIN, json=NEW_PROVIDER)
    assert created.status_code == 201
    pid = created.json()["id"]
    assert "sk-test" not in str(created.json())          # لا مفتاح في الاستجابة

    patched = client.patch(f"/v1/admin/providers/{pid}", headers=ADMIN,
                           json={"status": "active",
                                 "extra_body_defaults": {"reasoning_effort": {"default": "low"}}})
    assert patched.status_code == 200 and patched.json()["status"] == "active"

    tested = client.post(f"/v1/admin/providers/{pid}/test", headers=ADMIN)
    assert tested.status_code == 200 and "models" in tested.json()

    disabled = client.delete(f"/v1/admin/providers/{pid}", headers=ADMIN)
    assert disabled.status_code == 200 and disabled.json()["status"] == "disabled"


def test_provider_update_blocks_ssrf_target(client):
    created = client.post("/v1/admin/providers", headers=ADMIN, json=NEW_PROVIDER).json()
    r = client.patch(f"/v1/admin/providers/{created['id']}", headers=ADMIN,
                     json={"base_url": "http://169.254.169.254/v1"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "SSRF_BLOCKED"


def test_provider_admin_requires_role(client):
    assert client.get("/v1/admin/providers", headers=USER).status_code == 403
    assert client.post("/v1/admin/providers", headers=USER, json=NEW_PROVIDER).status_code == 403


def test_tracing_disabled_by_default_and_records_events(client):
    from app import STATE
    assert STATE.tracer.enabled is False          # بلا مفاتيح Langfuse
    before = len(STATE.tracer.buffer)
    pid = client.post("/v1/admin/providers", headers=ADMIN,
                      json={**NEW_PROVIDER, "slug": "trace-probe"}).json()["id"]
    client.delete(f"/v1/admin/providers/{pid}", headers=ADMIN)   # يولّد provider.disabled
    # Span قد لا يُسجَّل، لكن حدث التتبّع يُسجَّل دائماً في المخزن المحلي
    assert len(STATE.tracer.buffer) > before
    assert any(e.name.startswith("provider.") for e in STATE.tracer.buffer)
