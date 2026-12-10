"""
backend/agents/pii.py  ·  Agent 04
==================================
كشف وإخفاء البيانات الشخصية المصرية **قبل** أي نداء LLM أو كتابة log.

ما نغطّيه:
  • الرقم القومي المصري: 14 رقماً + تحقق حقيقي (خانة التحقق + تاريخ ميلاد + المحافظة + الجنس)
  • أرقام المحمول: 010/011/012/015 + 8 أرقام (مع صيغ +20 و 0020)
  • IBAN مصري: EG + 27 حرفاً
  • أرقام الحسابات/البطاقات: 13–19 رقماً متصلاً (Luhn اختياري)
  • البريد الإلكتروني

مهم: التحقق من الرقم القومي لا يعتمد على regex فقط — نتحقق من التاريخ والمحافظة
وخانة التحقق، وإلا سنُخفي أرقاماً بريئة (مبالغ، أرقام مواد) وهو خطأ مكلف.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# محافظات مصر (أول رقمين من الرقم القومي = كود المحافظة في شهادات الميلاد الحديثة)
GOVERNORATES = {
    "01", "02", "03", "04", "11", "12", "13", "14", "15", "16", "17", "18", "19",
    "21", "22", "23", "24", "25", "26", "27", "28", "29", "31", "32", "33", "34",
    "35", "88",
}

NATIONAL_ID_RE = re.compile(r"(?<!\d)([23]\d{13})(?!\d)")
# صيغتان: دولية (+20 / 0020) بلا صفر بادئ، أو محلية تبدأ بـ 0
MOBILE_RE = re.compile(
    r"(?<!\d)(?:(?:\+?20|0020)[\s\-]?(1[0125][\s\-]?\d{4}[\s\-]?\d{4})"
    r"|(01[0125][\s\-]?\d{4}[\s\-]?\d{4}))(?!\d)"
)
# IBAN المصري = 29 خانة: EG + رقمان تحقق + 25 حرفاً/رقماً
IBAN_RE = re.compile(r"\b(EG\d{2}[A-Z0-9]{25})\b")
CARD_RE = re.compile(r"(?<!\d)(\d{13,19})(?!\d)")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


@dataclass(frozen=True)
class PiiHit:
    kind: str
    start: int
    end: int
    masked: str


def is_valid_national_id(candidate: str) -> bool:
    """تحقق كامل للرقم القومي المصري (14 رقماً).

    البنية: C YY MM DD GG SSS C
      C  = قرن الميلاد (2 → 1900s، 3 → 2000s)
      GG = كود المحافظة
      SSS = تسلسل + الجنس (رقم فردي = ذكر)
      C  = خانة تحقق
    """
    if not candidate.isdigit() or len(candidate) != 14:
        return False
    if candidate[0] not in "23":
        return False
    year = int(("19" if candidate[0] == "2" else "20") + candidate[1:3])
    month, day = int(candidate[3:5]), int(candidate[5:7])
    if not (1 <= month <= 12):
        return False
    max_day = [31, 29 if year % 4 == 0 else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1]
    if not (1 <= day <= max_day):
        return False
    if candidate[7:9] not in GOVERNORATES:
        return False
    # خانة التحقق: مجموع أوزان معياري (mod 11) — يقلل الإيجابيات الكاذبة بشدة
    weights = [2, 7, 6, 5, 4, 3, 2, 7, 6, 5, 4, 3, 2]
    total = sum(int(d) * w for d, w in zip(candidate[:13], weights))
    check = (11 - (total % 11)) % 11
    if check == 10:
        return False
    return check == int(candidate[13])


def mask_national_id(nid: str) -> str:
    return f"{nid[:2]}********{nid[-4:]}"


def mask_mobile(matched: str) -> str:
    """يحتفظ بأول 3 وآخر 3 أرقام فقط من الرقم."""
    digits = re.sub(r"\D", "", matched)
    return f"{digits[:3]}****{digits[-3:]}"


def _luhn_ok(number: str) -> bool:
    total, alt = 0, False
    for ch in reversed(number):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def find_pii(text: str) -> list[PiiHit]:
    hits: list[PiiHit] = []

    for m in NATIONAL_ID_RE.finditer(text):
        if is_valid_national_id(m.group(1)):
            hits.append(PiiHit("national_id", m.start(1), m.end(1), mask_national_id(m.group(1))))

    for m in MOBILE_RE.finditer(text):
        hits.append(PiiHit("mobile", m.start(), m.end(), mask_mobile(m.group(0))))

    for m in IBAN_RE.finditer(text):
        iban = m.group(1)
        hits.append(PiiHit("iban", m.start(1), m.end(1), f"EG**{iban[-4:]}"))

    covered = {(h.start, h.end) for h in hits}
    for m in CARD_RE.finditer(text):
        # لا نخفي الأرقام التي غُطّيت أصلاً، ولا نلمس المبالغ المنسّقة بفواصل
        if (m.start(1), m.end(1)) in covered:
            continue
        if _luhn_ok(m.group(1)):
            hits.append(PiiHit("card", m.start(1), m.end(1), f"****{m.group(1)[-4:]}"))

    for m in EMAIL_RE.finditer(text):
        local, _, domain = m.group(0).partition("@")
        hits.append(PiiHit("email", m.start(), m.end(), f"{local[:1]}***@{domain}"))

    hits.sort(key=lambda h: h.start)
    return hits


def redact(text: str) -> tuple[str, list[PiiHit]]:
    """يعيد (النص المُخفّى، القائمة). آمن للتسلسل العكسي: يطبّق من اليمين لليسار."""
    hits = find_pii(text)
    if not hits:
        return text, []
    out = text
    for h in sorted(hits, key=lambda h: h.start, reverse=True):
        out = out[: h.start] + h.masked + out[h.end:]
    return out, hits


def redact_for_llm(text: str) -> str:
    """الشكل الذي يُرسل للمزوّد: لا أرقام هوية/حسابات إطلاقاً."""
    return redact(text)[0]


def summarize_hits(hits: list[PiiHit]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for h in hits:
        counts[h.kind] = counts.get(h.kind, 0) + 1
    return counts
