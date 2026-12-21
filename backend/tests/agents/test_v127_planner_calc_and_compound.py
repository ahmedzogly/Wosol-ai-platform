"""v1.2.7 Red->Green tests: clipped fiscal years, Arabic keyword boundaries, safe CalcError
handling without raw English Python errors, and compound retrieval + deterministic calc.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from agents.graph import (  # noqa: E402
    CALC,
    GENERAL,
    MONEY,
    SovereignAgent,
    format_calc_error_ar,
    plan,
)
from agents.tools.calc import CalcError  # noqa: E402
from audit.hash_chain import HashChainedLedger  # noqa: E402
from rag.acl import ACLPolicy, AclContext  # noqa: E402
from rag.ports import ScoredChunk  # noqa: E402
from verification.number_gate import NumberGateStream, StreamNumberViolation  # noqa: E402
from verification.numeric_verifier import NumericVerifier  # noqa: E402


RETRIEVAL_PRESERVED_V127 = [
    ("026 / 2025 خالل العام المالي معدل نمو سنوي بلغ كم حقق قطاع الكهرباء", MONEY),
    ("كم حقق قطاع الكهرباء في العام المالي 26/2025؟", MONEY),
    ("نمو الاقتصاد في 2025 / 026 خلال الربع الرابع", GENERAL),
    ("مقارنة أداء 25/26 بالمقارنة مع 24/25", None),
    # Word-boundary collisions discovered in v1.2.7 matrix:
    ("ما هو رمز السلسلة والمدى المقبول لمؤشر overall_balance_pct_gdp الرصيد الكلي كنسبة من الناتج المحلي الإجمالي؟", MONEY),
    ("ما تفاصيل حساب المعاملات الجارية في ميزان المدفوعات؟", GENERAL),
    ("ما أداء المجموعات السلعية في الربع الأول؟", GENERAL),
]


@pytest.mark.parametrize("query,expected_intent", RETRIEVAL_PRESERVED_V127)
def test_clipped_years_and_arabic_substrings_preserve_retrieval(query: str, expected_intent: str | None):
    result = plan(query)
    assert result.needs_retrieval is True, (query, result)
    assert result.needs_calc is False, (query, result)
    assert result.calc_expression is None, (query, result)
    if expected_intent is not None:
        assert result.intent == expected_intent, (query, result)


def test_explicit_invalid_calc_returns_arabic_message_without_python_syntax_error():
    ledger = HashChainedLedger()
    agent = SovereignAgent(gateway=object(), retriever=None, audit=ledger, narrator=None)  # type: ignore[arg-type]
    ctx = AclContext("t-1", "dept-finance", ("dept_admin",), "u-fin")
    events = list(
        agent.run(
            message="احسب 026 / 2025",
            ctx=ctx,
            policies=[ACLPolicy("finance:2026", ("dept_admin",), dept_id="dept-finance")],
            tenant_id="t-1",
            requested_tier="egypt_sovereign",
        )
    )
    err = next(e.data for e in events if e.type == "error")
    assert err["code"] == "CALC_REJECTED"
    msg = err["message"]
    assert "leading zeros" not in msg.lower()
    assert "syntax error" not in msg.lower()
    assert "0o prefix" not in msg.lower()
    assert "octal" not in msg.lower()
    assert any("\u0600" <= ch <= "\u06ff" for ch in msg)

    assert "leading zeros" not in format_calc_error_ar(CalcError("syntax error: leading zeros in decimal integer literals")).lower()
    assert "division by zero" not in format_calc_error_ar(CalcError("division by zero")).lower()


def test_agent_falls_back_to_rag_if_non_explicit_calc_fails(monkeypatch):
    import agents.graph as graph_mod

    # Simulate heuristic calc expression slipping into plan without explicit_calc intent.
    fake_plan = graph_mod.AgentPlan(
        intent=MONEY,
        needs_retrieval=False,
        needs_calc=True,
        calc_expression="026 / 2025",
        explicit_calc=False,
    )
    monkeypatch.setattr(graph_mod, "plan", lambda *_a, **_kw: fake_plan)

    calls: list[str] = []

    class _SpyRetriever:
        def search(self, q, *, ctx, policies, top_k=6):
            calls.append(q)
            return [
                ScoredChunk(
                    chunk_id="c-13",
                    document_id="d-exec",
                    filename="الملخص التنفيذي.pdf",
                    page=5,
                    section_path="صفحة 5",
                    snippet="حقق قطاع الكهرباء معدل نمو سنوي بلغ 5.3% خلال العام المالي 2025/2026.",
                    dense_score=0.74,
                    sparse_score=0.60,
                    acl_tags=("finance:2026",),
                )
            ]

    class _SpyNarrator:
        last_cost_egp = 0.0
        last_provider_id = None
        last_provider_slug = None
        last_sovereignty_tier = "egypt_sovereign"
        last_model_name = "mock"

        def narrate_stream(self, **_kw):
            yield "حقق قطاع الكهرباء معدل نمو سنوي بلغ 5.3% خلال العام المالي 2025/2026 [1]."

    ledger = HashChainedLedger()
    agent = SovereignAgent(gateway=object(), retriever=_SpyRetriever(), audit=ledger, narrator=_SpyNarrator())  # type: ignore[arg-type]
    events = list(
        agent.run(
            message="026 / 2025 خالل العام المالي معدل نمو سنوي بلغ كم حقق قطاع الكهرباء",
            ctx=AclContext("t-1", "dept-finance", ("dept_admin",), "u-fin"),
            policies=[ACLPolicy("finance:2026", ("dept_admin",), dept_id="dept-finance")],
            tenant_id="t-1",
            requested_tier="egypt_sovereign",
        )
    )
    assert calls
    assert not any(e.type == "error" for e in events)
    done = next(e.data for e in events if e.type == "done")
    assert "5.3%" in done["answer"]


def test_compound_query_with_document_ref_and_prose_numbers_runs_both_rag_and_calc():
    query = "احسب الفرق بين نمو المحضرات الغذائية 29.9% والملابس الجاهزة 24.8% وفقاً للملخص التنفيذي"
    p = plan(query)
    assert p.intent != "summary"
    assert p.needs_retrieval is True
    assert p.needs_calc is True
    assert p.calc_expression == "abs(29.9 - 24.8)"

    page11 = (
        "فقد نمت السلع تامة الصنع مثل الملابس الجاهزة (24.8% )والمحضرات الغذائية المصنعة (29.9%) "
        "وكذلك حققت السلع نصف المصنعة نمواً قوياً بلغ (21.4%)."
    )

    class _SpyRetriever:
        def search(self, q, *, ctx, policies, top_k=6):
            return [
                ScoredChunk(
                    chunk_id="c-26",
                    document_id="d-exec",
                    filename="الملخص التنفيذي.pdf",
                    page=11,
                    section_path="صفحة 11",
                    snippet=page11,
                    dense_score=0.65,
                    sparse_score=0.55,
                    acl_tags=("finance:2026",),
                )
            ]

    class _SpyNarrator:
        last_cost_egp = 0.0
        last_provider_id = None
        last_provider_slug = None
        last_sovereignty_tier = "egypt_sovereign"
        last_model_name = "mock"

        def narrate_stream(self, **kw):
            assert kw["tool_values"].get("calc") == "5.10"
            yield "الفرق بين 29.9% و24.8% هو 5.1% [1]."

    agent = SovereignAgent(gateway=object(), retriever=_SpyRetriever(), audit=HashChainedLedger(), narrator=_SpyNarrator())  # type: ignore[arg-type]
    events = list(
        agent.run(
            message=query,
            ctx=AclContext("t-1", "dept-finance", ("dept_admin",), "u-fin"),
            policies=[ACLPolicy("finance:2026", ("dept_admin",), dept_id="dept-finance")],
            tenant_id="t-1",
            requested_tier="egypt_sovereign",
        )
    )
    tool_results = [e.data for e in events if e.type == "tool_result"]
    assert any(t.get("tool") == "retrieval" for t in tool_results)
    assert any(t.get("tool") == "calc" and t.get("value") == "5.10" for t in tool_results)
    assert not any(e.type == "error" for e in events)


def test_compound_query_without_inline_numbers_binds_doc_values_for_calc():
    query = "احسب الفرق بين معدل نمو المحضرات الغذائية المصنعة والملابس الجاهزة في الربع الأول من العام المالي 2025/2026؟"
    p = plan(query)
    assert p.needs_retrieval is True
    assert p.needs_calc is True
    assert p.calc_expression is None

    page11 = (
        "سجل الربع الأول من العام المالي 2025/2026 أداءً قوياً عبر المجموعات السلعية؛ "
        "فقد نمت السلع تامة الصنع مثل الملابس الجاهزة (24.8% )والمحضرات الغذائية المصنعة (29.9%) "
        "وكذلك حققت السلع نصف المصنعة نمواً قوياً بلغ (21.4%)."
    )

    class _SpyRetriever:
        def search(self, q, *, ctx, policies, top_k=6):
            return [
                ScoredChunk(
                    chunk_id="c-26",
                    document_id="d-exec",
                    filename="الملخص التنفيذي.pdf",
                    page=11,
                    section_path="صفحة 11",
                    snippet=page11,
                    dense_score=0.65,
                    sparse_score=0.55,
                    acl_tags=("finance:2026",),
                )
            ]

    class _SpyNarrator:
        last_cost_egp = 0.0
        last_provider_id = None
        last_provider_slug = None
        last_sovereignty_tier = "egypt_sovereign"
        last_model_name = "mock"

        def narrate_stream(self, **kw):
            assert kw["tool_values"].get("calc") == "5.10"
            yield "بلغ الفرق بين نمو المحضرات الغذائية المصنعة (29.9%) والملابس الجاهزة (24.8%) نحو 5.1% [1]."

    agent = SovereignAgent(gateway=object(), retriever=_SpyRetriever(), audit=HashChainedLedger(), narrator=_SpyNarrator())  # type: ignore[arg-type]
    events = list(
        agent.run(
            message=query,
            ctx=AclContext("t-1", "dept-finance", ("dept_admin",), "u-fin"),
            policies=[ACLPolicy("finance:2026", ("dept_admin",), dept_id="dept-finance")],
            tenant_id="t-1",
            requested_tier="egypt_sovereign",
        )
    )
    tool_results = [e.data for e in events if e.type == "tool_result"]
    assert any(t.get("tool") == "calc" and t.get("value") == "5.10" for t in tool_results)
    assert any(e.type == "done" for e in events)

    # Hallucinated derived number must still be blocked by NumericVerifier & NumberGateStream.
    assert not NumericVerifier().verify("الفرق هو 5.9%.", tool_outputs=["5.10"], retrieved_chunks=[page11]).ok
    with pytest.raises(StreamNumberViolation):
        g = NumberGateStream(tool_outputs=["5.10"], retrieved_chunks=[page11])
        g.push("الفرق هو 5.9%.")
        g.flush()


def test_compound_vat_query_binds_audit_sample_amount():
    query = "كم قيمة ضريبة القيمة المضافة 14% على مبلغ مراجعة الفواتير في عينة المراجعة؟"
    audit_chunk = (
        "اللائحة المالية: لا يعتمد مصروف يتجاوز 48,000 ج.م دون موافقة المدير المالي\n"
        "تُراجع الفواتير التي تزيد على 22,244.45 ج.م شهرياً.\n"
        "نسبة الضريبة14%.\n"
        "سقف الاعتماد48,000 ج.م\n"
        "مراجعة الفواتير22,244.45 ج.م\n"
        "نسبة الضريبة14%"
    )
    p = plan(query)
    assert p.needs_retrieval is True
    assert p.needs_calc is True

    class _SpyRetriever:
        def search(self, q, *, ctx, policies, top_k=6):
            return [
                ScoredChunk(
                    chunk_id="c-a",
                    document_id="d-a",
                    filename="tmp_audit_sample.pdf",
                    page=1,
                    section_path="صفحة 1",
                    snippet=audit_chunk,
                    dense_score=0.55,
                    sparse_score=0.55,
                    acl_tags=("finance:2026",),
                )
            ]

    class _SpyNarrator:
        last_cost_egp = 0.0
        last_provider_id = None
        last_provider_slug = None
        last_sovereignty_tier = "egypt_sovereign"
        last_model_name = "mock"

        def narrate_stream(self, **kw):
            assert kw["tool_values"].get("calc") == "3114.22"
            yield "قيمة ضريبة القيمة المضافة 14% على 22,244.45 ج.م هي 3,114.22 ج.م [1]."

    agent = SovereignAgent(gateway=object(), retriever=_SpyRetriever(), audit=HashChainedLedger(), narrator=_SpyNarrator())  # type: ignore[arg-type]
    events = list(
        agent.run(
            message=query,
            ctx=AclContext("t-1", "dept-finance", ("dept_admin",), "u-fin"),
            policies=[ACLPolicy("finance:2026", ("dept_admin",), dept_id="dept-finance")],
            tenant_id="t-1",
            requested_tier="egypt_sovereign",
        )
    )
    tool_results = [e.data for e in events if e.type == "tool_result"]
    assert any(t.get("tool") == "calc" and t.get("value") == "3114.22" for t in tool_results)
    assert any(e.type == "done" for e in events)
