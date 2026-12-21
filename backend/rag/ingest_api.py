"""
backend/rag/ingest_api.py  ·  Agent-03 (WP-7 / v1.1.3)
======================================================
رفع وفهرسة ملفات على **CPU فقط**:
PDF نصي، DOCX، XLSX، XLS، CSV، TSV، TXT، MD.

قواعد الرفض (رسالة واضحة + HTTP 400):
  • صيغة غير مدعومة (MIME/امتداد) أو ملف مزوّر (فحص التوقيع الثنائي والبنية).
  • ملف أكبر من `MAX_UPLOAD_MB` (افتراضي 25MB) أو قنبلة ZIP.
  • PDF/DOCX/XLSX/XLS مشفّر بكلمة مرور.
  • مستند بلا نص كافٍ (يُحجر quarantined — لا فهرسة ولا إجابات تخمينية).

يمنع أيضاً **CSV Injection**: أي خلية تبدأ بـ = + - @ أو TAB أو CR (ولو بعد مسافات)
تُبطل قبل الفهرسة حتى لا تتحول صيغة عند فتح التصدير في Excel.
"""
from __future__ import annotations

import csv
import hashlib
import io
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from typing import Any

SUPPORTED_EXT = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "xls": "application/vnd.ms-excel",
    "csv": "text/csv",
    "tsv": "text/tab-separated-values",
    "txt": "text/plain",
    "md": "text/markdown",
}

ALLOWED_MIMES: dict[str, frozenset[str]] = {
    "pdf": frozenset({"application/pdf", "application/x-pdf", "application/octet-stream"}),
    "docx": frozenset({
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/zip",
        "application/x-zip-compressed",
        "application/octet-stream",
    }),
    "xlsx": frozenset({
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/zip",
        "application/x-zip-compressed",
        "application/octet-stream",
    }),
    "xls": frozenset({
        "application/vnd.ms-excel",
        "application/x-msexcel",
        "application/msexcel",
        "application/x-xls",
        "application/octet-stream",
    }),
    "csv": frozenset({
        "text/csv",
        "application/csv",
        "text/x-csv",
        "application/x-csv",
        "text/comma-separated-values",
        "application/vnd.ms-excel",
        "text/plain",
        "application/octet-stream",
    }),
    "tsv": frozenset({
        "text/tab-separated-values",
        "text/tsv",
        "text/plain",
        "application/vnd.ms-excel",
        "application/octet-stream",
    }),
    "txt": frozenset({"text/plain", "application/octet-stream"}),
    "md": frozenset({"text/markdown", "text/x-markdown", "text/plain", "application/octet-stream"}),
}

MAX_UPLOAD_MB = 25
MIN_TEXT_CHARS = 40
_MAX_ZIP_UNCOMPRESSED_BYTES = MAX_UPLOAD_MB * 20 * 1024 * 1024  # 500 MB cap
_MAX_ZIP_RATIO = 200
_MAX_ZIP_ENTRIES = 5000

_OLE2_MAGIC = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"
_BINARY_TEXT_MAGICS = (
    b"%PDF-",
    b"PK\x03\x04",
    b"PK\x05\x06",
    _OLE2_MAGIC,
    b"MZ",
    b"\x7fELF",
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"GIF87a",
    b"GIF89a",
)

_ARABIC_LETTER_RE = re.compile(r"[\u0621-\u063A\u0641-\u064A]")
_ARABIC_DIACRITIC_RE = re.compile(r"[\u064B-\u0652\u0640]")
_LATIN1_ACCENT_RE = re.compile(r"[\u00C0-\u00FF]")
_BAD_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


class IngestRejected(ValueError):
    """رفض رفع الملف — يُترجم إلى 400 برسالة عربية واضحة."""

    code = "INGEST_REJECTED"


@dataclass
class ExtractedFile:
    filename: str
    ext: str
    text: str
    pages: int = 1
    tables: list[list[list[str]]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    units: list[dict[str, object]] = field(default_factory=list)
    encoding: str | None = None
    ocr_used: bool = False
    ocr_confidence: float | None = None
    ocr_engine: str | None = None

    @property
    def chars(self) -> int:
        return len(self.text)


_MAX_EMBEDDED_IMAGE_BYTES = 15 * 1024 * 1024


def _ocr_is_ready(ocr: Any, tenant_id: str | None) -> bool:
    if ocr is None:
        return False
    checker = getattr(ocr, "available_for", None)
    if callable(checker):
        return bool(checker(tenant_id))
    return bool(getattr(ocr, "available", False))


def _run_embedded_image_ocr(
    image_bytes: bytes,
    *,
    ocr: Any,
    tenant_id: str | None,
    filename: str,
    context_label: str,
    image_name: str = "",
) -> tuple[str, float | None, str | None, list[str], bool]:
    """يمرّر صورة مضمّنة لمحرك الـ OCR (إن كانت ذات محتوى). يعيد (نص، ثقة، محرك، تحذيرات، استُخدم_OCR)."""
    from .ocr import DEFAULT_MIN_CONFIDENCE, OCRResult, OCRUnavailable, confidence_warning, detect_image_mime, is_substantive_image

    if not image_bytes or len(image_bytes) > _MAX_EMBEDDED_IMAGE_BYTES:
        return "", None, None, [], False
    if not _ocr_is_ready(ocr, tenant_id):
        return "", None, None, [], False
    if not is_substantive_image(image_bytes):
        return "", None, None, [], False

    mime_type = detect_image_mime(image_bytes, image_name)
    try:
        try:
            raw_ocr = ocr.image_to_text(
                image_bytes, tenant_id=tenant_id, filename=filename, mime_type=mime_type
            )
        except TypeError:
            try:
                raw_ocr = ocr.image_to_text(image_bytes, tenant_id=tenant_id, filename=filename)
            except TypeError:
                raw_ocr = ocr.image_to_text(image_bytes)
    except (OCRUnavailable, Exception) as exc:  # noqa: BLE001
        return "", None, None, [f"{context_label}: تعذّر OCR للصورة المضمّنة ({type(exc).__name__})."], False

    warnings: list[str] = []
    if isinstance(raw_ocr, OCRResult):
        text = raw_ocr.text.strip()
        conf = float(raw_ocr.confidence)
        engine = str(raw_ocr.engine or getattr(ocr, "name", "ocr"))
        for w in raw_ocr.warnings:
            warnings.append(w if w.startswith(f"{context_label}:") else f"{context_label}: {w}")
    else:
        raw_text, raw_conf = raw_ocr
        text = str(raw_text or "").strip()
        conf = float(raw_conf or 0.0)
        engine = str(getattr(ocr, "name", getattr(ocr, "engine", "ocr")))
        threshold = float(getattr(ocr, "min_confidence", DEFAULT_MIN_CONFIDENCE))
        warn = confidence_warning(conf, threshold, engine=engine)
        if warn:
            warnings.append(f"{context_label}: {warn}")

    if not text:
        return "", conf, engine, warnings, False
    return text, conf, engine, warnings, True


def _resolve_zip_rel_target(base_part: str, target: str) -> str | None:
    if not target or target.startswith(("http://", "https://", "mailto:", "file:")):
        return None
    if target.startswith("/"):
        norm = posixpath.normpath(target.lstrip("/"))
    else:
        norm = posixpath.normpath(posixpath.join(posixpath.dirname(base_part), target))
    if norm.startswith("..") or "/../" in norm:
        return None
    return norm


def _rels_path_for(part_path: str) -> str:
    d, base = posixpath.split(part_path)
    return posixpath.join(d, "_rels", f"{base}.rels") if d else f"_rels/{base}.rels"


def _parse_rels(zf: zipfile.ZipFile, rels_path: str) -> dict[str, tuple[str, str]]:
    """يعيد {rId: (rel_type_suffix, target)} من ملف .rels إن وُجد."""
    if rels_path not in zf.namelist():
        return {}
    try:
        root = ET.fromstring(zf.read(rels_path))
    except ET.ParseError:
        return {}
    out: dict[str, tuple[str, str]] = {}
    for elem in root:
        if not elem.tag.endswith("Relationship"):
            continue
        rid = elem.attrib.get("Id", "")
        rtype = elem.attrib.get("Type", "")
        target = elem.attrib.get("Target", "")
        mode = elem.attrib.get("TargetMode", "")
        if not rid or mode.lower() == "external":
            continue
        out[rid] = (rtype.rsplit("/", 1)[-1].lower(), target)
    return out


def _extract_xlsx_sheet_images(data: bytes) -> dict[int, list[tuple[str, bytes]]]:
    """يستخرج صور كل ورقة عمل في XLSX عبر علاقات ZIP XML دون التأثير على read_only cells."""
    sheet_images: dict[int, list[tuple[str, bytes]]] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
            names = set(zf.namelist())
            if "xl/workbook.xml" not in names:
                return {}
            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            wb_rels = _parse_rels(zf, "xl/_rels/workbook.xml.rels")
            sheet_idx = 0
            for elem in wb_root.iter():
                if not elem.tag.endswith("}sheet") and elem.tag != "sheet":
                    continue
                sheet_idx += 1
                rid = next((v for k, v in elem.attrib.items() if k.endswith("}id") or k == "r:id"), "")
                rel = wb_rels.get(rid)
                if not rel:
                    continue
                ws_path = _resolve_zip_rel_target("xl/workbook.xml", rel[1])
                if not ws_path or ws_path not in names:
                    continue
                ws_rels = _parse_rels(zf, _rels_path_for(ws_path))
                collected: list[tuple[str, bytes]] = []
                for _rrid, (rtype, target) in ws_rels.items():
                    if rtype == "image":
                        img_path = _resolve_zip_rel_target(ws_path, target)
                        if img_path and img_path in names:
                            info = zf.getinfo(img_path)
                            if info.file_size <= _MAX_EMBEDDED_IMAGE_BYTES:
                                collected.append((img_path, zf.read(img_path)))
                    elif rtype == "drawing":
                        dr_path = _resolve_zip_rel_target(ws_path, target)
                        if not dr_path or dr_path not in names:
                            continue
                        dr_rels = _parse_rels(zf, _rels_path_for(dr_path))
                        for _drid, (drtype, dtarget) in dr_rels.items():
                            if drtype != "image":
                                continue
                            img_path = _resolve_zip_rel_target(dr_path, dtarget)
                            if img_path and img_path in names:
                                info = zf.getinfo(img_path)
                                if info.file_size <= _MAX_EMBEDDED_IMAGE_BYTES:
                                    collected.append((img_path, zf.read(img_path)))
                if collected:
                    sheet_images[sheet_idx] = collected
    except Exception:  # noqa: BLE001
        return {}
    return sheet_images


def _ext(filename: str) -> str:
    return (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()


def _guard_csv_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    if text[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    stripped = text.lstrip(" \t\r\n")
    if stripped[:1] in ("=", "+", "-", "@"):
        return "'" + text
    return text


def _check_size(data: bytes) -> None:
    limit = MAX_UPLOAD_MB * 1024 * 1024
    if len(data) > limit:
        raise IngestRejected(
            f"حجم الملف {len(data)/1024/1024:.1f}MB يتجاوز الحد المسموح {MAX_UPLOAD_MB}MB")
    if not data:
        raise IngestRejected("الملف فارغ")


def validate_upload_header(data: bytes, filename: str, *, mime_type: str = "") -> str:
    """التحقق الموحّد من الحجم والامتداد وMIME المسموح قبل أي معالجة."""
    _check_size(data)
    ext = _ext(filename)
    if ext not in SUPPORTED_EXT:
        raise IngestRejected(
            f"صيغة غير مدعومة '{ext or '؟'}' — المدعوم: {', '.join(sorted(SUPPORTED_EXT))}")
    if mime_type and "/" in mime_type:
        declared = mime_type.split(";")[0].strip().lower()
        if declared not in ALLOWED_MIMES[ext]:
            raise IngestRejected(
                f"نوع المحتوى '{declared}' لا يطابق الامتداد '{ext}'")
    return ext


def _check_no_spoofed_binary_text(data: bytes, ext: str) -> None:
    head = data.lstrip(b"\xef\xbb\xbf \t\r\n")[:16]
    if any(head.startswith(magic) for magic in _BINARY_TEXT_MAGICS):
        raise IngestRejected(f"محتوى الملف لا يطابق صيغة '{ext}' النصية (ملف ثنائي أو مقنّع)")


def _check_zip_container(data: bytes, *, required_entry: str, label: str) -> None:
    if not data.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        raise IngestRejected(f"ملف {label} تالف أو ليس أرشيف Office صالحاً")
    try:
        with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
            infos = zf.infolist()
            if len(infos) > _MAX_ZIP_ENTRIES:
                raise IngestRejected(f"ملف {label} يحتوي عدداً مفرطاً من العناصر المضمّنة")
            names = {info.filename for info in infos}
            if required_entry not in names or "[Content_Types].xml" not in names:
                raise IngestRejected(f"محتوى الأرشيف لا يطابق مستند {label} صالحاً")
            total_uncompressed = 0
            for info in infos:
                total_uncompressed += info.file_size
                if total_uncompressed > _MAX_ZIP_UNCOMPRESSED_BYTES:
                    raise IngestRejected(f"حجم محتوى {label} بعد فك الضغط يتجاوز الحد الآمن")
                if info.file_size > 1024 * 1024:
                    ratio = info.file_size / max(info.compress_size, 1)
                    if ratio > _MAX_ZIP_RATIO:
                        raise IngestRejected(f"نسبة ضغط مريبة داخل ملف {label} — رُفض أمنياً")
    except IngestRejected:
        raise
    except zipfile.BadZipFile as exc:
        raise IngestRejected(f"ملف {label} تالف أو ليس مستنداً صالحاً") from exc


def _looks_like_utf16(data: bytes) -> str | None:
    """كشف UTF-16 بدون BOM للنصوص العربية والإنجليزية دون التأثير على UTF-8/cp1256."""
    if len(data) < 4 or len(data) % 2 != 0:
        return None
    even = data[0::2]
    odd = data[1::2]
    pairs = len(even)
    odd_hi = sum(1 for b in odd if b in (0x00, 0x06))
    even_hi = sum(1 for b in even if b in (0x00, 0x06))
    odd_zero = sum(1 for b in odd if b == 0x00)
    even_zero = sum(1 for b in even if b == 0x00)
    # Require high share of 0x00/0x06 on one lane and at least some NUL byte to avoid false positives.
    if odd_zero >= 1 and odd_hi / pairs >= 0.70 and even_zero / pairs < 0.10:
        return "utf-16-le"
    if even_zero >= 1 and even_hi / pairs >= 0.70 and odd_zero / pairs < 0.10:
        return "utf-16-be"
    return None


def _arabic_decode_score(text: str) -> float:
    arabic_letters = len(_ARABIC_LETTER_RE.findall(text))
    latin1_accents = len(_LATIN1_ACCENT_RE.findall(text))
    diacritics = len(_ARABIC_DIACRITIC_RE.findall(text))
    bad_ctrl = len(_BAD_CONTROL_RE.findall(text))
    return (
        arabic_letters * 2.0
        - latin1_accents * 6.0
        - diacritics * 3.5
        - bad_ctrl * 10.0
    )


def decode_arabic_text(data: bytes, *, context: str = "النصي") -> tuple[str, str]:
    """فك ترميز آمن ودقيق للعربية والإنجليزية: UTF-8 (مع/بلا BOM)، UTF-16، cp1256، ISO-8859-6."""
    if not data:
        return "", "utf-8"

    # 1) Deterministic BOM checks.
    if data.startswith(b"\xef\xbb\xbf"):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise IngestRejected(f"تعذّر فك ترميز الملف {context} (UTF-8 BOM تالف)") from exc
        if "\x00" in text:
            raise IngestRejected(f"محتوى الملف {context} يحتوي بايتات ثنائية غير صالحة")
        return text, "utf-8-sig"

    if data.startswith((b"\xff\xfe", b"\xfe\xff")) and not data.startswith(b"\xff\xfe\x00\x00"):
        try:
            text = data.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise IngestRejected(f"تعذّر فك ترميز الملف {context} (UTF-16 تالف)") from exc
        if "\x00" in text:
            raise IngestRejected(f"محتوى الملف {context} يحتوي بايتات ثنائية غير صالحة")
        return text, "utf-16"

    # 2) BOM-less UTF-16-LE / UTF-16-BE detection BEFORE UTF-8 (Arabic UTF-16 bytes can be < 0x80!).
    utf16_codec = _looks_like_utf16(data)
    if utf16_codec is not None:
        try:
            text = data.decode(utf16_codec)
            if "\x00" not in text and "\ufffd" not in text:
                return text, utf16_codec
        except UnicodeDecodeError:
            pass

    # 3) Strict UTF-8 (handles ASCII and modern Arabic UTF-8 without BOM).
    try:
        text = data.decode("utf-8")
        if "\x00" in text:
            raise IngestRejected(f"محتوى الملف {context} يحتوي بايتات ثنائية غير صالحة")
        return text, "utf-8"
    except UnicodeDecodeError:
        pass

    # Reject raw NUL bytes in single-byte text files (binary spoofing guard).
    if b"\x00" in data:
        raise IngestRejected(f"محتوى الملف {context} يحتوي بيانات ثنائية غير نصية")

    # 4) Single-byte Arabic codecs: cp1256 vs iso-8859-6 (strict, score when both succeed).
    candidates: list[tuple[float, str, str]] = []
    for codec in ("iso-8859-6", "cp1256"):
        try:
            decoded = data.decode(codec, errors="strict")
        except UnicodeDecodeError:
            continue
        if "\ufffd" in decoded:
            continue
        candidates.append((_arabic_decode_score(decoded), codec, decoded))

    if candidates:
        candidates.sort(key=lambda item: (item[0], item[1] == "cp1256"), reverse=True)
        _score, chosen_codec, chosen_text = candidates[0]
        return chosen_text, chosen_codec

    raise IngestRejected(
        f"تعذّر فك ترميز الملف {context}؛ استخدم UTF-8 أو UTF-16 أو Windows-1256 أو ISO-8859-6"
    )


# ---------------------------------------------------------------------------
# المستخرجات (كل واحدة ترفع IngestRejected عند مشكلة غير قابلة للإصلاح)
# ---------------------------------------------------------------------------
def _assert_pdf_header(data: bytes) -> None:
    lead = data.lstrip(b"\xef\xbb\xbf \t\r\n")[:1024]
    if b"%PDF-" not in lead[:16]:
        raise IngestRejected("محتوى الملف لا يطابق صيغة PDF صالحة")


def _extract_pdf(data: bytes, filename: str) -> ExtractedFile:
    from pypdf import PdfReader
    from pypdf.errors import FileNotDecryptedError

    _assert_pdf_header(data)
    try:
        reader = PdfReader(io.BytesIO(data))
    except FileNotDecryptedError as exc:
        raise IngestRejected("ملف PDF مشفّر بكلمة مرور — أزل الحماية ثم أعد الرفع") from exc
    except Exception as exc:  # noqa: BLE001 - ملف تالف
        raise IngestRejected(f"تعذّر قراءة PDF: {type(exc).__name__}") from exc

    if reader.is_encrypted:
        try:
            if reader.decrypt("") == 0:
                raise IngestRejected("ملف PDF مشفّر بكلمة مرور — أزل الحماية ثم أعد الرفع")
        except IngestRejected:
            raise
        except Exception as exc:  # noqa: BLE001
            raise IngestRejected("ملف PDF مشفّر بكلمة مرور — أزل الحماية ثم أعد الرفع") from exc

    texts: list[str] = []
    units: list[dict[str, object]] = []
    for idx, page in enumerate(reader.pages, start=1):
        try:
            pt = (page.extract_text() or "").strip()
        except Exception:  # noqa: BLE001 - صفحة مصوّرة
            pt = ""
        texts.append(pt)
        if pt:
            units.append({
                "page": idx,
                "text": pt,
                "tables": [],
                "section_path": f"صفحة {idx}",
                "location_meta": {"kind": "pdf_page", "page": idx},
            })
    text = "\n".join(t for t in texts if t)
    warnings = []
    if not text.strip():
        warnings.append("PDF بلا طبقة نصية (مصوّر) — يحتاج OCR (غير متاح على CPU هنا)")
    return ExtractedFile(
        filename=filename,
        ext="pdf",
        text=text,
        pages=max(len(reader.pages), 1),
        warnings=warnings,
        units=units,
    )


DOCX_ESTIMATED_CHARS_PER_PAGE = 2500


def _docx_row_cells_dedup(row, qn) -> list[str]:
    """استخراج خلايا الصف مع منع تكرار الخلايا المدمجة أفقياً (gridSpan) وعمودياً (vMerge)."""
    seen_tc_ids: set[int] = set()
    cells: list[str] = []
    for cell in row.cells:
        tc = cell._tc
        tc_id = id(tc)
        if tc_id in seen_tc_ids:
            continue
        seen_tc_ids.add(tc_id)
        # In python-docx, vertically merged continuation rows return the originating <w:tc>
        # which lives inside an earlier <w:tr>; compare parent <w:tr> against current row._tr.
        parent_tr = tc.getparent()
        if parent_tr is not row._tr:
            cells.append("")
            continue
        tc_pr = tc.find(qn("w:tcPr"))
        if tc_pr is not None:
            vmerge = tc_pr.find(qn("w:vMerge"))
            if vmerge is not None:
                val = (vmerge.get(qn("w:val")) or "").strip().lower()
                if val in ("", "continue"):
                    cells.append("")
                    continue
        cells.append(_guard_csv_cell(cell.text.strip()))
    return cells


def extract_docx_units(
    data: bytes,
    *,
    ocr: Any = None,
    tenant_id: str | None = None,
    filename: str = "",
) -> tuple[list[dict[str, object]], list[str]]:
    """استخراج DOCX مع فواصل الصفحات والأقسام، منع تكرار الدمج، وحفظ الجداول والصور المضمّنة (OCR)."""
    import docx
    from docx.opc.exceptions import PackageNotFoundError
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    from .ocr import ocr_max_pages

    _check_zip_container(data, required_entry="word/document.xml", label="DOCX")
    try:
        document = docx.Document(io.BytesIO(data))
    except (PackageNotFoundError, zipfile.BadZipFile) as exc:
        raise IngestRejected("ملف DOCX تالف أو ليس مستند Word صالحاً") from exc
    except Exception as exc:  # noqa: BLE001 - مستند مشفّر
        raise IngestRejected(f"تعذّر قراءة DOCX ({type(exc).__name__}) — إن كان محمياً بكلمة مرور فأزل الحماية") from exc

    body = document.element.body
    units: list[dict[str, object]] = []
    warnings: list[str] = []
    cur_lines: list[str] = []
    cur_tables: list[list[list[str]]] = []
    cur_ocr_meta: list[tuple[float | None, str | None]] = []
    # Track blocks (lines, optional table_matrix) so estimated-page splitting keeps each table on its page.
    cur_blocks: list[tuple[list[str], list[list[str]] | None]] = []
    page_num = 1
    section_num = 1
    saw_explicit_break = False
    seen_image_keys: set[str] = set()
    ocr_images_attempted = 0
    max_ocr_images = ocr_max_pages()
    related_parts = getattr(document.part, "related_parts", {})
    ocr_ready = _ocr_is_ready(ocr, tenant_id)
    r_embed_attr = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
    r_id_attr = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"

    def _extract_paragraph_image_lines(p_el) -> list[str]:
        nonlocal ocr_images_attempted
        if not ocr_ready:
            return []
        rids: list[str] = []
        for node in p_el.iter():
            local = node.tag.rsplit("}", 1)[-1]
            if local == "blip":
                rid = node.attrib.get(r_embed_attr)
                if rid:
                    rids.append(rid)
            elif local == "imagedata":
                rid = node.attrib.get(r_id_attr)
                if rid:
                    rids.append(rid)
        out_lines: list[str] = []
        for rid in rids:
            if rid in seen_image_keys:
                continue
            part = related_parts.get(rid)
            if part is None:
                continue
            blob = getattr(part, "blob", b"")
            if not blob:
                continue
            digest = hashlib.sha256(blob).hexdigest()
            if digest in seen_image_keys:
                seen_image_keys.add(rid)
                continue
            from .ocr import is_substantive_image

            if not is_substantive_image(blob):
                seen_image_keys.add(rid)
                continue
            if ocr_images_attempted >= max_ocr_images:
                warnings.append(
                    f"صفحة {page_num}: تم تجاوز حد الصور المعالجة بـ OCR ({max_ocr_images} — OCR_MAX_PAGES) داخل DOCX."
                )
                break
            seen_image_keys.add(rid)
            seen_image_keys.add(digest)
            ocr_images_attempted += 1
            part_name = str(getattr(part, "partname", "") or "")
            text, conf, eng, img_warns, used = _run_embedded_image_ocr(
                blob,
                ocr=ocr,
                tenant_id=tenant_id,
                filename=filename,
                context_label=f"صفحة {page_num} (صورة DOCX)",
                image_name=part_name,
            )
            warnings.extend(img_warns)
            if used and text:
                out_lines.append(f"[نص صورة مضمّنة (OCR): {text}]")
                cur_ocr_meta.append((conf, eng))
        return out_lines

    def _flush(*, is_estimated: bool = False) -> None:
        nonlocal cur_lines, cur_tables, cur_ocr_meta, page_num
        if not any(line.strip() for line in cur_lines):
            cur_lines = []
            cur_tables = []
            cur_ocr_meta = []
            return
        label = f"صفحة تقديرية {page_num}" if is_estimated else f"صفحة {page_num}"
        if section_num > 1 and not is_estimated:
            label = f"قسم {section_num} > {label}"
        meta: dict[str, object] = {
            "kind": "docx_estimated_page" if is_estimated else "docx_page",
            "page": page_num,
            "section": section_num,
            "is_estimated": is_estimated,
        }
        if cur_ocr_meta:
            confs = [c for c, _ in cur_ocr_meta if c is not None]
            engines = list(dict.fromkeys(e for _, e in cur_ocr_meta if e))
            meta["ocr_used"] = True
            if confs:
                meta["ocr_confidence"] = min(confs)
            if engines:
                meta["ocr_engine"] = ",".join(engines)
        units.append({
            "page": page_num,
            "text": "\n".join(cur_lines),
            "tables": cur_tables,
            "section_path": label,
            "location_meta": meta,
        })
        page_num += 1
        cur_lines = []
        cur_tables = []
        cur_ocr_meta = []

    def _has_section_break(p_el) -> bool:
        ppr = p_el.find(qn("w:pPr"))
        return ppr is not None and ppr.find(qn("w:sectPr")) is not None

    def _split_paragraph_on_page_breaks(p_el) -> tuple[list[str], bool]:
        """يُقسّم الفقرة عند فواصل w:br[type=page] وw:lastRenderedPageBreak مع حفظ ترتيب النص."""
        segments: list[str] = [""]
        found_break = False
        for node in p_el.iter():
            tag = node.tag
            if tag == qn("w:lastRenderedPageBreak"):
                found_break = True
                if segments[-1].strip():
                    segments.append("")
            elif tag == qn("w:br") and node.get(qn("w:type")) == "page":
                found_break = True
                segments.append("")
            elif tag == qn("w:t") and node.text:
                segments[-1] += node.text
            elif tag == qn("w:tab"):
                segments[-1] += "\t"
            elif tag == qn("w:br") and node.get(qn("w:type")) != "page":
                segments[-1] += "\n"
        return segments, found_break

    for child in body.iterchildren():
        if child.tag == qn("w:p"):
            para = Paragraph(child, document)
            if para.paragraph_format.page_break_before and cur_lines:
                saw_explicit_break = True
                _flush(is_estimated=False)
            segments, found_br = _split_paragraph_on_page_breaks(child)
            if found_br:
                saw_explicit_break = True
            for seg_idx, seg in enumerate(segments):
                if seg_idx > 0:
                    _flush(is_estimated=False)
                para_lines: list[str] = []
                for line in seg.splitlines():
                    cleaned = line.strip()
                    if cleaned:
                        cur_lines.append(cleaned)
                        para_lines.append(cleaned)
                if para_lines:
                    cur_blocks.append((para_lines, None))
            img_ocr_lines = _extract_paragraph_image_lines(child)
            if img_ocr_lines:
                cur_lines.extend(img_ocr_lines)
                cur_blocks.append((img_ocr_lines, None))
            if _has_section_break(child):
                saw_explicit_break = True
                _flush(is_estimated=False)
                section_num += 1
        elif child.tag == qn("w:tbl"):
            tbl = Table(child, document)
            table_rows: list[list[str]] = []
            tbl_lines: list[str] = []
            for row in tbl.rows:
                cells = _docx_row_cells_dedup(row, qn)
                if any(c.strip() for c in cells):
                    tbl_line = " | ".join(cells)
                    cur_lines.append(tbl_line)
                    tbl_lines.append(tbl_line)
                    table_rows.append(cells)
            if table_rows:
                cur_tables.append(table_rows)
                cur_blocks.append((tbl_lines, table_rows))

    _flush(is_estimated=not saw_explicit_break)

    if not saw_explicit_break and len(units) == 1:
        ocr_unit_meta = {
            k: v
            for k, v in (units[0].get("location_meta") or {}).items()  # type: ignore[union-attr]
            if k in ("ocr_used", "ocr_confidence", "ocr_engine")
        }
        total_len = sum(len(ln) for block_lines, _ in cur_blocks for ln in block_lines)
        if total_len > DOCX_ESTIMATED_CHARS_PER_PAGE:
            estimated_units: list[dict[str, object]] = []
            buf_lines: list[str] = []
            buf_tables: list[list[list[str]]] = []
            buf_len = 0
            epage = 1

            def _emit_est() -> None:
                nonlocal buf_lines, buf_tables, buf_len, epage
                if not buf_lines:
                    return
                estimated_units.append({
                    "page": epage,
                    "text": "\n".join(buf_lines),
                    "tables": buf_tables,
                    "section_path": f"صفحة تقديرية {epage}",
                    "location_meta": {
                        "kind": "docx_estimated_page",
                        "page": epage,
                        "estimated_page": epage,
                        "section": 1,
                        "is_estimated": True,
                        **ocr_unit_meta,
                    },
                })
                epage += 1
                buf_lines = []
                buf_tables = []
                buf_len = 0

            for block_lines, block_table in cur_blocks:
                block_len = sum(len(ln) + 1 for ln in block_lines)
                if buf_lines and buf_len + block_len > DOCX_ESTIMATED_CHARS_PER_PAGE:
                    _emit_est()
                buf_lines.extend(block_lines)
                buf_len += block_len
                if block_table is not None:
                    buf_tables.append(block_table)
            _emit_est()
            units = estimated_units
            warnings.append("لا يحتوي ملف DOCX على فواصل صفحات صريحة؛ استُخدم ترقيم صفحات تقديرية (estimated_page).")
        else:
            units[0]["location_meta"] = {
                "kind": "docx_estimated_page",
                "page": 1,
                "estimated_page": 1,
                "section": 1,
                "is_estimated": True,
                **ocr_unit_meta,
            }
            units[0]["section_path"] = "صفحة تقديرية 1"
    return units, list(dict.fromkeys(warnings))


def _extract_docx(
    data: bytes,
    filename: str,
    *,
    ocr: Any = None,
    tenant_id: str | None = None,
) -> ExtractedFile:
    units, warnings = extract_docx_units(data, ocr=ocr, tenant_id=tenant_id, filename=filename)
    text = "\n".join(str(u["text"]) for u in units if str(u.get("text") or "").strip())
    all_tables: list[list[list[str]]] = []
    ocr_confs: list[float] = []
    ocr_engines: list[str] = []
    ocr_used = False
    for u in units:
        all_tables.extend(u.get("tables") or [])  # type: ignore[arg-type]
        meta = u.get("location_meta") or {}
        if isinstance(meta, dict) and meta.get("ocr_used"):
            ocr_used = True
            if meta.get("ocr_confidence") is not None:
                ocr_confs.append(float(meta["ocr_confidence"]))
            if meta.get("ocr_engine"):
                for eng in str(meta["ocr_engine"]).split(","):
                    if eng and eng not in ocr_engines:
                        ocr_engines.append(eng)
    return ExtractedFile(
        filename=filename,
        ext="docx",
        text=text,
        pages=max(len(units), 1),
        tables=all_tables,
        warnings=warnings,
        units=units,
        ocr_used=ocr_used,
        ocr_confidence=min(ocr_confs) if ocr_confs else None,
        ocr_engine=",".join(ocr_engines) if ocr_used and ocr_engines else None,
    )


def _format_cell_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _extract_xlsx(
    data: bytes,
    filename: str,
    *,
    ocr: Any = None,
    tenant_id: str | None = None,
) -> ExtractedFile:
    from openpyxl import load_workbook

    from .ocr import is_substantive_image, ocr_max_pages

    _check_zip_container(data, required_entry="xl/workbook.xml", label="XLSX")
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - ملف مشفّر/تالف
        raise IngestRejected(
            f"تعذّر قراءة XLSX ({type(exc).__name__}) — الملفات المحمية بكلمة مرور غير مدعومة") from exc

    ocr_ready = _ocr_is_ready(ocr, tenant_id)
    sheet_images = _extract_xlsx_sheet_images(data) if ocr_ready else {}
    seen_hashes: set[str] = set()
    ocr_images_attempted = 0
    max_ocr_images = ocr_max_pages()
    warnings: list[str] = []
    ocr_confs: list[float] = []
    ocr_engines: list[str] = []
    ocr_used = False

    lines: list[str] = []
    tables: list[list[list[str]]] = []
    units: list[dict[str, object]] = []
    for sheet_idx, ws in enumerate(wb.worksheets, start=1):
        sheet_title = str(ws.title or f"Sheet{sheet_idx}")
        sheet_lines: list[str] = [f"# ورقة: {sheet_title}"]
        table: list[list[str]] = []
        for row in ws.iter_rows(values_only=True):
            cells = [_guard_csv_cell(_format_cell_value(v)) for v in row]
            if not any(c.strip() for c in cells):
                continue
            sheet_lines.append(" | ".join(cells))
            table.append(cells)

        sheet_ocr_used = False
        sheet_ocr_confs: list[float] = []
        sheet_ocr_engines: list[str] = []
        if ocr_ready and sheet_idx in sheet_images:
            for img_path, img_bytes in sheet_images[sheet_idx]:
                digest = hashlib.sha256(img_bytes).hexdigest()
                if digest in seen_hashes:
                    continue
                if not is_substantive_image(img_bytes):
                    seen_hashes.add(digest)
                    continue
                if ocr_images_attempted >= max_ocr_images:
                    warnings.append(
                        f"ورقة {sheet_idx} ({sheet_title}): تم تجاوز حد الصور المعالجة بـ OCR ({max_ocr_images} — OCR_MAX_PAGES)."
                    )
                    break
                seen_hashes.add(digest)
                ocr_images_attempted += 1
                text, conf, eng, img_warns, used = _run_embedded_image_ocr(
                    img_bytes,
                    ocr=ocr,
                    tenant_id=tenant_id,
                    filename=filename,
                    context_label=f"ورقة {sheet_idx}: {sheet_title} (صورة XLSX)",
                    image_name=img_path,
                )
                warnings.extend(img_warns)
                if used and text:
                    sheet_lines.append(f"[نص صورة مضمّنة (OCR): {text}]")
                    sheet_ocr_used = True
                    ocr_used = True
                    if conf is not None:
                        sheet_ocr_confs.append(conf)
                        ocr_confs.append(conf)
                    if eng:
                        if eng not in sheet_ocr_engines:
                            sheet_ocr_engines.append(eng)
                        if eng not in ocr_engines:
                            ocr_engines.append(eng)

        if table or sheet_ocr_used:
            lines.extend(sheet_lines)
            if table:
                tables.append(table)
            meta: dict[str, object] = {
                "kind": "xlsx_sheet",
                "sheet_index": sheet_idx,
                "sheet_name": sheet_title,
            }
            if sheet_ocr_used:
                meta["ocr_used"] = True
                if sheet_ocr_confs:
                    meta["ocr_confidence"] = min(sheet_ocr_confs)
                if sheet_ocr_engines:
                    meta["ocr_engine"] = ",".join(sheet_ocr_engines)
            units.append({
                "page": sheet_idx,
                "text": "\n".join(sheet_lines),
                "tables": [table] if table else [],
                "section_path": f"ورقة {sheet_idx}: {sheet_title}",
                "location_meta": meta,
            })
    wb.close()
    return ExtractedFile(
        filename=filename,
        ext="xlsx",
        text="\n".join(lines),
        pages=len(units) or 1,
        tables=tables,
        warnings=list(dict.fromkeys(warnings)),
        units=units,
        ocr_used=ocr_used,
        ocr_confidence=min(ocr_confs) if ocr_confs else None,
        ocr_engine=",".join(ocr_engines) if ocr_used and ocr_engines else None,
    )


def _extract_xls(data: bytes, filename: str) -> ExtractedFile:
    if not data.startswith(_OLE2_MAGIC):
        raise IngestRejected("محتوى الملف لا يطابق صيغة Excel (.xls) الثنائية الصالحة")
    try:
        import xlrd
    except ImportError as exc:
        raise IngestRejected("محلّل ملفات XLS (xlrd) غير متاح في هذه البيئة") from exc

    try:
        wb = xlrd.open_workbook(file_contents=data, formatting_info=False)
    except Exception as exc:  # noqa: BLE001
        msg = str(exc).lower()
        if "encrypted" in msg or "password" in msg:
            raise IngestRejected("ملف XLS مشفّر بكلمة مرور — أزل الحماية ثم أعد الرفع") from exc
        raise IngestRejected(f"تعذّر قراءة XLS ({type(exc).__name__})") from exc

    lines: list[str] = []
    tables: list[list[list[str]]] = []
    units: list[dict[str, object]] = []
    for sheet_idx in range(wb.nsheets):
        ws = wb.sheet_by_index(sheet_idx)
        num = sheet_idx + 1
        sheet_title = str(ws.name or f"Sheet{num}")
        sheet_lines: list[str] = [f"# ورقة: {sheet_title}"]
        table: list[list[str]] = []
        for r_idx in range(ws.nrows):
            cells: list[str] = []
            for c_idx in range(ws.ncols):
                cell = ws.cell(r_idx, c_idx)
                val = cell.value
                if cell.ctype == xlrd.XL_CELL_EMPTY:
                    raw_str = ""
                elif cell.ctype == xlrd.XL_CELL_DATE:
                    try:
                        dt = xlrd.xldate_as_datetime(val, wb.datemode)
                        raw_str = dt.isoformat(sep=" ") if (dt.hour or dt.minute or dt.second) else dt.date().isoformat()
                    except Exception:  # noqa: BLE001
                        raw_str = _format_cell_value(val)
                elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                    raw_str = "TRUE" if val else "FALSE"
                else:
                    raw_str = _format_cell_value(val)
                cells.append(_guard_csv_cell(raw_str))
            if not any(c.strip() for c in cells):
                continue
            sheet_lines.append(" | ".join(cells))
            table.append(cells)
        if table:
            lines.extend(sheet_lines)
            tables.append(table)
            units.append({
                "page": num,
                "text": "\n".join(sheet_lines),
                "tables": [table],
                "section_path": f"ورقة {num}: {sheet_title}",
                "location_meta": {
                    "kind": "xls_sheet",
                    "sheet_index": num,
                    "sheet_name": sheet_title,
                },
            })
    return ExtractedFile(
        filename=filename,
        ext="xls",
        text="\n".join(lines),
        pages=len(units) or 1,
        tables=tables,
        units=units,
    )


def _extract_delimited(data: bytes, filename: str, *, ext: str, forced_delimiter: str | None = None) -> ExtractedFile:
    _check_no_spoofed_binary_text(data, ext)
    raw, encoding = decode_arabic_text(data, context=ext.upper())
    if forced_delimiter is not None:
        rows = list(csv.reader(io.StringIO(raw), delimiter=forced_delimiter))
    else:
        sample = raw[:8192]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        rows = list(csv.reader(io.StringIO(raw), dialect))
    table = [[_guard_csv_cell(c) for c in r] for r in rows if any(c.strip() for c in r)]
    text = "\n".join(" | ".join(r) for r in table)
    kind = f"{ext}_table"
    units = [{
        "page": 1,
        "text": text,
        "tables": [table] if table else [],
        "section_path": f"جدول {ext.upper()}",
        "location_meta": {"kind": kind, "page": 1, "encoding": encoding},
    }] if text else []
    return ExtractedFile(
        filename=filename,
        ext=ext,
        text=text,
        pages=1,
        tables=[table] if table else [],
        units=units,
        encoding=encoding,
    )


def _extract_csv(data: bytes, filename: str) -> ExtractedFile:
    return _extract_delimited(data, filename, ext="csv")


def _extract_tsv(data: bytes, filename: str) -> ExtractedFile:
    return _extract_delimited(data, filename, ext="tsv", forced_delimiter="\t")


def _extract_plain(data: bytes, filename: str, *, ext: str) -> ExtractedFile:
    _check_no_spoofed_binary_text(data, ext)
    text, encoding = decode_arabic_text(data, context=ext.upper())
    cleaned = text.strip()
    units = [{
        "page": 1,
        "text": cleaned,
        "tables": [],
        "section_path": "صفحة 1",
        "location_meta": {"kind": f"{ext}_document", "page": 1, "encoding": encoding},
    }] if cleaned else []
    return ExtractedFile(filename=filename, ext=ext, text=cleaned, pages=1, units=units, encoding=encoding)


def _extract_txt(data: bytes, filename: str) -> ExtractedFile:
    return _extract_plain(data, filename, ext="txt")


def _extract_md(data: bytes, filename: str) -> ExtractedFile:
    return _extract_plain(data, filename, ext="md")


_EXTRACTORS = {
    "pdf": _extract_pdf,
    "docx": _extract_docx,
    "xlsx": _extract_xlsx,
    "xls": _extract_xls,
    "csv": _extract_csv,
    "tsv": _extract_tsv,
    "txt": _extract_txt,
    "md": _extract_md,
}


def extracted_to_parsed(extracted: ExtractedFile, *, mime_type: str = ""):
    """تحويل ExtractedFile إلى ParsedDocument دون إعادة قراءة البايتات مع حفظ بيانات الـ OCR."""
    from .ports import ParsedDocument, ParsedPage

    effective_mime = mime_type or SUPPORTED_EXT.get(extracted.ext, "application/octet-stream")
    if extracted.units:
        page_objs = [
            ParsedPage(
                page=int(u["page"]),
                text=str(u["text"]),
                tables=u.get("tables") or None,  # type: ignore[arg-type]
                is_ocr=bool(isinstance(u.get("location_meta"), dict) and u["location_meta"].get("ocr_used")),
                confidence=(
                    float(u["location_meta"]["ocr_confidence"])
                    if isinstance(u.get("location_meta"), dict) and u["location_meta"].get("ocr_confidence") is not None
                    else None
                ),
                section_path=u.get("section_path"),  # type: ignore[arg-type]
                location_meta=u.get("location_meta"),  # type: ignore[arg-type]
            )
            for u in extracted.units
            if str(u.get("text") or "").strip()
        ]
        if page_objs:
            return ParsedDocument(
                pages=page_objs,
                mime_type=effective_mime,
                ocr_used=bool(extracted.ocr_used),
                warnings=list(extracted.warnings) or None,
                ocr_confidence=extracted.ocr_confidence,
                ocr_engine=extracted.ocr_engine,
            )

    return ParsedDocument(
        pages=[ParsedPage(page=1, text=extracted.text, tables=extracted.tables or None, section_path="صفحة 1")],
        mime_type=effective_mime,
        ocr_used=bool(extracted.ocr_used),
        warnings=list(extracted.warnings) or None,
        ocr_confidence=extracted.ocr_confidence,
        ocr_engine=extracted.ocr_engine,
    )


def extract(
    data: bytes,
    filename: str,
    *,
    mime_type: str = "",
    ocr: Any = None,
    tenant_id: str | None = None,
) -> ExtractedFile:
    """الواجهة العامة: يتحقق ثم يستخرج مرة واحدة (مع دعم OCR لـ DOCX/XLSX عند تمريره). أي مشكلة ⇒ IngestRejected."""
    ext = validate_upload_header(data, filename, mime_type=mime_type)
    if ext == "docx":
        result = _extract_docx(data, filename, ocr=ocr, tenant_id=tenant_id)
    elif ext == "xlsx":
        result = _extract_xlsx(data, filename, ocr=ocr, tenant_id=tenant_id)
    else:
        result = _EXTRACTORS[ext](data, filename)
    if result.chars < MIN_TEXT_CHARS:
        raise IngestRejected(
            f"لا يوجد نص كافٍ في الملف ({result.chars} حرفاً) — "
            "قد يكون مصوّراً أو محمياً؛ راجع الملف قبل الرفع")
    return result
