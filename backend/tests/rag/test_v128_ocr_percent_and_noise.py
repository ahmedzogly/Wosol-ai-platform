"""v1.2.8 Red->Green tests: accurate % / signed decimal OCR, low-confidence Latin noise cleanup,
and CPU-safe latency bounds in LocalTesseractOCRBackend.
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from rag.ocr import (  # noqa: E402
    DEFAULT_PDF_RASTER_DPI,
    LocalTesseractOCRBackend,
    _clean_arabic_ocr_noise_words,
    _is_numeric_repair_suspect,
)


def _render_dec03_sample_png(dpi: int) -> bytes:
    import weasyprint

    html = '''<html dir="rtl" lang="ar"><head><meta charset="utf-8">
    <style>
    @page { size: A4; margin: 16mm; }
    body { font-family: 'DejaVu Sans', sans-serif; font-size: 11pt; color: #111; line-height: 1.5; }
    table { width: 100%; border-collapse: collapse; margin-top: 8px; }
    td, th { border: 1px solid #999; padding: 6px; text-align: right; font-size: 10pt; }
    .ltr { direction: ltr; unicode-bidi: embed; }
    </style></head><body>
    <h2>مقترح عمل مشروع «بوصلة القرار» (<span class="ltr">DEC-03</span>)</h2>
    <p>إصدار النواة الحالية <span class="ltr">v0.3.1-freeze</span> — توثيق الأرقام والنسب المالية باستخدام <span class="ltr">RAG</span> و<span class="ltr">SQL</span> و<span class="ltr">UUID</span>.</p>
    <table>
    <tr><th>الشاشة / الوحدة</th><th>النتيجة والمؤشر</th></tr>
    <tr><td>السيناريوهات</td><td>هيمنة فوائد الدين المحلي (<span class="ltr">~87%</span> بمتوسط عمر <span class="ltr">2.92</span> سنة).</td></tr>
    <tr><td>المقارنة الزمنية</td><td>اتساع تقدير العجز من <span class="ltr">-4.9%</span> إلى <span class="ltr">-7.0%</span> موثقاً برقم الصفحة الأصلية.</td></tr>
    <tr><td>المجموعة المرجعية</td><td>دقة رقمية وإسناد مصادر <span class="ltr">100%</span> وهلوسة حسابية <span class="ltr">0.0%</span> في الحالات المختبرة.</td></tr>
    <tr><td>القطاعات الصناعية</td><td>نمت الملابس الجاهزة (<span class="ltr">24.8%</span>) والمحضرات الغذائية المصنعة (<span class="ltr">29.9%</span>).</td></tr>
    </table>
    </body></html>'''
    pdf = weasyprint.HTML(string=html).write_pdf()
    proc = subprocess.run(
        ["pdftoppm", "-png", "-r", str(dpi), "-singlefile", "-"],
        input=pdf,
        capture_output=True,
        check=True,
        timeout=20,
    )
    return proc.stdout


def test_percent_suspect_detector_flags_corrupted_percent_shapes_only():
    for bad in ("(-8790", "(8796-", "4.990-", "4.996-", "7.090-", "7.096-.", "0.09", "0.096", "10096", "9619.00", "9029.6"):
        assert _is_numeric_repair_suspect({"text": bad, "width": 60, "height": 20}), bad
    for clean in ("المالية", "DEC-03", "2026", "48,500", "2.92", "RAG"):
        assert not _is_numeric_repair_suspect({"text": clean, "width": 50, "height": 20}), clean


def test_clean_arabic_ocr_noise_strips_low_conf_latin_garbage_and_keeps_acronyms():
    line_words = [
        {"text": "تحت", "conf": 95.0},
        {"text": "UL,", "conf": 32.0},
        {"text": "حارس", "conf": 94.0},
        {"text": "الأرقام", "conf": 96.0},
        {"text": "باستخدام", "conf": 93.0},
        {"text": "RAG", "conf": 91.0},
        {"text": "و", "conf": 90.0},
        {"text": "SQL", "conf": 88.0},
        {"text": "و", "conf": 90.0},
        {"text": "UUID", "conf": 52.0},  # acronym must survive even at lower conf
        {"text": "Le", "conf": 41.0},
        {"text": "اختبارات", "conf": 92.0},
        {"text": "el", "conf": 38.0},
        {"text": "التضليل", "conf": 91.0},
        {"text": "DEC-03", "conf": 85.0},
    ]
    cleaned = [w["text"] for w in _clean_arabic_ocr_noise_words(line_words)]
    for garbage in ("UL,", "Le", "el"):
        assert garbage not in cleaned
    for keep in ("تحت", "حارس", "الأرقام", "RAG", "SQL", "UUID", "DEC-03", "اختبارات", "التضليل"):
        assert keep in cleaned

    # English header/footer lines must stay completely untouched.
    en_line = [
        {"text": "Page", "conf": 95.0},
        {"text": "1", "conf": 95.0},
        {"text": "of", "conf": 45.0},
        {"text": "3", "conf": 95.0},
    ]
    assert [w["text"] for w in _clean_arabic_ocr_noise_words(en_line)] == ["Page", "1", "of", "3"]


def test_local_tesseract_reads_negative_decimal_and_zero_percentages_accurately():
    assert DEFAULT_PDF_RASTER_DPI >= 200
    png = _render_dec03_sample_png(DEFAULT_PDF_RASTER_DPI)
    backend = LocalTesseractOCRBackend()
    started = time.perf_counter()
    res = backend.image_to_text(png, filename="dec03_bench.pdf", mime_type="image/png")
    elapsed_s = time.perf_counter() - started

    assert elapsed_s < 15.0, f"OCR too slow on CPU: {elapsed_s:.2f}s"
    for expected in ("87%", "4.9%", "7.0%", "0.0%", "100%", "24.8%", "29.9%", "DEC-03", "RAG", "SQL"):
        assert expected in res.text, f"missing {expected!r} in OCR output:\n{res.text}"
    for corrupted in ("8790", "8796", "4.990", "4.996", "7.090", "7.096", "0.096", "10096"):
        assert corrupted not in res.text, f"found corrupted token {corrupted!r} in OCR output:\n{res.text}"
