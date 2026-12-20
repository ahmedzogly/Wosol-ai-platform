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
from verification.number_gate import NumberGateStream, StreamNumberViolation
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
class NumericVerificationError(RuntimeError):
    code = "NUMERIC_VERIFICATION_FAILED"


@dataclass
class NarrativeOutcome:
    text: str
    attempts: int
    verified: bool
    fallback_used: bool
    violations: list[str] = field(default_factory=list)
    mode: str = "llm"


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
    # دورة السرد المحمية: استدعاء واحد → فحص أرقام → رفض صريح عند المخالفة
    # ------------------------------------------------------------------
    def compose(self, *, message: str, p: "AgentPlan", hits: Sequence[Any],
                tool_values: dict[str, str], tenant_id: str, requested_tier: str) -> NarrativeOutcome:
        """Validate one generated answer; reject it rather than issue a second model call."""
        context_blocks = [f"{getattr(h, 'filename', 'مستند')} ص{getattr(h, 'page', '?')}: "
                          f"{getattr(h, 'snippet', '')}" for h in hits]
        if self.narrator is None:
            raise RuntimeError("لا يوجد مزوّد سرد مهيأ؛ رُفض إنشاء إجابة بديلة")

        text = self.narrator.narrate(
            message=message, context_blocks=context_blocks,
            tool_values=tool_values, task_profile=p.task_profile,
            tenant_id=tenant_id, requested_tier=requested_tier,
            correction="")
        if not (text or "").strip():
            raise RuntimeError("لم يُرجع المزوّد نصاً؛ رُفض تركيب إجابة بديلة صامتة")

        result = self.verifier.verify(
            text, tool_outputs=list(tool_values.values()),
            retrieved_chunks=[getattr(h, "snippet", "") or "" for h in hits],
        )
        if result.ok:
            return NarrativeOutcome(text=text, attempts=1, verified=True,
                                    fallback_used=False, mode="llm")

        violations = [token.raw for token in result.violations]
        self._audit(tenant_id, "guardrail.numeric_violation",
                    {"violations": violations, "attempt": 1})
        self._audit(tenant_id, "guardrail.numeric_rejected",
                    {"violations": violations, "attempts": 1,
                     "reason_code": NumericVerificationError.code})
        raise NumericVerificationError(
            "لم تجتز الإجابة التحقق الرقمي بعد استدعاء واحد؛ رُفض إرسالها.")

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
            try:
                hits = list(self.retriever.search(message, ctx=ctx, policies=policies, top_k=top_k))
            except Exception as exc:  # noqa: BLE001 - يسجل ثم يفشل الطلب صراحة
                model_name = getattr(getattr(self.retriever, "embedder", None), "model_id", None)
                self._audit(tenant_id, "chat.retrieval_failed", {
                    "intent": p.intent, "reason_code": "RETRIEVAL_FAILED",
                    "reason": f"{type(exc).__name__}: {exc}",
                    "policy_applied": "pre_retrieval_acl", "model_name": model_name,
                    "requested_tier": requested_tier,
                }, model_name=model_name, sovereignty_tier=requested_tier)
                yield AgentEvent("error", {"code": "RETRIEVAL_FAILED",
                                            "message": "تعذّر الوصول إلى المستندات الآن. حاول لاحقاً."})
                return
            yield AgentEvent("tool_result", {"tool": "retrieval", "count": len(hits)})
            for i, h in enumerate(hits, start=1):
                yield AgentEvent("citation", {
                    "index": i,
                    "document_id": getattr(h, "document_id", None),
                    "filename": getattr(h, "filename", None),
                    "page": getattr(h, "page", None),
                    "snippet": getattr(h, "snippet", ""),
                    "acl_tags": list(getattr(h, "acl_tags", ()) or ()),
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
                self._audit(tenant_id, "chat.calc_failed", {
                    "intent": p.intent, "reason_code": "CALC_REJECTED",
                    "reason": str(exc), "policy_applied": "decimal_ast_calculator",
                })
                yield AgentEvent("error", {
                    "code": "CALC_REJECTED", "message": f"رُفض التعبير الحسابي: {exc}",
                })
                return

        if p.needs_retrieval and not hits:
            reason = "لم تُرجع فلاتر ACL السابقة للاسترجاع أي مستند صالح لهذا المستخدم"
            self._audit(tenant_id, "chat.no_context.pre_retrieval_acl", {
                "intent": p.intent, "reason_code": "NO_CONTEXT", "reason": reason,
                "policy_applied": "pre_retrieval_acl", "model_name": None,
                "requested_tier": requested_tier,
            }, sovereignty_tier=requested_tier)
            yield AgentEvent("error", {
                "code": "NO_CONTEXT",
                "message": "لا توجد مستندات مسموح بها وكافية للإجابة عن هذا السؤال.",
            })
            return

        if self.narrator is not None and hasattr(self.narrator, "last_cost_egp"):
            self.narrator.last_cost_egp = 0.0
            for attr in ("last_provider_id", "last_provider_slug", "last_sovereignty_tier",
                         "last_model_name"):
                if hasattr(self.narrator, attr):
                    setattr(self.narrator, attr, None)

        if self.narrator is not None and hasattr(self.narrator, "narrate_stream"):
            context_blocks = [
                f"{getattr(h, 'filename', 'مستند')} ص{getattr(h, 'page', '?')}: "
                f"{getattr(h, 'snippet', '')}"
                for h in hits
            ]
            tool_values = {"calc": tool_value} if tool_value else {}
            retrieved_chunks = [getattr(h, "snippet", "") or "" for h in hits]
            gate = NumberGateStream(
                verifier=self.verifier,
                tool_outputs=list(tool_values.values()),
                retrieved_chunks=retrieved_chunks,
            )
            try:
                for delta in self.narrator.narrate_stream(
                    message=message, context_blocks=context_blocks,
                    tool_values=tool_values, task_profile=p.task_profile,
                    tenant_id=tenant_id, requested_tier=requested_tier,
                    correction="",
                ):
                    safe = gate.push(delta)
                    if safe:
                        yield AgentEvent("token", {"text": safe})
                tail = gate.flush()
                if tail:
                    yield AgentEvent("token", {"text": tail})
                answer = gate.emitted_text.strip()
                if not answer:
                    raise RuntimeError("لم يُرجع المزوّد نصاً؛ رُفض تركيب إجابة بديلة صامتة")
                # Final comprehensive numeric verification before emitting done / saving.
                final_check = self.verifier.verify(
                    answer,
                    tool_outputs=list(tool_values.values()),
                    retrieved_chunks=retrieved_chunks,
                )
                if not final_check.ok:
                    violations = [token.raw for token in final_check.violations]
                    raise StreamNumberViolation(
                        "لم تجتز الإجابة التحقق الرقمي الختامي؛ رُفض اعتمادها أو تصديرها.",
                        token=", ".join(violations),
                        violations=final_check.violations,
                    )
            except StreamNumberViolation as exc:
                violations = [token.raw for token in exc.violations] or [exc.token]
                self._audit(tenant_id, "guardrail.numeric_violation",
                            {"violations": violations, "attempt": 1, "streaming": True})
                self._audit(tenant_id, "guardrail.numeric_rejected",
                            {"violations": violations, "attempts": 1,
                             "reason_code": NumericVerificationError.code, "streaming": True})
                yield AgentEvent("error", {
                    "code": NumericVerificationError.code,
                    "message": str(exc),
                })
                return
            except Exception as exc:  # noqa: BLE001 - البوابة تسجل خطأ المزوّد بالتفصيل
                error_code = getattr(exc, "code", type(exc).__name__).upper()
                self._audit(tenant_id, f"chat.failed:{error_code}", {
                    "intent": p.intent, "reason_code": error_code,
                    "reason": f"{type(exc).__name__}: {exc}",
                    "policy_applied": "sovereign_gateway", "requested_tier": requested_tier,
                }, model_name=getattr(self.narrator, "last_model_name", None),
                    provider_id=getattr(self.narrator, "last_provider_id", None),
                    sovereignty_tier=(getattr(self.narrator, "last_sovereignty_tier", None)
                                      or requested_tier))
                error_messages = {
                    "NO_ELIGIBLE_PROVIDER": "لا يوجد مزوّد مؤهّل ضمن مستوى السيادة المطلوب.",
                    "EGRESS_MODE_BLOCKED": "رفضت سياسة الخروج الاتصال بهذا المزوّد.",
                    "TENANT_TIER_BLOCKED": "مستوى المزوّد يتجاوز الحد السيادي للمستأجر.",
                    "TENANT_NOT_FOUND": "المستأجر غير موجود أو غير مفعّل في قاعدة البيانات.",
                    "BUDGET_EXCEEDED": "أُوقف الطلب لأن الميزانية الشهرية ستبلغ سقفها.",
                    NumericVerificationError.code: str(exc),
                }
                error_message = error_messages.get(
                    error_code, "تعذّر إكمال الإجابة الآن. حاول لاحقاً أو تواصل مع مسؤول النظام.")
                yield AgentEvent("error", {"code": error_code, "message": error_message})
                return
            cost_egp = float(getattr(self.narrator, "last_cost_egp", 0.0) or 0.0)
            provider_id = getattr(self.narrator, "last_provider_id", None)
            provider_slug = getattr(self.narrator, "last_provider_slug", None)
            sovereignty_tier = getattr(self.narrator, "last_sovereignty_tier", None) or requested_tier
            self._audit(tenant_id, "chat.turn.completed", {
                "intent": p.intent, "hits": len(hits), "cost_egp": cost_egp,
                "provider_id": provider_id, "pii": summarize_hits(find_pii(message)),
            })
            yield AgentEvent("done", {
                "answer": answer, "intent": p.intent, "citations": len(hits),
                "numeric_verified": True, "fallback_used": False,
                "cost_egp": cost_egp, "provider": provider_slug,
                "sovereignty_tier": sovereignty_tier,
                "elapsed_ms": int((time.time() - started) * 1000),
            })
            return

        try:
            outcome = self.compose(message=message, p=p, hits=hits,
                                   tool_values={"calc": tool_value} if tool_value else {},
                                   tenant_id=tenant_id, requested_tier=requested_tier)
        except Exception as exc:  # noqa: BLE001 - البوابة تسجل خطأ المزوّد بالتفصيل
            error_code = getattr(exc, "code", type(exc).__name__).upper()
            self._audit(tenant_id, f"chat.failed:{error_code}", {
                "intent": p.intent, "reason_code": error_code,
                "reason": f"{type(exc).__name__}: {exc}",
                "policy_applied": "sovereign_gateway", "requested_tier": requested_tier,
            }, model_name=getattr(self.narrator, "last_model_name", None),
                provider_id=getattr(self.narrator, "last_provider_id", None),
                sovereignty_tier=(getattr(self.narrator, "last_sovereignty_tier", None)
                                  or requested_tier))
            error_messages = {
                "NO_ELIGIBLE_PROVIDER": "لا يوجد مزوّد مؤهّل ضمن مستوى السيادة المطلوب.",
                "EGRESS_MODE_BLOCKED": "رفضت سياسة الخروج الاتصال بهذا المزوّد.",
                "TENANT_TIER_BLOCKED": "مستوى المزوّد يتجاوز الحد السيادي للمستأجر.",
                "TENANT_NOT_FOUND": "المستأجر غير موجود أو غير مفعّل في قاعدة البيانات.",
                "BUDGET_EXCEEDED": "أُوقف الطلب لأن الميزانية الشهرية ستبلغ سقفها.",
                NumericVerificationError.code: str(exc),
            }
            error_message = error_messages.get(
                error_code, "تعذّر إكمال الإجابة الآن. حاول لاحقاً أو تواصل مع مسؤول النظام.")
            yield AgentEvent("error", {"code": error_code, "message": error_message})
            return
        answer = outcome.text
        cost_egp = float(getattr(self.narrator, "last_cost_egp", 0.0) or 0.0) if self.narrator is not None else 0.0
        provider_id = getattr(self.narrator, "last_provider_id", None) if self.narrator is not None else None
        provider_slug = getattr(self.narrator, "last_provider_slug", None) if self.narrator is not None else None
        sovereignty_tier = (
            getattr(self.narrator, "last_sovereignty_tier", None) if self.narrator is not None else None
        ) or requested_tier

        yield AgentEvent("token", {"text": answer})
        self._audit(tenant_id, "chat.turn.completed", {
            "intent": p.intent, "hits": len(hits), "cost_egp": cost_egp,
            "provider_id": provider_id, "pii": summarize_hits(find_pii(message)),
        })
        yield AgentEvent("done", {
            "answer": answer, "intent": p.intent, "citations": len(hits),
            "numeric_verified": outcome.verified, "fallback_used": outcome.fallback_used,
            "cost_egp": cost_egp, "provider": provider_slug,
            "sovereignty_tier": sovereignty_tier,
            "elapsed_ms": int((time.time() - started) * 1000),
        })


    def _audit(self, tenant_id: str, action: str, payload: dict[str, Any], *,
               model_name: str | None = None, sovereignty_tier: str | None = None,
               provider_id: str | None = None, cost_egp: float = 0.0) -> None:
        """يكتب بصمة البيانات الوصفية فقط، مع النموذج/السيادة عند توفرهما."""
        if self.audit is not None:
            self.audit.append(action=action, tenant_id=tenant_id, provider_id=provider_id,
                              model_name=model_name, sovereignty_tier=sovereignty_tier,
                              cost_egp=cost_egp, payload_digest=payload_digest(payload))
