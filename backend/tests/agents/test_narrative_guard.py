"""AC-3 تكامل: إعادة التوليد مرة واحدة ثم السقوط الآمن + تسجيل الحدث في سجل التدقيق."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from agents.graph import SovereignAgent, plan  # noqa: E402
from audit.hash_chain import HashChainedLedger  # noqa: E402

TENANT = "11111111-1111-1111-1111-111111111111"


class Hit:
    def __init__(self, snippet, filename="عقد.txt", page=1):
        self.snippet, self.filename, self.page, self.score = snippet, filename, page, 0.9


class StubGateway:
    """بوابة وهمية: تُرجع النص كما هو (لا نداء شبكة)."""

    def __init__(self):
        self.calls = []

    def complete(self, *, task_profile, messages, requested_tier, tenant_id=None,
                 max_tokens=512, temperature=0.2):
        self.calls.append(messages)
        return {"text": "قيمة العقد 2,400,000 ج.م.", "cost_egp": 0.02}


class ScriptedNarrator:
    """نموذج مُحاكى يعيد نصاً محدداً في كل محاولة."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def narrate(self, *, message, context_blocks, tool_values, task_profile, tenant_id,
                requested_tier, correction=""):
        self.calls.append(correction)
        idx = min(len(self.calls) - 1, len(self.answers) - 1)
        return self.answers[idx]


def _agent(narrator=None):
    ledger = HashChainedLedger()
    return SovereignAgent(gateway=StubGateway(), audit=ledger, narrator=narrator), ledger


HITS = [Hit("البند السابع: جزاء مالي 1.5% أسبوعياً بحد أقصى 10% من قيمة التعاقد 2,400,000 ج.م")]


def test_grounded_narrative_passes_first_attempt():
    agent, ledger = _agent(ScriptedNarrator([
        "الجزاء 1.5% أسبوعياً بحد أقصى 10% من 2,400,000 ج.م، أي 48,000.00 ج.م."
    ]))
    out = agent.compose(message="ما الغرامة؟", p=plan("غرامة"), hits=HITS,
                        tool_values={"calc": "48000.00"}, tenant_id=TENANT,
                        requested_tier="air_gapped")
    assert out.verified and not out.fallback_used and out.attempts == 1
    assert "48,000.00" in out.text


def test_hallucinated_number_is_regenerated_once_then_passes():
    narrator = ScriptedNarrator([
        "الغرامة 999,999 ج.م.",                      # مخترع
        "الغرامة 48,000.00 ج.م وفق البند [1].",       # مصحّح
    ])
    agent, ledger = _agent(narrator)
    out = agent.compose(message="ما الغرامة؟", p=plan("غرامة"), hits=HITS,
                        tool_values={"calc": "48000.00"}, tenant_id=TENANT,
                        requested_tier="air_gapped")
    assert out.attempts == 2 and out.verified and not out.fallback_used
    assert "999,999" not in out.text
    actions = [r["action"] for r in ledger.to_rows()]
    assert "guardrail.numeric_violation" in actions
    assert "guardrail.numeric_fallback" not in actions


def test_repeated_violation_triggers_safe_deterministic_fallback():
    narrator = ScriptedNarrator(["الغرامة 999,999 ج.م.", "الغرامة 888,888 ج.م."])
    agent, ledger = _agent(narrator)
    out = agent.compose(message="ما الغرامة؟", p=plan("غرامة"), hits=HITS,
                        tool_values={"calc": "48000.00"}, tenant_id=TENANT,
                        requested_tier="air_gapped")
    assert out.fallback_used is True
    assert out.mode == "deterministic_fallback"
    assert "999,999" not in out.text and "888,888" not in out.text
    assert "48000.00" in out.text or "48,000.00" in out.text
    actions = [r["action"] for r in ledger.to_rows()]
    assert actions.count("guardrail.numeric_violation") == 2
    assert "guardrail.numeric_fallback" in actions


def test_no_narrator_uses_deterministic_composer_only():
    agent, _ = _agent(narrator=None)
    out = agent.compose(message="ما الغرامة؟", p=plan("غرامة"), hits=HITS,
                        tool_values={"calc": "48000.00"}, tenant_id=TENANT,
                        requested_tier="air_gapped")
    assert out.mode == "deterministic" and out.verified
    assert "999" not in out.text


def test_zero_ungrounded_numbers_reach_user_across_many_attempts():
    """معدل تسلل الأرقام غير المسندة = 0% (عينات متعددة من نموذج سيئ)."""
    bad_answers = ["الغرامة 1,234,567 ج.م.", "المبلغ 765,432 ج.م.", "القيمة 111,111 ج.م."]
    for ans in bad_answers:
        agent, _ = _agent(ScriptedNarrator([ans, ans]))
        out = agent.compose(message="ما الغرامة؟", p=plan("غرامة"), hits=HITS,
                            tool_values={"calc": "48000.00"}, tenant_id=TENANT,
                            requested_tier="air_gapped")
        for bad in ("1,234,567", "765,432", "111,111"):
            assert bad not in out.text
