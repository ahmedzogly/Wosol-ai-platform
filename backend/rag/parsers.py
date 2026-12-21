"""
backend/rag/parsers.py  ·  Agent 03
===================================
خط استيعاب المستندات: نص PDF / OCR لـ PDF المصوّر / Word / Excel.

القرارات:
  • PDF نصي (طبقة نص موجودة) → pypdf مباشرة، بلا OCR (أسرع وأدق).
  • PDF مصوّر (صفحة بلا نص أو بنص تافه) → يُمرَّر إلى OCRBackend (Paddle/Falcon).
    الـ OCR ليس مكتبة إلزامية: إن لم يكن مُثبَّتاً تصبح الصفحة `quarantined`
    بدل إنتاج نص مخمّن — (fail-closed).
  • الجداول: تُستخرج كما هي (لا تُعاد صياغتها) ويُسجَّل ترتيب الأعمدة كما ظهر.
"""
from __future__ import annotations

import io
import os
from dataclasses import dataclass

from .ports import DocumentParser, ParsedDocument, ParsedPage

MIN_TEXT_PER_PAGE = 40          # أقل من ذلك = صفحة مصوّرة/فارغة
MAX_PAGES = 600


class ParserUnavailable(RuntimeError):
    pass


class OCRBackend:
    """غلاف اختياري حول PaddleOCR / Falcon-OCR. يُحمَّل lazy."""

    def __init__(self, engine: str = "paddle", lang: str = "ar") -> None:
        self.engine = engine
        self.lang = lang
        self._ocr = None

    @property
    def available(self) -> bool:
        try:
            import importlib.util
            return importlib.util.find_spec("paddleocr") is not None if self.engine == "paddle" else False
        except Exception:  # noqa: BLE001
            return False

    def image_to_text(self, image_bytes: bytes) -> tuple[str, float]:
        """يعيد (النص، الثقة). غير متاح في هذه البيئة → يرفع استثناءً واضحاً."""
        if not self.available:
            raise ParserUnavailable(
                "OCR backend not installed (paddleocr/falcon-ocr). "
                "Install in the gpu-local profile; page will be quarantined."
            )
        raise ParserUnavailable("OCR adapter not wired in this build")  # pragma: no cover


@dataclass
class TextPdfParser:
    """PDF بطبقة نص. لا يعتمد على أي مكتبة ثقيلة."""

    name: str = "pypdf"
    ocr: OCRBackend | None = None

    def parse(self, data: bytes, filename: str, mime_type: str, *, tenant_id: str | None = None) -> ParsedDocument:
        try:
            from pypdf import PdfReader
        except ImportError as exc:  # pragma: no cover
            raise ParserUnavailable("pypdf is not installed") from exc

        from .ocr import DEFAULT_MIN_CONFIDENCE, OCRResult, OCRUnavailable, confidence_warning

        reader = PdfReader(io.BytesIO(data))
        pages: list[ParsedPage] = []
        warnings: list[str] = []
        ocr_used = False
        ocr_confidences: list[float] = []
        ocr_engine: str | None = None

        for idx, page in enumerate(reader.pages[:MAX_PAGES], start=1):
            text = (page.extract_text() or "").strip()
            if len(text) < MIN_TEXT_PER_PAGE:
                # صفحة مصوّرة أو شبه فارغة
                if self.ocr and getattr(self.ocr, "available", False):
                    try:
                        img_bytes = _first_image_bytes(page)
                        try:
                            raw_ocr = self.ocr.image_to_text(
                                img_bytes, tenant_id=tenant_id, filename=filename
                            )
                        except TypeError:
                            raw_ocr = self.ocr.image_to_text(img_bytes)
                        if isinstance(raw_ocr, OCRResult):
                            ocr_text = raw_ocr.text.strip()
                            conf = float(raw_ocr.confidence)
                            ocr_engine = raw_ocr.engine
                            for w in raw_ocr.warnings:
                                warnings.append(f"صفحة {idx}: {w}")
                        else:
                            ocr_text, raw_conf = raw_ocr
                            ocr_text = str(ocr_text or "").strip()
                            conf = float(raw_conf or 0.0)
                            ocr_engine = getattr(self.ocr, "name", getattr(self.ocr, "engine", "ocr"))
                            threshold = float(getattr(self.ocr, "min_confidence", DEFAULT_MIN_CONFIDENCE))
                            warn = confidence_warning(conf, threshold, engine=str(ocr_engine), page=idx)
                            if warn:
                                warnings.append(warn)
                        if ocr_text:
                            ocr_used = True
                            ocr_confidences.append(conf)
                            pages.append(ParsedPage(
                                page=idx,
                                text=ocr_text,
                                is_ocr=True,
                                confidence=conf,
                                section_path=f"صفحة {idx} (OCR)",
                                location_meta={"kind": "pdf_ocr_page", "page": idx, "engine": ocr_engine},
                            ))
                            continue
                        warnings.append(f"صفحة {idx}: أعاد OCR نصاً فارغاً — وُسمت quarantined")
                    except (ParserUnavailable, OCRUnavailable) as exc:
                        warnings.append(f"صفحة {idx}: {exc}")
                else:
                    warnings.append(f"صفحة {idx}: نص غير كافٍ — تحتاج OCR (وُسمت quarantined)")
                pages.append(ParsedPage(page=idx, text="", is_ocr=False, confidence=0.0,
                                        section_path=f"صفحة {idx}"))
                continue
            pages.append(ParsedPage(page=idx, text=text, section_path=f"صفحة {idx}"))

        overall_conf = min(ocr_confidences) if ocr_confidences else None
        return ParsedDocument(
            pages=pages,
            mime_type=mime_type or "application/pdf",
            ocr_used=ocr_used,
            warnings=warnings or None,
            ocr_confidence=overall_conf,
            ocr_engine=ocr_engine if ocr_used else None,
        )


def _first_image_bytes(page) -> bytes:  # pragma: no cover - يتطلب مستنداً مصوّراً حقيقياً
    for img in page.images:
        return img.data
    return b""


@dataclass
class PlainTextParser:
    name: str = "plain"

    def parse(self, data: bytes, filename: str, mime_type: str) -> ParsedDocument:
        from .ingest_api import decode_arabic_text

        text, _encoding = decode_arabic_text(data, context="النصي")
        return ParsedDocument(
            pages=[ParsedPage(page=1, text=text.strip(), section_path="صفحة 1")],
            mime_type=mime_type or "text/plain",
        )


@dataclass
class DocxParser:
    name: str = "docx"

    def parse(self, data: bytes, filename: str, mime_type: str) -> ParsedDocument:
        from .ingest_api import extract_docx_units

        try:
            units, warnings = extract_docx_units(data)
        except Exception as exc:  # noqa: BLE001
            raise ParserUnavailable(str(exc)) from exc
        pages = [
            ParsedPage(
                page=int(u["page"]),
                text=str(u["text"]),
                tables=u.get("tables") or None,
                section_path=u.get("section_path"),
                location_meta=u.get("location_meta"),
            )
            for u in units
            if str(u.get("text") or "").strip()
        ]
        return ParsedDocument(
            pages=pages,
            mime_type=mime_type or "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            warnings=warnings or None,
        )


@dataclass
class XlsxParser:
    name: str = "xlsx"

    def parse(self, data: bytes, filename: str, mime_type: str) -> ParsedDocument:
        from .ingest_api import _extract_xlsx, extracted_to_parsed

        return extracted_to_parsed(
            _extract_xlsx(data, filename),
            mime_type=mime_type or "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )


@dataclass
class XlsParser:
    name: str = "xls"

    def parse(self, data: bytes, filename: str, mime_type: str) -> ParsedDocument:
        from .ingest_api import _extract_xls, extracted_to_parsed

        return extracted_to_parsed(
            _extract_xls(data, filename),
            mime_type=mime_type or "application/vnd.ms-excel",
        )


@dataclass
class DelimitedParser:
    name: str = "delimited"
    ext: str = "csv"
    forced_delimiter: str | None = None

    def parse(self, data: bytes, filename: str, mime_type: str) -> ParsedDocument:
        from .ingest_api import _extract_delimited, extracted_to_parsed

        return extracted_to_parsed(
            _extract_delimited(data, filename, ext=self.ext, forced_delimiter=self.forced_delimiter),
            mime_type=mime_type or ("text/tab-separated-values" if self.ext == "tsv" else "text/csv"),
        )


def detect_mime(filename: str, fallback: str = "") -> str:
    ext = os.path.splitext(filename)[1].lower()
    return {
        ".pdf": "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".xls": "application/vnd.ms-excel",
        ".csv": "text/csv",
        ".tsv": "text/tab-separated-values",
        ".txt": "text/plain",
        ".md": "text/markdown",
    }.get(ext, fallback or "application/octet-stream")


def pick_parser(filename: str, mime_type: str, *, ocr: OCRBackend | None = None) -> DocumentParser:
    mt = detect_mime(filename, mime_type)
    if mt == "application/pdf":
        return TextPdfParser(ocr=ocr)
    if mt.endswith("wordprocessingml.document"):
        return DocxParser()
    if mt.endswith("spreadsheetml.sheet"):
        return XlsxParser()
    if mt == "application/vnd.ms-excel":
        return XlsParser()
    if mt == "text/csv":
        return DelimitedParser(ext="csv")
    if mt == "text/tab-separated-values":
        return DelimitedParser(ext="tsv", forced_delimiter="\t")
    return PlainTextParser()
