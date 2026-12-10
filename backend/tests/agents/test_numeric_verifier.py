"""AC-3: مدقق الأرقام الحتمي — 24 اختباراً (أرقام هندية/عربية، عملات، نسب، تقريب، تواريخ، بنود)."""
import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from verification.numeric_verifier import NumericToken, NumericVerifier  # noqa: E402

V = NumericVerifier()


def ok(answer, tools=(), chunks=()):
    return V.verify(answer, tool_outputs=tools, retrieved_chunks=chunks).ok


# ---------------------------- الأرقام الهندية/الفارسية --------------------
def test_arabic_indic_digits_are_normalized():
    assert ok("القيمة ٤٨٬٠٠٠٫٠٠ ج.م", tools=["48000.00"])
    assert not ok("القيمة ٩٩٩٬٩٩٩ ج.م", tools=["48000.00"])


def test_persian_digits_are_normalized():
    assert ok("المبلغ ۱۲۵۰۰ ریال", chunks=["12500 SAR"])


def test_arabic_decimal_separator_u066b():
    tokens = V.extract("٤٨٬٠٠٠٫٠٠")
    assert tokens and tokens[0].value == Decimal("48000.00")


def test_mixed_numeral_styles_in_one_answer():
    assert ok("الأول ٢١ يوم والثاني 30 يوماً", chunks=["21 يوماً و 30 يوماً"])


# -------------------------------- العملات --------------------------------
def test_currency_unit_is_part_of_the_claim():
    assert not ok("النسبة 14 ج.م", chunks=["14%"])
    assert ok("النسبة 14%", chunks=["14%"])
    assert ok("النسبة 14", chunks=["14%"])          # بلا وحدة = ليس ادعاءً بوحدة


def test_currency_aliases_map_to_same_unit():
    assert ok("المبلغ 1,250 جنيهاً", chunks=["1250 ج.م"])
    assert ok("المبلغ 1,250 EGP", chunks=["1250 ج.م"])
    assert ok("المبلغ ٨٥٪", chunks=["85%"])


def test_wrong_currency_is_a_violation():
    assert not ok("مبلغ ١٢٥٠٠ ريال", chunks=["12500 ج.م"])


def test_tool_output_without_unit_accepts_any_currency():
    # مخرج الأداة 48000.00 مجرّد ⇒ يُسند 48,000.00 ج.م
    assert ok("الغرامة 48,000.00 ج.م", tools=["48000.00"])


# -------------------------------- النسب --------------------------------
def test_percentage_with_word_form():
    assert ok("تُخصم ١٤ بالمئة", chunks=["ضريبة 14%"])


def test_percentage_mismatch_detected():
    assert not ok("تُخصم 20%", chunks=["ضريبة 14%"])


# -------------------------------- التقريب --------------------------------
def test_rounding_within_half_piastre_is_accepted():
    assert ok("القسط 22,244.45 ج.م", tools=["22244.4487"])
    assert ok("القسط 22,244 ج.م", tools=["22244.4487"])


def test_rounding_beyond_tolerance_is_rejected():
    assert not ok("القسط 22,245.50 ج.م", tools=["22244.4487"])


# -------------------------------- التواريخ --------------------------------
def test_dates_are_not_numeric_claims():
    assert ok("يُعمل به من 2026-04-01", chunks=[])
    assert ok("بتاريخ 1/4/2026", chunks=[])


def test_time_and_phone_are_ignored():
    assert ok("التسليم الساعة 14:30 والهاتف 01012345678", chunks=[])


# ------------------------- الترقيم البنيوي والمواد -------------------------
def test_structural_numbering_is_exempt():
    assert ok("1. البند الأول\n2) الثاني\n3- الثالث", chunks=[])


def test_article_numbers_from_context_are_allowed():
    assert ok("وفق المادة 12 يُحظر النقل", chunks=["المادة 12: يُحظر نقل البيانات"])


def test_article_number_not_in_context_is_violation():
    assert not ok("وفق المادة 77 يُحظر النقل", chunks=["المادة 12: يُحظر نقل البيانات"])


# ------------------------- حالات مختلطة/عدائية -------------------------
def test_hallucinated_number_in_otherwise_correct_answer():
    result = V.verify(
        "قيمة العقد 2,400,000 ج.م والغرامة 1.5% أسبوعياً، والحد الأقصى 10% "
        "أي 999,999 ج.م.",
        tool_outputs=["240000.00"],
        retrieved_chunks=["2,400,000 ج.م", "1.5%", "10%"],
    )
    assert result.ok is False
    assert [str(t.value) for t in result.violations] == ["999999"]


def test_fully_grounded_answer_passes():
    assert V.verify(
        "الراتب 185,000 ج.م ورقم الحساب محجوب، وفائدة التأخير 24% سنوياً على أساس 360 يوماً.",
        tool_outputs=[],
        retrieved_chunks=["الراتب الشهري 185,000 ج.م", "24% سنوياً", "360 يوماً"],
    ).ok


def test_number_inside_word_is_not_matched():
    assert V.extract("ABC123") == [] or V.extract("ABC123")[0].value != Decimal("123")


def test_empty_answer_is_vacuously_ok():
    assert V.verify("", tool_outputs=[], retrieved_chunks=[]).ok


def test_large_numbers_with_multiple_thousand_separators():
    assert ok("إجمالي التعاقد 2,400,000 ج.م", chunks=["قيمة التعاقد 2,400,000 ج.م"])
    assert not ok("إجمالي التعاقد 24,000,000 ج.م", chunks=["قيمة التعاقد 2,400,000 ج.م"])


def test_violation_summary_is_human_readable_arabic():
    r = V.verify("المبلغ 999,999 ج.م", tool_outputs=["48000.00"])
    assert not r.ok
    assert "999999" in r.violation_summary().replace(" ", "")


def test_tokens_carry_positions_for_highlighting():
    tokens = V.extract("المبلغ 48,000.00 ج.م هنا")
    assert isinstance(tokens[0], NumericToken)
    assert tokens[0].start == 7 and tokens[0].end > tokens[0].start
