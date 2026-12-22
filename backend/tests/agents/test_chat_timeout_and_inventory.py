"""Unit tests for colloquial DOC_INVENTORY detection, CHAT_TIMEOUT_S isolation,
and user-facing UPSTREAM_RATE_LIMITED / UPSTREAM_TIMEOUT SSE errors + pre-token 429 retry.
"""
from __future__ import annotations

import base64
import contextlib
import sys
from pathlib import Path

import httpx
import pytest

BACKEND = Path(__file__).resolve().parents[2]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from agents.graph import DOC_INVENTORY, SovereignAgent, deterministic_plan  # noqa: E402
from gateway.crypto import generate_kek  # noqa: E402
from gateway.engine import (  # noqa: E402
    CostModel,
    HttpDiscovery,
    ProviderModel,
    Route,
    SovereignModelGateway,
)
from gateway.policy import Tier  # noqa: E402
from rag.acl import AclContext  # noqa: E402


# ---------------------------------------------------------------------------
# 1. DOC_INVENTORY Egyptian colloquial + stored/saved detection
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "query",
    [
        "كام cv محفوظ ؟",
        "كام ملف مرفوع؟",
        "كام سيرة ذاتية محفوظة؟",
        "عندي كام cv مسجل؟",
        "عندنا كام ملف؟",
        "ما هي المستندات المحفوظة؟",
        "كم cv فى قاعده البيانات؟",
        "كم ملف مرفوع؟",
        "ايه الملفات المخزنة عندك؟",
        "what are the documents saved?",
        "list documents stored",
    ],
)
def test_doc_inventory_matches_colloquial_and_saved_queries(query: str):
    plan = deterministic_plan(query)
    assert plan.intent == DOC_INVENTORY
    assert plan.needs_retrieval is False


@pytest.mark.parametrize(
    "query",
    [
        "كام سعر العقد المحفوظ؟",
        "كام يوم إجازة؟",
        "ما محتوى السيرة الذاتية لأحمد؟",
        "اذكر بند الغرامة في العقد المحفوظ",
        "ما هي شروط العقد الموجود في النظام؟",
        "كم موظف في الشركة؟",
        "لخّص ملفات الموارد البشرية",
    ],
)
def test_doc_inventory_does_not_capture_content_queries(query: str):
    plan = deterministic_plan(query)
    assert plan.intent != DOC_INVENTORY


# ---------------------------------------------------------------------------
# 2. CHAT_TIMEOUT_S configuration, clamping, and transport isolation
# ---------------------------------------------------------------------------
def test_chat_timeout_default_clamping_and_fallback(monkeypatch):
    monkeypatch.delenv("CHAT_TIMEOUT_S", raising=False)
    d = HttpDiscovery()
    assert d._chat_timeout_s == 45.0
    assert d._chat_timeout == httpx.Timeout(connect=5.0, read=45.0, write=15.0, pool=5.0)
    assert d._client.timeout == httpx.Timeout(5.0, connect=3.0)

    monkeypatch.setenv("CHAT_TIMEOUT_S", "invalid")
    assert HttpDiscovery()._chat_timeout_s == 45.0

    monkeypatch.setenv("CHAT_TIMEOUT_S", "1")
    assert HttpDiscovery()._chat_timeout_s == 5.0

    monkeypatch.setenv("CHAT_TIMEOUT_S", "999")
    assert HttpDiscovery()._chat_timeout_s == 120.0

    assert HttpDiscovery(chat_timeout=72.0)._chat_timeout_s == 72.0


def test_chat_and_stream_use_chat_timeout_while_list_models_keeps_5s(monkeypatch):
    monkeypatch.setenv("CHAT_TIMEOUT_S", "60")
    disc = HttpDiscovery()

    recorded: list[tuple[str, object]] = []

    class _FakeResp:
        def __init__(self, status_code=200, data=None):
            self.status_code = status_code
            self.content = b"{}"
            self._data = data or {}

        def raise_for_status(self):
            return None

        def json(self):
            return self._data

        def iter_lines(self):
            yield 'data: {"model":"m","choices":[{"delta":{"content":"ok"}}]}'
            yield 'data: {"model":"m","usage":{"prompt_tokens":1,"completion_tokens":1},"choices":[]}'
            yield "data: [DONE]"

    class _FakeClient:
        def get(self, url, **kwargs):
            recorded.append(("get", kwargs.get("timeout")))
            return _FakeResp(data={"data": [{"id": "m"}]})

        def post(self, url, **kwargs):
            recorded.append(("post", kwargs.get("timeout")))
            return _FakeResp(
                data={
                    "model": "m",
                    "choices": [{"message": {"content": "مرحبا"}}],
                    "usage": {"prompt_tokens": 2, "completion_tokens": 3},
                }
            )

        @contextlib.contextmanager
        def stream(self, method, url, **kwargs):
            recorded.append(("stream", kwargs.get("timeout")))
            yield _FakeResp()

    disc._client = _FakeClient()  # type: ignore[assignment]

    disc.list_models("https://example.test/v1/models", "sk-test", {})
    disc.chat("https://example.test/v1/chat/completions", "sk-test", {"model": "m", "messages": []})
    list(disc.chat_stream("https://example.test/v1/chat/completions", "sk-test", {"model": "m", "messages": []}))

    expected = httpx.Timeout(connect=5.0, read=60.0, write=15.0, pool=5.0)
    assert recorded == [
        ("get", None),          # inherits client's 5.0s discovery timeout
        ("post", expected),
        ("stream", expected),
    ]


# ---------------------------------------------------------------------------
# 3. Friendly Arabic SSE errors for HTTP 429 and TimeoutException
# ---------------------------------------------------------------------------
class _StubHit:
    document_id = "d-1"
    filename = "policy.txt"
    page = 1
    snippet = "نص تجريبي موثّق."
    acl_tags = ("hr",)
    score = 0.9


class _StubRetriever:
    def search(self, query, *, ctx, policies, top_k=6):
        return [_StubHit()]


class _FailingNarrator:
    def __init__(self, exc: Exception) -> None:
        self._exc = exc
        self.last_cost_egp = 0.0
        self.last_provider_id = "p-1"
        self.last_provider_slug = "sovereigneg"
        self.last_sovereignty_tier = "egypt_sovereign"
        self.last_model_name = "SovereignEG/Qwen3.8-27B-FP8"

    def narrate_stream(self, **_kw):
        raise self._exc
        yield  # pragma: no cover


def test_agent_maps_429_and_read_timeout_to_clear_arabic_errors():
    ctx = AclContext("t-1", "dept-hr", ("employee",), "u-1")

    req = httpx.Request("POST", "https://secret.example.test/v1/chat/completions")
    exc_429 = httpx.HTTPStatusError(
        "Client error '429 Too Many Requests'",
        request=req,
        response=httpx.Response(429, request=req),
    )
    events_429 = list(
        SovereignAgent(gateway=None, retriever=_StubRetriever(), narrator=_FailingNarrator(exc_429)).run(
            message="ما سياسة الإجازات؟", ctx=ctx, policies=[], tenant_id="t-1", requested_tier="egypt_sovereign"
        )
    )
    err_429 = next(e for e in events_429 if e.type == "error")
    assert err_429.data["code"] == "UPSTREAM_RATE_LIMITED"
    assert "بحدّ الطلبات" in err_429.data["message"]
    assert "secret.example.test" not in err_429.data["message"]

    exc_to = httpx.ReadTimeout("timed out reading https://secret.example.test", request=req)
    events_to = list(
        SovereignAgent(gateway=None, retriever=_StubRetriever(), narrator=_FailingNarrator(exc_to)).run(
            message="ما سياسة الإجازات؟", ctx=ctx, policies=[], tenant_id="t-1", requested_tier="egypt_sovereign"
        )
    )
    err_to = next(e for e in events_to if e.type == "error")
    assert err_to.data["code"] == "UPSTREAM_TIMEOUT"
    assert "المهلة المحدّدة" in err_to.data["message"]
    assert "secret.example.test" not in err_to.data["message"]


# ---------------------------------------------------------------------------
# 4. Pre-token HTTP 429 single retry in SovereignModelGateway.stream_text()
# ---------------------------------------------------------------------------
class _MemoryBudget:
    def __init__(self):
        self.reserved = 0
        self.released = 0
        self.settled = 0

    def reserve(self, tenant_id, month_key, amount_egp, **_kw):
        self.reserved += 1
        return {
            "reservation_id": f"res-{self.reserved}",
            "lock_wait_ms": 0.1,
            "warning_event": False,
            "blocked": False,
        }

    def release(self, reservation_id, tenant_id, month_key=None):
        self.released += 1

    def settle(self, reservation_id, tenant_id, month_key, actual_cost_egp):
        self.settled += 1
        return {"spent_egp": actual_cost_egp, "warning_event": False}


class _MemoryAudit:
    def __init__(self):
        self.actions: list[str] = []

    def append(self, rec):
        self.actions.append(str(rec.get("action") or ""))


def _make_gateway(transport, budget, audit):
    gw = SovereignModelGateway(
        kek=base64.b64decode(generate_kek()),
        egress_mode="restricted",
        transport=transport,
        resolver=lambda host, *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))],
        cost_model=CostModel(),
        audit_sink=audit.append,
        budget_repository=budget,
    )
    gw.tenant_max_tiers["t-1"] = Tier.EGYPT_SOVEREIGN
    gw.budget_cap_egp["t-1"] = 100.0
    prov = gw.register_provider(
        slug="sovereigneg",
        display_name="SovereignEG",
        base_url="https://backend.sovereigneg.com/v1",
        api_key="sk-test-placeholder-0000",
        tier=Tier.EGYPT_SOVEREIGN,
        tenant_id="t-1",
        auto_discover=False,
    )
    prov.status = "active"
    prov.models = [ProviderModel(model_name="m-chat")]
    gw.save_provider(prov)
    gw.set_routes([Route(task_profile="chat_fast", priority=0, provider_id=prov.id, model_name="m-chat", tenant_id="t-1")])
    return gw


def _http_429(retry_after: str | None = None) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "https://backend.sovereigneg.com/v1/chat/completions")
    headers = {"Retry-After": retry_after} if retry_after is not None else {}
    return httpx.HTTPStatusError("429", request=req, response=httpx.Response(429, headers=headers, request=req))


def test_stream_text_retries_once_on_429_before_tokens_without_double_reserve(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr("gateway.engine.time.sleep", sleeps.append)

    class _Flaky429Transport:
        def __init__(self):
            self.calls = 0

        def chat_stream(self, url, key, payload):
            self.calls += 1
            if self.calls == 1:
                raise _http_429(retry_after="99")  # capped to 3.0s
            yield {"delta": "إجابة", "model": "m-chat"}
            yield {"done": True, "tokens_in": 5, "tokens_out": 2, "has_usage": True, "latency_ms": 10}

    transport = _Flaky429Transport()
    budget, audit = _MemoryBudget(), _MemoryAudit()
    gw = _make_gateway(transport, budget, audit)
    events = list(gw.stream_text(
        task_profile="chat_fast", messages=[{"role": "user", "content": "hi"}],
        requested_tier="egypt_sovereign", tenant_id="t-1",
    ))
    assert transport.calls == 2
    assert sleeps == [3.0]
    assert budget.reserved == 1
    assert budget.settled == 1
    assert budget.released == 0
    assert any(e.get("delta") == "إجابة" for e in events)
    assert audit.actions.count("chat.completion") == 1
    assert not any("HTTP_429" in a for a in audit.actions)


def test_stream_text_stops_after_second_429_and_releases_once(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr("gateway.engine.time.sleep", sleeps.append)

    class _Always429Transport:
        def __init__(self):
            self.calls = 0

        def chat_stream(self, url, key, payload):
            self.calls += 1
            raise _http_429(retry_after=None)  # uses default 1.5s
            yield  # pragma: no cover

    transport = _Always429Transport()
    budget, audit = _MemoryBudget(), _MemoryAudit()
    gw = _make_gateway(transport, budget, audit)
    with pytest.raises(httpx.HTTPStatusError):
        list(gw.stream_text(
            task_profile="chat_fast", messages=[{"role": "user", "content": "hi"}],
            requested_tier="egypt_sovereign", tenant_id="t-1",
        ))
    assert transport.calls == 2
    assert sleeps == [1.5]
    assert budget.reserved == 1
    assert budget.released == 1
    assert budget.settled == 0
    assert audit.actions.count("chat.provider_failed:HTTP_429") == 1


def test_stream_text_does_not_retry_429_after_emitting_token(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr("gateway.engine.time.sleep", sleeps.append)

    class _MidStream429Transport:
        def __init__(self):
            self.calls = 0

        def chat_stream(self, url, key, payload):
            self.calls += 1
            yield {"delta": "جزء", "model": "m-chat"}
            raise _http_429(retry_after="1")

    transport = _MidStream429Transport()
    budget, audit = _MemoryBudget(), _MemoryAudit()
    gw = _make_gateway(transport, budget, audit)
    with pytest.raises(httpx.HTTPStatusError):
        list(gw.stream_text(
            task_profile="chat_fast", messages=[{"role": "user", "content": "hi"}],
            requested_tier="egypt_sovereign", tenant_id="t-1",
        ))
    assert transport.calls == 1
    assert sleeps == []
    assert budget.reserved == 1
    assert budget.settled == 1
    assert audit.actions.count("chat.provider_failed:HTTP_429") == 1


def test_app_version_is_133():
    import re

    app_py = (BACKEND / "app.py").read_text(encoding="utf-8")
    ver_match = re.search(r'version="(\d+\.\d+\.\d+)"', app_py)
    assert ver_match is not None and ver_match.group(1) == "1.3.3"
