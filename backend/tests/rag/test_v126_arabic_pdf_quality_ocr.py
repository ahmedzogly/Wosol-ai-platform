"""v1.2.6 Red->Green tests: detect corrupted Arabic PDF text layers and route page to whole-page OCR."""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from rag.acl import ACLPolicy, AclContext  # noqa: E402
from rag.ocr import OCRResult  # noqa: E402
from rag.parsers import TextPdfParser, assess_pdf_text_quality  # noqa: E402
from rag.pipeline import ArabicRagPipeline  # noqa: E402
from rag.ports import HashingEmbedder  # noqa: E402

CORRUPTED_PAGE_TEXT = (
    "ﻳـﺔ اﻟﻨﻘﺪ  اﻟﺴﻴﺎﺳﺔ  ﻟﺠﻨﺔ  ﻗﺮرت \n"
    "24  ﻳﻮم  ﻓﻲ  اﻟﻤﺮﻛــﺰي  ﻟﻠﺒﻨﻚ \n"
    "ﺳﻌﺮي  ﺗﺜﺒﻴﺖ  2026  ﺳﺒﺘﻤﺒﺮ \n"
    "ﻟﻠﻴﻠﺔ  واﻹﻗﺮاض  اﻹﻳﺪاع  ﻋﺎﺋﺪ \n"
    "اﻟﺮﺋﻴﺴﻴﺔ  اﻟﻌﻤﻠﻴﺔ  وﺳﻌﺮ  واﺣﺪة \n"
    "%19.00  ﻋﻨﺪ  اﻟﻤﺮﻛﺰي  ﻟﻠﺒﻨﻚ \n"
    "فترة تقديم إقرارات الضرائب العقارية حتى نهاية ديسمبر ٦٢٠٢ م \n"
    "2 0 2 6 / 2 0 2 5ق ميزان المدفوعات في العام المالي حق \n"
)

CLEAN_PAGE_TEXT = (
    "التقرير المالي الشهري - أكتوبر 2026\n"
    "تحول ميزان المدفوعات إلى تحقيق فائضاً كلياً بلغ نحو 2.8 مليار دولار "
    "خلال العام المالي 2025/2026 مقابل عجز كلي بلغ نحو 2.1 مليار دولار خلال العام السابق."
)


def test_assess_pdf_text_quality_flags_corrupted_layers_and_passes_clean_text():
    assert assess_pdf_text_quality(CORRUPTED_PAGE_TEXT) == "broken_arabic_presentation_forms"
    assert assess_pdf_text_quality("نص (cid:12) غير (cid:45) مفهوم (cid:88) تماماً.") == "broken_cmap_glyphs"
    assert assess_pdf_text_quality("م ر ح ب ا ب ك م ف ي ت ق ر ي ر ا ل م ا ل ي ة ا ل س ن و ي ا ل م ع ت م د") == "fragmented_arabic_text"
    assert assess_pdf_text_quality("\ufffd" * 10 + "نص تالف تماماً") == "broken_cmap_glyphs"

    # Clean standard Arabic, BOM-prefixed Arabic, and clean English must NOT trigger OCR.
    assert assess_pdf_text_quality(CLEAN_PAGE_TEXT) is None
    assert assess_pdf_text_quality("\ufeff" + CLEAN_PAGE_TEXT) is None
    assert assess_pdf_text_quality("Executive Summary FY 2025/2026 surplus USD 2.8 billion.") is None


def test_text_pdf_parser_routes_only_corrupted_page_to_whole_page_ocr_and_replaces_text(monkeypatch):
    import pypdf
    import rag.ocr as ocr_mod

    raster_calls: list[int] = []
    ocr_calls: list[dict[str, object]] = []

    class _FakeImg:
        data = b"\x89PNG\r\n\x1a\nfake"
        name = "logo.png"

    class _FakePage:
        def __init__(self, txt: str, imgs=()):
            self._txt = txt
            self.images = list(imgs)

        def extract_text(self):
            return self._txt

    class _FakeReader:
        pages = [_FakePage(CORRUPTED_PAGE_TEXT, [_FakeImg()]), _FakePage(CLEAN_PAGE_TEXT)]
        is_encrypted = False

        def __init__(self, _stream):
            pass

    class _SpyOCR:
        name = "local-tesseract"
        min_confidence = 0.75

        @property
        def available(self):
            return True

        def image_to_text(self, image_bytes, *, tenant_id=None, filename="", mime_type="image/png"):
            ocr_calls.append({"size": len(image_bytes), "mime": mime_type, "filename": filename})
            return OCRResult(
                text=(
                    "قررت لجنة السياسة النقدية تثبيت أسعار العائد.\x00\n"
                    "حقق ميزان المدفوعات في العام المالي 2025/2026 فائضاً كلياً بلغ 2.8 مليار دولار."
                ),
                confidence=0.91,
                engine="local-tesseract",
            )

    monkeypatch.setattr(pypdf, "PdfReader", _FakeReader)
    monkeypatch.setattr(
        ocr_mod,
        "rasterize_pdf_page",
        lambda _data, page_num, **_kw: raster_calls.append(page_num) or b"\x89PNG\r\n\x1a\nraster",
    )

    parsed = TextPdfParser(ocr=_SpyOCR()).parse(b"%PDF-1.7 fake", "الملخص التنفيذي.pdf", "application/pdf")
    assert len(parsed.pages) == 2
    assert parsed.ocr_used is True
    assert parsed.ocr_engine == "local-tesseract"
    # Only page 1 (corrupted) must be rasterized as a full page (not just embedded logo!).
    assert raster_calls == [1]
    assert len(ocr_calls) == 1
    assert parsed.pages[0].is_ocr is True
    assert "\x00" not in parsed.pages[0].text
    assert "2025/2026" in parsed.pages[0].text
    assert "2.8" in parsed.pages[0].text
    # Corrupted reversed text MUST be replaced, not concatenated.
    assert "٦٢٠٢" not in parsed.pages[0].text
    assert "ﻳـﺔ" not in parsed.pages[0].text
    assert parsed.pages[0].location_meta and parsed.pages[0].location_meta.get("reason") == "broken_arabic_presentation_forms"
    # Clean page 2 must stay untouched digital text.
    assert parsed.pages[1].is_ocr is False
    assert parsed.pages[1].text == CLEAN_PAGE_TEXT.strip()


def test_corrupted_page_without_ocr_keeps_text_with_warning_and_respects_page_cap(monkeypatch):
    import pypdf
    import rag.ocr as ocr_mod

    class _FakePage:
        images = []

        def extract_text(self):
            return CORRUPTED_PAGE_TEXT

    class _FakeReader:
        pages = [_FakePage(), _FakePage()]
        is_encrypted = False

        def __init__(self, _stream):
            pass

    monkeypatch.setattr(pypdf, "PdfReader", _FakeReader)

    # 1) No OCR backend available: keep extracted text, emit clear Arabic warning.
    no_ocr = TextPdfParser(ocr=None).parse(b"%PDF-1.7 fake", "تالف.pdf", "application/pdf")
    assert no_ocr.ocr_used is False
    assert len(no_ocr.pages) == 2
    assert no_ocr.pages[0].text == CORRUPTED_PAGE_TEXT.strip()
    assert no_ocr.warnings and any("تلف" in w for w in no_ocr.warnings)

    # 2) Respect OCR_MAX_PAGES cap.
    monkeypatch.setenv("OCR_MAX_PAGES", "1")
    monkeypatch.setattr(ocr_mod, "rasterize_pdf_page", lambda _d, _p, **_k: b"\x89PNG\r\n\x1a\nr")
    calls = 0

    class _CountingOCR:
        name = "local-tesseract"
        available = True
        min_confidence = 0.75

        def image_to_text(self, *_a, **_kw):
            nonlocal calls
            calls += 1
            return OCRResult(
                text="حقق ميزان المدفوعات في العام المالي 2025/2026 فائضاً كلياً بلغ 2.8 مليار دولار.",
                confidence=0.88,
                engine="local-tesseract",
            )

    capped = TextPdfParser(ocr=_CountingOCR()).parse(b"%PDF-1.7 fake", "تالف.pdf", "application/pdf")
    assert calls == 1
    assert capped.pages[0].is_ocr is True
    assert capped.pages[1].is_ocr is False
    assert capped.warnings and any("OCR_MAX_PAGES" in w for w in capped.warnings)


def test_corrupted_page_empty_or_tiny_ocr_does_not_wipe_existing_text(monkeypatch):
    import pypdf
    import rag.ocr as ocr_mod

    class _FakePage:
        images = []

        def extract_text(self):
            return CORRUPTED_PAGE_TEXT

    class _FakeReader:
        pages = [_FakePage()]
        is_encrypted = False

        def __init__(self, _stream):
            pass

    class _TinyOCR:
        name = "local-tesseract"
        available = True
        min_confidence = 0.75

        def image_to_text(self, *_a, **_kw):
            return OCRResult(text="شعار", confidence=0.35, engine="local-tesseract")

    monkeypatch.setattr(pypdf, "PdfReader", _FakeReader)
    monkeypatch.setattr(ocr_mod, "rasterize_pdf_page", lambda _d, _p, **_k: b"\x89PNG\r\n\x1a\nr")

    parsed = TextPdfParser(ocr=_TinyOCR()).parse(b"%PDF-1.7 fake", "تالف.pdf", "application/pdf")
    assert parsed.ocr_used is False
    assert parsed.pages[0].is_ocr is False
    assert parsed.pages[0].text == CORRUPTED_PAGE_TEXT.strip()
    assert parsed.warnings and any("تلف" in w for w in parsed.warnings)


def test_pipeline_reindexes_corrupted_pdf_with_clean_ocr_text_for_retrieval(monkeypatch):
    import pypdf
    import rag.ocr as ocr_mod

    class _FakePage:
        images = []

        def extract_text(self):
            return CORRUPTED_PAGE_TEXT

    class _FakeReader:
        pages = [_FakePage()]
        is_encrypted = False

        def __init__(self, _stream):
            pass

    class _CleanOCR:
        name = "local-tesseract"
        available = True
        min_confidence = 0.75

        def image_to_text(self, *_a, **_kw):
            return OCRResult(
                text=(
                    "حقق ميزان المدفوعات في العام المالي 2025/2026 فائضاً كلياً بلغ نحو 2.8 مليار دولار "
                    "مقارنة بعجز كلي بلغ 2.1 مليار دولار خلال العام المالي السابق."
                ),
                confidence=0.90,
                engine="local-tesseract",
            )

    monkeypatch.setattr(pypdf, "PdfReader", _FakeReader)
    monkeypatch.setattr(ocr_mod, "rasterize_pdf_page", lambda _d, _p, **_k: b"\x89PNG\r\n\x1a\nr")

    pipe = ArabicRagPipeline(collection_tag="finance:2026", embedder=HashingEmbedder(dim=128), ocr=_CleanOCR())
    rec = pipe.ingest(b"%PDF-1.7 fake", filename="الملخص التنفيذي.pdf", tenant_id="t-1", acl_tags=["finance:2026"])
    assert rec.status == "indexed"
    assert rec.ocr_used is True

    policies = [ACLPolicy("finance:2026", ("dept_admin", "tenant_admin"), dept_id="dept-finance")]
    ctx = AclContext("t-1", "dept-finance", ("dept_admin",), "u-fin")
    hits = pipe.search("كم حقق ميزان المدفوعات في العام المالي 2026/2025 فائضا كليا؟", ctx=ctx, policies=policies, top_k=3)
    assert hits
    assert "2.8" in hits[0].snippet
    assert "2025/2026" in hits[0].snippet
    assert "٦٢٠٢" not in hits[0].snippet
