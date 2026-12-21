"""v1.2.0 Red->Green tests: PDF ordered lists, header dedup & username, BiDi times/decimals/terms/stamp."""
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

from agents.exporters import REPORT_LETTERHEAD, ExportBundle, _html, to_pdf  # noqa: E402

SAMPLE_TENANT = "11111111-1111-1111-1111-111111111111"
SAMPLE_MSG_ID = "abcdef12-3456-7890-abcd-ef1234567890"
SAMPLE_SHA = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"


def _v120_bundle(*, title: str = "تقرير موثّق") -> ExportBundle:
    snippet = "نظام multi-tenant يعمل الساعة 23:55 UTC بتكلفة 0.0000 ج.م."
    return ExportBundle(
        title=title,
        tenant_id=SAMPLE_TENANT,
        generated_by="tenant-admin",
        answer=(
            "ملخص النقاط:\n\n"
            "1. العنصر الأول مع multi-tenant وتوقيت 23:55 UTC.\n"
            "2. العنصر الثاني بمبلغ 0.0000 ج.م.\n"
            "3. العنصر الثالث للتحقق.\n"
            "4. العنصر الرابع للتحقق.\n"
            "5. العنصر الخامس للتحقق.\n\n"
            "قائمة مرقمة بفواصل:\n\n"
            "1. خطوة أولى\n\n"
            "2. خطوة ثانية\n\n"
            "3. خطوة ثالثة\n\n"
            "4. خطوة رابعة\n\n"
            "5. خطوة خامسة\n"
        ),
        columns=["#", "المستند", "الصفحة", "المقطع"],
        rows=[[1, "DOC-SEC-2026.pdf", 2, snippet]],
        sources=[{"filename": "DOC-SEC-2026.pdf", "page": 2, "snippet": snippet, "score": 0.93}],
        audit_seq=12,
        audit_hash="a1b2c3d4e5f60718293a4b5c" + "0" * 40,
        cost_egp=0.0,
        generated_at=_dt.datetime(2026, 12, 20, 23, 55, 0),
        message_id=SAMPLE_MSG_ID,
        content_sha256=SAMPLE_SHA,
    )


def test_pdf_ordered_lists_number_sequentially_with_and_without_blank_lines():
    from pypdf import PdfReader

    html = _html(_v120_bundle())
    # Must produce exactly TWO <ol> blocks (one tight list + one blank-line-separated list), each with 5 <li>.
    ols = re.findall(r"<ol[^>]*>(.*?)</ol>", html, flags=re.DOTALL)
    assert len(ols) == 2, f"expected 2 <ol> lists, got {len(ols)}"
    for ol_inner in ols:
        assert len(re.findall(r"<li>", ol_inner)) == 5

    pdf_bytes, _ = to_pdf(_v120_bundle())
    text = "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf_bytes)).pages)
    for num in ("1", "2", "3", "4", "5"):
        assert text.count(f"{num}.") + text.count(f".{num}") >= 2, (
            f"missing sequential marker {num} in extracted PDF text:\n{text}"
        )


def test_pdf_header_keeps_full_username_and_avoids_duplicate_verified_report_title():
    from pypdf import PdfReader

    bundle = _v120_bundle(title="تقرير موثّق")
    html = _html(bundle)
    assert REPORT_LETTERHEAD in html
    assert html.count("تقرير موثّق") == 1, "تقرير موثّق must not appear duplicated in both letterhead and h1"
    assert "tenant-admin" in html
    assert SAMPLE_TENANT in html

    pdf_bytes, _ = to_pdf(bundle)
    text = "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf_bytes)).pages)
    assert "tenant-admin" in text
    assert SAMPLE_TENANT in text
    assert text.count("تقرير موثّق") == 1

    main_ts = (ROOT / "frontend" / "src" / "main.ts").read_text(encoding="utf-8")
    assert '"تقرير موثّق"' not in main_ts


def test_pdf_bidi_time_utc_decimals_mixed_terms_and_stamp_integrity():
    html = _html(_v120_bundle())
    # 23:55 UTC must be isolated as a single atomic LTR token (not 23 and 55 split).
    assert re.search(r'<bdi[^>]*dir="ltr"[^>]*>23:55\s+UTC</bdi>', html), (
        f"23:55 UTC was not isolated atomically:\n{html}"
    )
    # 0.0000 and multi-tenant must be atomically isolated in LTR.
    assert re.search(r'<bdi[^>]*dir="ltr"[^>]*>0\.0000</bdi>', html)
    assert re.search(r'<bdi[^>]*dir="ltr"[^>]*>multi-tenant</bdi>', html)
    # Footer stamp must keep SHA-256 label + hash together in one atomic LTR wrapper (and message_id separate).
    stamp_part = html.split('class="stamp"', 1)[1].split("</div>", 1)[0]
    assert re.search(rf'dir="ltr"[^>]*>SHA-256:\s*<bdi[^>]*dir="ltr"[^>]*>{re.escape(SAMPLE_SHA[:24])}…</bdi>', stamp_part), (
        f"SHA-256 label and hash are not grouped in LTR:\n{stamp_part}"
    )
    assert re.search(rf'<bdi[^>]*dir="ltr"[^>]*>{re.escape(SAMPLE_MSG_ID)}</bdi>', stamp_part)
