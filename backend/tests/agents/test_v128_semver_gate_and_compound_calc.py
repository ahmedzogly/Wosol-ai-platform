"""v1.2.8 Red->Green tests: grounded semantic version identifiers in NumberGateStream/NumericVerifier
and generalized co-located/prefixed Arabic compound calculation binding.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from agents.graph import _bind_doc_calc_expression, plan  # noqa: E402
from agents.tools.calc import calculate  # noqa: E402
from rag.ports import ScoredChunk  # noqa: E402
from verification.number_gate import NumberGateStream, StreamNumberViolation  # noqa: E402
from verification.numeric_verifier import NumericVerifier  # noqa: E402


DEC03_SNIPPET = (
    "مقترح عمل مشروع «بوصلة القرار» (DEC-03)\n"
    "إصدار النواة الحالية V0.3.1-freeze (مجمّدة ومستقرة)\n"
    "تم تجميد النسخة الحالية (v0.3.1-freeze) عبر أربع شاشات عاملة.\n"
    "كشف اتساع تقدير العجز من 4.990- إلى 7.0%-."
)


def _stream(parts: list[str], chunks: list[str], tools: list[str] = ()) -> str:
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


def test_grounded_semver_passes_number_gate_stream_and_verifier():
    # Streamed character-by-character just like SSE token deltas.
    answer = "يُلخّص مقترح بوصلة القرار إصدار النواة الحالية v0.3.1-freeze [1]."
    emitted = _stream(list(answer), [DEC03_SNIPPET])
    assert emitted == answer
    vr = NumericVerifier().verify(emitted, retrieved_chunks=[DEC03_SNIPPET])
    assert vr.ok, vr.violations


@pytest.mark.parametrize("bad_answer", [
    "إصدار النواة الحالية v0.4.1-freeze [1].",
    "إصدار النواة الحالية v9.9.9 [1].",
    "بلغت النسبة 0.3% في المقترح [1].",
    "اتسع العجز من 4.9% إلى 7.0% [1].",  # source has OCR '4.990-', NOT '4.9%'!
])
def test_ungrounded_semver_and_guessed_ocr_numbers_remain_strictly_blocked(bad_answer: str):
    vr = NumericVerifier().verify(bad_answer, retrieved_chunks=[DEC03_SNIPPET])
    assert not vr.ok, f"expected violation for {bad_answer!r}"
    with pytest.raises(StreamNumberViolation):
        _stream(list(bad_answer), [DEC03_SNIPPET])


def test_compound_bind_prefers_colocated_chunk_and_strips_shared_modifier_prefix():
    query = "احسب الفرق بين معدل نمو المحضرات الغذائية والملابس الجاهزة في الملخص التنفيذي"
    p = plan(query)
    assert p.needs_retrieval is True
    assert p.needs_calc is True

    hits = [
        ScoredChunk(
            chunk_id="c-11",
            document_id="d-exec",
            filename="الملخص التنفيذي.pdf",
            page=11,
            section_path="صفحة 11",
            snippet=(
                "فقد نمت السلع تامة الصنع مثل الملابس الجاهزة (24.8% )والمحضرات\n"
                "الغذائية المصنعة (29.9%) وكذلك حققت السلع نصف المصنعة نمواً قوياً بلغ (21.4%)."
            ),
            dense_score=0.3573,
            sparse_score=0.40,
            acl_tags=("finance:2026",),
        ),
        ScoredChunk(
            chunk_id="c-10",
            document_id="d-exec",
            filename="الملخص التنفيذي.pdf",
            page=10,
            section_path="صفحة 10",
            snippet="وصناعة الملابس الجاهزة محققاً 17%.",
            dense_score=0.2508,
            sparse_score=0.50,
            acl_tags=("finance:2026",),
        ),
        ScoredChunk(
            chunk_id="c-24",
            document_id="d-exec",
            filename="الملخص التنفيذي.pdf",
            page=24,
            section_path="صفحة 24",
            snippet="المطبوخة، والذهب والملابس الجاهزة، والأجهزة الكهربائية للاستعمال المنزلي.",
            dense_score=0.2931,
            sparse_score=0.40,
            acl_tags=("finance:2026",),
        ),
    ]
    expr = _bind_doc_calc_expression(query, hits)
    assert expr == "abs(29.9 - 24.8)"
    calc_res = calculate(expr)
    assert calc_res.value == "5.10"
    assert NumericVerifier().verify(
        "بلغ الفرق بين معدل نمو المحضرات الغذائية المصنعة (29.9%) والملابس الجاهزة (24.8%) نحو 5.1% [1].",
        tool_outputs=[calc_res.value],
        retrieved_chunks=[h.snippet for h in hits],
    ).ok


def test_compound_bind_supports_value_prefix_and_ratio_and_fails_closed_on_ambiguity():
    doc = "بلغت قيمة الإيرادات السياحية نحو 18.4 مليار دولار وبلغت قيمة رسوم قناة السويس نحو 4.4 مليار دولار."
    hit = ScoredChunk(
        chunk_id="c-23", document_id="d-1", filename="تقرير.pdf", page=23, section_path="ص23",
        snippet=doc, dense_score=0.7, sparse_score=0.8, acl_tags=("finance:2026",),
    )
    diff_expr = _bind_doc_calc_expression("احسب الفرق بين قيمة الإيرادات السياحية ورسوم قناة السويس", [hit])
    assert diff_expr == "abs(18.4 - 4.4)"
    assert calculate(diff_expr).value == "14.00"

    ratio_expr = _bind_doc_calc_expression("احسب نسبة رسوم قناة السويس إلى الإيرادات السياحية", [hit])
    assert ratio_expr == "((4.4) / (18.4)) * 100"
    assert calculate(ratio_expr).value == "23.91"

    # Conflicting co-located chunks MUST fail closed (return None, zero guessing).
    hit_conflict = ScoredChunk(
        chunk_id="c-25", document_id="d-1", filename="تقرير.pdf", page=25, section_path="ص25",
        snippet="بلغت قيمة الإيرادات السياحية نحو 19.0 مليار دولار ورسوم قناة السويس نحو 3.6 مليار دولار.",
        dense_score=0.6, sparse_score=0.7, acl_tags=("finance:2026",),
    )
    assert _bind_doc_calc_expression("احسب الفرق بين قيمة الإيرادات السياحية ورسوم قناة السويس", [hit, hit_conflict]) is None

    # Same chunk with two different values adjacent to one entity MUST also fail closed.
    hit_intra_ambig = ScoredChunk(
        chunk_id="c-26", document_id="d-1", filename="تقرير.pdf", page=26, section_path="ص26",
        snippet="بلغت الإيرادات السياحية 18.4 مليار دولار مقابل الإيرادات السياحية 16.7 مليار دولار ورسوم قناة السويس 4.4 مليار دولار.",
        dense_score=0.6, sparse_score=0.7, acl_tags=("finance:2026",),
    )
    assert _bind_doc_calc_expression("احسب الفرق بين قيمة الإيرادات السياحية ورسوم قناة السويس", [hit_intra_ambig]) is None
