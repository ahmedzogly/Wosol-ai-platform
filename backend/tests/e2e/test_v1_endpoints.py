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
