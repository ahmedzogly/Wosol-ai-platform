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
                "Install in the air-gapped-gpu profile; page will be quarantined."
            )
        raise ParserUnavailable("OCR adapter not wired in this build")  # pragma: no cover


@dataclass
class TextPdfParser:
    """PDF بطبقة نص. لا يعتمد على أي مكتبة ثقيلة."""

    name: str = "pypdf"
    ocr: OCRBackend | None = None

    def parse(self, data: bytes, filename: str, mime_type: str) -> ParsedDocument:
        try:
            from pypdf import PdfReader
        except ImportError as exc:  # pragma: no cover
            raise ParserUnavailable("pypdf is not installed") from exc

        reader = PdfReader(io.BytesIO(data))
        pages: list[ParsedPage] = []
        warnings: list[str] = []
        ocr_used = False

        for idx, page in enumerate(reader.pages[:MAX_PAGES], start=1):
            text = (page.extract_text() or "").strip()
            if len(text) < MIN_TEXT_PER_PAGE:
                # صفحة مصوّرة أو شبه فارغة
                if self.ocr and self.ocr.available:
                    try:
                        # استخراج الصورة الأساسية للصفحة ثم OCR
                        img_bytes = _first_image_bytes(page)
                        text, conf = self.ocr.image_to_text(img_bytes)
                        ocr_used = True
                        pages.append(ParsedPage(page=idx, text=text, is_ocr=True, confidence=conf))
                        continue
                    except ParserUnavailable as exc:
                        warnings.append(f"صفحة {idx}: {exc}")
                warnings.append(f"صفحة {idx}: نص غير كافٍ — تحتاج OCR (وُسمت quarantined)")
                pages.append(ParsedPage(page=idx, text="", is_ocr=False, confidence=0.0))
                continue
            pages.append(ParsedPage(page=idx, text=text))

        return ParsedDocument(pages=pages, mime_type=mime_type or "application/pdf",
                              ocr_used=ocr_used, warnings=warnings or None)


def _first_image_bytes(page) -> bytes:  # pragma: no cover - يتطلب مستنداً مصوّراً حقيقياً
    for img in page.images:
        return img.data
    return b""


@dataclass
class PlainTextParser:
    name: str = "plain"

    def parse(self, data: bytes, filename: str, mime_type: str) -> ParsedDocument:
        text = data.decode("utf-8", errors="replace")
        return ParsedDocument(pages=[ParsedPage(page=1, text=text)], mime_type=mime_type or "text/plain")


@dataclass
class DocxParser:
    name: str = "docx"

    def parse(self, data: bytes, filename: str, mime_type: str) -> ParsedDocument:
        try:
            import docx  # python-docx
        except ImportError as exc:  # pragma: no cover
            raise ParserUnavailable("python-docx is not installed") from exc
        doc = docx.Document(io.BytesIO(data))
        parts = [p.text for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                parts.append(" | ".join(c.text.strip() for c in row.cells))
        text = "\n".join(parts)
        return ParsedDocument(pages=[ParsedPage(page=1, text=text)],
                              mime_type=mime_type or "application/vnd.openxmlformats-officedocument.wordprocessingml.document")


@dataclass
class XlsxParser:
    name: str = "xlsx"

    def parse(self, data: bytes, filename: str, mime_type: str) -> ParsedDocument:
        try:
            import openpyxl
        except ImportError as exc:  # pragma: no cover
            raise ParserUnavailable("openpyxl is not installed") from exc
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        pages: list[ParsedPage] = []
        for i, ws in enumerate(wb.worksheets, start=1):
            lines, tables = [], []
            for row in ws.iter_rows(values_only=True):
                cells = ["" if v is None else str(v) for v in row]
                if any(c.strip() for c in cells):
                    lines.append(" | ".join(cells))
                    tables.append([cells])
            pages.append(ParsedPage(page=i, text="\n".join(lines), tables=tables or None))
        return ParsedDocument(pages=pages, mime_type=mime_type or
                              "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def detect_mime(filename: str, fallback: str = "") -> str:
    ext = os.path.splitext(filename)[1].lower()
    return {
        ".pdf": "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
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
    return PlainTextParser()
