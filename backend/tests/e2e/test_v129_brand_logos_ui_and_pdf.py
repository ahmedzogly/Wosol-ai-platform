"""v1.2.9 Red->Green tests: Wosol brand assets optimization, frontend wiring, offline PDF logo, version 1.2.9."""
from __future__ import annotations

import base64
import datetime as _dt
import io
import logging
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from agents.exporters import REPORT_LETTERHEAD, ExportBundle, _html, to_pdf  # noqa: E402


def _sample_bundle() -> ExportBundle:
    snippet = "Annual revenue reached 2,400,000.50 EGP; نظام multi-tenant يعمل الساعة 23:55 UTC."
    return ExportBundle(
        title="تقرير موثّق",
        tenant_id="11111111-1111-1111-1111-111111111111",
        generated_by="tenant-admin",
        answer=(
            "ملخص تنفيذي:\n\n"
            "1. البند الأول.\n\n"
            "2. البند الثاني بتكلفة 0.0000 ج.م.\n\n"
            "3. البند الثالث للتحقق من التسلسل."
        ),
        columns=["#", "المستند", "الصفحة", "المقطع"],
        rows=[[1, "DOC-BRAND-2026.pdf", 1, snippet]],
        sources=[{"filename": "DOC-BRAND-2026.pdf", "page": 1, "snippet": snippet, "score": 0.92}],
        audit_seq=19,
        audit_hash="a1b2c3d4e5f60718293a4b5c" + "0" * 40,
        cost_egp=0.0,
        generated_at=_dt.datetime(2026, 12, 21, 20, 0, 0),
        message_id="abcdef12-3456-7890-abcd-ef1234567890",
        content_sha256="0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
    )


def _check_horizontal_logo(path: Path) -> None:
    from PIL import Image

    assert path.is_file(), f"missing horizontal logo asset: {path}"
    assert path.stat().st_size < 80_000, f"logo too large ({path.stat().st_size} bytes): {path}"
    with Image.open(path) as im:
        assert im.format == "PNG"
        assert im.mode == "RGBA"
        w, h = im.size
        assert 120 <= h <= 160, f"expected Retina height 120..160px, got {w}x{h}"
        ratio = w / h
        assert 1.9 <= ratio <= 2.35, f"logo does not look tightly cropped (w={w}, h={h}, ratio={ratio:.2f})"
        # Corners must stay transparent.
        for corner in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
            assert im.getpixel(corner)[3] == 0, f"expected transparent corner {corner} in {path}"


def test_brand_assets_exist_are_optimized_and_incoming_removed():
    from PIL import Image

    assert not (ROOT / "brand_incoming").exists(), "temporary brand_incoming/ directory must be removed"

    fe_public = ROOT / "frontend" / "public"
    favicon_png = fe_public / "favicon.png"
    apple_icon = fe_public / "apple-touch-icon.png"
    favicon_ico = fe_public / "favicon.ico"
    assert favicon_png.is_file(), "missing frontend/public/favicon.png"
    assert apple_icon.is_file(), "missing frontend/public/apple-touch-icon.png"
    assert favicon_ico.is_file(), "missing frontend/public/favicon.ico"
    assert favicon_ico.read_bytes()[:4] == b"\x00\x00\x01\x00"
    assert favicon_png.stat().st_size < 50_000
    assert apple_icon.stat().st_size < 80_000

    with Image.open(favicon_png) as im:
        assert im.format == "PNG"
        assert im.width == im.height and im.width in (64, 192)
    with Image.open(apple_icon) as im:
        assert im.format == "PNG"
        assert im.size == (180, 180)

    _check_horizontal_logo(fe_public / "brand" / "wosol-logo-dark.png")
    _check_horizontal_logo(BACKEND / "assets" / "brand" / "wosol-logo-light.png")


def test_frontend_wires_favicon_and_horizontal_logo_without_text_duplication():
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    css = (ROOT / "frontend" / "src" / "styles.css").read_text(encoding="utf-8")

    # Favicon + apple-touch-icon wired to static files (no legacy green inline SVG favicon).
    assert "data:image/svg+xml" not in html
    assert re.search(r'<link[^>]+rel="icon"[^>]+href="/favicon\.(?:png|ico)"', html)
    assert re.search(r'<link[^>]+rel="apple-touch-icon"[^>]+href="/apple-touch-icon\.png"', html)

    # Dark horizontal logo rendered with exact alt text, no duplicate plain-text brand title.
    assert re.search(r'<img[^>]+src="/brand/wosol-logo-dark\.png"[^>]*alt="منصة وصول"', html) or re.search(
        r'<img[^>]+alt="منصة وصول"[^>]*src="/brand/wosol-logo-dark\.png"', html
    )
    assert "brand-text" not in html
    assert "<b>وصول</b>" not in html

    # Existing controls & title remain intact.
    assert "<title>وصول | Wosol AI</title>" in html
    assert 'id="demo-auth-picker"' in html
    assert 'id="token-picker"' in html
    assert 'id="auth-status"' in html

    # Logo CSS uses balanced height (32px-40px) and topbar uses deep brand navy (#0B1221).
    assert re.search(r"\.brand-logo\s*\{[^}]*height:\s*(?:3[2-9]|40)px", css)
    assert re.search(r"header\.topbar\s*\{[^}]*background:\s*#0[bB]1221", css)


def test_pdf_embeds_light_logo_offline_and_preserves_v120_v122_guarantees(caplog):
    from pypdf import PdfReader

    logo_path = BACKEND / "assets" / "brand" / "wosol-logo-light.png"
    assert logo_path.is_file(), f"missing backend logo asset: {logo_path}"
    expected_b64 = base64.b64encode(logo_path.read_bytes()).decode("ascii")

    bundle = _sample_bundle()
    html = _html(bundle)

    # Embedded offline via data URI (no external URLs in <img> tags).
    assert f'src="data:image/png;base64,{expected_b64}"' in html
    img_tags = re.findall(r"<img\b[^>]*>", html, flags=re.IGNORECASE)
    assert len(img_tags) == 1
    assert "http://" not in img_tags[0].lower() and "https://" not in img_tags[0].lower()
    # Avoid repeating "منصة وصول" or "تقرير موثّق" in alt/heading.
    assert html.count("منصة وصول") == 1
    assert REPORT_LETTERHEAD in html
    assert html.count("تقرير موثّق") == 1
    assert 'dir="auto"' in html
    assert re.search(r'<bdi[^>]*dir="ltr"[^>]*>23:55\s+UTC</bdi>', html)
    assert re.search(r'<bdi[^>]*dir="ltr"[^>]*>0\.0000</bdi>', html)

    with caplog.at_level(logging.WARNING, logger="weasyprint"):
        pdf_bytes, engine = to_pdf(bundle)
    assert engine == "weasyprint"
    assert pdf_bytes.startswith(b"%PDF-")
    assert len(pdf_bytes) > 5_000
    weasy_warnings = [
        rec.getMessage() for rec in caplog.records
        if rec.name.startswith("weasyprint")
        and rec.levelno >= logging.WARNING
        and "unicode-bidi" not in rec.getMessage()
    ]
    assert not weasy_warnings, f"unexpected WeasyPrint warnings: {weasy_warnings}"

    text = "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf_bytes)).pages)
    assert "tenant-admin" in text
    assert "11111111-1111-1111-1111-111111111111" in text
    assert text.count("تقرير موثّق") == 1
    for num in ("1.", "2.", "3."):
        assert num in text or num[::-1] in text


def test_app_version_bumped_to_129():
    app_py = (BACKEND / "app.py").read_text(encoding="utf-8")
    ver_match = re.search(r'version="(\d+)\.(\d+)\.(\d+)"', app_py)
    assert ver_match is not None and tuple(int(g) for g in ver_match.groups()) >= (1, 2, 9)
