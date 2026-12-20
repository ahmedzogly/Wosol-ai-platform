"""AC-3 تكامل: إعادة التوليد مرة واحدة ثم السقوط الآمن + تسجيل الحدث في سجل التدقيق."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from agents.graph import NumericVerificationError, SovereignAgent, plan  # noqa: E402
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


def test_hallucinated_number_is_rejected_after_one_call():
    narrator = ScriptedNarrator([
        "الغرامة 999,999 ج.م.",                      # مخترع
        "الغرامة 48,000.00 ج.م وفق البند [1].",       # لا يُطلب استدعاء ثانٍ
    ])
    agent, ledger = _agent(narrator)
    with pytest.raises(NumericVerificationError, match="استدعاء واحد"):
        agent.compose(message="ما الغرامة؟", p=plan("غرامة"), hits=HITS,
                      tool_values={"calc": "48000.00"}, tenant_id=TENANT,
                      requested_tier="air_gapped")
    assert len(narrator.calls) == 1
    actions = [r["action"] for r in ledger.to_rows()]
    assert actions.count("guardrail.numeric_violation") == 1
    assert "guardrail.numeric_rejected" in actions
    assert "guardrail.numeric_fallback" not in actions


def test_numeric_violation_fails_closed_without_a_second_call():
    narrator = ScriptedNarrator(["الغرامة 999,999 ج.م.", "الغرامة 888,888 ج.م."])
    agent, ledger = _agent(narrator)
    with pytest.raises(NumericVerificationError, match="استدعاء واحد"):
        agent.compose(message="ما الغرامة؟", p=plan("غرامة"), hits=HITS,
                      tool_values={"calc": "48000.00"}, tenant_id=TENANT,
                      requested_tier="air_gapped")
    assert len(narrator.calls) == 1
    actions = [r["action"] for r in ledger.to_rows()]
    assert actions.count("guardrail.numeric_violation") == 1
    assert "guardrail.numeric_rejected" in actions
    assert "guardrail.numeric_fallback" not in actions


def test_no_narrator_fails_loud_without_deterministic_composer():
    agent, _ = _agent(narrator=None)
    with pytest.raises(RuntimeError, match="لا يوجد مزوّد سرد مهيأ"):
        agent.compose(message="ما الغرامة؟", p=plan("غرامة"), hits=HITS,
                      tool_values={"calc": "48000.00"}, tenant_id=TENANT,
                      requested_tier="air_gapped")


def test_zero_ungrounded_numbers_reach_user_across_many_attempts():
    """معدل تسلل الأرقام غير المسندة = 0% (عينات متعددة من نموذج سيئ)."""
    bad_answers = ["الغرامة 1,234,567 ج.م.", "المبلغ 765,432 ج.م.", "القيمة 111,111 ج.م."]
    for ans in bad_answers:
        agent, ledger = _agent(ScriptedNarrator([ans, ans]))
        with pytest.raises(NumericVerificationError):
            agent.compose(message="ما الغرامة؟", p=plan("غرامة"), hits=HITS,
                          tool_values={"calc": "48000.00"}, tenant_id=TENANT,
                          requested_tier="air_gapped")
        assert len(agent.narrator.calls) == 1
        actions = [r["action"] for r in ledger.to_rows()]
        assert actions.count("guardrail.numeric_violation") == 1
        assert "guardrail.numeric_rejected" in actions
        assert "guardrail.numeric_fallback" not in actions


def test_failure_audit_uses_the_effective_requested_tier():
    from rag.acl import ACLPolicy, AclContext

    class CapturingAudit:
        def __init__(self):
            self.entries = []

        def append(self, **fields):
            self.entries.append(fields)

    class EmptyRetriever:
        def search(self, *_args, **_kwargs):
            return []

    class BrokenRetriever:
        class Embedder:
            model_id = "embeddinggemma-300m"

        embedder = Embedder()

        def search(self, *_args, **_kwargs):
            raise TimeoutError("internal timeout detail")

    ctx = AclContext(TENANT, "dept-finance", ("employee", "dept_admin"), "u-fin")
    policy = [ACLPolicy(resource_tag="finance:2026", allow_roles=("dept_admin",),
                        dept_id="dept-finance")]
    for retriever, action in (
        (EmptyRetriever(), "chat.no_context.pre_retrieval_acl"),
        (BrokenRetriever(), "chat.retrieval_failed"),
    ):
        audit = CapturingAudit()
        agent = SovereignAgent(gateway=StubGateway(), retriever=retriever,
                               audit=audit, narrator=None)
        events = list(agent.run(message="ما السياسة؟", ctx=ctx, policies=policy,
                                tenant_id=TENANT, requested_tier="egypt_sovereign"))
        assert next(event for event in events if event.type == "error")
        record = next(entry for entry in audit.entries if entry["action"] == action)
        assert record["sovereignty_tier"] == "egypt_sovereign"


def test_run_calls_llm_once_and_propagates_real_cost():
    """SovereignAgent.run لا يكرر استدعاء المزوّد ويمرّر last_cost_egp إلى done وسجل التدقيق."""
    from agents.narrator import GatewayNarrator
    from rag.acl import ACLPolicy, AclContext

    class CountingGateway:
        def __init__(self):
            self.complete_calls = 0
            self.complete_text_calls = 0

        def complete(self, **kwargs):
            self.complete_calls += 1
            return {"text": "probe", "cost_egp": 9.99}

        def complete_text(self, *, task_profile, messages, requested_tier,
                          tenant_id=None, max_tokens=700, temperature=0.1):
            self.complete_text_calls += 1
            return {
                "text": "الجزاء 1.5% أسبوعياً من 2,400,000 ج.م [1].",
                "provider_id": "prov-real",
                "provider_slug": "sovereign-eg",
                "sovereignty_tier": "egypt_sovereign",
                "cost_egp": 0.0425,
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
                "latency_ms": 15,
                "model": "Qwen3.8-27B-FP8",
            }

    class StaticRetriever:
        def search(self, query, *, ctx, policies, top_k=8):
            return HITS

    class CapturingAudit:
        def __init__(self):
            self.entries = []

        def append(self, **fields):
            self.entries.append(fields)

    gw = CountingGateway()
    audit = CapturingAudit()
    narrator = GatewayNarrator(gateway=gw)
    agent = SovereignAgent(gateway=gw, retriever=StaticRetriever(), audit=audit, narrator=narrator)

    ctx = AclContext(tenant_id=TENANT, dept_id="dept-legal", roles=("employee",), user_id="u-1")
    events = list(agent.run(
        message="ما هي غرامة التأخير؟",
        ctx=ctx,
        policies=[ACLPolicy(resource_tag="public")],
        tenant_id=TENANT,
        requested_tier="egypt_sovereign",
    ))

    assert gw.complete_calls == 0
    assert gw.complete_text_calls == 1
    done = next(e.data for e in events if e.type == "done")
    assert done["cost_egp"] == pytest.approx(0.0425)
    assert done["provider"] == "sovereign-eg"
    assert done["sovereignty_tier"] == "egypt_sovereign"
    assert len(audit.entries) == 1
    assert audit.entries[0]["action"] == "chat.turn.completed"
    assert audit.entries[0]["cost_egp"] == 0.0
