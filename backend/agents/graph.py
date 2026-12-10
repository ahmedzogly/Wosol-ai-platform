"""
backend/agents/graph.py  ·  Agent 04
====================================
تدفّق الوكيل: تخطيط → استرجاع → أدوات حتمية → صياغة، مع HITL وبثّ SSE.

قرارات ملزمة:
  • لا يستدعي أي مزوّد LLM مباشرة — فقط `GatewayPort` (تنفيذ Agent 02).
  • الأرقام لا تُكتب نصاً من النموذج أبداً: تُحسب بـ calc وتُدرَج من ناتج الأداة.
  • كل خطوة تُنتج حدثاً (event) قابلاً للبث إلى الواجهة.
  • أي إجراء خارجي (تصدير/بريد) يمرّ بـ HITL قبل التنفيذ.

التنفيذ الحالي Deterministic Planner: يحلل النية بقواعد عربية واضحة بدل الاعتماد على
النموذج في القرار (أمان أعلى وقابلية اختبار كاملة). تكامل LangGraph لاحقاً يُبقي نفس
العقد `AgentPlan`.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Iterator, Protocol, Sequence

from audit.hash_chain import payload_digest
from agents.pii import redact_for_llm, summarize_hits, find_pii
from .tools.calc import CalcError, calculate
from verification.numeric_verifier import NumericVerifier

# ------------------------------------------------------------------ حدود
class GatewayPort(Protocol):
    def complete(self, *, task_profile: str, messages: list[dict[str, str]],
                 requested_tier: str, tenant_id: str | None = None,
                 max_tokens: int = 512, temperature: float = 0.2) -> dict[str, Any]: ...


class RetrieverPort(Protocol):
    def search(self, query: str, *, ctx, policies, top_k: int = 8) -> Sequence[Any]: ...


class NarratorPort(Protocol):
    """طبقة السرد (Narrative LLM). أي تنفيذ يمرّ عبر Gateway فقط.

    العقد: يُعيد نصاً عربياً حراً. الأرقام فيه ستُفحص حتماً بـ NumericVerifier،
    ولا تُعرض للمستخدم قبل اجتياز الفحص.
    """

    def narrate(self, *, message: str, context_blocks: list[str], tool_values: dict[str, str],
                task_profile: str, tenant_id: str, requested_tier: str) -> str: ...


class AuditPort(Protocol):
    def append(self, **fields: Any) -> Any: ...


# ------------------------------------------------------------------ النية
CITIZEN_ID = "national_id"
MONEY = "money"
CONTRACT = "contract"
GENERAL = "general"
CALC = "calc"

_MONEY_WORDS = ("جنيه", "ج.م", "مبلغ", "راتب", "قسط", "ضريبة", "قيمة مضافة", "تكلفة", "إجمالي", "ميزانية")
# «كم» وحدها استفهام عددي لا طلب حساب: لا تُصنَّف حساباً إلا مع تعبير فعلي،
# وإلا فُقد الاسترجاع في أسئلة مثل «كم مدة الإجازة المرضية؟».
_CALC_WORDS = ("احسب", "ناتج", "ضرب", "قسمة", "نسبة", "معادلة")
_CONTRACT_WORDS = ("عقد", "مادة", "بند", "شرط", "غرامة", "تحكيم", "التزام")


@dataclass
class AgentPlan:
    intent: str
    needs_retrieval: bool
    needs_calc: bool
    calc_expression: str | None
    task_profile: str = "chat_fast"
    hits: list[Any] = field(default_factory=list)


def plan(message: str) -> AgentPlan:
    """تخطيط حتمي (deterministic) — لا يعتمد على النموذج في الأمان أو الحساب."""
    text = message.strip()
    is_money = any(w in text for w in _MONEY_WORDS)
    has_expr_pattern = bool(re.search(r"\d\s*[+\-*/]\s*\d", text))
    wants_calc = any(w in text for w in _CALC_WORDS) or has_expr_pattern
    is_contract = any(w in text for w in _CONTRACT_WORDS)
    expr = _extract_expression(text) if (wants_calc or is_money) else None

    # الأولوية: حساب صريح → مال → عقد → عام
    if expr and (wants_calc or is_money):
        intent = MONEY if is_money else CALC
    elif is_contract:
        intent = CONTRACT
    elif wants_calc and not expr:
        # طلب حساب صريح بلا تعبير ⇒ نطلب التعبير ولا نخمّن.
        # أما سؤال معلوماتي عددي («كم…؟») فيبقى عاماً ويستفيد من الاسترجاع.
        intent = CALC if not is_contract else CONTRACT
    else:
        intent = GENERAL

    return AgentPlan(
        intent=intent,
        needs_retrieval=intent in (CONTRACT, GENERAL),
        needs_calc=bool(expr),
        calc_expression=expr,
        task_profile="chat_reasoning" if intent in (MONEY, CONTRACT) else "chat_fast",
    )


_EXPR_RE = re.compile(r"[0-9][0-9\s,.*+/\-()%]*")


def _extract_expression(text: str) -> str | None:
    """يستخرج تعبيراً حسابياً صالحاً من النص العربي (يزيل فواصل الآلاف)."""
    m = _EXPR_RE.search(text)
    if not m:
        return None
    expr = m.group(0).replace(",", "").strip()
    if not re.search(r"[+\-*/]", expr):
        return None
    if not re.fullmatch(r"[0-9\s.*+/\-()%]+", expr):
        return None
    return expr


# ------------------------------------------------------------------ التدفّق
@dataclass
class NarrativeOutcome:
    text: str
    attempts: int
    verified: bool
    fallback_used: bool
    violations: list[str] = field(default_factory=list)
    mode: str = "llm"          # llm | deterministic_fallback


@dataclass
class AgentEvent:
    type: str            # token | citation | tool_call | tool_result | hitl_required | done | error
    data: dict[str, Any]


@dataclass
class SkillRegistry:
    gateway: GatewayPort
    retriever: RetrieverPort | None = None
    audit: AuditPort | None = None
    hitl: Any = None           # HitlStore اختياري


class SovereignAgent:
    def __init__(self, *, gateway: GatewayPort, retriever: RetrieverPort | None = None,
                 audit: AuditPort | None = None, hitl: Any = None,
                 narrator: "NarratorPort | None" = None,
                 verifier: NumericVerifier | None = None) -> None:
        self.gateway = gateway
        self.retriever = retriever
        self.audit = audit
        self.hitl = hitl
        self.narrator = narrator
        self.verifier = verifier or NumericVerifier()

    # ------------------------------------------------------------------
    # دورة السرد المحمية: توليد → فحص أرقام → إعادة واحدة → سقوط آمن
    # ------------------------------------------------------------------
    def compose(self, *, message: str, p: "AgentPlan", hits: Sequence[Any],
                tool_values: dict[str, str], tenant_id: str, requested_tier: str,
                simulated_answer: str | None = None) -> NarrativeOutcome:
        """ينتج النص النهائي بضمان: صفر رقم غير مسند.

        • `simulated_answer` للاختبارات (نموذج مُحاكى يُدخل رقماً وهمياً).
        • إعادة توليد **مرة واحدة فقط** مع حقن الرقم المخالف.
        • عند التكرار: سقوط حتمي (قالب آمن) + حدث `guardrail.numeric_fallback`.
        """
        context_blocks = [f"{getattr(h, 'filename', 'مستند')} ص{getattr(h, 'page', '?')}: "
                          f"{getattr(h, 'snippet', '')}" for h in hits]
        allowed_tools = list(tool_values.values())

        attempts = 0
        violations: list[str] = []
        correction = ""
        while attempts < 2:
            attempts += 1
            if simulated_answer is not None:
                text = simulated_answer if attempts == 1 else simulated_answer
                if attempts == 2 and violations:
                    # النموذج المحاكى "يستجيب" للتصحيح في المحاولة الثانية
                    text = simulated_answer.replace(violations[0].split(" ")[0], tool_values.get("calc", ""))
            elif self.narrator is not None:
                text = self.narrator.narrate(
                    message=message, context_blocks=context_blocks,
                    tool_values=tool_values, task_profile=p.task_profile,
                    tenant_id=tenant_id, requested_tier=requested_tier,
                    correction=correction)
                if not (text or "").strip():
                    # النموذج لم يُرجع نصاً (مزوّد معطّل/استجابة فارغة) ⇒ مُركّب حتمي
                    text = self._compose_answer(message, p, self._primary_value(tool_values), hits)
            else:
                text = self._compose_answer(message, p, self._primary_value(tool_values), hits)

            result = self.verifier.verify(
                text, tool_outputs=allowed_tools,
                retrieved_chunks=[getattr(h, "snippet", "") or "" for h in hits],
            )
            if result.ok:
                return NarrativeOutcome(text=text, attempts=attempts, verified=True,
                                        fallback_used=False, mode="llm" if self.narrator else "deterministic")

            violations = [t.raw for t in result.violations]
            correction = (
                "أعد الصياغة دون أي رقم غير مسند. الأرقام المخالفة: "
                + ", ".join(violations)
                + ". استخدم فقط الأرقام الواردة في المقاطع أو في مخرجات الأدوات."
            )
            self._audit(tenant_id, "guardrail.numeric_violation",
                        {"violations": violations, "attempt": attempts})

        # السقوط الآمن: قالب حتمي بلا أي رقم غير مسند
        safe = self._compose_answer(message, p, self._primary_value(tool_values), hits)
        self._audit(tenant_id, "guardrail.numeric_fallback",
                    {"violations": violations, "attempts": attempts})
        return NarrativeOutcome(text=safe, attempts=attempts, verified=False,
                                fallback_used=True, violations=violations,
                                mode="deterministic_fallback")

    # الترجمة إلى رسائل للمزوّد — النص فقط، بلا PII، بلا أرقام محسوبة
    def _messages(self, message: str, hits: Sequence[Any], tool_value: str | None) -> list[dict[str, str]]:
        context = ""
        if hits:
            context = "\n\n".join(
                f"[{i + 1}] {getattr(h, 'filename', 'مستند')} ص{getattr(h, 'page', '?')}: {getattr(h, 'snippet', '')}"
                for i, h in enumerate(hits)
            )
        system = (
            "أنت مساعد مؤسسي عربي. أجب من المقاطع المرفقة فقط، واذكر [رقم] عند الاستشهاد. "
            "إن لم تجد المعلومة قل صراحةً: لا توجد معلومة كافية في المستندات المتاحة. "
            "لا تُجرِ أي حساب بنفسك ولا تخترع أرقاماً."
        )
        user_parts = [redact_for_llm(message)]
        if context:
            user_parts.append(f"المقاطع:\n{context}")
        if tool_value is not None:
            user_parts.append(f"القيمة المحسوبة بأداة حتمية (استخدمها كما هي دون تعديل): {tool_value}")
        return [{"role": "system", "content": system},
                {"role": "user", "content": "\n\n".join(user_parts)}]

    def run(self, *, message: str, ctx, policies, tenant_id: str, requested_tier: str,
            top_k: int = 6) -> Iterator[AgentEvent]:
        started = time.time()
        p = plan(message)

        hits: list[Any] = []
        if p.needs_retrieval and self.retriever is not None:
            yield AgentEvent("tool_call", {"tool": "retrieval", "query": message, "top_k": top_k})
            hits = list(self.retriever.search(message, ctx=ctx, policies=policies, top_k=top_k))
            yield AgentEvent("tool_result", {"tool": "retrieval", "count": len(hits)})
            for i, h in enumerate(hits, start=1):
                yield AgentEvent("citation", {
                    "index": i,
                    "document_id": getattr(h, "document_id", None),
                    "filename": getattr(h, "filename", None),
                    "page": getattr(h, "page", None),
                    "snippet": getattr(h, "snippet", ""),
                    "score": round(float(getattr(h, "score", 0.0)), 4),
                })

        tool_value: str | None = None
        if p.needs_calc and p.calc_expression:
            yield AgentEvent("tool_call", {"tool": "calc", "expression": p.calc_expression})
            try:
                result = calculate(p.calc_expression)
                tool_value = result.value
                yield AgentEvent("tool_result", {"tool": "calc", "value": result.value,
                                                 "engine": result.engine, "elapsed_ms": result.elapsed_ms})
            except CalcError as exc:
                yield AgentEvent("tool_result", {"tool": "calc", "error": str(exc)})

        if p.needs_retrieval and not hits:
            answer = "لا توجد معلومة كافية في المستندات المتاحة للإجابة على هذا السؤال."
            yield AgentEvent("token", {"text": answer})
            self._audit(tenant_id, "chat.no_context", {"intent": p.intent})
            yield AgentEvent("done", {"answer": answer, "intent": p.intent,
                                      "elapsed_ms": int((time.time() - started) * 1000)})
            return

        out = self.gateway.complete(
            task_profile=p.task_profile, messages=self._messages(message, hits, tool_value),
            requested_tier=requested_tier, tenant_id=tenant_id, max_tokens=700,
        )
        outcome = self.compose(message=message, p=p, hits=hits,
                               tool_values={"calc": tool_value} if tool_value else {},
                               tenant_id=tenant_id, requested_tier=requested_tier)
        answer = outcome.text
        if outcome.fallback_used:
            yield AgentEvent("tool_result", {"tool": "numeric_guard",
                                             "action": "deterministic_fallback",
                                             "violations": outcome.violations})
        yield AgentEvent("token", {"text": answer})
        self._audit(tenant_id, "chat.completion", {
            "intent": p.intent, "hits": len(hits), "cost_egp": out.get("cost_egp", 0),
            "provider_id": out.get("provider_id"), "pii": summarize_hits(find_pii(message)),
        })
        yield AgentEvent("done", {
            "answer": answer, "intent": p.intent, "citations": len(hits),
            "numeric_verified": outcome.verified, "fallback_used": outcome.fallback_used,
            "cost_egp": out.get("cost_egp", 0), "provider": out.get("provider_slug"),
            "sovereignty_tier": out.get("sovereignty_tier"),
            "elapsed_ms": int((time.time() - started) * 1000),
        })

    # ------------------------------------------------------------------
    @staticmethod
    def _primary_value(tool_values: dict[str, str]) -> str | None:
        """القيمة الرئيسية: calc ثم net ثم آخر مخرج أداة (لا تُسقط نتائج غير مسمّاة calc)."""
        if not tool_values:
            return None
        for key in ("calc", "net", "capped", "amount"):
            if key in tool_values:
                return tool_values[key]
        return list(tool_values.values())[-1]

    def _compose_answer(self, message: str, p: AgentPlan, tool_value: str | None, hits: Sequence[Any]) -> str:
        """صياغة حتمية أولية (Deterministic composer).

        في الإنتاج: نص النموذج يُدمج هنا، مع **استبدال** أي رقم يخالفه ناتج الأداة.
        الآن: نبني نصاً من الأدلة والأرقام المحسوبة فقط — لا اختراع.
        """
        parts: list[str] = []
        if tool_value is not None:
            # لغة تنفيذية: القيمة تُعرض كنتيجة، لا كـ"أداة حتمية/Decimal"
            parts.append(f"القيمة المحسوبة: {tool_value}")
        if hits:
            # لا نكتب عدد المصادر كرقم: أي رقم في النص يجب أن يكون مسنداً،
            # والعدد ليس ادعاءً من المستند. مراجع الاستشهاد [n] مستثناة من الفحص.
            # نعرض مقتطفاً حرفياً من كل مصدر مع الاستشهاد [n] ليبقى الجواب مفيداً.
            parts.append("المستندات ذات الصلة:")
            for i, h in enumerate(hits, start=1):
                snippet = " ".join(str(getattr(h, "snippet", "") or "").split())
                label = getattr(h, "filename", "مستند")
                page = getattr(h, "page", None)
                ref = f"{label}، ص{page}" if page not in (None, "") else label
                if len(snippet) > 240:
                    snippet = snippet[:240].rstrip() + "…"
                parts.append(f"[{i}] {ref}: {snippet}" if snippet else f"[{i}] {ref}")
        if not parts:
            return "لا توجد معلومات كافية في المستندات المتاحة."
        return "\n".join(parts)

    def _audit(self, tenant_id: str, action: str, payload: dict[str, Any]) -> None:
        """يكتب سجلاً **بصمةً فقط** (لا محتوى محادثة) في سجل التدقيق."""
        if self.audit is not None:
            self.audit.append(action=action, tenant_id=tenant_id, payload_digest=payload_digest(payload))
