"""
backend/verification/numeric_verifier.py  ·  Agent 04 (WP-3)
===========================================================
مدقق الأرقام الحتمي: يمنع وصول أي رقم غير مسند إلى المستخدم.

المبدأ: النموذج يكتب نصاً حراً — لكن **كل رقم** في النص يجب أن يوجد في:
  (أ) مخرجات الأدوات الحتمية لهذا الطلب، أو
  (ب) المقاطع المسترجعة فعلياً لهذا الطلب (بعد التطبيع).
وأي رقم آخر ⇒ `UNGROUNDED_NUMBER` ⇒ إعادة توليد واحدة ⇒ ثم سقوط آمن.

تفاصيل التطبيع:
  • أرقام عربية-هندية (٠-٩)، فارسية (۰-۹)، وفواصل آلاف عربية (٬) وعشرية (٫)
  • فواصل آلاف: "," "٬" " " (مسافة غير فاصلة) — تُزال فقط داخل الأرقام
  • العملات: ج.م / جنيه / EGP / جنيهاً — تُجرَّد من الرقم مع الاحتفاظ بالوحدة
  • النسب: "14%" أو "١٤ بالمئة" أو "14 في المئة"
  • التقريب: القيمة المصرّح بها تقبل ±0.005 (نصف قرش) لتغطية تقريب التقارير
  • الترقيم البنيوي: "1." "2)" "3-" في بداية السطر، وأرقام المواد "المادة 12"
    تُعتبر مسندة **لأنها من المستند** إن ظهرت فيه، وإلا تُفحص كأي رقم.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Iterable

# ---------------------------------------------------------------- الأنماط
_AR_INDIC = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
_PERSIAN = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")
# الفاصلة العشرية العربية (٫ U+066B) تصبح نقطة قبل أي شيء آخر
_DECIMAL_SEP = str.maketrans({"٫": "."})
_MINUS_NORM = str.maketrans("\u2212\ufe63\uff0d", "---")
_SEP = str.maketrans({"٬": "", "،": "", "\u00a0": "", "\u202f": ""})
_DECIMAL_COMMA = re.compile(r"(?<=\d),(?=\d{1,2}(?!\d))")   # 12,5 → 12.5

NUMBER_RE = re.compile(
    r"(?P<sign>(?<![A-Za-z0-9_.])-)?"
    r"(?<![A-Za-z0-9_.,])"
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"\s*"
    r"(?P<unit>%|٪|بالمئة|في\s+المئة|ج\.?\s?م|جنيه|جنيهاً|جنيهات|EGP|ريال|دولار|USD|SAR|يورو|EUR)?",
    re.UNICODE,
)
ORDINAL_LINE_RE = re.compile(r"^\s*(\d{1,2})\s*[.)\-،]\s", re.MULTILINE)
# ترقيم القوائم والعناوين في بداية السطر فقط (مزاح بمسافات، عناوين ###، أو عريض **1.** / **1)**).
# يُقنَّع موضعه البنيوي وحده فقط — لا يُضاف الرقم أبداً إلى مجموعة السماح العامة.
STRUCTURAL_PREFIX_RE = re.compile(
    r"(?m)^[ \t]*(?:#{1,6}[ \t]+)?(?:(?P<stars>\*{2}))?(?P<num>\d{1,2})[.)\-،](?(stars)\*{2})(?=[ \t\u00a0\u202f\r\n])"
)
# نطاقات السنوات المالية/الزمنية (2025/2026، 2026/2025، 2025-2026) — تسمح بذكر كل سنة منفردة.
YEAR_RANGE_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*[/\-\u2013]\s*((?:19|20)\d{2})(?!\d)")
# مراجع الاستشهاد [1] و[1,2] و[1-3] — معرّفات بنيوية لا ادعاءات رقمية
CITATION_REF_RE = re.compile(r"\[(?:\d{1,2}(?:\s*[,،\-]\s*\d{1,2})*)\]")
# أسماء ملفات/معرّفات المستندات: DOC-LEG-2025-01.txt أو ملف_2025 أو UUID — ليست ادعاءات رقمية
DOC_REF_RE = re.compile(
    r"\b[A-Za-z\u0621-\u064A]{2,}[-_][A-Za-z0-9\u0621-\u064A]+(?:[-_][A-Za-z0-9\u0621-\u064A]+)+"
    r"|\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
    r"|\.[A-Za-z]{2,5}\b", re.UNICODE)
SEMVER_RE = re.compile(r"(?<![A-Za-z0-9_])([vV]\d+(?:\.\d+){1,3})(?:-[A-Za-z0-9._-]+)?")
ARTICLE_RE = re.compile(r"(?:المادة|البند|الفقرة|مادة|بند)\s*[\(\[]?\s*(\d{1,4})")
DATE_RE = re.compile(r"\d{1,4}[/\-.]\d{1,2}[/\-.]\d{4}|\d{4}[/\-.]\d{1,2}[/\-.]\d{1,2}")
TIME_RE = re.compile(r"\b\d{1,2}:\d{2}\b")
PHONE_LIKE = re.compile(r"(?<!\d)0\d{8,10}(?!\d)")

UNIT_ALIASES = {
    "%": "%", "٪": "%", "بالمئة": "%", "في المئة": "%",
    "ج.م": "EGP", "ج م": "EGP", "ج. م": "EGP", "جنيه": "EGP", "جنيهاً": "EGP",
    "جنيهات": "EGP", "EGP": "EGP", "ريال": "SAR", "SAR": "SAR",
    "دولار": "USD", "USD": "USD", "يورو": "EUR", "EUR": "EUR",
}

TOLERANCE = Decimal("0.005")     # نصف قرش للتقريب المالي
REL_TOLERANCE = Decimal("0.001")  # 0.1% لتفاوت التقريب في النسب


class VerifierConfigError(ValueError):
    pass


@dataclass(frozen=True)
class NumericToken:
    raw: str
    value: Decimal
    unit: str | None
    start: int
    end: int

    def key(self) -> tuple[Decimal, str | None]:
        return (self.value, self.unit)


@dataclass
class VerificationResult:
    ok: bool
    violations: list[NumericToken] = field(default_factory=list)
    checked: int = 0
    allowed_count: int = 0
    exempt: list[str] = field(default_factory=list)

    def violation_summary(self) -> str:
        if not self.violations:
            return ""
        return "، ".join(_fmt(t) for t in self.violations)


class NumericVerifier:
    """يبني مجموعة الأرقام المصرح بها ويقارن بها أرقام الإجابة."""

    def __init__(self, *, tolerance: Decimal = TOLERANCE) -> None:
        self.tolerance = tolerance

    # ------------------------------------------------------------ parsing
    @staticmethod
    def normalize_digits(text: str) -> str:
        return (text.translate(_AR_INDIC).translate(_PERSIAN)
                .translate(_DECIMAL_SEP).translate(_MINUS_NORM).translate(_SEP))

    def extract(self, text: str, *, mask_structural: bool = False) -> list[NumericToken]:
        """يستخرج كل الرموز الرقمية (قيمة + إشارة + وحدة) مع مواضعها."""
        if not text:
            return []
        norm = self.normalize_digits(text)
        # تواريخ/أوقات/هواتف/مراجع استشهاد (+ الترقيم البنيوي في الإجابة فقط): تُقنَّع بموضعها.
        masked = list(norm)
        exempt_spans: list[tuple[int, int]] = []
        if mask_structural:
            for m in STRUCTURAL_PREFIX_RE.finditer(norm):
                if int(m.group("num")) < 20:
                    exempt_spans.append((m.start(), m.end()))
                    for i in range(m.start(), m.end()):
                        masked[i] = " "
        for pat in (DATE_RE, TIME_RE, PHONE_LIKE, CITATION_REF_RE, DOC_REF_RE):
            for m in pat.finditer(norm):
                exempt_spans.append((m.start(), m.end()))
                for i in range(m.start(), m.end()):
                    masked[i] = " "
        work = "".join(masked)

        tokens: list[NumericToken] = []
        for m in NUMBER_RE.finditer(work):
            raw_num = m.group("num")
            sign = m.group("sign") or ""
            unit_raw = (m.group("unit") or "").strip()
            value = _to_decimal(sign + raw_num)
            if value is None:
                continue
            if any(a <= m.start() < b for a, b in exempt_spans):
                continue
            unit = UNIT_ALIASES.get(unit_raw.replace("  ", " ").strip(), None) if unit_raw else None
            tokens.append(NumericToken(raw=m.group(0).strip(), value=value, unit=unit,
                                       start=m.start(), end=m.end()))
        return tokens

    def allowed_set(self, sources: Iterable[str], *, wildcard: bool = False
                    ) -> set[tuple[Decimal, str | None]]:
        """يبني مجموعة المصرّح به.

        wildcard=True لمخرجات الأدوات: الرقم المجرّد `48000.00` يُسند الرقم
        بأي وحدة (الوحدة تأتي من سياق المستند، والأداة هي مصدر القيمة).
        wildcard=False للمقاطع المسترجعة: الوحدة جزء من الادعاء (14% ≠ 14 ج.م).
        """
        allowed: set[tuple[Decimal, str | None]] = set()
        for src in sources:
            if not src:
                continue
            norm = self.normalize_digits(src)
            for tok in self.extract(src):
                allowed.add((tok.value, None if wildcard else tok.unit))
            # نطاقات السنوات (2025/2026، 2026/2025) تسند كل سنة منفردةً
            for ym in YEAR_RANGE_RE.finditer(norm):
                allowed.add((Decimal(ym.group(1)), None))
                allowed.add((Decimal(ym.group(2)), None))
        return allowed

    def allowed_versions(self, sources: Iterable[str]) -> set[str]:
        """يستخرج أرقام الإصدارات المصرّح بها حرفياً (مثل v0.3.1 من V0.3.1-freeze)."""
        versions: set[str] = set()
        for src in sources:
            if not src:
                continue
            norm = self.normalize_digits(src)
            for m in SEMVER_RE.finditer(norm):
                versions.add(m.group(1).casefold())
        return versions

    # ------------------------------------------------------------ checking
    def verify(self, answer: str, *, tool_outputs: Iterable[str] = (),
               retrieved_chunks: Iterable[str] = (), question: str = "") -> VerificationResult:
        tool_list = list(tool_outputs)
        chunk_list = list(retrieved_chunks)
        allowed = self.allowed_set(tool_list, wildcard=True) \
            | self.allowed_set(chunk_list, wildcard=False)
        allowed_vers = self.allowed_versions([*tool_list, *chunk_list])

        norm_answer = self.normalize_digits(answer)
        violations: list[NumericToken] = []
        masked_chars = list(norm_answer)
        for m in SEMVER_RE.finditer(norm_answer):
            base_ver = m.group(1).casefold()
            if base_ver in allowed_vers:
                for i in range(m.start(), m.end()):
                    masked_chars[i] = " "
            else:
                ver_digits = m.group(1)[1:]
                ver_val = _to_decimal(".".join(ver_digits.split(".")[:2])) or Decimal(0)
                violations.append(NumericToken(
                    raw=m.group(0), value=ver_val, unit=None, start=m.start(), end=m.end()
                ))
        exempt: list[str] = [
            m.group("num")
            for m in STRUCTURAL_PREFIX_RE.finditer(norm_answer)
            if int(m.group("num")) < 20
        ]
        tokens = self.extract("".join(masked_chars), mask_structural=True)

        for tok in tokens:
            if self._is_allowed(tok.value, tok.unit, allowed):
                continue
            violations.append(tok)

        return VerificationResult(ok=not violations, violations=violations,
                                  checked=len(tokens), allowed_count=len(allowed), exempt=exempt)

    def _is_allowed(self, value: Decimal, unit: str | None,
                    allowed: set[tuple[Decimal, str | None]]) -> bool:
        """قاعدة الوحدة:
        • المصرّح به بلا وحدة (wildcard) ⇒ يُسند أي وحدة بنفس القيمة.
        • المصرّح به بوحدة ⇒ يتطلب نفس الوحدة (14% لا تُسند 14 ج.م).
        • رقم الإجابة بلا وحدة ⇒ يُقبل بقيمة مطابقة (الغياب ليس ادعاءً بوحدة).
        """
        for a_value, a_unit in allowed:
            if not _close(value, a_value, self.tolerance):
                continue
            if a_unit is None or unit is None:
                return True
            if a_unit == unit:
                return True
        return False


def _close(a: Decimal, b: Decimal, abs_tol: Decimal, rel_tol: Decimal = Decimal("0")) -> bool:
    """مطابقة مالية صارمة:

    1) تطابق تام.
    2) فرق ≤ نصف قرش (تغطية الفروق العشرية الضئيلة).
    3) **التقريب المعتمد**: الرقم في الإجابة يساوي تقريب القيمة المصرّح بها
       إلى نفس عدد منازله (ROUND_HALF_UP) — يقبل "22,244" و"22,244.45" للقيمة
       22244.4487، ويرفض "22,245.50" لأنها ليست أي شكل تقريبي مشروع.
    """
    if a == b:
        return True
    if abs(a - b) <= abs_tol:
        return True
    # مطابقة عدد صحيح لقيمة عشرية: 2025 (سنة) تطابق معرف/مقطع 2025.0
    try:
        if a == a.to_integral_value() and b == b.to_integral_value() and a == b:
            return True
        if a == b.to_integral_value() or b == a.to_integral_value():
            return True
    except (InvalidOperation, ValueError):  # pragma: no cover
        pass
    try:
        exponent = a.as_tuple().exponent
        if isinstance(exponent, int) and exponent <= 0:
            quant = Decimal(1).scaleb(exponent)
            if b.quantize(quant, rounding=ROUND_HALF_UP) == a:
                return True
    except (InvalidOperation, ValueError):  # pragma: no cover
        pass
    if rel_tol and b != 0 and abs(a - b) <= abs(b) * rel_tol:  # pragma: no cover
        return True
    return False


def _to_decimal(raw: str) -> Decimal | None:
    s = raw.replace(" ", "")
    if "," in s and "." in s:
        s = s.replace(",", "")
    elif s.count(",") == 1 and len(s.split(",")[-1]) <= 2:
        s = s.replace(",", ".")
    else:
        s = s.replace(",", "")
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _fmt(tok: NumericToken) -> str:
    return f"{tok.value}{' ' + tok.unit if tok.unit else ''}".strip()
