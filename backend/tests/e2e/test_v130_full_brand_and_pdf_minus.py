"""v1.3.0 Red->Green tests: full Wosol Navy/Cyan brand identity & PDF Unicode minus preservation."""
from __future__ import annotations

import datetime as _dt
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from agents.exporters import REPORT_LETTERHEAD, ExportBundle, _html, _pdf_text, to_pdf  # noqa: E402

OLD_GREEN_TOKENS = (
    "#0F5132",
    "#17724A",
    "#EAF4EE",
    "#F7F8F7",
    "#E3E8E4",
    "#CBD6CE",
    "#15201A",
    "#66756C",
    "#BFDDCB",
    "#D5E7DB",
    "#EFF4F0",
    "#F0F3F1",
    "#FBFCFB",
    "#FCFDFC",
    "#EEF3F0",
    "#F6F9F7",
    "#EEF7F1",
    "#F2F6F3",
    "#FAFCFA",
    "#E9EEEA",
    "#35443B",
    "rgba(15, 81, 50",
    "rgba(15, 40, 28",
)


def test_frontend_eliminates_old_green_theme_and_uses_sovereign_navy_cyan_default():
    css = (ROOT / "frontend" / "src" / "styles.css").read_text(encoding="utf-8")
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    main_ts = (ROOT / "frontend" / "src" / "main.ts").read_text(encoding="utf-8")

    css_upper = css.upper()
    html_upper = html.upper()
    for token in OLD_GREEN_TOKENS:
        assert token.upper() not in css_upper, f"old green/legacy palette token left in styles.css: {token}"
        assert token.upper() not in html_upper, f"old green/legacy palette token left in index.html: {token}"

    # Zero external CDN font/asset requests (100% offline).
    assert "fonts.googleapis.com" not in css.lower() and "fonts.googleapis.com" not in html.lower()
    assert "fonts.gstatic.com" not in css.lower() and "fonts.gstatic.com" not in html.lower()
    assert "http://" not in css.lower() and "https://" not in css.lower()

    # Sovereign Navy (#0B1221) + Technical Cyan (#06B6D4) identity, dark default.
    assert "#0b1221" in css.lower()
    assert "#06b6d4" in css.lower()
    assert "color-scheme: dark" in css.lower()
    assert "tabular-nums" in css.lower()
    assert "scrollbar-color" in css.lower() or "::-webkit-scrollbar" in css.lower()

    # Primary button uses technical cyan accent, NOT semantic --ok green or legacy --brand.
    primary_match = re.search(r"button\.primary\s*\{([^}]+)\}", css)
    assert primary_match is not None
    primary_block = primary_match.group(1).lower()
    assert "var(--ok)" not in primary_block
    assert "--accent" in primary_block or "#06b6d4" in primary_block

    # Preserve v1.2.9 topbar logo contract.
    assert re.search(r"header\.topbar\s*\{[^}]*background:\s*#0[bB]1221", css)
    assert re.search(r"\.brand-logo\s*\{[^}]*height:\s*(?:3[2-9]|40)px", css)

    # Theme toggle defaults to Sovereign Navy dark and supports clean light mode.
    assert 'id="theme-toggle"' in html
    assert 'data-theme="dark"' in html
    assert '[data-theme="light"]' in css

    # Semantic status chips stay defined strictly for status badges.
    for cls in (".chip.ok", ".chip.warn", ".chip.err"):
        assert cls in css

    # Source snippets use dir="auto" and inline padding/flex styles are refactored to CSS classes.
    assert '<p dir="auto">' in main_ts
    assert 'style="justify-content:space-between"' not in main_ts
    assert 'style="padding:5px 16px"' not in main_ts
    assert 'style="padding:4px 12px"' not in main_ts


def test_pdf_preserves_unicode_and_ascii_minus_signs_in_bidi():
    cases = [
        ("بلغ التغير \u22124.9% اليوم", "-4.9%"),
        ("القيمة \u22124.9 فقط", "-4.9"),
        ("القيمة \u2212 4.9 مع مسافة", "-4.9"),
        ("القيمة \u2212\u0664\u066b\u0669 عربية", "-4.9"),
        ("القيمة \uff0d4.9 عرض كامل", "-4.9"),
        ("القيمة \ufe634.9 صغيرة", "-4.9"),
        ("القيمة \u20134.9 شرطة", "-4.9"),
        ("القيمة -4.9% قياسية", "-4.9%"),
    ]
    for sample, expected in cases:
        rendered = _pdf_text(sample)
        assert re.search(
            rf'<bdi[^>]*dir="ltr"[^>]*>{re.escape(expected)}</bdi>', rendered
        ), f"failed to isolate negative number {expected!r} in {rendered!r}"
        # No stray Unicode minus sign left outside <bdi>.
        assert "\u2212" not in rendered and "\uff0d" not in rendered and "\ufe63" not in rendered

    # Numeric ranges must NOT convert the second bound into a negative number.
    range_html = _pdf_text("الفترة 2025\u20132026")
    assert ">-2026<" not in range_html

    # Trailing OCR minus sign (v1.2.8 fixture) must NOT become leading negative -4.990.
    ocr_html = _pdf_text("العجز 4.990- حالياً")
    assert ">-4.990<" not in ocr_html

    bundle = ExportBundle(
        title="تقرير السالب الموثّق",
        tenant_id="11111111-1111-1111-1111-111111111111",
        generated_by="tenant-admin",
        answer=(
            "1. انخفض المؤشر إلى \u22124.9% مقارنة بـ \u22127.0%.\n\n"
            "2. الفرق المقاس `\u22124.9` والنسخة الكاملة \uff0d12.5%.\n\n"
            "3. الفترة المرجعية 2025\u20132026 بتوقيت 23:55 UTC وتكلفة 0.0000 ج.م."
        ),
        columns=["#", "المستند", "الصفحة", "المقطع"],
        rows=[[1, "DOC-MINUS-2026.pdf", 1, "التغير \u22124.9% في 2026."]],
        sources=[{"filename": "DOC-MINUS-2026.pdf", "page": 1, "snippet": "التغير \u22124.9% في 2026.", "score": 0.9}],
        audit_seq=42,
        audit_hash="a1b2c3d4" * 8,
        cost_egp=0.0,
        generated_at=_dt.datetime(2026, 12, 21, 20, 30, 0),
        message_id="abcdef12-3456-7890-abcd-ef1234567890",
        content_sha256="0123456789abcdef" * 4,
    )
    html = _html(bundle)
    assert REPORT_LETTERHEAD in html
    assert "data:image/png;base64," in html
    assert html.count("تقرير موثّق") == 1
    assert '<code dir="ltr">-4.9</code>' in html
    assert re.search(r'<bdi[^>]*dir="ltr"[^>]*>-4\.9%</bdi>', html)
    assert re.search(r'<bdi[^>]*dir="ltr"[^>]*>-7\.0%</bdi>', html)
    assert re.search(r'<bdi[^>]*dir="ltr"[^>]*>-12\.5%</bdi>', html)
    assert re.search(r'<bdi[^>]*dir="ltr"[^>]*>23:55\s+UTC</bdi>', html)
    assert re.search(r'<bdi[^>]*dir="ltr"[^>]*>0\.0000</bdi>', html)

    pdf_bytes, engine = to_pdf(bundle)
    assert engine == "weasyprint" and pdf_bytes.startswith(b"%PDF-")

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=True) as tmp:
        tmp.write(pdf_bytes)
        tmp.flush()
        extracted = subprocess.check_output(["pdftotext", tmp.name, "-"], text=True)
    assert "-4.9%" in extracted, f"missing '-4.9%' in pdftotext output:\n{extracted}"
    assert "-7.0%" in extracted, f"missing '-7.0%' in pdftotext output:\n{extracted}"
    assert "-12.5%" in extracted, f"missing '-12.5%' in pdftotext output:\n{extracted}"
    assert "-4.9" in extracted
    assert "tenant-admin" in extracted


def test_app_version_bumped_to_130():
    app_py = (BACKEND / "app.py").read_text(encoding="utf-8")
    ver_match = re.search(r'version="(\d+)\.(\d+)\.(\d+)"', app_py)
    assert ver_match is not None and tuple(int(g) for g in ver_match.groups()) >= (1, 3, 0)
