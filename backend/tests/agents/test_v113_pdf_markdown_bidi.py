"""v1.1.3 Red->Green tests: safe Markdown rendering, PDF BiDi isolation, single Sources section, UI polish."""
from __future__ import annotations

import datetime as _dt
import io
import re
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
ROOT = Path(__file__).resolve().parents[3]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from agents.exporters import ExportBundle, _html, _pdf_text, to_pdf  # noqa: E402

SAMPLE_UUID = "11111111-2222-3333-4444-555555555555"
SAMPLE_MSG_ID = "abcdef12-3456-7890-abcd-ef1234567890"
SAMPLE_SHA = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"


def _rich_bundle(*, duplicate_sources: bool = True) -> ExportBundle:
    sources = [
        {"filename": "DOC-LEG-2025-01.txt", "page": 1, "snippet": "غرامة التأخير 12.5% حتى 2026-12-20.", "score": 0.94},
        {"filename": "FIN-2026.xlsx", "page": 2, "snippet": "إجمالي العقد 2,400,000.50 ج.م.", "score": 0.88},
    ]
    rows = (
        [[i + 1, s["filename"], s["page"], s["snippet"]] for i, s in enumerate(sources)]
        if duplicate_sources
        else [["نسبة الغرامة", "12.5%"], ["القيمة", "2,400,000.50 ج.م"]]
    )
    cols = ["#", "المستند", "الصفحة", "المقطع"] if duplicate_sources else ["البند", "القيمة"]
    return ExportBundle(
        title="تقرير تحليل العقد — 2026-12-20",
        tenant_id=SAMPLE_UUID,
        generated_by="u-fin",
        answer=(
            "## ملخص تنفيذي\n\n"
            "قيمة الغرامة **12.5%** بإجمالي **2,400,000.50 ج.م** بتاريخ 2026-12-20 "
            f"(مرجع {SAMPLE_MSG_ID}) وببصمة `abc123def456`.\n\n"
            "- **البند الأول:** التوريد خلال 30 يوماً\n"
            "- *البند الثاني:* فحص الجودة\n\n"
            "| البند | القيمة |\n| --- | --- |\n| الغرامة | 12.5% |\n\n"
            "رابط آمن: [المرجع](https://example.gov.eg/doc) "
            "ورابط ضار: [اضغط](javascript:alert(1)) "
            "<script>alert('xss')</script> <img src=x onerror=alert(2)>"
        ),
        columns=cols,
        rows=rows,
        sources=sources,
        audit_seq=77,
        audit_hash="a1b2c3d4" * 8,
        cost_egp=0.003515,
        generated_at=_dt.datetime(2026, 12, 20, 14, 30, 0),
        message_id=SAMPLE_MSG_ID,
        content_sha256=SAMPLE_SHA,
    )


def test_pdf_renders_safe_markdown_without_raw_asterisks_or_xss():
    html = _html(_rich_bundle())
    assert "<strong>" in html
    assert "<em>" in html
    assert "<h2>" in html or "<h3>" in html
    assert "<li>" in html
    assert '<code dir="ltr">abc123def456</code>' in html
    assert "**" not in html
    assert "<script>" not in html.lower()
    assert "&lt;script&gt;" in html
    answer_section = html.split('class="answer"', 1)[1]
    assert "<img " not in answer_section.lower()
    assert "&lt;img src=x" in answer_section.lower()
    assert "javascript:" not in html.lower()
    assert 'href="https://example.gov.eg/doc"' in html


def test_pdf_isolates_decimals_dates_uuids_and_sha256_atomically():
    html = _html(_rich_bundle())
    # Dates, UUIDs, audit hash, SHA-256 and decimals must be inside single atomic LTR <bdi> tags.
    assert re.search(r'<bdi[^>]*dir="ltr"[^>]*>2026-12-20</bdi>', html)
    assert re.search(rf'<bdi[^>]*dir="ltr"[^>]*>{re.escape(SAMPLE_UUID)}</bdi>', html)
    assert re.search(rf'<bdi[^>]*dir="ltr"[^>]*>{re.escape(SAMPLE_MSG_ID)}</bdi>', html)
    assert re.search(rf'<bdi[^>]*dir="ltr"[^>]*>{re.escape(SAMPLE_SHA[:24])}…</bdi>', html)
    assert re.search(r'<bdi[^>]*dir="ltr"[^>]*>12\.5%</bdi>', html)
    assert re.search(r'<bdi[^>]*dir="ltr"[^>]*>2,400,000\.50</bdi>', html)

    # Also test standalone _pdf_text on date & UUID
    rendered = _pdf_text(f"بتاريخ 2026-12-20 والمعرف {SAMPLE_UUID}")
    assert re.search(r'<bdi[^>]*dir="ltr"[^>]*>2026-12-20</bdi>', rendered)
    assert re.search(rf'<bdi[^>]*dir="ltr"[^>]*>{re.escape(SAMPLE_UUID)}</bdi>', rendered)


def test_pdf_avoids_duplicate_consecutive_sources_section():
    dup_html = _html(_rich_bundle(duplicate_sources=True))
    assert dup_html.count("<h3>المصادر</h3>") == 1
    # Must NOT have both a top-level sources table AND a second <ul> sources list.
    after_answer = dup_html.split("class=\"answer\"", 1)[1]
    assert after_answer.count("DOC-LEG-2025-01.txt") == 1

    # Distinct data table must still render both data table AND sources list.
    distinct_html = _html(_rich_bundle(duplicate_sources=False))
    assert distinct_html.count("<h3>المصادر</h3>") == 1
    assert "نسبة الغرامة" in distinct_html
    assert "DOC-LEG-2025-01.txt" in distinct_html


def test_pdf_binary_generates_cleanly_with_markdown_and_bidi():
    data, engine = to_pdf(_rich_bundle(duplicate_sources=True))
    assert data.startswith(b"%PDF-") and engine == "weasyprint"


def test_frontend_routing_labels_upload_warnings_and_safe_markdown():
    main_ts = (ROOT / "frontend" / "src" / "main.ts").read_text(encoding="utf-8")
    for profile in ("chat_reasoning", "chat_fast", "vision_ocr", "embedding", "rerank"):
        assert f"{profile}:" in main_ts, f"missing Arabic label for {profile} in main.ts"
    assert "result.warnings" in main_ts
    assert "markdown" in main_ts.lower()
    assert (ROOT / "frontend" / "src" / "markdown.ts").is_file()
