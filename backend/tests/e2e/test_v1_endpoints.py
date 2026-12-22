"""E2E: نقاط نهاية WP-3 الحقيقية (HITL، SQL قراءة فقط، تصدير Excel/PDF)."""
from __future__ import annotations

import hashlib
import io
import re
import socket

import pytest
from fastapi.testclient import TestClient

import app as app_mod
from app import app

ADMIN = {"x-demo-user": "tenant-admin"}
AUDITOR = {"x-demo-user": "auditor"}
USER = {"x-demo-user": "fin-user"}


class _StubEmbedder:
    """Deterministic 768d test embedder for isolated E2E pipeline checks (not semantic eval)."""

    model_id = "embeddinggemma-300m"
    dim = 768

    def _vec(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for tok in (text or "").split():
            idx = int(hashlib.sha256(tok.encode("utf-8")).hexdigest()[:8], 16) % self.dim
            vec[idx] += 1.0
        norm = sum(v * v for v in vec) ** 0.5 or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts, *, tenant_id=None):
        return [self._vec(t) for t in texts]

    def embed_query(self, text, *, tenant_id=None):
        return self._vec(text)


class _StubDiscovery:
    """Offline discovery stub preventing paid/external HTTP calls in E2E tests."""

    def list_models(self, url, api_key, extra_headers):
        return ([{"id": "SovereignEG/Qwen3.8-27B-FP8", "capabilities": ["tools", "json"]}], 1.0)

    def chat_probe(self, url, api_key, model):
        return {"ok": True, "status": 200, "json": {}}


@pytest.fixture(scope="module")
def client():
    state = app_mod.STATE
    prev_embedder = state.rag.embedder
    prev_narrator = state.agent.narrator
    prev_egress = state.gateway.egress_mode
    prev_transport = state.gateway._transport
    prev_resolver = state.gateway._resolver
    limiter = app_mod.TENANT_RATE_LIMITER
    prev_rate = limiter.rate_per_second
    prev_burst = limiter.burst

    def _test_resolver(host, *args, **kwargs):
        if host == "backend.sovereigneg.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        return socket.getaddrinfo(host, *args, **kwargs)

    state.rag.embedder = _StubEmbedder()
    state.agent.narrator = None
    state.gateway.egress_mode = "restricted"
    state.gateway._transport = _StubDiscovery()
    state.gateway._resolver = _test_resolver
    # Avoid cross-suite Redis 429s when E2E suites run back-to-back in CI.
    limiter.rate_per_second = 500.0
    limiter.burst = 500.0
    if getattr(limiter, "_redis", None) is not None:
        limiter._redis.eval("return redis.call('DEL', KEYS[1])", 1, f"{limiter._key_prefix}{state.tenant_id}")

    try:
        with TestClient(app) as c:
            yield c
    finally:
        state.rag.embedder = prev_embedder
        state.agent.narrator = prev_narrator
        state.gateway.egress_mode = prev_egress
        state.gateway._transport = prev_transport
        state.gateway._resolver = prev_resolver
        limiter.rate_per_second = prev_rate
        limiter.burst = prev_burst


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

    visible = client.get("/v1/documents", headers=HR)
    assert visible.status_code == 200
    listed = next(document for document in visible.json()
                  if document["id"] == body["document_id"])
    assert listed["chunks"] == body["chunks"]
    assert listed["departments"] == ["hr"]
    assert listed["effective_date"] == "2026-01-01" and listed["lifecycle"] == "active"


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
                                 "base_url": "https://backend.sovereigneg.com",
                                 "extra_body_defaults": {"reasoning_effort": {"default": "low"}}})
    assert patched.status_code == 200 and patched.json()["status"] == "active"
    assert patched.json()["base_url"] == "https://backend.sovereigneg.com/v1"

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


def test_test_provider_rejects_cross_tenant_access(client, monkeypatch):
    """منع test_provider عبر مستأجرين مختلفين (404)."""
    import app as app_mod

    created = client.post("/v1/admin/providers", headers=ADMIN,
                          json={**NEW_PROVIDER, "slug": "tenant-a-only"})
    assert created.status_code == 201
    pid = created.json()["id"]

    other_user = app_mod.CurrentUser(
        tenant_id="22222222-2222-2222-2222-222222222222",
        dept_id=None,
        roles=("tenant_admin", "auditor"),
        user_id="u-other-admin",
    )
    app_mod.app.dependency_overrides[app_mod.current_user] = lambda: other_user
    try:
        r = client.post(f"/v1/admin/providers/{pid}/test")
        assert r.status_code == 404
    finally:
        app_mod.app.dependency_overrides.pop(app_mod.current_user, None)


def test_sql_endpoint_requires_privileged_role(client):
    r = client.post("/v1/tools/sql", headers=USER,
                    json={"sql": "SELECT * FROM v_documents_public"})
    assert r.status_code == 403


def test_auditor_cannot_read_content_or_mutate_documents(client):
    assert client.post("/v1/search", json={"query": "إجازة", "top_k": 5}, headers=AUDITOR).status_code == 403
    assert client.post("/v1/chat", json={"message": "ما هي الإجازة؟"}, headers=AUDITOR).status_code == 403
    assert client.post("/v1/export", json={"format": "xlsx", "answer": "x"}, headers=AUDITOR).status_code == 403
    assert _upload(client, headers=AUDITOR).status_code == 403
    assert client.post("/v1/admin/providers", headers=AUDITOR, json=NEW_PROVIDER).status_code == 403
    docs = client.get("/v1/documents", headers=AUDITOR)
    assert docs.status_code == 200
    for item in docs.json():
        assert "content" not in item and "snippet" not in item
    assert client.get("/v1/audit/entries?limit=5", headers=AUDITOR).status_code == 200
    assert client.get("/v1/audit/verify", headers=AUDITOR).json()["valid"] is True


def test_export_enforces_hitl_when_policy_enabled(client, monkeypatch):
    import app as app_mod

    monkeypatch.setattr(app_mod.STATE, "require_export_hitl", True)
    denied = client.post("/v1/export", headers=USER, json={"format": "xlsx", "answer": "x"})
    assert denied.status_code == 403
    assert denied.json()["detail"]["code"] == "HITL_REQUIRED"

    req = client.post("/v1/hitl/requests", headers=USER,
                      json={"tool": "export", "reason": "تصدير تقرير"}).json()
    client.post(f"/v1/hitl/requests/{req['id']}/approve", headers=ADMIN, json={"note": "ok"})
    ok = client.post("/v1/export", headers=USER,
                     json={"format": "xlsx", "answer": "x", "hitl_request_id": req["id"]})
    assert ok.status_code == 200
    replay = client.post("/v1/export", headers=USER,
                         json={"format": "xlsx", "answer": "x", "hitl_request_id": req["id"]})
    assert replay.status_code == 403


def test_memory_rag_ingest_works_without_explicit_document_id():
    from rag.pipeline import ArabicRagPipeline
    from rag.ports import HashingEmbedder

    pipe = ArabicRagPipeline(collection_tag="hr", embedder=HashingEmbedder(dim=64))
    rec = pipe.ingest(ARABIC_DOC, filename="mem_doc.txt", tenant_id="t-1", acl_tags=["hr"])
    assert rec.status == "indexed"
    assert rec.id
