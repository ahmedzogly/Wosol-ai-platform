"""WP-5 offline unit tests for NumberGateStream, SSE abort, and fail-closed Redis limiter."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from agents.graph import NumericVerificationError, SovereignAgent  # noqa: E402
from audit.hash_chain import HashChainedLedger  # noqa: E402
from common.tenant_rate_limit import TenantRateLimiter  # noqa: E402
from rag.acl import ACLPolicy, AclContext  # noqa: E402
from verification.number_gate import NumberGateStream, StreamNumberViolation  # noqa: E402


class _Hit:
    def __init__(self, snippet: str, filename: str = "عقد.txt", page: int = 1) -> None:
        self.snippet = snippet
        self.filename = filename
        self.page = page
        self.score = 0.92


CHUNKS = ["البند السابع: جزاء مالي 1.5% أسبوعياً بحد أقصى 10% من قيمة التعاقد 2,400,000 ج.م."]


def _stream_through_gate(chunks: list[str], *, tool_outputs=(), retrieved=CHUNKS) -> str:
    gate = NumberGateStream(tool_outputs=tool_outputs, retrieved_chunks=retrieved)
    out: list[str] = []
    for part in chunks:
        safe = gate.push(part)
        if safe:
            out.append(safe)
    tail = gate.flush()
    if tail:
        out.append(tail)
    return "".join(out)


def test_non_numeric_arabic_text_emits_immediately():
    gate = NumberGateStream(retrieved_chunks=CHUNKS)
    assert gate.push("وفق البند ") == "وفق البند "
    assert gate.push("السابع من العقد.") == "السابع من العقد."
    assert gate.flush() == ""


def test_grounded_latin_and_arabic_indic_numbers_pass_preserving_original():
    latin_result = _stream_through_gate(
        ["الجزاء ", "1", ".", "5", "% أسبوعياً من ", "2,", "400,", "000 ", "ج.", "م", "، أي ", "48,", "000", ".00 ج.م."],
        tool_outputs=["48000.00"],
    )
    assert "1.5%" in latin_result
    assert "2,400,000 ج.م" in latin_result
    assert "48,000.00 ج.م" in latin_result

    arabic_result = _stream_through_gate(
        ["الجزاء ", "١٫٥٪", " من ", "٢٬٤٠٠٬٠٠٠ ", "ج.م، أي ", "٤٨٬٠٠٠٫٠٠ ", "ج.م."],
        tool_outputs=["48000.00"],
    )
    assert "١٫٥٪" in arabic_result
    assert "٢٬٤٠٠٬٠٠٠ ج.م" in arabic_result
    assert "٤٨٬٠٠٠٫٠٠ ج.م" in arabic_result


def test_unit_mismatch_is_blocked_with_zero_leakage():
    gate = NumberGateStream(retrieved_chunks=["النسبة 14% سنوياً."])
    emitted: list[str] = []
    with pytest.raises(StreamNumberViolation):
        for ch in "النسبة 14 جنيه سنوياً.":
            safe = gate.push(ch)
            if safe:
                emitted.append(safe)
        gate.flush()
    joined = "".join(emitted)
    assert "14" not in joined
    assert "جنيه" not in joined


@pytest.mark.parametrize("chunks", [
    ["الغرامة ", "9", "9", "9", ",", "9", "9", "9", " ج.م وفق البند."],
    ["الغرامة المستحقة هي ", "7", "6", "5", ",", "4", "3", "2"],
    ["القيمة ", "١", "٢", "٣", "٤", "٥", " ج.م."],
])
def test_hallucinated_number_middle_or_end_has_zero_leakage(chunks):
    gate = NumberGateStream(tool_outputs=["48000.00"], retrieved_chunks=CHUNKS)
    emitted: list[str] = []
    with pytest.raises(StreamNumberViolation):
        for ch in chunks:
            safe = gate.push(ch)
            if safe:
                emitted.append(safe)
        gate.flush()
    joined = "".join(emitted)
    for forbidden in ("999", "999,999", "765", "765,432", "12345", "١٢٣٤٥", "9", "7", "١"):
        assert forbidden not in joined, f"leaked {forbidden!r} in {joined!r}"


def test_structural_refs_and_dates_pass():
    text = _stream_through_gate(
        ["1. كما ورد في ", "[1]", " و", "[1,2]", " بتاريخ ", "2026-12-20", " ملف DOC-LEG-2025-01.txt."]
    )
    assert "[1]" in text
    assert "[1,2]" in text
    assert "2026-12-20" in text
    assert "DOC-LEG-2025-01.txt" in text


def test_agent_streaming_aborts_on_hallucination_and_audits():
    class StreamNarrator:
        last_cost_egp = 0.01
        last_provider_id = None
        last_provider_slug = "mock-stream"
        last_sovereignty_tier = "air_gapped"
        last_model_name = "mock-model"

        def narrate_stream(self, **_kwargs):
            for chunk in ("الغرامة هي ", "888", ",888", " ج.م في البند."):
                yield chunk

    class StaticRetriever:
        def search(self, *_args, **_kwargs):
            return [_Hit(CHUNKS[0])]

    ledger = HashChainedLedger()
    agent = SovereignAgent(gateway=object(), retriever=StaticRetriever(),
                           audit=ledger, narrator=StreamNarrator())
    ctx = AclContext("11111111-1111-1111-1111-111111111111", "dept-legal", ("employee",), "u-1")
    events = list(agent.run(
        message="ما غرامة التأخير؟",
        ctx=ctx,
        policies=[ACLPolicy(resource_tag="public")],
        tenant_id="11111111-1111-1111-1111-111111111111",
        requested_tier="air_gapped",
    ))

    tokens = "".join(ev.data["text"] for ev in events if ev.type == "token")
    assert "888" not in tokens
    assert "8" not in tokens
    assert not any(ev.type == "done" for ev in events)
    error_ev = next(ev for ev in events if ev.type == "error")
    assert error_ev.data["code"] == NumericVerificationError.code
    actions = [row["action"] for row in ledger.to_rows()]
    assert "guardrail.numeric_violation" in actions
    assert "guardrail.numeric_rejected" in actions


def test_redis_rate_limiter_fails_closed_when_redis_unavailable():
    class BrokenRedis:
        def eval(self, *_args):
            raise ConnectionError("redis down")

    limiter = TenantRateLimiter(rate_per_second=10, burst=5, redis_client=BrokenRedis(), fail_open=False)
    assert limiter.allow("tenant-a") is False


def test_numbered_arabic_list_and_glued_pdf_chunks_pass_without_false_abort():
    glued_pdf_chunks = [
        "نسبة الضريبة14%.\nمراجعة الفواتير22,244.45 ج.م.\nسقف الاعتماد48,000 ج.م.",
        "لائحة مالية لعام ٢٠٢٦.",
    ]
    streamed = [
        "أهم الاستنتاجات:\n",
        "1", ".", " سقف الاعتماد ", "48,000", " ج.م لعام ", "2026", ".\n",
        "٢", ".", " مراجعة الفواتير التي تزيد على ", "٢٢٬٢٤٤٫٤٥", " ج.م.\n",
        "3", ")", " نسبة الضريبة ", "14", "%.\n",
        "4", "-", " اللائحة سارية لعام ", "٢٠٢٦", ".",
    ]
    result = _stream_through_gate(streamed, retrieved=glued_pdf_chunks)
    assert "1. سقف الاعتماد 48,000 ج.م لعام 2026." in result
    assert "٢. مراجعة الفواتير التي تزيد على ٢٢٬٢٤٤٫٤٥ ج.م." in result
    assert "3) نسبة الضريبة 14%." in result
    assert "4- اللائحة سارية لعام ٢٠٢٦." in result


@pytest.mark.parametrize("parts,forbidden", [
    (["1. ارتفعت الإيرادات إلى ", "987", ",", "654", " ج.م."], ("987", "654", "9")),
    (["1. بند سليم\n", "3) الزيادة ", "123", ",", "456", " ج.م."], ("123", "456")),
    (["4- مصروف غير مسند ", "555", " ج.م."], ("555",)),
    (["25. بند برقم غير مسموح به."], ("25",)),
    (["1-2 مليون ج.م."], ("1-2", "2")),
])
def test_hallucinated_number_inside_numbered_list_aborts_with_zero_leakage(parts, forbidden):
    gate = NumberGateStream(retrieved_chunks=CHUNKS)
    emitted: list[str] = []
    with pytest.raises(StreamNumberViolation):
        for part in parts:
            safe = gate.push(part)
            if safe:
                emitted.append(safe)
        gate.flush()
    joined = "".join(emitted)
    for bad in forbidden:
        assert bad not in joined, f"leaked {bad!r} in {joined!r}"


def test_bold_markdown_numbered_list_passes_and_hallucination_blocks():
    chunks = ["سقف الاعتماد 48,000 ج.م.", "نسبة الضريبة 14%."]
    ok_text = _stream_through_gate(
        ["**", "1", ".", "**", " سقف الاعتماد ", "48,000", " ج.م.\n", "**", "2", ".", "**", " نسبة الضريبة ", "14", "%."],
        retrieved=chunks,
    )
    assert "**1.** سقف الاعتماد 48,000 ج.م." in ok_text
    assert "**2.** نسبة الضريبة 14%." in ok_text

    gate = NumberGateStream(retrieved_chunks=chunks)
    emitted: list[str] = []
    with pytest.raises(StreamNumberViolation):
        for part in ["**1.** ارتفعت الإيرادات إلى ", "987", ",", "654", " ج.م."]:
            safe = gate.push(part)
            if safe:
                emitted.append(safe)
        gate.flush()
    joined = "".join(emitted)
    for bad in ("987", "654", "9"):
        assert bad not in joined, f"leaked {bad!r} in {joined!r}"


def test_numeric_guardrail_logs_stage_and_rejected_tokens_without_doc_text(caplog):
    import logging

    class StreamNarrator:
        last_cost_egp = 0.01
        last_provider_id = None
        last_provider_slug = "mock-stream"
        last_sovereignty_tier = "air_gapped"
        last_model_name = "mock-model"

        def narrate_stream(self, **_kwargs):
            for chunk in ("الغرامة هي ", "888", ",888", " ج.م في البند."):
                yield chunk

    class StaticRetriever:
        def search(self, *_args, **_kwargs):
            return [_Hit(CHUNKS[0])]

    ledger = HashChainedLedger()
    agent = SovereignAgent(gateway=object(), retriever=StaticRetriever(),
                           audit=ledger, narrator=StreamNarrator())
    ctx = AclContext("11111111-1111-1111-1111-111111111111", "dept-legal", ("employee",), "u-1")
    with caplog.at_level(logging.WARNING, logger="agents.graph"):
        events = list(agent.run(
            message="ما غرامة التأخير؟",
            ctx=ctx,
            policies=[ACLPolicy(resource_tag="public")],
            tenant_id="11111111-1111-1111-1111-111111111111",
            requested_tier="air_gapped",
        ))
    assert any(ev.type == "error" and ev.data["code"] == NumericVerificationError.code for ev in events)
    assert "stream_gate" in caplog.text
    assert "888,888" in caplog.text
    assert "البند السابع" not in caplog.text
    assert "2,400,000" not in caplog.text
