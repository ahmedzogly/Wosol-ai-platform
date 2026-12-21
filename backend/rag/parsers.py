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
import re
from dataclasses import dataclass

from .arabic_normalize import strip_control_chars
from .ports import DocumentParser, ParsedDocument, ParsedPage

MIN_TEXT_PER_PAGE = 40          # أقل من ذلك = صفحة مصوّرة/فارغة
MAX_PAGES = 600
_CID_RE = re.compile(r"\(cid:\d+\)")
_AR_ONLY_TOKEN_RE = re.compile(r"^[\u0621-\u063A\u0641-\u064A]+$")


def assess_pdf_text_quality(text: str) -> str | None:
    """رصد تلف طبقة النص العربي في PDF (CMap معطوب أو أشكال عرض معكوسة أو حروف متفرقة)."""
    if not text:
        return None
    non_ws = 0
    pres_forms = 0
    std_arabic = 0
    bad_glyphs = 0
    for ch in text:
        if ch.isspace():
            continue
        non_ws += 1
        code = ord(ch)
        if (0xFB50 <= code <= 0xFDFF) or (0xFE70 <= code <= 0xFEFE):
            pres_forms += 1
        elif (0x0621 <= code <= 0x063A) or (0x0641 <= code <= 0x064A):
            std_arabic += 1
        elif code == 0xFFFD or (0xE000 <= code <= 0xF8FF) or (code < 0x20):
            bad_glyphs += 1

    if len(_CID_RE.findall(text)) >= 3 or (non_ws >= 20 and (bad_glyphs / non_ws) >= 0.10):
        return "broken_cmap_glyphs"

    total_arabic = pres_forms + std_arabic
    if pres_forms >= 15 and total_arabic > 0 and (pres_forms / total_arabic) >= 0.20:
        return "broken_arabic_presentation_forms"

    if total_arabic >= 20:
        ar_tokens = [tok for tok in text.split() if _AR_ONLY_TOKEN_RE.match(tok)]
        if len(ar_tokens) >= 12:
            single_non_waw = sum(1 for tok in ar_tokens if len(tok) == 1 and tok != "و")
            if (single_non_waw / len(ar_tokens)) >= 0.45:
                return "fragmented_arabic_text"
    return None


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


def _ocr_available(ocr: object, tenant_id: str | None = None) -> bool:
    if ocr is None:
        return False
    checker = getattr(ocr, "available_for", None)
    if callable(checker):
        return bool(checker(tenant_id))
    return bool(getattr(ocr, "available", False))


def _page_substantive_images(page) -> tuple[list[tuple[bytes, str]], bool]:
    """يستخرج كل الصور ذات المحتوى في الصفحة (متجاوزاً الشعارات والأيقونات الصغيرة).

    يعيد (القائمة[(bytes, mime)], هل_فشل_الوصول_لصور_الصفحة).
    """
    from .ocr import detect_image_mime, is_substantive_image

    images: list[tuple[bytes, str]] = []
    failed = False
    try:
        raw_images = list(page.images)
    except Exception:  # noqa: BLE001
        return [], True
    for img in raw_images:
        try:
            blob = img.data
            name = str(getattr(img, "name", "") or "")
        except Exception:  # noqa: BLE001
            failed = True
            continue
        if blob and is_substantive_image(blob):
            images.append((blob, detect_image_mime(blob, name)))
    return images, failed


def _first_image_bytes(page) -> bytes:  # pragma: no cover - retained for backward compat
    imgs, _ = _page_substantive_images(page)
    return imgs[0][0] if imgs else b""


@dataclass
class TextPdfParser:
    """PDF بطبقة نص مع توجيه OCR على مستوى كل صفحة (يدعم الهجين والصور المتعددة والتصيير)."""

    name: str = "pypdf"
    ocr: OCRBackend | None = None

    def _call_ocr(
        self,
        image_bytes: bytes,
        *,
        tenant_id: str | None,
        filename: str,
        mime_type: str,
        page_idx: int,
    ) -> tuple[str, float, str, list[str]]:
        from .ocr import DEFAULT_MIN_CONFIDENCE, OCRResult, confidence_warning

        try:
            raw_ocr = self.ocr.image_to_text(  # type: ignore[union-attr]
                image_bytes, tenant_id=tenant_id, filename=filename, mime_type=mime_type
            )
        except TypeError:
            try:
                raw_ocr = self.ocr.image_to_text(  # type: ignore[union-attr]
                    image_bytes, tenant_id=tenant_id, filename=filename
                )
            except TypeError:
                raw_ocr = self.ocr.image_to_text(image_bytes)  # type: ignore[union-attr]

        page_warnings: list[str] = []
        if isinstance(raw_ocr, OCRResult):
            ocr_text = raw_ocr.text.strip()
            conf = float(raw_ocr.confidence)
            engine = str(raw_ocr.engine or getattr(self.ocr, "name", "ocr"))
            for w in raw_ocr.warnings:
                page_warnings.append(w if w.startswith(f"صفحة {page_idx}:") else f"صفحة {page_idx}: {w}")
        else:
            ocr_text, raw_conf = raw_ocr
            ocr_text = str(ocr_text or "").strip()
            conf = float(raw_conf or 0.0)
            engine = str(getattr(self.ocr, "name", getattr(self.ocr, "engine", "ocr")))
            threshold = float(getattr(self.ocr, "min_confidence", DEFAULT_MIN_CONFIDENCE))
            warn = confidence_warning(conf, threshold, engine=engine, page=page_idx)
            if warn:
                page_warnings.append(warn)
        return ocr_text, conf, engine, page_warnings

    def parse(self, data: bytes, filename: str, mime_type: str, *, tenant_id: str | None = None) -> ParsedDocument:
        try:
            from pypdf import PdfReader
        except ImportError as exc:  # pragma: no cover
            raise ParserUnavailable("pypdf is not installed") from exc

        from .ocr import OCRUnavailable, ocr_max_pages, ocr_page_timeout_s, rasterize_pdf_page

        reader = PdfReader(io.BytesIO(data))
        pages: list[ParsedPage] = []
        warnings: list[str] = []
        ocr_used = False
        ocr_confidences: list[float] = []
        ocr_engines: list[str] = []
        max_ocr_pages = ocr_max_pages()
        page_timeout = ocr_page_timeout_s()
        ocr_pages_attempted = 0
        ocr_ready = _ocr_available(self.ocr, tenant_id)

        for idx, page in enumerate(reader.pages[:MAX_PAGES], start=1):
            try:
                text = strip_control_chars(page.extract_text() or "").strip()
            except Exception:  # noqa: BLE001
                text = ""
            quality_issue = assess_pdf_text_quality(text) if len(text) >= MIN_TEXT_PER_PAGE else None
            if len(text) < MIN_TEXT_PER_PAGE or quality_issue is not None:
                if ocr_ready:
                    if ocr_pages_attempted >= max_ocr_pages:
                        if quality_issue is not None:
                            warnings.append(
                                f"صفحة {idx}: تم رصد تلف في طبقة النص العربي ({quality_issue}) "
                                f"وتم تجاوز الحد الأقصى لصفحات OCR ({max_ocr_pages} — OCR_MAX_PAGES) "
                                "— أُبقي النص المستخرج كما هو لحماية موارد المعالج."
                            )
                        else:
                            warnings.append(
                                f"صفحة {idx}: تم تجاوز الحد الأقصى لصفحات OCR ({max_ocr_pages} — OCR_MAX_PAGES) "
                                "— تُركت الصفحة دون معالجة لحماية موارد المعالج."
                            )
                        pages.append(ParsedPage(page=idx, text=text, is_ocr=False, confidence=0.0,
                                                section_path=f"صفحة {idx}"))
                        continue
                    ocr_pages_attempted += 1
                    try:
                        sub_images, img_err = _page_substantive_images(page)
                        targets: list[tuple[bytes, str]]
                        # Corrupted vector text layers MUST rasterize the whole page (not only embedded images).
                        if quality_issue is not None or not sub_images or img_err or len(sub_images) > 4:
                            try:
                                page_png = rasterize_pdf_page(data, idx, timeout_s=page_timeout)
                                targets = [(page_png, "image/png")]
                            except OCRUnavailable as raster_exc:
                                if sub_images:
                                    targets = sub_images
                                else:
                                    raise raster_exc
                        else:
                            targets = sub_images

                        chunk_texts: list[str] = []
                        page_confs: list[float] = []
                        page_engines: list[str] = []
                        for img_bytes, img_mime in targets:
                            t, conf, eng, pw = self._call_ocr(
                                img_bytes,
                                tenant_id=tenant_id,
                                filename=filename,
                                mime_type=img_mime,
                                page_idx=idx,
                            )
                            warnings.extend(pw)
                            if t:
                                t_clean = strip_control_chars(t).strip()
                                if t_clean:
                                    chunk_texts.append(t_clean)
                                    page_confs.append(conf)
                                    if eng not in page_engines:
                                        page_engines.append(eng)

                        ocr_text = "\n".join(chunk_texts).strip()
                        min_ocr_len = (
                            max(20, min(MIN_TEXT_PER_PAGE, len(text) // 4))
                            if quality_issue is not None
                            else 1
                        )
                        if ocr_text and len(ocr_text) >= min_ocr_len:
                            ocr_used = True
                            page_conf = min(page_confs) if page_confs else 0.0
                            ocr_confidences.append(page_conf)
                            for eng in page_engines:
                                if eng not in ocr_engines:
                                    ocr_engines.append(eng)
                            loc_meta: dict[str, object] = {
                                "kind": "pdf_ocr_page",
                                "page": idx,
                                "engine": ",".join(page_engines),
                                "images_processed": len(targets),
                            }
                            if quality_issue is not None:
                                combined = ocr_text
                                loc_meta["reason"] = quality_issue
                                warnings.append(
                                    f"صفحة {idx}: تم رصد تلف في طبقة النص العربي ({quality_issue}) "
                                    "— أُعيدت قراءة الصفحة تلقائياً عبر OCR."
                                )
                            else:
                                combined = f"{text}\n{ocr_text}".strip() if (text and text not in ocr_text) else ocr_text
                            pages.append(ParsedPage(
                                page=idx,
                                text=combined,
                                is_ocr=True,
                                confidence=page_conf,
                                section_path=f"صفحة {idx} (OCR)",
                                location_meta=loc_meta,
                            ))
                            continue
                        if quality_issue is not None:
                            warnings.append(
                                f"صفحة {idx}: تم رصد تلف في طبقة النص العربي ({quality_issue}) "
                                "ولم يُنتج OCR نصاً بديلاً كافياً — أُبقي النص المستخرج كما هو."
                            )
                        else:
                            warnings.append(f"صفحة {idx}: أعاد OCR نصاً فارغاً — وُسمت quarantined")
                    except (ParserUnavailable, OCRUnavailable) as exc:
                        if quality_issue is not None:
                            warnings.append(
                                f"صفحة {idx}: تم رصد تلف في طبقة النص العربي ({quality_issue}) "
                                f"وتعذّر OCR ({exc}) — أُبقي النص المستخرج كما هو."
                            )
                        else:
                            warnings.append(f"صفحة {idx}: {exc}")
                else:
                    if quality_issue is not None:
                        warnings.append(
                            f"صفحة {idx}: تم رصد تلف في طبقة النص العربي ({quality_issue}) "
                            "وخدمة OCR غير متاحة — أُبقي النص المستخرج كما هو."
                        )
                    else:
                        warnings.append(f"صفحة {idx}: نص غير كافٍ — تحتاج OCR (وُسمت quarantined)")
                pages.append(ParsedPage(page=idx, text=text, is_ocr=False, confidence=0.0,
                                        section_path=f"صفحة {idx}"))
                continue
            pages.append(ParsedPage(page=idx, text=text, section_path=f"صفحة {idx}"))

        overall_conf = min(ocr_confidences) if ocr_confidences else None
        engine_label = (",".join(ocr_engines) if ocr_engines else None) if ocr_used else None
        return ParsedDocument(
            pages=pages,
            mime_type=mime_type or "application/pdf",
            ocr_used=ocr_used,
            warnings=list(dict.fromkeys(warnings)) or None,
            ocr_confidence=overall_conf,
            ocr_engine=engine_label,
        )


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
    ocr: OCRBackend | None = None

    def parse(self, data: bytes, filename: str, mime_type: str, *, tenant_id: str | None = None) -> ParsedDocument:
        from .ingest_api import _extract_docx, extracted_to_parsed

        try:
            extracted = _extract_docx(data, filename, ocr=self.ocr, tenant_id=tenant_id)
        except Exception as exc:  # noqa: BLE001
            raise ParserUnavailable(str(exc)) from exc
        return extracted_to_parsed(
            extracted,
            mime_type=mime_type or "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )


@dataclass
class XlsxParser:
    name: str = "xlsx"
    ocr: OCRBackend | None = None

    def parse(self, data: bytes, filename: str, mime_type: str, *, tenant_id: str | None = None) -> ParsedDocument:
        from .ingest_api import _extract_xlsx, extracted_to_parsed

        return extracted_to_parsed(
            _extract_xlsx(data, filename, ocr=self.ocr, tenant_id=tenant_id),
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
        return DocxParser(ocr=ocr)
    if mt.endswith("spreadsheetml.sheet"):
        return XlsxParser(ocr=ocr)
    if mt == "application/vnd.ms-excel":
        return XlsParser()
    if mt == "text/csv":
        return DelimitedParser(ext="csv")
    if mt == "text/tab-separated-values":
        return DelimitedParser(ext="tsv", forced_delimiter="\t")
    return PlainTextParser()
