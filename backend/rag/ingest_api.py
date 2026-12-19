"""
backend/rag/ingest_api.py  ·  Agent-03 (WP-7)
=============================================
رفع وفهرسة ملفات على **CPU فقط**: PDF نصي، DOCX، XLSX، CSV، TXT.

قواعد الرفض (رسالة واضحة + HTTP 400):
  • صيغة غير مدعومة (MIME/امتداد).
  • ملف أكبر من `MAX_UPLOAD_MB` (افتراضي 25MB).
  • PDF مشفّر بكلمة مرور أو محمي بصلاحيات نسخ.
  • مستند بلا نص كافٍ (يُحجر quarantined — لا فهرسة ولا إجابات تخمينية).

يمنع أيضاً **CSV Injection**: أي خلية تبدأ بـ = + - @ أو TAB تُبطل قبل الفهرسة
حتى لا تتحول صيغة عند فتح التصدير في Excel.
"""
from __future__ import annotations

import csv
import io
import zipfile
from dataclasses import dataclass, field

SUPPORTED_EXT = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv",
    "txt": "text/plain",
}
MAX_UPLOAD_MB = 25
MIN_TEXT_CHARS = 40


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

    @property
    def chars(self) -> int:
        return len(self.text)


def _ext(filename: str) -> str:
    ext = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()
    return ext


def _guard_csv_cell(value: str) -> str:
    text = "" if value is None else str(value)
    if text[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text          # تعطيل الصيغة مع الحفاظ على النص المقروء
    return text


def _check_size(data: bytes) -> None:
    limit = MAX_UPLOAD_MB * 1024 * 1024
    if len(data) > limit:
        raise IngestRejected(
            f"حجم الملف {len(data)/1024/1024:.1f}MB يتجاوز الحد المسموح {MAX_UPLOAD_MB}MB")
    if not data:
        raise IngestRejected("الملف فارغ")


# ---------------------------------------------------------------------------
# المستخرجات (كل واحدة ترفع IngestRejected عند مشكلة غير قابلة للإصلاح)
# ---------------------------------------------------------------------------
def _extract_pdf(data: bytes, filename: str) -> ExtractedFile:
    from pypdf import PdfReader
    from pypdf.errors import FileNotDecryptedError

    try:
        reader = PdfReader(io.BytesIO(data))
    except FileNotDecryptedError as exc:
        raise IngestRejected("ملف PDF مشفّر بكلمة مرور — أزل الحماية ثم أعد الرفع") from exc
    except Exception as exc:  # noqa: BLE001 - ملف تالف
        raise IngestRejected(f"تعذّر قراءة PDF: {type(exc).__name__}") from exc

    if reader.is_encrypted:
        # نحاول فك التشفير بكلمة مرور فارغة (شائع لملفات "مسموحة للقراءة فقط")
        try:
            if reader.decrypt("") == 0:
                raise IngestRejected("ملف PDF مشفّر بكلمة مرور — أزل الحماية ثم أعد الرفع")
        except IngestRejected:
            raise
        except Exception as exc:  # noqa: BLE001
            raise IngestRejected("ملف PDF مشفّر بكلمة مرور — أزل الحماية ثم أعد الرفع") from exc

    texts: list[str] = []
    for page in reader.pages:
        try:
            texts.append(page.extract_text() or "")
        except Exception:  # noqa: BLE001 - صفحة مصوّرة
            texts.append("")
    text = "\n".join(t.strip() for t in texts if t and t.strip())
    warnings = []
    if not text.strip():
        warnings.append("PDF بلا طبقة نصية (مصوّر) — يحتاج OCR (غير متاح على CPU هنا)")
    return ExtractedFile(filename=filename, ext="pdf", text=text,
                         pages=max(len(reader.pages), 1), warnings=warnings)


def _extract_docx(data: bytes, filename: str) -> ExtractedFile:
    import docx
    from docx.opc.exceptions import PackageNotFoundError

    try:
        document = docx.Document(io.BytesIO(data))
    except (PackageNotFoundError, zipfile.BadZipFile) as exc:
        raise IngestRejected("ملف DOCX تالف أو ليس مستند Word صالحاً") from exc
    except Exception as exc:  # noqa: BLE001 - مستند مشفّر
        raise IngestRejected(f"تعذّر قراءة DOCX ({type(exc).__name__}) — إن كان محمياً بكلمة مرور فأزل الحماية") from exc

    parts = [p.text for p in document.paragraphs if p.text.strip()]
    for table in document.tables:
        for row in table.rows:
            cells = [_guard_csv_cell(c.text.strip()) for c in row.cells]
            if any(cells):
                parts.append(" | ".join(cells))
    return ExtractedFile(filename=filename, ext="docx", text="\n".join(parts),
                         pages=max(len(document.sections), 1))


def _extract_xlsx(data: bytes, filename: str) -> ExtractedFile:
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - ملف مشفّر/تالف
        raise IngestRejected(
            f"تعذّر قراءة XLSX ({type(exc).__name__}) — الملفات المحمية بكلمة مرور غير مدعومة") from exc

    lines: list[str] = []
    tables: list[list[list[str]]] = []
    for ws in wb.worksheets:
        lines.append(f"# ورقة: {ws.title}")
        table: list[list[str]] = []
        for row in ws.iter_rows(values_only=True):
            cells = [_guard_csv_cell("" if v is None else str(v)) for v in row]
            if not any(c.strip() for c in cells):
                continue
            lines.append(" | ".join(cells))
            table.append(cells)
        if table:
            tables.append(table)
    wb.close()
    return ExtractedFile(filename=filename, ext="xlsx", text="\n".join(lines),
                         pages=len(tables) or 1, tables=tables)


def _extract_csv(data: bytes, filename: str) -> ExtractedFile:
    try:
        raw = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            raw = data.decode("cp1256")
        except UnicodeDecodeError as exc:
            raise IngestRejected("تعذّر فك ترميز CSV؛ استخدم UTF-8 أو Windows-1256") from exc
    sample = raw[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(raw), dialect))
    table = [[_guard_csv_cell(c) for c in r] for r in rows if any(c.strip() for c in r)]
    text = "\n".join(" | ".join(r) for r in table)
    return ExtractedFile(filename=filename, ext="csv", text=text, pages=1,
                         tables=[table] if table else [])


def _extract_txt(data: bytes, filename: str) -> ExtractedFile:
    for enc in ("utf-8-sig", "utf-8", "cp1256", "latin-1"):
        try:
            return ExtractedFile(filename=filename, ext="txt",
                                 text=data.decode(enc).strip(), pages=1)
        except UnicodeDecodeError:
            continue
    raise IngestRejected("تعذّر فك ترميز الملف النصي (جرّب UTF-8)")


_EXTRACTORS = {
    "pdf": _extract_pdf, "docx": _extract_docx, "xlsx": _extract_xlsx,
    "csv": _extract_csv, "txt": _extract_txt,
}


def extract(data: bytes, filename: str, *, mime_type: str = "") -> ExtractedFile:
    """الواجهة العامة: يتحقق ثم يستخرج. أي مشكلة ⇒ IngestRejected برسالة عربية."""
    _check_size(data)
    ext = _ext(filename)
    if ext not in SUPPORTED_EXT:
        raise IngestRejected(
            f"صيغة غير مدعومة '{ext or '؟'}' — المدعوم: {', '.join(sorted(SUPPORTED_EXT))}")
    if mime_type and "/" in mime_type:
        declared = mime_type.split(";")[0].strip().lower()
        if declared not in ("application/octet-stream",) and declared != SUPPORTED_EXT[ext]:
            raise IngestRejected(
                f"نوع المحتوى '{declared}' لا يطابق الامتداد '{ext}'")
    result = _EXTRACTORS[ext](data, filename)
    if result.chars < MIN_TEXT_CHARS:
        raise IngestRejected(
            f"لا يوجد نص كافٍ في الملف ({result.chars} حرفاً) — "
            "قد يكون مصوّراً أو محمياً؛ راجع الملف قبل الرفع")
    return result
