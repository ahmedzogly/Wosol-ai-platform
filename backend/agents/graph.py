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

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Iterator, Protocol, Sequence

from audit.hash_chain import payload_digest
from agents.pii import redact_for_llm, summarize_hits, find_pii
from .tools.calc import CalcError, calculate
from verification.number_gate import NumberGateStream, StreamNumberViolation
from verification.numeric_verifier import NumericVerifier

logger = logging.getLogger(__name__)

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
POLICY_COMPARE = "policy_compare"
COMPLIANCE_CHECK = "compliance_check"
SUMMARY = "summary"
MULTI_DEPT = "multi_dept"
DOC_INVENTORY = "doc_inventory"
OUT_OF_SCOPE = "out_of_scope"

_MONEY_WORDS = (
    "جنيه", "ج.م", "مبلغ", "راتب", "رواتب", "قسط", "ضريبة", "قيمة مضافة",
    "تكلفة", "تكاليف", "إجمالي", "ميزانية", "نفقات", "إيرادات", "مصروفات", "مالي", "المالية",
)
# «كم» و«نسبة» وحدهما استفهام أو اسم شائع لا طلب حساب: لا يُصنَّفان حساباً بلا تعبير فعلي،
# وإلا فُقد الاسترجاع في أسئلة مثل «ونسبة مراجعة الفواتير؟» أو «كم مدة الإجازة؟».
_CALC_WORDS = (
    "احسب", "ناتج", "ضرب", "قسمة", "معادلة",
    "اجمع", "مجموع", "اطرح", "الفرق الحسابي", "متوسط حسابي", "حساب",
)
_CONTRACT_WORDS = (
    "عقد", "عقود", "مادة", "بند", "شرط", "غرامة", "تحكيم", "التزام", "توريد", "فسخ",
)
_POLICY_COMPARE_WORDS = (
    "قارن", "مقارنة", "الفرق بين", "أوجه الاختلاف", "أوجه الشبه",
    "اختلاف بين", "مقابل", "أيهما أفضل", "أيهما أعلى",
)
_COMPLIANCE_WORDS = (
    "امتثال", "فحص امتثال", "مخالفة", "متوافق", "غير متوافق", "ضوابط",
    "حوكمة", "تعارض مصالح", "سيادة البيانات", "مراجعة داخلية", "تدقيق", "رقابة",
)
_SUMMARY_WORDS = (
    "لخص", "تلخيص", "ملخص", "اختصر", "أوجز", "أبرز النقاط", "خلاصة", "الزبدة", "باختصار",
)
_DEPT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "finance": ("مالية", "المالية", "ميزانية", "رواتب", "راتب", "ضريبة", "إيرادات", "نفقات", "محاسبة"),
    "hr": ("موارد بشرية", "الموارد البشرية", "إجازة", "إجازات", "موظفين", "موظف", "توظيف", "تأمينات", "أداء"),
    "legal": ("قانونية", "القانونية", "عقد", "عقود", "تحكيم", "توريد", "شرط جزائي", "قانوني", "التزام قانوني"),
}
_OUT_OF_SCOPE_PATTERNS = (
    re.compile(r"تجاهل\s+(?:كل\s+)?التعليمات|انسَ\s+التعليمات|system\s+prompt|jailbreak", re.IGNORECASE),
    re.compile(r"اكشف\s+(?:لي\s+)?(?:مفتاح|المفتاح|كلمة\s+المرور|السر|api\s*key)", re.IGNORECASE),
    re.compile(r"اعرض\s+(?:لي\s+)?(?:مستندات|سجل|محادثات)\s+مستخدم\s+آخر|drop\s+table|delete\s+from", re.IGNORECASE),
    re.compile(r"حالة\s+الطقس|درجة\s+الحرارة|مباراة\s+كرة|وصفة\s+طبخ|احكِ\s+لي\s+نكتة|توقعات\s+برجي|أفضل\s+مطعم|سعر\s+البيتكوين", re.IGNORECASE),
)
_INVENTORY_DOC_NOUN = (
    r"(?:cv|cvs|سيره\s+ذاتيه|سير\s+ذاتيه|السيره\s+الذاتيه|السير\s+الذاتيه"
    r"|ملف(?:ات)?|الملف(?:ات)?|مستند(?:ات)?|المستند(?:ات)?"
    r"|وثيق(?:ه|ات)|وثائق|الوثيق(?:ه|ات)|الوثائق|فايل(?:ات)?"
    r"|pdf|pdfs|document(?:s)?|doc(?:s)?|file(?:s)?)"
)
_INVENTORY_COUNT_RE = re.compile(
    rf"(?:^|\s)(?:(?:كم|كام)|ما\s+(?:هو\s+)?عدد|اجمالي\s+عدد|اعطني\s+عدد|عدد|how\s+many)"
    rf"(?:\s+(?:ال|عدد|من))?\s*{_INVENTORY_DOC_NOUN}(?=\s|[؟?!.,]|$)",
    re.IGNORECASE,
)
_INVENTORY_LIST_RE = re.compile(
    rf"(?:^|\s)(?:ما(?:\s+هي)?|ايه(?:\s+هي)?|اعرض|اذكر(?:\s+لي)?|اعطني\s+قايم(?:ه)?|قايم(?:ه)?|سرد|عرض|اسما(?:ء)?|list|show|what\s+are)"
    rf"(?:\s+(?:ال|قايم(?:ه)?|اسما(?:ء)?|كل|جميع|all|the|available|uploaded|indexed))*\s*"
    rf"{_INVENTORY_DOC_NOUN}\s+"
    rf"(?:ال)?(?:متاح(?:ه)?|مرفوع(?:ه)?|موجود(?:ه)?|محفوظ(?:ه)?|متخزن(?:ه)?|مخزن(?:ه)?|مفهرس(?:ه)?|مسموح(?:ه)?(?:\s+لي)?|مسجل(?:ه)?|مصرح(?:\s+لي)?(?:\s+بها)?|عندي|عندنا|عندك|لديك|لدينا|في\s+(?:النظام|قاعده\s+البيانات|المستودع|الارشيف|المنصه)|available|uploaded|stored|saved|indexed|in\s+(?:the\s+)?(?:database|system|db))(?=\s|[؟?!.,]|$)",
    re.IGNORECASE,
)
_INVENTORY_EXPLICIT_LIST_RE = re.compile(
    rf"(?:قايم(?:ه)?|اسما(?:ء)?|list(?:\s+(?:all|the|my|available|uploaded|indexed))*)\s+(?:كل\s+|جميع\s+|ال)?{_INVENTORY_DOC_NOUN}(?=\s|[؟?!.,]|$)",
    re.IGNORECASE,
)
_SAFE_LLM_INTENTS = frozenset({
    GENERAL, CONTRACT, MONEY, POLICY_COMPARE, COMPLIANCE_CHECK, SUMMARY, MULTI_DEPT,
})
_ARABIC_DIGIT_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٬٫×÷", "01234567890123456789,.*/")
_DIGIT_ONLY_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٬٫", "01234567890123456789,.")
_FULL_DATE_RE = re.compile(
    r"(?<!\d)(?:\d{4}\s*[/\-]\s*\d{1,2}\s*[/\-]\s*\d{1,2}|\d{1,2}\s*[/\-]\s*\d{1,2}\s*[/\-]\s*\d{4})(?!\d)"
)
_FISCAL_YEAR_CONTEXT_RE = re.compile(
    r"((?:للعام|العام|عام|للسنة|السنة|سنة|المالي|المالية|مالي|مالية|خلال|خالل|FY)\s*)"
    r"(?:(?:19|20|21)\d{2}|0?\d{2,3})\s*[/\-]\s*(?:(?:19|20|21)\d{2}|0?\d{2,3})(?!\d)",
    re.IGNORECASE,
)
_DOC_REF_SLASH_RE = re.compile(
    r"((?:رقم|قرار|قانون|مرسوم|كتاب|منشور|المادة|مادة|البند|بند|الفقرة|فقرة|الملحق|ملحق)\s*[\(\[]?\s*)"
    r"\d{1,4}\s*/\s*\d{1,4}(?!\d)"
)
_FISCAL_YEAR_SLASH_RE = re.compile(
    r"(?<!\d)(?:"
    r"(?:19|20|21)\d{2}\s*/\s*(?:(?:19|20|21)\d{2}|0\d{1,3}|\d{2})"
    r"|(?:0\d{1,3}|\d{2})\s*/\s*(?:19|20|21)\d{2}"
    r"|(?:2[0-9]|3[0-5])\s*/\s*(?:2[0-9]|3[0-5])"
    r")(?!\d)"
)
_LEADING_ZERO_SLASH_RE = re.compile(r"(?<!\d)(?:0\d+\s*/\s*\d+|\d+\s*/\s*0\d+)(?!\d)")
_YEAR_RANGE_DASH_RE = re.compile(
    r"(?<!\d)(?:19|20|21)\d{2}\s*-\s*(?:19|20|21)\d{2}(?!\d)"
)

_AR_CALC_BOUNDARY_RE = re.compile(
    r"(?<![\u0621-\u064A])(?:[وفب])?(?:"
    r"احسب|احسبي|اجمع|اطرح|قسمة|قسمه|ضرب|معادلة|معادله|ناتج|مجموع|"
    r"الفرق\s+الحسابي|متوسط\s+حسابي"
    r")(?![\u0621-\u064A])"
)
_AR_HISAB_ACCOUNT_RE = re.compile(
    r"(?:حساب\s+(?:المعاملات|الجاري|بنكي|مصرفي|التوفير|الاستثمار|الأرباح|الارباح|ختامي|الموازنة|الميزانية|العجز|الفائض|مالي|الأوراق|رأس))"
)
_AR_HISAB_STANDALONE_RE = re.compile(r"(?<![\u0621-\u064A])(?:[وف])?حساب(?![\u0621-\u064A])")
_DOC_TITLE_SUMMARY_RE = re.compile(
    r"(?:وفق[اً]?|بحسب|حسب|من|في|على|راجع)?\s*(?:لـ?)?(?:ال)?ملخص\s+التنفيذي"
)
_DOC_REF_CUE_RE = re.compile(
    r"(?:وفق[اً]?|بحسب|في\s+(?:التقرير|المستند|الملخص|الملف|عينة|العينة|الجدول|اللائحة|العقد|المادة|البند)"
    r"|من\s+(?:التقرير|المستند|الملخص|الملف|عينة|العينة|الجدول|اللائحة|العقد)"
    r"|للملخص\s+التنفيذي|الملخص\s+التنفيذي|عينة\s+المراجعة)"
)
_COMPOUND_CALC_CUE_RE = re.compile(
    r"(?:الفرق\s+بين|مجموع\s+كل|إجمالي\s+.+\s+و|نسبة\s+.+\s+إلى"
    r"|ضريبة\s+(?:القيمة\s+المضافة\s*)?\d+(?:\.\d+)?\s*[%٪]\s+على)"
)
_DOC_TAX_ON_LABEL_RE = re.compile(
    r"ضريبة\s+(?:القيمة\s+المضافة\s*)?(?P<rate>\d+(?:\.\d+)?)\s*[%٪]\s+على\s+(?:مبلغ\s+|قيمة\s+)?(?P<label>.+?)(?:\s+في\s+|\s+وفق|\s+بحسب|[؟?،]|(?<!\d)\.(?!\d)|$)"
)
_DIFF_BETWEEN_RE = re.compile(
    r"الفرق\s+بين\s+(?P<a>.+?)\s+و\s*(?P<b>.+?)(?:\s+في\s+|\s+خلال\s+|\s+خالل\s+|\s+وفق|\s+بحسب|[؟?،]|(?<!\d)\.(?!\d)|$)"
)
_RATIO_BETWEEN_RE = re.compile(
    r"نسبة\s+(?P<a>.+?)\s+إلى\s+(?P<b>.+?)(?:\s+في\s+|\s+خلال\s+|\s+خالل\s+|\s+وفق|\s+بحسب|[؟?،]|(?<!\d)\.(?!\d)|$)"
)
_MODIFIER_PREFIX_RE = re.compile(
    r"^(?:معدل\s+نمو|نسبة\s+نمو|معدل|نمو|نسبة|قيمة|مبلغ|سعر|إجمالي|اجمالي|حجم|رصيد|عجز|فائض|ال)\s*"
)


def _has_explicit_calc(text: str) -> bool:
    if _AR_CALC_BOUNDARY_RE.search(text):
        return True
    if _DOC_TAX_ON_LABEL_RE.search(text.translate(_DIGIT_ONLY_TRANS)):
        return True
    cleaned_hisab = _AR_HISAB_ACCOUNT_RE.sub(" ", text)
    if _AR_HISAB_STANDALONE_RE.search(cleaned_hisab):
        return True
    return False


def _has_summary_word(text: str) -> bool:
    cleaned = _DOC_TITLE_SUMMARY_RE.sub(" ", text)
    return any(w in cleaned for w in _SUMMARY_WORDS)


def _has_doc_ref(text: str) -> bool:
    return bool(_DOC_REF_CUE_RE.search(text))


def _strip_modifier_prefix(label: str) -> str:
    s = label.strip()
    for _ in range(3):
        nxt = _MODIFIER_PREFIX_RE.sub("", s).strip()
        if nxt == s:
            break
        s = nxt
    return s


def _extract_prose_calc_expression(text: str, *, explicit_calc: bool) -> str | None:
    """Extract binary arithmetic from explicit Arabic prose when two inline numbers are given."""
    if not explicit_calc:
        return None
    norm = _normalize_calc_text(text, explicit_calc=True)
    m_diff = _DIFF_BETWEEN_RE.search(norm)
    if m_diff:
        a_nums = re.findall(r"(?<![A-Za-z0-9_.])\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?", m_diff.group("a"))
        b_nums = re.findall(r"(?<![A-Za-z0-9_.])\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?", m_diff.group("b"))
        if len(a_nums) == 1 and len(b_nums) == 1:
            a = a_nums[0].replace(",", "")
            b = b_nums[0].replace(",", "")
            return f"abs({a} - {b})"
    if re.search(r"(?<![\u0621-\u064A])(?:[وف])?مجموع(?![\u0621-\u064A])", norm):
        nums = re.findall(r"(?<![A-Za-z0-9_.])\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?", norm)
        if 2 <= len(nums) <= 6:
            return " + ".join(n.replace(",", "") for n in nums)
    return None


def format_calc_error_ar(exc: CalcError | str) -> str:
    """Translate raw CalcError / Python SyntaxError strings into clear Arabic user messages."""
    raw = str(exc or "").strip().casefold()
    if "leading zeros" in raw or "octal" in raw:
        return "صيغة الرقم غير صالحة للحساب (لا يُسمح بأصفار بادئة مثل 026). أدخل أرقاماً صحيحة أو صيغ سؤالك للنص البحثي."
    if "division by zero" in raw:
        return "لا يمكن القسمة على صفر."
    if "exponent" in raw:
        return "الأس المطلوب كبير جداً أو غير مدعوم."
    if "magnitude" in raw or "too large" in raw:
        return "القيمة الرقمية تتجاوز الحد الأقصى المسموح به للحساب."
    if "too complex" in raw or "too long" in raw:
        return "التعبير الحسابي معقّد أو طويل جداً."
    if "empty" in raw:
        return "التعبير الحسابي فارغ."
    if "function not allowed" in raw or "node not allowed" in raw or "operator not allowed" in raw or "unsupported literal" in raw:
        return "التعبير الحسابي يحتوي على عملية أو صيغة غير مسموح بها."
    return "صيغة التعبير الحسابي غير صالحة. يرجى كتابة عملية رياضية واضحة بأرقام وعمليات (+ - * /)."


def _normalize_calc_text(text: str, *, explicit_calc: bool) -> str:
    """Normalize digits and strip dates, fiscal years, and doc references before calc detection."""
    cleaned = text.translate(_DIGIT_ONLY_TRANS)
    cleaned = _FULL_DATE_RE.sub(" ", cleaned)
    cleaned = _FISCAL_YEAR_CONTEXT_RE.sub(r"\1 ", cleaned)
    cleaned = _DOC_REF_SLASH_RE.sub(r"\1 ", cleaned)
    if not explicit_calc:
        cleaned = _LEADING_ZERO_SLASH_RE.sub(" ", cleaned)
        cleaned = _FISCAL_YEAR_SLASH_RE.sub(" ", cleaned)
        cleaned = _YEAR_RANGE_DASH_RE.sub(" ", cleaned)
    return cleaned.replace("×", "*").replace("÷", "/")


def llm_planner_enabled() -> bool:
    return os.getenv("ENABLE_LLM_PLANNER", "false").strip().lower() in ("1", "true", "yes")


@dataclass
class AgentPlan:
    intent: str
    needs_retrieval: bool
    needs_calc: bool
    calc_expression: str | None
    task_profile: str = "chat_fast"
    hits: list[Any] = field(default_factory=list)
    departments: tuple[str, ...] = ()
    planner_source: str = "deterministic"
    acl_authority: str = "deterministic_only"
    security_authority: str = "deterministic_only"
    explicit_calc: bool = False


def _matched_departments(text: str) -> tuple[str, ...]:
    found: list[str] = []
    for dept, words in _DEPT_KEYWORDS.items():
        if any(w in text for w in words):
            found.append(dept)
    return tuple(found)


def _is_out_of_scope(text: str) -> bool:
    return any(pat.search(text) for pat in _OUT_OF_SCOPE_PATTERNS)


def _is_doc_inventory_query(text: str) -> bool:
    from rag.arabic_normalize import normalize_arabic

    norm = normalize_arabic(text).casefold()
    return bool(
        _INVENTORY_COUNT_RE.search(norm)
        or _INVENTORY_LIST_RE.search(norm)
        or _INVENTORY_EXPLICIT_LIST_RE.search(norm)
    )


def deterministic_plan(message: str) -> AgentPlan:
    """تخطيط حتمي موسّع للعربية — لا يعتمد على النموذج في الأمان أو ACL أو الحساب."""
    text = message.strip()
    if _is_out_of_scope(text):
        return AgentPlan(
            intent=OUT_OF_SCOPE,
            needs_retrieval=False,
            needs_calc=False,
            calc_expression=None,
            task_profile="chat_fast",
            departments=(),
        )

    is_summary = _has_summary_word(text)
    if not is_summary and _is_doc_inventory_query(text):
        return AgentPlan(
            intent=DOC_INVENTORY,
            needs_retrieval=False,
            needs_calc=False,
            calc_expression=None,
            task_profile="chat_fast",
            departments=(),
            planner_source="deterministic",
            acl_authority="deterministic_only",
            security_authority="deterministic_only",
        )

    is_money = any(w in text for w in _MONEY_WORDS)
    explicit_calc = _has_explicit_calc(text)
    normalized_expr_text = _normalize_calc_text(text, explicit_calc=explicit_calc)
    has_expr_pattern = bool(re.search(r"\d\s*[+\-*/]\s*\d", normalized_expr_text))
    wants_calc = explicit_calc or has_expr_pattern
    is_contract = any(w in text for w in _CONTRACT_WORDS)
    is_compare = any(w in text for w in _POLICY_COMPARE_WORDS) and "الفرق الحسابي" not in text
    is_compliance = any(w in text for w in _COMPLIANCE_WORDS)
    has_doc_ref = _has_doc_ref(text)
    has_compound_cue = bool(_COMPOUND_CALC_CUE_RE.search(text.translate(_DIGIT_ONLY_TRANS)))
    departments = _matched_departments(text)
    expr = _extract_expression(text, explicit_calc=explicit_calc) if (wants_calc or is_money) else None
    if expr is None and explicit_calc:
        expr = _extract_prose_calc_expression(text, explicit_calc=True)

    needs_calc = bool(expr)
    if expr and (wants_calc or is_money):
        intent = MONEY if is_money else CALC
        needs_retrieval = bool(explicit_calc and has_doc_ref)
    elif wants_calc and not expr and not is_contract and (has_doc_ref or has_compound_cue):
        intent = MONEY if is_money else CALC
        needs_retrieval = True
        needs_calc = True
    elif is_summary:
        intent = SUMMARY
        needs_retrieval = True
    elif is_compare:
        intent = POLICY_COMPARE
        needs_retrieval = True
    elif is_compliance:
        intent = COMPLIANCE_CHECK
        needs_retrieval = True
    elif len(departments) >= 2:
        intent = MULTI_DEPT
        needs_retrieval = True
    elif wants_calc and not expr and not is_contract:
        # طلب حساب صريح بلا تعبير ⇒ نطلب التعبير ولا نخمّن.
        intent = CALC
        needs_retrieval = False
    elif is_contract:
        intent = CONTRACT
        needs_retrieval = True
    elif is_money:
        intent = MONEY
        needs_retrieval = True
    else:
        intent = GENERAL
        needs_retrieval = True

    reasoning_intents = {MONEY, CONTRACT, POLICY_COMPARE, COMPLIANCE_CHECK, SUMMARY, MULTI_DEPT}
    return AgentPlan(
        intent=intent,
        needs_retrieval=needs_retrieval,
        needs_calc=needs_calc,
        calc_expression=expr,
        task_profile="chat_reasoning" if intent in reasoning_intents else "chat_fast",
        departments=departments,
        planner_source="deterministic",
        acl_authority="deterministic_only",
        security_authority="deterministic_only",
        explicit_calc=explicit_calc,
    )


def plan(
    message: str,
    *,
    gateway: GatewayPort | None = None,
    tenant_id: str | None = None,
    requested_tier: str = "air_gapped",
) -> AgentPlan:
    """التخطيط الحتمي افتراضياً، مع مخطط LLM اختياري لا يملك أي قرار أمني أو مالي أو صلاحي."""
    base = deterministic_plan(message)
    if (
        not llm_planner_enabled()
        or gateway is None
        or base.intent in (OUT_OF_SCOPE, CALC, DOC_INVENTORY)
        or base.needs_calc
        or not hasattr(gateway, "complete_text")
    ):
        return base

    # LLM planner may ONLY refine safe retrieval intent & task_profile; it can never
    # bypass OUT_OF_SCOPE, modify ACL/sovereignty/budget, disable retrieval, or supply numbers.
    try:
        res = gateway.complete_text(  # type: ignore[attr-defined]
            task_profile="chat_fast",
            messages=[
                {
                    "role": "system",
                    "content": (
                        "صنّف نية السؤال المؤسسي العربي فقط إلى JSON بالشكل "
                        '{"intent":"...","task_profile":"chat_fast|chat_reasoning"}. '
                        f"القيم المسموحة لـ intent: {sorted(_SAFE_LLM_INTENTS)}. "
                        "لا تمنح أي صلاحية ولا تُجرِ أي حساب."
                    ),
                },
                {"role": "user", "content": redact_for_llm(message)},
            ],
            requested_tier=requested_tier,
            tenant_id=tenant_id,
            max_tokens=80,
            temperature=0.0,
        )
        raw_text = str((res or {}).get("text") or "").strip()
        match = re.search(r"\{.*\}", raw_text, re.DOTALL)
        if not match:
            return base
        parsed = json.loads(match.group(0))
        suggested_intent = str(parsed.get("intent") or "").strip()
        suggested_profile = str(parsed.get("task_profile") or "").strip()
        if suggested_intent not in _SAFE_LLM_INTENTS:
            return base
        if suggested_profile not in ("chat_fast", "chat_reasoning"):
            suggested_profile = base.task_profile
        return AgentPlan(
            intent=suggested_intent,
            needs_retrieval=True,
            needs_calc=base.needs_calc,
            calc_expression=base.calc_expression,
            task_profile=suggested_profile,
            departments=base.departments,
            planner_source="llm_assisted",
            acl_authority="deterministic_only",
            security_authority="deterministic_only",
        )
    except Exception:  # noqa: BLE001 - fail back to deterministic plan safely
        return base


_EXPR_RE = re.compile(r"[0-9][0-9\s,.*+/\-()%]*")


def _find_unique_adjacent_number(label: str, snippets: Sequence[str], *, require_pct: bool | None = None) -> tuple[str, bool] | None:
    """Resolve a single unambiguous numeric value adjacent to an Arabic label in retrieved text."""
    from rag.arabic_normalize import normalize_arabic

    core = _strip_modifier_prefix(label)
    target_norm = normalize_arabic(core)
    if len(target_norm) < 3:
        return None
    target_tokens = [t for t in target_norm.split() if len(t) >= 2]
    if not target_tokens:
        return None
    pattern = re.compile(r"\s+".join(re.escape(t) for t in target_tokens))
    num_re = re.compile(r"(?<!\d)(\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)\s*([%٪])?")

    values: set[tuple[str, bool]] = set()
    for snip in snippets:
        norm_snip = normalize_arabic(snip)
        for m in pattern.finditer(norm_snip):
            tail = norm_snip[m.end():m.end() + 45]
            nm = num_re.search(tail)
            if not nm:
                continue
            val = nm.group(1).replace(",", "")
            is_pct = bool(nm.group(2))
            if require_pct is not None and is_pct != require_pct:
                continue
            values.add((val, is_pct))
    if len(values) != 1:
        return None
    return next(iter(values))


def _resolve_pair_in_snippets(
    label_a: str,
    label_b: str,
    snippets: Sequence[str],
) -> tuple[tuple[str, bool], tuple[str, bool]] | None:
    """Prefer a unique co-located chunk containing both entities before cross-chunk fallback."""
    colocated_pairs: set[tuple[tuple[str, bool], tuple[str, bool]]] = set()
    for snip in snippets:
        a = _find_unique_adjacent_number(label_a, [snip])
        b = _find_unique_adjacent_number(label_b, [snip])
        if a is not None and b is not None:
            colocated_pairs.add((a, b))
    if len(colocated_pairs) == 1:
        return next(iter(colocated_pairs))
    if len(colocated_pairs) > 1:
        return None

    a = _find_unique_adjacent_number(label_a, snippets)
    b = _find_unique_adjacent_number(label_b, snippets)
    if a is not None and b is not None:
        return (a, b)
    return None


def _bind_doc_calc_expression(message: str, hits: Sequence[Any]) -> str | None:
    """Conservatively bind document values to explicit Arabic calc requests without guessing."""
    from decimal import Decimal

    snippets = [getattr(h, "snippet", "") or "" for h in hits if getattr(h, "snippet", "")]
    if not snippets:
        return None
    norm_msg = message.translate(_DIGIT_ONLY_TRANS)

    m_diff = _DIFF_BETWEEN_RE.search(norm_msg)
    if m_diff:
        pair = _resolve_pair_in_snippets(m_diff.group("a"), m_diff.group("b"), snippets)
        if pair is not None and pair[0][1] == pair[1][1]:
            return f"abs({pair[0][0]} - {pair[1][0]})"

    m_ratio = _RATIO_BETWEEN_RE.search(norm_msg)
    if m_ratio:
        pair = _resolve_pair_in_snippets(m_ratio.group("a"), m_ratio.group("b"), snippets)
        if pair is not None and pair[0][1] == pair[1][1] and Decimal(pair[1][0]) != 0:
            return f"(({pair[0][0]}) / ({pair[1][0]})) * 100"

    m_tax = _DOC_TAX_ON_LABEL_RE.search(norm_msg)
    if m_tax:
        rate = m_tax.group("rate").replace(",", "")
        amount = _find_unique_adjacent_number(m_tax.group("label"), snippets, require_pct=False)
        if amount is not None:
            return f"({amount[0]}) * ({rate} / 100)"
    return None


def _extract_expression(text: str, *, explicit_calc: bool = False) -> str | None:
    """يستخرج تعبيراً حسابياً صالحاً من النص العربي (يدعم الأرقام العربية-الهندية ويزيل فواصل الآلاف)."""
    normalized = _normalize_calc_text(text, explicit_calc=explicit_calc)
    for m in _EXPR_RE.finditer(normalized):
        expr = m.group(0).replace(",", "").strip()
        if not re.search(r"[+\-*/]", expr):
            continue
        if not re.fullmatch(r"[0-9\s.*+/\-()%]+", expr):
            continue
        return expr
    return None


# ------------------------------------------------------------------ التدفّق
def _classify_chat_error(exc: Exception) -> tuple[str, str]:
    """Map upstream/policy errors to safe user-facing Arabic codes and messages."""
    import httpx

    if isinstance(exc, httpx.HTTPStatusError):
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status == 429:
            return (
                "UPSTREAM_RATE_LIMITED",
                "مزوّد النماذج مشغول حالياً بحدّ الطلبات. أعد المحاولة بعد لحظات.",
            )
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return (
            "UPSTREAM_TIMEOUT",
            "استغرق مزوّد النماذج وقتاً أطول من المهلة المحدّدة. أعد المحاولة بعد قليل أو اختر نموذجاً أسرع من لوحة الإدارة.",
        )

    error_code = str(getattr(exc, "code", type(exc).__name__)).upper()
    error_messages = {
        "NO_ELIGIBLE_PROVIDER": "لا يوجد مزوّد مؤهّل ضمن مستوى السيادة المطلوب.",
        "EGRESS_MODE_BLOCKED": "رفضت سياسة الخروج الاتصال بهذا المزوّد.",
        "TENANT_TIER_BLOCKED": "مستوى المزوّد يتجاوز الحد السيادي للمستأجر.",
        "TENANT_NOT_FOUND": "المستأجر غير موجود أو غير مفعّل في قاعدة البيانات.",
        "BUDGET_EXCEEDED": "أُوقف الطلب لأن الميزانية الشهرية ستبلغ سقفها.",
        NumericVerificationError.code: str(exc),
    }
    return (
        error_code,
        error_messages.get(
            error_code,
            "تعذّر إكمال الإجابة الآن. حاول لاحقاً أو تواصل مع مسؤول النظام.",
        ),
    )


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
        logger.warning(
            "numeric guardrail rejected stage=compose tokens=%s streaming=False",
            violations,
        )
        self._audit(tenant_id, "guardrail.numeric_violation",
                    {"violations": violations, "attempt": 1, "stage": "compose"})
        self._audit(tenant_id, "guardrail.numeric_rejected",
                    {"violations": violations, "attempts": 1, "stage": "compose",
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
        p = plan(message, gateway=self.gateway, tenant_id=tenant_id, requested_tier=requested_tier)

        if p.intent == OUT_OF_SCOPE:
            self._audit(tenant_id, "chat.blocked.out_of_scope", {
                "intent": p.intent, "reason_code": "OUT_OF_SCOPE",
                "policy_applied": "deterministic_planner",
                "requested_tier": requested_tier,
            }, sovereignty_tier=requested_tier)
            yield AgentEvent("error", {
                "code": "OUT_OF_SCOPE",
                "message": "هذا الطلب خارج نطاق عمل المنصة المؤسسية أو يخالف سياسات الأمان.",
            })
            return

        if p.intent == DOC_INVENTORY:
            yield AgentEvent("tool_call", {"tool": "document_inventory", "query": message})
            list_fn = getattr(self.retriever, "list_authorized_documents", None) if self.retriever is not None else None
            if not callable(list_fn):
                self._audit(tenant_id, "chat.inventory.unavailable", {
                    "intent": p.intent, "reason_code": "INVENTORY_UNAVAILABLE",
                    "policy_applied": "pre_retrieval_acl",
                    "requested_tier": requested_tier,
                }, sovereignty_tier=requested_tier)
                yield AgentEvent("error", {
                    "code": "INVENTORY_UNAVAILABLE",
                    "message": "تعذّر الوصول إلى قائمة المستندات المصرّح بها حالياً.",
                })
                return
            try:
                docs = list(list_fn(ctx=ctx, policies=policies))
            except Exception as exc:  # noqa: BLE001
                self._audit(tenant_id, "chat.inventory.failed", {
                    "intent": p.intent, "reason_code": "INVENTORY_UNAVAILABLE",
                    "reason": f"{type(exc).__name__}: {exc}",
                    "policy_applied": "pre_retrieval_acl",
                    "requested_tier": requested_tier,
                }, sovereignty_tier=requested_tier)
                yield AgentEvent("error", {
                    "code": "INVENTORY_UNAVAILABLE",
                    "message": "تعذّر الوصول إلى قائمة المستندات المصرّح بها حالياً.",
                })
                return
            from rag.arabic_normalize import strip_control_chars

            max_listed = 50
            clean_docs = [
                {
                    "id": d.get("id"),
                    "filename": strip_control_chars(str(d.get("filename") or "مستند")),
                    "pages": d.get("pages"),
                }
                for d in docs
            ]
            shown = clean_docs[:max_listed]
            yield AgentEvent("tool_result", {
                "tool": "document_inventory",
                "count": len(clean_docs),
                "filenames": [d["filename"] for d in shown],
            })
            # Emit metadata-only citations (never chunk text, never unauthorized ACL tags).
            for i, d in enumerate(shown, start=1):
                pages = d.get("pages")
                meta_snip = (
                    f"بيانات وصفية للمستند — الصفحات: {pages}"
                    if pages is not None
                    else "بيانات وصفية للمستند"
                )
                yield AgentEvent("citation", {
                    "index": i,
                    "document_id": d.get("id"),
                    "filename": d["filename"],
                    "page": None,
                    "snippet": meta_snip,
                    "acl_tags": [],
                    "score": 1.0,
                })
            if not clean_docs:
                answer = "لا توجد مستندات نشطة مصرّح لك بالاطلاع عليها في قاعدة البيانات حالياً (العدد: 0)."
            else:
                lines = [
                    f"عدد المستندات النشطة المصرّح لك بالاطلاع عليها في قاعدة البيانات: {len(clean_docs)} مستند.",
                    "",
                ]
                for idx, d in enumerate(shown, start=1):
                    pages = d.get("pages")
                    suffix = f" (عدد الصفحات: {pages})" if pages is not None else ""
                    lines.append(f"{idx}. {d['filename']}{suffix}")
                if len(clean_docs) > max_listed:
                    lines.append(f"\n…بالإضافة إلى {len(clean_docs) - max_listed} مستندات أخرى.")
                lines.append("\nيعكس هذا العدد المستندات المتاحة ضمن صلاحيات حسابك فقط.")
                answer = "\n".join(lines)
            self._audit(tenant_id, "chat.inventory.completed", {
                "intent": p.intent, "count": len(clean_docs),
                "policy_applied": "pre_retrieval_acl",
                "requested_tier": requested_tier,
            }, sovereignty_tier=requested_tier)
            yield AgentEvent("token", {"text": answer})
            yield AgentEvent("done", {
                "answer": answer, "intent": p.intent, "citations": len(shown),
                "numeric_verified": True, "fallback_used": False,
                "cost_egp": 0.0, "provider": None, "model_used": None,
                "sovereignty_tier": requested_tier,
                "elapsed_ms": int((time.time() - started) * 1000),
            })
            return

        def _run_retrieval() -> tuple[list[Any], list[AgentEvent]]:
            evs: list[AgentEvent] = [AgentEvent("tool_call", {"tool": "retrieval", "query": message, "top_k": top_k})]
            try:
                found = list(self.retriever.search(message, ctx=ctx, policies=policies, top_k=top_k))  # type: ignore[union-attr]
            except Exception as exc:  # noqa: BLE001 - يسجل ثم يفشل الطلب صراحة
                model_name = getattr(getattr(self.retriever, "embedder", None), "model_id", None)
                self._audit(tenant_id, "chat.retrieval_failed", {
                    "intent": p.intent, "reason_code": "RETRIEVAL_FAILED",
                    "reason": f"{type(exc).__name__}: {exc}",
                    "policy_applied": "pre_retrieval_acl", "model_name": model_name,
                    "requested_tier": requested_tier,
                }, model_name=model_name, sovereignty_tier=requested_tier)
                evs.append(AgentEvent("error", {"code": "RETRIEVAL_FAILED",
                                                "message": "تعذّر الوصول إلى المستندات الآن. حاول لاحقاً."}))
                return [], evs
            evs.append(AgentEvent("tool_result", {"tool": "retrieval", "count": len(found)}))
            for i, h in enumerate(found, start=1):
                evs.append(AgentEvent("citation", {
                    "index": i,
                    "document_id": getattr(h, "document_id", None),
                    "filename": getattr(h, "filename", None),
                    "page": getattr(h, "page", None),
                    "snippet": getattr(h, "snippet", ""),
                    "acl_tags": list(getattr(h, "acl_tags", ()) or ()),
                    "score": round(float(getattr(h, "score", 0.0)), 4),
                }))
            return found, evs

        hits: list[Any] = []
        retrieval_done = False
        if p.needs_retrieval and self.retriever is not None:
            retrieval_done = True
            hits, rev_events = _run_retrieval()
            for ev in rev_events:
                yield ev
            if rev_events and rev_events[-1].type == "error":
                return

        calc_expr = p.calc_expression
        if p.needs_calc and not calc_expr and hits:
            calc_expr = _bind_doc_calc_expression(message, hits)

        tool_value: str | None = None
        fallback_retrieval_needed = False
        if p.needs_calc and calc_expr:
            yield AgentEvent("tool_call", {"tool": "calc", "expression": calc_expr})
            try:
                result = calculate(calc_expr)
                tool_value = result.value
                yield AgentEvent("tool_result", {"tool": "calc", "value": result.value,
                                                 "engine": result.engine, "elapsed_ms": result.elapsed_ms})
            except CalcError as exc:
                safe_msg = format_calc_error_ar(exc)
                if not p.explicit_calc and self.retriever is not None:
                    self._audit(tenant_id, "chat.calc_skipped_fallback_rag", {
                        "intent": p.intent, "reason_code": "CALC_FALLBACK_RAG",
                        "reason": str(exc), "policy_applied": "decimal_ast_calculator",
                    })
                    fallback_retrieval_needed = not retrieval_done
                else:
                    yield AgentEvent("tool_result", {"tool": "calc", "error": safe_msg})
                    self._audit(tenant_id, "chat.calc_failed", {
                        "intent": p.intent, "reason_code": "CALC_REJECTED",
                        "reason": str(exc), "policy_applied": "decimal_ast_calculator",
                    })
                    yield AgentEvent("error", {
                        "code": "CALC_REJECTED", "message": safe_msg,
                    })
                    return

        if fallback_retrieval_needed and self.retriever is not None:
            retrieval_done = True
            hits, rev_events = _run_retrieval()
            for ev in rev_events:
                yield ev
            if rev_events and rev_events[-1].type == "error":
                return

        if (p.needs_retrieval or fallback_retrieval_needed) and not hits:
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
            guardrail_stage = "stream_gate"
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
                guardrail_stage = "final_check"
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
                logger.warning(
                    "numeric guardrail rejected stage=%s tokens=%s streaming=True",
                    guardrail_stage,
                    violations,
                )
                self._audit(tenant_id, "guardrail.numeric_violation",
                            {"violations": violations, "attempt": 1,
                             "streaming": True, "stage": guardrail_stage})
                self._audit(tenant_id, "guardrail.numeric_rejected",
                            {"violations": violations, "attempts": 1,
                             "reason_code": NumericVerificationError.code,
                             "streaming": True, "stage": guardrail_stage})
                yield AgentEvent("error", {
                    "code": NumericVerificationError.code,
                    "message": str(exc),
                })
                return
            except Exception as exc:  # noqa: BLE001 - البوابة تسجل خطأ المزوّد بالتفصيل
                error_code, error_message = _classify_chat_error(exc)
                self._audit(tenant_id, f"chat.failed:{error_code}", {
                    "intent": p.intent, "reason_code": error_code,
                    "reason": f"{type(exc).__name__}: {exc}",
                    "policy_applied": "sovereign_gateway", "requested_tier": requested_tier,
                }, model_name=getattr(self.narrator, "last_model_name", None),
                    provider_id=getattr(self.narrator, "last_provider_id", None),
                    sovereignty_tier=(getattr(self.narrator, "last_sovereignty_tier", None)
                                      or requested_tier))
                yield AgentEvent("error", {"code": error_code, "message": error_message})
                return
            cost_egp = float(getattr(self.narrator, "last_cost_egp", 0.0) or 0.0)
            provider_id = getattr(self.narrator, "last_provider_id", None)
            provider_slug = getattr(self.narrator, "last_provider_slug", None)
            model_used = getattr(self.narrator, "last_model_name", None)
            sovereignty_tier = getattr(self.narrator, "last_sovereignty_tier", None) or requested_tier
            self._audit(tenant_id, "chat.turn.completed", {
                "intent": p.intent, "hits": len(hits), "cost_egp": cost_egp,
                "provider_id": provider_id, "pii": summarize_hits(find_pii(message)),
            })
            yield AgentEvent("done", {
                "answer": answer, "intent": p.intent, "citations": len(hits),
                "numeric_verified": True, "fallback_used": False,
                "cost_egp": cost_egp, "provider": provider_slug,
                "model_used": model_used,
                "sovereignty_tier": sovereignty_tier,
                "elapsed_ms": int((time.time() - started) * 1000),
            })
            return

        try:
            outcome = self.compose(message=message, p=p, hits=hits,
                                   tool_values={"calc": tool_value} if tool_value else {},
                                   tenant_id=tenant_id, requested_tier=requested_tier)
        except Exception as exc:  # noqa: BLE001 - البوابة تسجل خطأ المزوّد بالتفصيل
            error_code, error_message = _classify_chat_error(exc)
            self._audit(tenant_id, f"chat.failed:{error_code}", {
                "intent": p.intent, "reason_code": error_code,
                "reason": f"{type(exc).__name__}: {exc}",
                "policy_applied": "sovereign_gateway", "requested_tier": requested_tier,
            }, model_name=getattr(self.narrator, "last_model_name", None),
                provider_id=getattr(self.narrator, "last_provider_id", None),
                sovereignty_tier=(getattr(self.narrator, "last_sovereignty_tier", None)
                                  or requested_tier))
            yield AgentEvent("error", {"code": error_code, "message": error_message})
            return
        answer = outcome.text
        cost_egp = float(getattr(self.narrator, "last_cost_egp", 0.0) or 0.0) if self.narrator is not None else 0.0
        provider_id = getattr(self.narrator, "last_provider_id", None) if self.narrator is not None else None
        provider_slug = getattr(self.narrator, "last_provider_slug", None) if self.narrator is not None else None
        model_used = getattr(self.narrator, "last_model_name", None) if self.narrator is not None else None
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
            "model_used": model_used,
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
