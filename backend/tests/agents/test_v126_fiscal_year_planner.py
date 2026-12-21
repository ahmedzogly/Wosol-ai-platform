"""v1.2.6 Red->Green tests: do not treat fiscal years, dates, or doc refs as calc expressions."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from agents.graph import CALC, CONTRACT, GENERAL, MONEY, SovereignAgent, plan  # noqa: E402
from audit.hash_chain import HashChainedLedger  # noqa: E402
from rag.acl import ACLPolicy, AclContext  # noqa: E402
from rag.ports import ScoredChunk  # noqa: E402


RETRIEVAL_PRESERVED_CASES = [
    ("كم حقق ميزان المدفوعات في العام المالي 2026/2025 فائضا كليا؟", MONEY),
    ("كم بلغ العجز الكلي في العام المالي 2025/2026؟", MONEY),
    ("ما إجمالي الإيرادات في السنة المالية ٢٠٢٥/٢٠٢٦؟", MONEY),
    ("ما معدل النمو خلال الفترة 2025-2026؟", GENERAL),
    ("ما هو الفائض المالي في عام 2026/27؟", MONEY),
    ("ما هو الفائض في FY 2025/2026؟", GENERAL),
    ("ما هو قرار رئيس مجلس الوزراء رقم 12/2025؟", GENERAL),
    ("ما نص المادة 3/4 من العقد المالي؟", CONTRACT),
    ("كم بلغ صافي الاحتياطي في 21/12/2026؟", GENERAL),
    ("ما مبلغ الصرف المعتمد بتاريخ 2026-12-21؟", MONEY),
]


@pytest.mark.parametrize("query,expected_intent", RETRIEVAL_PRESERVED_CASES)
def test_fiscal_years_dates_and_refs_preserve_rag_retrieval(query: str, expected_intent: str):
    result = plan(query)
    assert result.intent == expected_intent, (query, result)
    assert result.needs_retrieval is True, f"retrieval was skipped for: {query!r} -> {result}"
    assert result.needs_calc is False, f"unexpected calc for: {query!r} -> {result}"
    assert result.calc_expression is None


EXPLICIT_CALC_CASES = [
    ("احسب 2026 / 2025", CALC, "2026 / 2025"),
    ("احسب 2026 - 2025", CALC, "2026 - 2025"),
    ("ما ناتج 2026 ÷ 2025؟", CALC, "2026 / 2025"),
    ("2026 ÷ 2025", CALC, "2026 / 2025"),
    ("احسب 100000 * 0.14", CALC, "100000 * 0.14"),
    ("اجمع 50000 + 75000 جنيه مصري", MONEY, "50000 + 75000"),
    ("12500000*0.14", CALC, "12500000*0.14"),
    ("ما قيمة 100 / 4؟", CALC, "100 / 4"),
]


@pytest.mark.parametrize("query,expected_intent,expected_expr", EXPLICIT_CALC_CASES)
def test_explicit_arithmetic_still_uses_calc_tool(query: str, expected_intent: str, expected_expr: str):
    result = plan(query)
    assert result.intent == expected_intent, (query, result)
    assert result.needs_calc is True
    assert result.needs_retrieval is False
    assert result.calc_expression == expected_expr


def test_explicit_calc_ignores_fiscal_year_and_extracts_real_expression():
    result = plan("احسب إجمالي الضريبة في العام المالي 2025/2026 على مبلغ 50000 * 0.14")
    assert result.needs_calc is True
    assert result.needs_retrieval is False
    assert result.calc_expression == "50000 * 0.14"


def test_agent_retrieves_finance_chunks_for_fiscal_year_question_without_calling_calc():
    query = "كم حقق ميزان المدفوعات في العام المالي 2026/2025 فائضا كليا؟"
    calls: list[str] = []

    class _SpyRetriever:
        def search(self, q, *, ctx, policies, top_k=6):
            calls.append(q)
            return [
                ScoredChunk(
                    chunk_id="c-50",
                    document_id="5d925218-eabc-4c45-a8e5-902efcdebcd9",
                    filename="الملخص التنفيذي.pdf",
                    page=23,
                    section_path="صفحة 23",
                    snippet=(
                        "تحول ميزان المدفوعات إلى تحقيق فائضاً كلياً بلغ نحو 2.8 مليار دولار "
                        "خلال العام المالي 2025/2026."
                    ),
                    dense_score=0.82,
                    sparse_score=0.54,
                    acl_tags=("finance:2026",),
                )
            ]

    class _SpyNarrator:
        last_cost_egp = 0.0
        last_provider_id = None
        last_provider_slug = None
        last_sovereignty_tier = "egypt_sovereign"
        last_model_name = "mock-model"

        def narrate_stream(self, **_kw):
            yield "حقق ميزان المدفوعات فائضاً كلياً بلغ نحو 2.8 مليار دولار في العام المالي 2025/2026 [1]."

    ledger = HashChainedLedger()
    agent = SovereignAgent(
        gateway=object(),  # type: ignore[arg-type]
        retriever=_SpyRetriever(),
        audit=ledger,
        narrator=_SpyNarrator(),
    )
    ctx = AclContext("t-1", "dept-finance", ("dept_admin",), "u-fin")
    policies = [ACLPolicy("finance:2026", ("dept_admin", "tenant_admin"), dept_id="dept-finance")]
    events = list(
        agent.run(
            message=query,
            ctx=ctx,
            policies=policies,
            tenant_id="t-1",
            requested_tier="egypt_sovereign",
            top_k=6,
        )
    )
    assert calls == [query]
    tool_results = [e.data for e in events if e.type == "tool_result"]
    assert {"tool": "retrieval", "count": 1} in tool_results
    assert not any(t.get("tool") == "calc" for t in tool_results)
    citations = [e.data for e in events if e.type == "citation"]
    assert len(citations) == 1
    assert citations[0]["filename"] == "الملخص التنفيذي.pdf"
    assert citations[0]["page"] == 23
    done = next(e.data for e in events if e.type == "done")
    assert "2.8" in done["answer"]
