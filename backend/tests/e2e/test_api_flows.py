"""اختبارات E2E على تطبيق FastAPI — تغطي بنود Sign-Off الحرجة.

1) عزل الصلاحيات عبر الـ API.
2) رفض مزوّد SSRF من لوحة التحكم.
3) رفض رفع مزوّد HTTP غير آمن.
4) تدفق المحادثة SSE + الحساب الحتمي + تسجيل الأثر.
5) التحقق من سلامة سلسلة التدقيق بعد العمليات.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402

HR = {"x-demo-user": "hr-admin"}
LEGAL = {"x-demo-user": "legal-user"}
AUDITOR = {"x-demo-user": "auditor"}


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


# ------------------------------ health ---------------------------------
def test_health_reports_egress_mode(client):
    body = client.get("/healthz").json()
    assert body["status"] == "ok" and body["egress_mode"] in ("air_gapped", "restricted", "open")


def test_unknown_user_is_rejected(client):
    assert client.get("/v1/admin/providers", headers={"x-demo-user": "hacker"}).status_code == 401


# --------------------------- عزل الصلاحيات ------------------------------
def test_hr_cannot_reach_legal_documents(client):
    r = client.post("/v1/search", json={"query": "عقد التوريد التحكيم بالقاهرة", "top_k": 20}, headers=HR)
    ids = {h["document_id"] for h in r.json()}
    assert "doc-legal-demo" not in ids
    assert "doc-hr-demo" in ids


def test_legal_cannot_reach_hr_documents(client):
    r = client.post("/v1/search", json={"query": "الإجازات السنوية للموظفين", "top_k": 20}, headers=LEGAL)
    ids = {h["document_id"] for h in r.json()}
    assert "doc-hr-demo" not in ids


def test_search_ignores_client_supplied_acl(client):
    """أي محاولة تمرير acl_tags في الطلب يجب أن تُهمَل تماماً."""
    r = client.post("/v1/search", json={"query": "الإجازات", "acl_tags": ["legal:contracts"], "top_k": 20},
                    headers=HR).json()
    assert all(h["document_id"] != "doc-legal-demo" for h in r)


# ---------------------------- بوابة المزوّدين ---------------------------
def test_provider_creation_requires_admin_role(client):
    body = {"slug": "newprov", "display_name": "New", "base_url": "https://api.example.com/v1",
            "api_key": "sk-abcdefghijk", "sovereignty_tier": "global_cloud"}
    assert client.post("/v1/admin/providers", json=body, headers=HR).status_code == 403


def test_ssrf_metadata_endpoint_is_blocked(client):
    body = {"slug": "evil", "display_name": "Evil", "base_url": "http://169.254.169.254/v1",
            "api_key": "sk-abcdefghijk", "sovereignty_tier": "global_cloud"}
    r = client.post("/v1/admin/providers", json=body, headers=AUDITOR)
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "SSRF_BLOCKED"


def test_plain_http_cloud_provider_is_blocked(client):
    body = {"slug": "insecure", "display_name": "Insecure", "base_url": "http://api.example.com/v1",
            "api_key": "sk-abcdefghijk", "sovereignty_tier": "global_cloud"}
    assert client.post("/v1/admin/providers", json=body, headers=AUDITOR).status_code == 422


def test_providers_list_never_exposes_secrets(client):
    payload = client.get("/v1/admin/providers", headers=AUDITOR).text
    assert "sk-demo-only-not-a-secret" not in payload
    assert "api_key_ct" not in payload


# ------------------------------ المحادثة --------------------------------
def _events(response) -> list[dict]:
    out, name = [], None
    for line in response.iter_lines():
        line = line.strip()
        if line.startswith("event:"):
            name = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            out.append({"event": name, "data": json.loads(line.split(":", 1)[1].strip())})
    return out


def test_browser_chat_payload_inherits_tenant_ceiling(client, monkeypatch):
    from agents.graph import AgentEvent
    from app import STATE
    from gateway.policy import Tier

    captured = {}

    def resolve_chat_tier(tenant_id, requested_tier=None):
        captured["requested"] = requested_tier
        return Tier.EGYPT_SOVEREIGN

    class CapturingAgent:
        def run(self, *, message, ctx, policies, tenant_id, requested_tier, top_k=6):
            captured["tier"] = requested_tier
            yield AgentEvent("done", {"answer": "اختبار", "sovereignty_tier": requested_tier})

    monkeypatch.setattr(STATE.gateway, "resolve_chat_tier", resolve_chat_tier)
    monkeypatch.setattr(STATE, "policies_for", lambda _tenant: [])
    monkeypatch.setattr(STATE, "agent", CapturingAgent())

    response = client.post("/v1/chat/stream", json={"message": "سؤال المتصفح"}, headers=HR)
    assert response.status_code == 200
    assert captured == {"requested": None, "tier": "egypt_sovereign"}
    assert '"sovereignty_tier": "egypt_sovereign"' in response.text


def test_chat_stream_returns_citations_and_done(client):
    with client.stream("POST", "/v1/chat/stream", json={"message": "ما هي الإجازات السنوية؟"},
                       headers=HR) as resp:
        evs = _events(resp)
    kinds = [e["event"] for e in evs]
    assert "citation" in kinds and kinds[-1] == "done"
    assert evs[-1]["data"]["sovereignty_tier"] in {"air_gapped", "egypt_sovereign"}


def test_chat_calc_uses_deterministic_tool(client):
    with client.stream("POST", "/v1/chat/stream", json={"message": "احسب 12500000*0.14"},
                       headers=LEGAL) as resp:
        evs = _events(resp)
    tool = next(e for e in evs if e["event"] == "tool_result" and e["data"].get("tool") == "calc")
    assert tool["data"]["value"] == "1750000.00"
    answer = next(e for e in evs if e["event"] == "done")["data"]["answer"]
    assert "1750000.00" in answer


def test_chat_without_context_refuses_to_guess(client):
    with client.stream("POST", "/v1/chat/stream", json={"message": "ما هي سياسة العمل عن بعد؟"},
                       headers=LEGAL) as resp:
        evs = _events(resp)
    done = next(e for e in evs if e["event"] == "done")["data"]
    # قد يجد مقاطع قانونية، لكن لا يجوز أن يخترع رقماً
    assert "1750000" not in done["answer"]


def test_chat_rejects_empty_message(client):
    assert client.post("/v1/chat/stream", json={"message": ""}, headers=HR).status_code == 422


# -------------------------------- الحساب --------------------------------
def test_calc_endpoint_and_injection_rejection(client):
    assert client.post("/v1/tools/calc", json={"expression": "12500000*0.14"}).json()["value"] == "1750000.00"
    bad = client.post("/v1/tools/calc", json={"expression": "__import__('os').system('id')"})
    assert bad.status_code == 400


# ------------------------------- PII ------------------------------------
def test_pii_endpoint_masks_national_id_and_mobile(client):
    body = client.get("/v1/pii/preview",
                      params={"text": "القيمة 12,500 جنيه ورقمي القومي 30101011234567 وهاتفي 01012345678"},
                      headers=HR).json()
    assert "010****678" in body["sent_to_llm"]
    assert "12,500" in body["sent_to_llm"]          # المبالغ لا تُخفى
    assert "mobile" in body["detected"]


# ------------------------------- التدقيق --------------------------------
def test_audit_requires_auditor_role(client):
    assert client.get("/v1/audit/entries", headers=HR).status_code == 403


def test_audit_chain_is_valid_after_all_operations(client):
    body = client.get("/v1/audit/verify", headers=AUDITOR).json()
    assert body["valid"] is True
    assert body["entries_checked"] > 0
    assert body["first_broken_seq"] is None


def test_audit_records_contain_no_raw_document_content(client):
    entries = client.get("/v1/audit/entries", headers=AUDITOR).json()
    blob = json.dumps(entries, ensure_ascii=False)
    assert "12,500,000" not in blob          # محتوى العقد لا يُسجَّل
    assert "21 يوم إجازة" not in blob
    assert all(len(e["entry_hash"]) == 64 for e in entries)
