"""WP-5: التتبّع معطّل افتراضياً، لا PII/مفاتيح، وفشل التتبّع لا يُسقط الطلب."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from observability.tracing import Tracer  # noqa: E402


def test_disabled_without_keys():
    assert Tracer.from_env({}).enabled is False
    assert Tracer.from_env({"LANGFUSE_PUBLIC_KEY": "pk"}).enabled is False
    assert Tracer.from_env({"LANGFUSE_PUBLIC_KEY": "pk",
                            "LANGFUSE_SECRET_KEY": "sk"}).enabled is True


def test_span_records_latency_and_success():
    t = Tracer()
    with t.span("retrieval", top_k=6):
        pass
    ev = t.buffer[-1]
    assert ev.name == "retrieval" and ev.metadata["ok"] is True
    assert ev.latency_ms >= 0


def test_span_marks_errors_without_swallowing():
    t = Tracer()
    try:
        with t.span("boom"):
            raise ValueError("x")
    except ValueError:
        pass
    ev = t.buffer[-1]
    assert ev.metadata["ok"] is False and ev.metadata["error"] == "ValueError"


def test_pii_is_redacted_before_emission():
    t = Tracer()
    t.event("chat", question="رقمي 01012345678 وبريدي ahmed@example.com")
    payload = str(t.buffer[-1].metadata)
    assert "01012345678" not in payload
    assert "ahmed@example.com" not in payload


def test_secrets_are_scrubbed():
    t = Tracer()
    t.event("call", authorization="Bearer abcdef1234567890", key="sk-live-ABCDEF123456")
    payload = str(t.buffer[-1].metadata)
    assert "abcdef1234567890" not in payload and "ABCDEF123456" not in payload


def test_sink_failure_is_swallowed():
    def bad_sink(_ev):
        raise RuntimeError("langfuse down")

    t = Tracer(sink=bad_sink, enabled=True)
    t.event("chat")            # لا استثناء
    assert t.buffer
