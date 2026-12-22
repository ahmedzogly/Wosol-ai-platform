"""v1.3.2 Red->Green tests: generalized NumberGateStream & NumericVerifier.

Covers all 4 acceptance categories:
1) Structural Markdown exemptions (nested/indented/bold/heading lists 1..12, Arabic-Indic,
   and citation refs [1], [2], [1][4][5]) without leaking digits globally.
2) Numeric equivalence (Arabic-Indic <-> Western, trailing zeros, thousand separators,
   ASCII '-' <-> Unicode '−' minus, space before '%', fiscal year ranges 2025/2026 <-> 2026/2025).
3) Token-boundary buffering in NumberGateStream under 1-2 char and tricky split deltas,
   matching NumericVerifier decisions identically.
4) Zero relaxation on hallucinated factual numbers inside list bodies, headings, brackets,
   negative sign flips, year mismatches, or ungrounded semver.
"""
from __future__ import annotations

import random
import re
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from verification.number_gate import NumberGateStream, StreamNumberViolation  # noqa: E402
from verification.numeric_verifier import NumericVerifier  # noqa: E402

SOURCE_CHUNKS = [
    "حقق الميزان فائضاً قدره 2.8 مليار دولار خلال العام المالي 2025/2026.",
    "نمو القطاع 5.3% والتغير في العجز -4.9%، والاعتماد 1,500 ج.م.",
    "مقارنة الأداء: إصدار النواة الحالية V0.3.1-freeze (مستقرة).",
    "الفرق المحسوب 5.10%.",
]
TOOL_OUTPUTS = ["5.10"]


def _stream(parts: list[str], *, chunks=SOURCE_CHUNKS, tools=TOOL_OUTPUTS) -> str:
    gate = NumberGateStream(tool_outputs=tools, retrieved_chunks=chunks)
    out: list[str] = []
    for p in parts:
        safe = gate.push(p)
        if safe:
            out.append(safe)
    tail = gate.flush()
    if tail:
        out.append(tail)
    return "".join(out)


def _chunk_fixed(text: str, size: int) -> list[str]:
    return [text[i:i + size] for i in range(0, len(text), size)]


def _chunk_random(text: str, seed: int) -> list[str]:
    rng = random.Random(seed)
    parts: list[str] = []
    i = 0
    while i < len(text):
        step = rng.randint(1, 2)
        parts.append(text[i:i + step])
        i += step
    return parts


# ---------------------------------------------------------------------------
# 1) Structural Markdown Exemptions (lists, nested/indented, headings, bold, refs)
# ---------------------------------------------------------------------------
def test_structural_lists_1_to_12_indented_headings_bold_and_citations_pass():
    answer = (
        "## 1. ملخص النتائج\n"
        "### 3) التفاصيل التشغيلية\n"
        "## **2.** مؤشرات الأداء\n"
        "1. البند الأول [1]\n"
        "2. البند الثاني [2]\n"
        "  3. بند متداخل أول [1][4][5]\n"
        "    4) بند متداخل ثانٍ [1, 2, 3, 4, 5]\n"
        "5. البند الخامس\n"
        "6. البند السادس\n"
        "7. البند السابع\n"
        "  8. مهارة التحليل والتقارير\n"
        "9. البند التاسع\n"
        "10. البند العاشر\n"
        "11. البند الحادي عشر\n"
        "  12) البند الثاني عشر\n"
        "٨. بند بأرقام عربية-هندية [١][٢]\n"
        "**8.** بند عريض عند بداية سطر\n"
        "  **10.** بند عريض مزاح بمسافات\n"
        "**12)** بند عريض بقوس\n"
    )
    vr = NumericVerifier().verify(answer, tool_outputs=TOOL_OUTPUTS, retrieved_chunks=SOURCE_CHUNKS)
    assert vr.ok, vr.violations
    for mode_parts in (
        [answer],
        _chunk_fixed(answer, 1),
        _chunk_fixed(answer, 2),
        # Tricky SSE delta containing newline + heading/bold prefixes together:
        ["## 1. ملخص\n### 3) فرعي\n\n**", "8", ".", "**", " بند عريض\n  **", "12", ")", "**", " بند آخر\n  ", "8", ".", " متداخل\n", "1", "0", ".", " عاشر [", "1", "][", "4", "][", "5", "]"],
    ):
        emitted = _stream(mode_parts)
        assert emitted == "".join(mode_parts)


def test_list_marker_digit_never_exempts_same_digit_in_prose():
    """CRITICAL: '8.' as a list marker must NEVER allow hallucinated '8 سنوات' in body text!"""
    answer = (
        "1. بند أول.\n"
        "2. بند ثانٍ.\n"
        "3. بند ثالث.\n"
        "4. بند رابع.\n"
        "5. بند خامس.\n"
        "6. بند سادس.\n"
        "7. بند سابع.\n"
        "8. خبرة لمدة 8 سنوات في التحليل.\n"
    )
    vr = NumericVerifier().verify(answer, retrieved_chunks=["لا توجد أرقام سنوات هنا."])
    assert not vr.ok, "NumericVerifier MUST reject '8 سنوات' even when '8.' is a list marker!"
    assert any(str(v.value) == "8" for v in vr.violations)
    with pytest.raises(StreamNumberViolation):
        _stream(_chunk_fixed(answer, 1), chunks=["لا توجد أرقام سنوات هنا."], tools=())


# ---------------------------------------------------------------------------
# 2) Numeric Equivalence (Arabic-Indic, decimals, thousands, minus, % space, years)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("answer", [
    "نمو القطاع ٥٫٣% والتغير −4.9% عام ٢٠٢٦ [1].",
    "نمو القطاع 5.3 % والتغير -4.9 % عام 2025 [2].",
    "الفرق 5.1% والاعتماد 1500 ج.م في 2026/2025 [1][2].",
    "الاعتماد ١٬٥٠٠ ج.م والنمو 5.30% والعجز \u22124.90% [1].",
    "الفائض ٢٫٨ مليار دولار خلال 2025/2026 [1].",
    "العام المالي 2026 ثم 2025 والتغير \uff0d4.9% [1].",
    "الإصدار الحالي v0.3.1-freeze مستقر [3].",
    "العجز \ufe634.9% في الجدول |\u22124.9%|.",
])
def test_numeric_equivalence_matches_in_both_verifier_and_stream(answer: str):
    vr = NumericVerifier().verify(answer, tool_outputs=TOOL_OUTPUTS, retrieved_chunks=SOURCE_CHUNKS)
    assert vr.ok, (answer, vr.violations)
    assert _stream(_chunk_fixed(answer, 1)) == answer
    assert _stream(_chunk_fixed(answer, 2)) == answer


def test_negative_sign_flip_is_strictly_blocked():
    """Source has '-4.9%'; flipping to '+4.9%' or unsigned '4.9%' MUST be rejected!"""
    for bad in (
        "التغير بلغ +4.9% [2].",
        "التغير بلغ 4.9% [2].",
        "التغير بلغ 4.9 % [2].",
    ):
        vr = NumericVerifier().verify(bad, tool_outputs=TOOL_OUTPUTS, retrieved_chunks=SOURCE_CHUNKS)
        assert not vr.ok, f"expected sign-mismatch rejection for {bad!r}"
        with pytest.raises(StreamNumberViolation):
            _stream(_chunk_fixed(bad, 1))


# ---------------------------------------------------------------------------
# 3) Token-Boundary Buffering (explicit splits + randomized 1-2 char fuzzing)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("parts", [
    ["1", "0", ".", " بند عاشر سليم."],
    ["1", "2", ")", " بند ثاني عشر سليم."],
    ["[", "1", "]", "[", "4", "]", "[", "5", "]"],
    ["الفائض ", "2", ".", "8", " مليار دولار."],
    ["الإصدار ", "v", "0.3", ".1", "-freeze", " مستقر."],
    ["الاعتماد ", "1", ",", "5", "0", "0", " ج.م."],
    ["التغير ", "−", "4", ".", "9", " ", "%."],
    ["السنة ", "20", "25", "/", "20", "26", "."],
    ["\n**", "8", ".", "**", " مهارة البرمجة."],
    ["\n  ## ", "1", ".", " عنوان فرعي."],
])
def test_explicit_token_split_boundaries_pass_without_false_abort(parts: list[str]):
    joined = "".join(parts)
    assert _stream(parts) == joined
    vr = NumericVerifier().verify(joined, tool_outputs=TOOL_OUTPUTS, retrieved_chunks=SOURCE_CHUNKS)
    assert vr.ok, (joined, vr.violations)


def test_randomized_1_to_2_char_stream_matches_verifier_parity():
    good = (
        "## 1. ملخص تنفيذي\n"
        "1. الفائض 2.8 مليار دولار في 2025/2026 [1].\n"
        "  8. نمو القطاع ٥٫٣ % والفرق 5.1% [2].\n"
        "**10.** العجز −4.9% والاعتماد 1500 ج.م على v0.3.1-freeze [1][4][5].\n"
        "12) العام 2026 والعام 2025 متطابقان مع 2026/2025."
    )
    assert NumericVerifier().verify(good, tool_outputs=TOOL_OUTPUTS, retrieved_chunks=SOURCE_CHUNKS).ok
    for seed in range(25):
        assert _stream(_chunk_random(good, seed)) == good


# ---------------------------------------------------------------------------
# 4) Zero Relaxation on Hallucinated Factual Numbers
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("bad_answer", [
    "1. خبرة 8 سنوات في الذكاء الاصطناعي [1].",
    "8. خبرة لمدة 8 سنوات [1].",
    "## 1. زيادة الأرباح بنسبة 15% [1].",
    "### 3) المبلغ المعتمد 5000 ج.م [1].",
    "**8.** التوقعات لعام 2099 [1].",
    "10. يعمل على الإصدار v9.9.9 [3].",
    "1. المرجع [999] غير صحيح.",
    "1. القيمة [5000 ج.م] غير مسندة.",
    "1. العام المالي 2025/2099.",
    "25. رقم قائمة كبير غير مسموح.",
    "1. نسبة 5.3 ج.م خطأ وحدة.",
    "1. التغير 4.9% بدون إشارة سالب [2].",
])
def test_hallucinated_factual_numbers_strictly_blocked_everywhere(bad_answer: str):
    vr = NumericVerifier().verify(bad_answer, tool_outputs=TOOL_OUTPUTS, retrieved_chunks=SOURCE_CHUNKS)
    assert not vr.ok, f"NumericVerifier leaked hallucination: {bad_answer!r}"
    with pytest.raises(StreamNumberViolation):
        _stream(_chunk_fixed(bad_answer, 1))
    with pytest.raises(StreamNumberViolation):
        _stream(_chunk_random(bad_answer, seed=7))


def test_app_version_bumped_to_132():
    app_py = (BACKEND / "app.py").read_text(encoding="utf-8")
    ver_match = re.search(r'version="(\d+)\.(\d+)\.(\d+)"', app_py)
    assert ver_match is not None and tuple(int(g) for g in ver_match.groups()) >= (1, 3, 2)
