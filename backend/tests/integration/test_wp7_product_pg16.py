"""WP-7 real PostgreSQL 16 integration & E2E verification (isolated container only).

Covers:
  - AC-P3-08: 3-turn conversations & messages persistence + strict tenant/user isolation
  - AC-P3-09: /v1/export bound to server-side message_id & content_sha256 (ignores client tampering)
  - AC-P3-10: APP_ENV=production enforces REQUIRE_EXPORT_HITL=true & mandatory message_id
  - AC-P3-12: strict auditor separation (metadata + audit_log allowed; content/chunks/chat/export forbidden)
  - AC-P3-14: document management (OCR metadata, quarantined visibility, reindex, delete)
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import uuid

import openpyxl
import pytest
from fastapi.testclient import TestClient

from tests.integration.conftest import requires_pg

pytestmark = requires_pg


class _StubEmbedder:
    model_id = "embeddinggemma-300m"
    dim = 768

    def _embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        # Deterministic simple hash projection for isolated pipeline tests (NOT semantic quality).
        for tok in (text or "").split():
            idx = int(hashlib.sha256(tok.encode("utf-8")).hexdigest()[:8], 16) % self.dim
            vec[idx] += 1.0
        norm = sum(v * v for v in vec) ** 0.5 or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts, *, tenant_id=None):
        return [self._embed(t) for t in texts]

    def embed_query(self, text, *, tenant_id=None):
        return self._embed(text)


class _StubNarrator:
    def __init__(self) -> None:
        self.last_cost_egp = 0.0
        self.last_provider_id = None
        self.last_provider_slug = "mock-wp7"
        self.last_sovereignty_tier = "egypt_sovereign"
        self.last_model_name = "mock-model-wp7"

    def narrate_stream(self, *, message, context_blocks, tool_values, task_profile,
                       tenant_id, requested_tier, correction=""):
        self.last_cost_egp = 0.0042
        self.last_provider_id = None
        self.last_provider_slug = "mock-wp7"
        self.last_sovereignty_tier = requested_tier
        self.last_model_name = "mock-model-wp7"
        if tool_values.get("calc"):
            yield f"الناتج المحسوب هو {tool_values['calc']}."
            return
        if context_blocks:
            yield "الإجابة المستندة إلى الوثيقة المعتمدة [1] بقيمة 48,000 ج.م."
            return
        yield "لا توجد معلومة كافية في المستندات المتاحة."


@pytest.fixture()
def wp7_env(dsn, monkeypatch):
    """Boot real FastAPI app bound to isolated PostgreSQL 16 (zero paid calls)."""
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DEMO_AUTH_ENABLED", "true")
    monkeypatch.setenv("DATABASE_DSN", dsn)
    monkeypatch.setenv("PROVIDER_KEY_ENC_KEY", base64.b64encode(b"w" * 32).decode("ascii"))
    monkeypatch.setenv("EGRESS_MODE", "egypt_sovereign")
    monkeypatch.setenv("REQUIRE_EXPORT_HITL", "false")
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("OIDC_ISSUER", raising=False)

    import importlib
    import sys

    sys.modules.pop("app", None)
    app_mod = importlib.import_module("app")

    # Apply migration 008 a second time to verify idempotency explicitly.
    from pathlib import Path
    mig_008 = Path(__file__).resolve().parents[3] / "infra" / "migrations" / "008_conversations_messages_meta.sql"
    sql_008 = mig_008.read_text(encoding="utf-8")
    with app_mod.STATE.pg.factory.transaction() as conn, conn.cursor() as cur:
        cur.execute(sql_008, prepare=False)
        cur.execute(sql_008, prepare=False)

    app_mod.STATE.rag.embedder = _StubEmbedder()
    app_mod.STATE.agent.narrator = _StubNarrator()
    # Ensure a real tenant row exists for Tenant B cross-tenant isolation tests.
    from db.connection import ensure_tenant
    tenant_b = "22222222-2222-2222-2222-222222222222"
    ensure_tenant(app_mod.STATE.pg.factory, tenant_b, slug="tenant-b-wp7",
                  name_ar="مستأجر معزول ب", max_tier="egypt_sovereign")
    app_mod.STATE.pg.acl_policies.ensure_defaults(tenant_b, app_mod.DEFAULT_POLICIES)

    # Disable per-test rate limit flakiness across rapid test assertions.
    monkeypatch.setattr(app_mod.TENANT_RATE_LIMITER, "allow", lambda _t: True)

    with TestClient(app_mod.app) as client:
        yield app_mod, client, tenant_b


def _parse_sse(text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for frame in text.split("\n\n"):
        name = "message"
        data_lines: list[str] = []
        for line in frame.splitlines():
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            events.append((name, json.loads("\n".join(data_lines))))
    return events


def _upload_sample(client, headers, filename: str, text: str, tag: str) -> dict:
    resp = client.post(
        "/v1/documents",
        headers=headers,
        files={"file": (filename, io.BytesIO(text.encode("utf-8")), "text/plain")},
        data={"acl_tags": tag, "effective_date": "2026-01-01", "status": "active"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_wp7_conversations_export_hitl_auditor_and_docs_e2e(wp7_env, monkeypatch):
    app_mod, client, tenant_b = wp7_env
    fin = {"x-demo-user": "fin-user"}
    hr = {"x-demo-user": "hr-admin"}
    admin = {"x-demo-user": "tenant-admin"}
    auditor = {"x-demo-user": "auditor"}

    # Seed department documents across finance, hr, and legal.
    fin_doc = _upload_sample(
        client, fin, "finance_report.txt",
        "البند المالي: إجمالي المستحقات المعتمدة 48,000 ج.م للربع الأول.",
        "finance",
    )
    hr_doc = _upload_sample(
        client, hr, "hr_secret.txt",
        "سري للغاية موارد بشرية: راتب المدير التنفيذي 350,000 جنيه شهرياً.",
        "hr",
    )
    legal_doc = _upload_sample(
        client, admin, "legal_contract.txt",
        "عقد التوريد القانوني: شرط التحكيم في القاهرة بقيمة 2,400,000 ج.م.",
        "legal",
    )

    # Insert one quarantined document (0 chunks) to verify metadata visibility & 409 on reindex.
    quarantined_id = str(uuid.uuid4())
    with app_mod.STATE.pg.factory.transaction() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT id FROM collections WHERE tenant_id = %s AND resource_tag = 'finance:2026' LIMIT 1
        """, (app_mod.DEMO_TENANT,))
        fin_col_id = cur.fetchone()["id"]
        cur.execute("""
            INSERT INTO documents (id, tenant_id, collection_id, filename, mime_type, sha256,
                                   pages, status, error, ocr_used, ocr_confidence, ocr_engine, quality_warnings)
            VALUES (%s, %s, %s, 'scanned_low_conf.pdf', 'application/pdf', %s, 1, 'quarantined',
                    'OCR غير متاح', FALSE, 0.4800, 'mock-ocr', %s::jsonb)
        """, (quarantined_id, app_mod.DEMO_TENANT, fin_col_id, uuid.uuid4().hex,
              json.dumps(["تحذير جودة OCR: درجة الثقة منخفضة"], ensure_ascii=False)))

    # ------------------------------------------------------------------
    # 1) AC-P3-08: 3-turn conversation persistence & strict isolation
    # ------------------------------------------------------------------
    t1 = client.post("/v1/chat", headers=fin, json={"message": "ما هو إجمالي المستحقات المالية؟"})
    assert t1.status_code == 200, t1.text
    d1 = t1.json()
    conv_id = d1["conversation_id"]
    msg1_id = d1["message_id"]
    msg1_sha = d1["content_sha256"]
    assert conv_id and msg1_id and len(msg1_sha) == 64
    assert d1["citations"] >= 1
    assert d1["cost_egp"] == pytest.approx(0.0042)
    assert d1["model_used"] == "mock-model-wp7"

    t2_resp = client.post("/v1/chat/stream", headers=fin, json={
        "conversation_id": conv_id, "message": "احسب 15000 + 33000"})
    assert t2_resp.status_code == 200, t2_resp.text
    t2_events = _parse_sse(t2_resp.text)
    t2_done = next(data for ev, data in t2_events if ev == "done")
    assert t2_done["conversation_id"] == conv_id
    assert "48000.00" in t2_done["answer"]

    t3 = client.post("/v1/chat", headers=fin, json={
        "conversation_id": conv_id, "message": "ما قيمة المستحقات المعتمدة في التقرير المالي؟"})
    assert t3.status_code == 200, t3.text
    d3 = t3.json()
    assert d3["conversation_id"] == conv_id

    convs = client.get("/v1/conversations", headers=fin)
    assert convs.status_code == 200
    assert any(c["id"] == conv_id for c in convs.json())

    detail = client.get(f"/v1/conversations/{conv_id}", headers=fin)
    assert detail.status_code == 200, detail.text
    msgs = detail.json()["messages"]
    roles_order = [m["role"] for m in msgs]
    # 3 user turns + 3 assistant turns (+ tool messages in between) in strict seq order.
    seqs = [m["seq"] for m in msgs]
    assert seqs == sorted(seqs) and len(seqs) == len(set(seqs))
    assert roles_order.count("user") == 3
    assert roles_order.count("assistant") == 3
    assert "tool" in roles_order
    user_msgs = [m["content"] for m in msgs if m["role"] == "user"]
    assert user_msgs == [
        "ما هو إجمالي المستحقات المالية؟",
        "احسب 15000 + 33000",
        "ما قيمة المستحقات المعتمدة في التقرير المالي؟",
    ]
    assistant_msgs = [m for m in msgs if m["role"] == "assistant"]
    assert assistant_msgs[0]["citations"] and assistant_msgs[0]["cost_egp"] == pytest.approx(0.0042)
    assert assistant_msgs[0]["content_sha256"] == msg1_sha
    assert assistant_msgs[0]["model_used"] == "mock-model-wp7"

    # Cross-user isolation inside same tenant
    assert client.get(f"/v1/conversations/{conv_id}", headers=hr).status_code == 404
    assert client.post("/v1/chat", headers=hr,
                       json={"conversation_id": conv_id, "message": "محاولة تسلل"}).status_code == 404
    assert client.post("/v1/chat/stream", headers=hr,
                       json={"conversation_id": conv_id, "message": "محاولة تسلل"}).status_code == 404

    # Cross-tenant isolation (tenant_b user with same user_id subject!)
    other_tenant_user = app_mod.CurrentUser(
        tenant_id=tenant_b, dept_id="dept-finance",
        roles=("employee", "dept_admin"), user_id="u-fin",
    )
    app_mod.app.dependency_overrides[app_mod.current_user] = lambda: other_tenant_user
    try:
        assert client.get(f"/v1/conversations/{conv_id}").status_code == 404
        assert client.post("/v1/export", json={"format": "xlsx", "message_id": msg1_id}).status_code == 404
    finally:
        app_mod.app.dependency_overrides.pop(app_mod.current_user, None)

    print(f"WP7_CONVERSATION_3TURN=conv_id={conv_id},messages={len(msgs)},users=3,assistants=3,tools={roles_order.count('tool')},seq_monotonic=true,cross_user=404,cross_tenant=404")

    # ------------------------------------------------------------------
    # 2) AC-P3-09 & AC-P3-10: message_id export + production HITL
    # ------------------------------------------------------------------
    tampered_export = client.post("/v1/export", headers=fin, json={
        "format": "xlsx",
        "title": "تقرير رسمي",
        "message_id": msg1_id,
        "answer": "نص مزوّر 999999999 ج.م",
        "cost_egp": 9999.0,
    })
    assert tampered_export.status_code == 200, tampered_export.text
    assert tampered_export.headers["x-message-id"] == msg1_id
    assert tampered_export.headers["x-content-sha256"] == msg1_sha
    wb = openpyxl.load_workbook(io.BytesIO(tampered_export.content))
    meta_map = {wb["بيانات وصفية"].cell(r, 1).value: wb["بيانات وصفية"].cell(r, 2).value
                for r in range(1, wb["بيانات وصفية"].max_row + 1)}
    assert "999999999" not in str(meta_map["الإجابة"])
    assert "48,000" in str(meta_map["الإجابة"])
    assert meta_map["معرّف الرسالة"] == msg1_id
    assert meta_map["بصمة المحتوى (SHA-256)"] == msg1_sha
    assert meta_map["تكلفة الاستعلام (ج.م)"] == "0.0042"

    # Cross-user export of another user's message_id is rejected
    assert client.post("/v1/export", headers=hr,
                       json={"format": "xlsx", "message_id": msg1_id}).status_code == 404

    # Production mode: mandatory message_id & mandatory HITL even if REQUIRE_EXPORT_HITL=false.
    # Demo auth is rightly rejected in production (401); simulate OIDC-authenticated users via override.
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("REQUIRE_EXPORT_HITL", "false")
    monkeypatch.setattr(app_mod.STATE, "require_export_hitl", False)

    assert client.post("/v1/export", headers=fin, json={"format": "xlsx", "message_id": msg1_id}).status_code == 401

    prod_fin = app_mod.CurrentUser(
        tenant_id=app_mod.DEMO_TENANT, dept_id="dept-finance",
        roles=("employee", "dept_admin"), user_id="u-fin",
    )
    prod_admin = app_mod.CurrentUser(
        tenant_id=app_mod.DEMO_TENANT, dept_id=None,
        roles=("tenant_admin",), user_id="u-admin",
    )
    prod_auditor = app_mod.CurrentUser(
        tenant_id=app_mod.DEMO_TENANT, dept_id=None,
        roles=("auditor",), user_id="u-auditor",
    )
    try:
        app_mod.app.dependency_overrides[app_mod.current_user] = lambda: prod_fin
        no_msg = client.post("/v1/export", json={"format": "xlsx", "answer": "نص حر"})
        assert no_msg.status_code == 422
        assert no_msg.json()["detail"]["code"] == "MESSAGE_ID_REQUIRED"

        no_hitl = client.post("/v1/export", json={"format": "xlsx", "message_id": msg1_id})
        assert no_hitl.status_code == 403
        assert no_hitl.json()["detail"]["code"] == "HITL_REQUIRED"

        req = client.post("/v1/hitl/requests",
                          json={"tool": "export", "reason": "تصدير تقرير مالي"}).json()
        # auditor cannot approve HITL; tenant-admin approves
        app_mod.app.dependency_overrides[app_mod.current_user] = lambda: prod_auditor
        assert client.post(f"/v1/hitl/requests/{req['id']}/approve",
                           json={"note": "غير مخوّل"}).status_code == 403
        app_mod.app.dependency_overrides[app_mod.current_user] = lambda: prod_admin
        assert client.post(f"/v1/hitl/requests/{req['id']}/approve",
                           json={"note": "معتمد"}).status_code == 200

        app_mod.app.dependency_overrides[app_mod.current_user] = lambda: prod_fin
        prod_ok = client.post("/v1/export", json={
            "format": "xlsx", "message_id": msg1_id, "hitl_request_id": req["id"],
        })
        assert prod_ok.status_code == 200, prod_ok.text
        prod_replay = client.post("/v1/export", json={
            "format": "xlsx", "message_id": msg1_id, "hitl_request_id": req["id"],
        })
        assert prod_replay.status_code == 403
    finally:
        app_mod.app.dependency_overrides.pop(app_mod.current_user, None)
        monkeypatch.setenv("APP_ENV", "development")

    # Also verify PDF export with message_id binds SHA-256 and ignores tampered text
    pdf_export = client.post("/v1/export", headers=fin, json={
        "format": "pdf", "title": "تقرير PDF", "message_id": msg1_id,
        "answer": "نص مزوّر 888888888",
    })
    assert pdf_export.status_code == 200 and pdf_export.content[:4] == b"%PDF"
    assert pdf_export.headers["x-content-sha256"] == msg1_sha

    print(
        f"WP7_PROD_EXPORT=tamper_blocked=true,sha256_bound=true,pdf_bound=true,no_msg_id={no_msg.status_code},"
        f"no_hitl={no_hitl.status_code},with_hitl={prod_ok.status_code},replay={prod_replay.status_code}"
    )

    # ------------------------------------------------------------------
    # 3) AC-P3-12: strict auditor separation penetration tests
    # ------------------------------------------------------------------
    assert client.get("/v1/audit/entries", headers=auditor).status_code == 200
    verify = client.get("/v1/audit/verify", headers=auditor)
    assert verify.status_code == 200 and verify.json()["valid"] is True
    budget = client.get("/v1/admin/budget", headers=auditor)
    assert budget.status_code == 200 and "utilization_pct" in budget.json() and "warning" in budget.json()

    aud_docs = client.get("/v1/documents", headers=auditor)
    assert aud_docs.status_code == 200
    docs_list = aud_docs.json()
    docs_blob = json.dumps(docs_list, ensure_ascii=False)
    assert "finance_report.txt" in docs_blob
    assert "hr_secret.txt" in docs_blob
    assert "legal_contract.txt" in docs_blob
    assert "scanned_low_conf.pdf" in docs_blob
    # Zero document text/snippets leak!
    assert "350,000" not in docs_blob
    assert "48,000" not in docs_blob
    assert "2,400,000" not in docs_blob
    assert all("snippet" not in d and "content" not in d for d in docs_list)

    r_search = client.post("/v1/search", headers=auditor, json={"query": "راتب المدير التنفيذي"})
    r_chat = client.post("/v1/chat", headers=auditor, json={"message": "ما راتب المدير؟"})
    r_stream = client.post("/v1/chat/stream", headers=auditor, json={"message": "ما عقد التوريد؟"})
    r_convs = client.get("/v1/conversations", headers=auditor)
    r_export = client.post("/v1/export", headers=auditor, json={"format": "xlsx", "answer": "x"})
    r_upload = client.post(
        "/v1/documents", headers=auditor,
        files={"file": ("x.txt", io.BytesIO("محتوى".encode("utf-8")), "text/plain")},
        data={"acl_tags": "hr"},
    )
    r_del = client.delete(f"/v1/documents/{hr_doc['document_id']}", headers=auditor)
    r_reindex = client.post(f"/v1/documents/{fin_doc['document_id']}/reindex", headers=auditor)
    r_prov = client.post("/v1/admin/providers", headers=auditor, json={
        "slug": "nope", "display_name": "Nope", "base_url": "https://example.com/v1",
        "api_key": "sk-test-12345678", "sovereignty_tier": "egypt_sovereign",
    })
    assert all(r.status_code == 403 for r in (
        r_search, r_chat, r_stream, r_convs, r_export, r_upload, r_del, r_reindex, r_prov
    ))

    # Direct RAG call with auditor context returns 0 chunks across all departments.
    from rag.acl import AclContext
    aud_ctx = AclContext(app_mod.DEMO_TENANT, None, ("auditor",), "u-auditor")
    assert app_mod.STATE.rag.search(
        "راتب المدير المستحقات التحكيم",
        ctx=aud_ctx,
        policies=app_mod.STATE.policies_for(app_mod.DEMO_TENANT),
        top_k=20,
    ) == []

    audit_actions = [e["action"] for e in client.get("/v1/audit/entries?limit=50", headers=auditor).json()]
    assert "access.denied.auditor_content" in audit_actions
    print(
        f"WP7_AUDITOR_ISOLATION=docs_meta={len(docs_list)},text_leaked=false,"
        f"search={r_search.status_code},chat={r_chat.status_code},stream={r_stream.status_code},"
        f"convs={r_convs.status_code},export={r_export.status_code},upload={r_upload.status_code},"
        f"delete={r_del.status_code},direct_rag_hits=0"
    )

    # ------------------------------------------------------------------
    # 4) AC-P3-14: document management (reindex, delete, non-admin 403)
    # ------------------------------------------------------------------
    assert client.post(f"/v1/documents/{fin_doc['document_id']}/reindex", headers=hr).status_code == 403
    assert client.delete(f"/v1/documents/{legal_doc['document_id']}", headers=hr).status_code == 403

    q_reindex = client.post(f"/v1/documents/{quarantined_id}/reindex", headers=admin)
    assert q_reindex.status_code == 409
    assert q_reindex.json()["detail"]["code"] == "REINDEX_REQUIRES_SOURCE_FILE"

    ok_reindex = client.post(f"/v1/documents/{fin_doc['document_id']}/reindex", headers=admin)
    assert ok_reindex.status_code == 200 and ok_reindex.json()["status"] == "indexed"

    ok_delete = client.delete(f"/v1/documents/{legal_doc['document_id']}", headers=admin)
    assert ok_delete.status_code == 200 and ok_delete.json()["deleted"] is True
    remaining_ids = {d["id"] for d in client.get("/v1/documents", headers=admin).json()}
    assert legal_doc["document_id"] not in remaining_ids
    assert quarantined_id in remaining_ids
    audit_actions_after = [e["action"] for e in client.get("/v1/audit/entries?limit=50", headers=auditor).json()]
    assert "document.reindexed" in audit_actions_after
    assert "document.deleted" in audit_actions_after
    final_verify = client.get("/v1/audit/verify", headers=auditor).json()
    assert final_verify["valid"] is True and final_verify["first_broken_seq"] is None
    print(f"WP7_DOC_MGMT=quarantined_reindex={q_reindex.status_code},ok_reindex={ok_reindex.status_code},delete={ok_delete.status_code},audit_valid={final_verify['valid']},entries={final_verify['entries_checked']}")
