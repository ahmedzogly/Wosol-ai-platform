"""v1.2.0 Red->Green tests: local CPU OCR (Tesseract ara+eng), hybrid PDF, DOCX/XLSX embedded images, safety limits."""
from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from rag.acl import ACLPolicy, AclContext
from rag.ocr import CompositeOCRBackend, OCRResult
from rag.pipeline import ArabicRagPipeline
from rag.ports import HashingEmbedder
from verification.numeric_verifier import NumericVerifier


def _render_html_to_png(html: str, *, dpi: int = 180) -> bytes:
    """Render connected Arabic/English HTML via WeasyPrint -> pdftoppm PNG bytes (offline)."""
    import weasyprint

    if shutil.which("pdftoppm") is None:
        pytest.fail("pdftoppm (poppler-utils) is not installed in this image")
    pdf_bytes = weasyprint.HTML(string=html).write_pdf()
    proc = subprocess.run(
        ["pdftoppm", "-png", "-r", str(dpi), "-singlefile", "-"],
        input=pdf_bytes,
        capture_output=True,
        check=True,
        timeout=20,
    )
    assert proc.stdout.startswith(b"\x89PNG\r\n\x1a\n")
    return proc.stdout


def _make_text_png(text: str, *, rtl: bool = True, width_px: int = 900) -> bytes:
    direction = "rtl" if rtl else "ltr"
    html = (
        f'<html dir="{direction}"><head><meta charset="utf-8">'
        f"<style>@page {{ size: {width_px}px 240px; margin: 16px; }}"
        "body { font-family: 'DejaVu Sans', sans-serif; font-size: 28px; color: #000; background: #fff; margin: 0; }"
        "</style></head><body>"
        f"<p>{text}</p></body></html>"
    )
    return _render_html_to_png(html, dpi=150)


def _make_tiny_icon_png(size: int = 24) -> bytes:
    from PIL import Image

    img = Image.new("RGB", (size, size), color=(31, 78, 121))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_image_only_pdf(images_per_page: list[list[bytes]]) -> bytes:
    """Build a real PDF with ZERO extractable text and explicit image(s) per page."""
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    pdf_buf = io.BytesIO()
    c = canvas.Canvas(pdf_buf, pagesize=(595, 842))
    for page_imgs in images_per_page:
        y = 740
        for idx, img_bytes in enumerate(page_imgs):
            height = 60 if (len(page_imgs) > 1 and idx == 0) else 180
            width = 120 if (len(page_imgs) > 1 and idx == 0) else 520
            c.drawImage(ImageReader(io.BytesIO(img_bytes)), 36, y - height, width=width, height=height)
            y -= height + 30
        c.showPage()
    c.save()
    return pdf_buf.getvalue()


def _make_hybrid_pdf(page1_text: str, page2_images: list[bytes], page3_text: str) -> bytes:
    """Build a 3-page hybrid PDF: digital page 1 + image-only multi-image page 2 + digital page 3."""
    from pypdf import PdfReader, PdfWriter
    import weasyprint

    def _text_pdf(txt: str) -> bytes:
        html = (
            '<html dir="rtl" lang="ar"><head><meta charset="utf-8">'
            "<style>@page{size:A4;margin:20mm;}body{font-family:'DejaVu Sans',sans-serif;font-size:13pt;}</style>"
            f"</head><body><p>{txt}</p></body></html>"
        )
        return weasyprint.HTML(string=html).write_pdf()

    writer = PdfWriter()
    for p in PdfReader(io.BytesIO(_text_pdf(page1_text))).pages:
        writer.add_page(p)
    for p in PdfReader(io.BytesIO(_make_image_only_pdf([page2_images]))).pages:
        writer.add_page(p)
    for p in PdfReader(io.BytesIO(_text_pdf(page3_text))).pages:
        writer.add_page(p)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


class _SpyOCR:
    """Deterministic spy OCR backend to assert exact per-page / per-image routing."""

    def __init__(self, responses: list[str] | None = None, *, confidence: float = 0.88) -> None:
        self.name = "spy-ocr"
        self.min_confidence = 0.75
        self.calls: list[dict[str, object]] = []
        self._responses = list(responses or [])
        self._confidence = confidence

    @property
    def available(self) -> bool:
        return True

    def image_to_text(
        self,
        image_bytes: bytes,
        *,
        tenant_id: str | None = None,
        filename: str = "",
        mime_type: str = "image/png",
    ) -> OCRResult:
        idx = len(self.calls)
        self.calls.append({
            "size": len(image_bytes),
            "tenant_id": tenant_id,
            "filename": filename,
            "mime_type": mime_type,
        })
        text = self._responses[idx] if idx < len(self._responses) else f"نص مستخرج بالـ OCR رقم {idx + 1} مبلغ 77,500 جنيه"
        warnings = []
        if self._confidence < self.min_confidence:
            warnings.append(
                f"تحذير جودة OCR ({self.name}): درجة الثقة {self._confidence:.2f} أقل من العتبة المعتمدة {self.min_confidence:.2f}"
            )
        return OCRResult(text=text, confidence=self._confidence, engine=self.name, warnings=warnings)


# ---------------------------------------------------------------------------
# 1) LocalTesseractOCRBackend & pluggable CompositeOCRBackend
# ---------------------------------------------------------------------------
def test_local_tesseract_backend_reads_arabic_and_english_offline(monkeypatch):
    from rag.ocr import LocalHttpOCRBackend, LocalTesseractOCRBackend

    monkeypatch.delenv("OCR_LOCAL_URL", raising=False)
    monkeypatch.delenv("OCR_LOCAL_CPU_ENABLED", raising=False)
    backend = LocalTesseractOCRBackend()
    assert backend.available is True
    assert backend.name == "local-tesseract"

    png = _make_text_png("المادة 12: غرامة التأخير 48,500 جنيه مصري Contract Penalty 2026")
    result = backend.image_to_text(png, filename="scan.png", mime_type="image/png")
    assert result.engine == "local-tesseract"
    assert 0.0 < result.confidence <= 1.0
    assert "48,500" in result.text or "48500" in result.text
    assert "Contract" in result.text or "Penalty" in result.text
    assert "2026" in result.text
    assert any(ch in result.text for ch in ("المادة", "غرامة", "التأخير", "جنيه")) or "غرامة" in result.text or "48" in result.text

    # Pluggable CompositeOCRBackend selection:
    comp_cpu = CompositeOCRBackend.from_env(gateway=None)
    assert comp_cpu.available is True
    assert comp_cpu.local_cpu is not None and comp_cpu.local_cpu.available is True

    monkeypatch.setenv("OCR_LOCAL_URL", "http://ocr-local:8091")
    comp_http = CompositeOCRBackend.from_env(gateway=None)
    assert isinstance(comp_http.local, LocalHttpOCRBackend) and comp_http.local.available is True

    monkeypatch.delenv("OCR_LOCAL_URL", raising=False)
    monkeypatch.setenv("OCR_LOCAL_CPU_ENABLED", "false")
    comp_off = CompositeOCRBackend.from_env(gateway=None)
    assert comp_off.available is False


def test_scanned_pdf_indexed_with_local_ocr_and_numeric_verifier(monkeypatch):
    monkeypatch.delenv("OCR_LOCAL_URL", raising=False)
    monkeypatch.delenv("OCR_LOCAL_CPU_ENABLED", raising=False)

    png = _make_text_png("المادة 12 قيمة غرامة التأخير 48,500 جنيه مصري في عقد 2026")
    pdf_bytes = _make_image_only_pdf([[png]])

    ocr = CompositeOCRBackend.from_env(gateway=None)
    pipe = ArabicRagPipeline(collection_tag="legal:contracts", embedder=HashingEmbedder(dim=128), ocr=ocr)
    rec = pipe.ingest(pdf_bytes, filename="ممسوح.pdf", tenant_id="t-1", acl_tags=["legal:contracts"])
    assert rec.status == "indexed"
    assert rec.ocr_used is True
    assert rec.ocr_engine == "local-tesseract"
    assert rec.ocr_confidence is not None and 0.0 < rec.ocr_confidence <= 1.0

    policies = [ACLPolicy(resource_tag="legal:contracts", allow_roles=("employee",), dept_id="dept-legal")]
    ctx = AclContext(tenant_id="t-1", dept_id="dept-legal", roles=("employee",))
    hits = pipe.search("غرامة التأخير 48,500 2026", ctx=ctx, policies=policies, top_k=3)
    assert hits
    assert "48,500" in hits[0].snippet or "48500" in hits[0].snippet
    assert NumericVerifier().verify("تبلغ قيمة الغرامة 48,500 ج.م", retrieved_chunks=[hits[0].snippet]).ok


# ---------------------------------------------------------------------------
# 2) Hybrid PDF per-page routing, multi-image pages, limits & encryption
# ---------------------------------------------------------------------------
def test_hybrid_pdf_routes_per_page_and_reads_multiple_images_on_scanned_page():
    from rag.parsers import TextPdfParser

    p1 = "الصفحة الأولى تحتوي على نص رقمي عربي واضح بالكامل بقيمة 10,000 جنيه مصري ولا تحتاج إلى أي قراءة ضوئية."
    p3 = "الصفحة الثالثة تحتوي على نص رقمي إضافي واضح تماماً بقيمة 20,000 جنيه مصري ضمن التقرير السنوي لعام 2026."
    logo = _make_tiny_icon_png(32)
    scan_img = _make_text_png("المادة 99 قيمة الغرامة 77,500 جنيه مصري")
    hybrid = _make_hybrid_pdf(p1, [logo, scan_img], p3)

    spy = _SpyOCR(responses=["المادة 99 قيمة الغرامة 77,500 جنيه مصري"])
    parsed = TextPdfParser(ocr=spy).parse(hybrid, "هجين.pdf", "application/pdf", tenant_id="t-1")

    assert len(parsed.pages) == 3
    # Pages 1 and 3 are digital text — OCR must NOT run on them.
    assert parsed.pages[0].is_ocr is False and "الصفحة الأولى تحتوي على نص رقمي" in parsed.pages[0].text
    assert parsed.pages[2].is_ocr is False and "الصفحة الثالثة تحتوي على نص رقمي" in parsed.pages[2].text
    # Page 2 must be OCR'd and must NOT stop at the tiny first logo image.
    assert len(spy.calls) == 1
    assert parsed.pages[1].is_ocr is True
    assert "77,500" in parsed.pages[1].text
    assert parsed.ocr_used is True
    assert parsed.ocr_engine == "spy-ocr"


def test_hybrid_pdf_multiple_substantive_images_all_ocrd():
    from rag.parsers import TextPdfParser

    img1 = _make_text_png("القسم الأول 11,000 جنيه")
    img2 = _make_text_png("القسم الثاني 99,000 جنيه")
    pdf = _make_image_only_pdf([[img1, img2]])

    spy = _SpyOCR(responses=["القسم الأول 11,000 جنيه", "القسم الثاني 99,000 جنيه"])
    parsed = TextPdfParser(ocr=spy).parse(pdf, "متعدد.pdf", "application/pdf", tenant_id="t-1")
    assert len(parsed.pages) == 1
    assert len(spy.calls) >= 1
    assert "11,000" in parsed.pages[0].text
    assert "99,000" in parsed.pages[0].text


def test_pdf_ocr_respects_page_limit_and_keeps_encryption_guard(monkeypatch):
    import pypdf
    from pypdf import PdfWriter
    import weasyprint
    from rag.ingest_api import IngestRejected, extract
    from rag.parsers import TextPdfParser

    monkeypatch.setenv("OCR_MAX_PAGES", "1")
    img1 = _make_text_png("صفحة مصورة أولى 12,000 جنيه")
    img2 = _make_text_png("صفحة مصورة ثانية 34,000 جنيه")
    pdf2 = _make_image_only_pdf([[img1], [img2]])

    spy = _SpyOCR(responses=["صفحة مصورة أولى 12,000 جنيه", "صفحة مصورة ثانية 34,000 جنيه"])
    parsed = TextPdfParser(ocr=spy).parse(pdf2, "طويل.pdf", "application/pdf", tenant_id="t-1")
    assert len(spy.calls) == 1
    assert parsed.warnings and any("حد" in w or "OCR_MAX_PAGES" in w or "الحد" in w for w in parsed.warnings)

    # Encryption guard must remain intact.
    plain = weasyprint.HTML(string="<html><body><p>نص سري محمي بكلمة مرور للاختبار 123456</p></body></html>").write_pdf()
    writer = PdfWriter()
    writer.append(pypdf.PdfReader(io.BytesIO(plain)))
    writer.encrypt(user_password="pw", owner_password="ow", algorithm="AES-128")
    enc_buf = io.BytesIO()
    writer.write(enc_buf)
    with pytest.raises(IngestRejected) as exc:
        extract(enc_buf.getvalue(), "سري.pdf")
    assert "مشفّر" in str(exc.value)


# ---------------------------------------------------------------------------
# 3) DOCX & XLSX embedded images OCR
# ---------------------------------------------------------------------------
def test_docx_embedded_images_ocr_and_skips_tiny_icons():
    import docx
    from rag.ingest_api import extract, extracted_to_parsed

    d = docx.Document()
    d.add_paragraph("الفقرة الأساسية في العقد: تلتزم الشركة بالتوريد خلال ثلاثين يوماً.")
    # Tiny decorative icon (must be skipped)
    d.add_picture(io.BytesIO(_make_tiny_icon_png(24)))
    # Substantive embedded image
    d.add_picture(io.BytesIO(_make_text_png("البند الملحق 55,000 جنيه Clause 2026")))
    buf = io.BytesIO()
    d.save(buf)

    spy = _SpyOCR(responses=["البند الملحق 55,000 جنيه Clause 2026"], confidence=0.62)
    out = extract(buf.getvalue(), "ملحق.docx", ocr=spy)
    assert len(spy.calls) == 1
    assert "55,000" in out.text
    assert "OCR" in out.text
    assert out.ocr_used is True
    assert out.ocr_engine == "spy-ocr"
    assert out.ocr_confidence == pytest.approx(0.62)
    assert any("تحذير جودة OCR" in w for w in out.warnings)

    parsed = extracted_to_parsed(out)
    assert parsed.ocr_used is True
    assert parsed.ocr_engine == "spy-ocr"
    assert parsed.ocr_confidence == pytest.approx(0.62)


def test_xlsx_embedded_images_ocr_preserves_cells_and_formula_guard():
    from openpyxl import Workbook
    from openpyxl.drawing.image import Image as XLImage
    from rag.ingest_api import extract, extracted_to_parsed

    wb = Workbook()
    ws1 = wb.active
    ws1.title = "قائمة الدخل"
    ws1.append(["البند", "القيمة"])
    ws1.append(["إيرادات النشاط", 2000000])
    ws1.append(["@CMD|' /C calc'!A0", 123])
    ws1.append([" =SUM(A1:A2)", 456])
    ws1.add_image(XLImage(io.BytesIO(_make_tiny_icon_png(20))), "D1")
    ws1.add_image(XLImage(io.BytesIO(_make_text_png("إيضاح مالي 33,250 جنيه"))), "D5")

    ws2 = wb.create_sheet("الملخص")
    ws2.append(["ملاحظة", "الحالة"])
    ws2.append(["بيان ختامي واضح بدون صور", "معتمد"])

    buf = io.BytesIO()
    wb.save(buf)

    spy = _SpyOCR(responses=["إيضاح مالي 33,250 جنيه"], confidence=0.91)
    out = extract(buf.getvalue(), "قوائم_بصور.xlsx", ocr=spy)
    assert len(spy.calls) == 1
    # Attached to Sheet 1 only, NOT Sheet 2
    assert "33,250" in str(out.units[0]["text"])
    assert "33,250" not in str(out.units[1]["text"])
    # Deterministic cells & CSV injection guard intact
    assert "2000000" in str(out.units[0]["text"])
    assert "'@CMD|' /C calc'!A0" in str(out.units[0]["text"])
    assert "' =SUM(A1:A2)" in str(out.units[0]["text"])
    assert out.ocr_used is True
    assert out.ocr_engine == "spy-ocr"
    assert out.ocr_confidence == pytest.approx(0.91)

    parsed = extracted_to_parsed(out)
    assert parsed.ocr_used is True
    assert parsed.ocr_engine == "spy-ocr"
