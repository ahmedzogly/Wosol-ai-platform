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
    units: list[dict[str, object]] = field(default_factory=list)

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


DOCX_ESTIMATED_CHARS_PER_PAGE = 2500


def extract_docx_units(data: bytes) -> tuple[list[dict[str, object]], list[str]]:
    """استخراج DOCX مع احترام فواصل الصفحات والأقسام الصريحة، أو وسم الصفحات التقديرية بوضوح."""
    import docx
    from docx.opc.exceptions import PackageNotFoundError
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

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
    page_num = 1
    section_num = 1
    saw_explicit_break = False

    def _flush(*, is_estimated: bool = False) -> None:
        nonlocal cur_lines, cur_tables, page_num
        if not any(line.strip() for line in cur_lines):
            cur_lines = []
            cur_tables = []
            return
        label = f"صفحة تقديرية {page_num}" if is_estimated else f"صفحة {page_num}"
        if section_num > 1 and not is_estimated:
            label = f"قسم {section_num} > {label}"
        units.append({
            "page": page_num,
            "text": "\n".join(cur_lines),
            "tables": cur_tables,
            "section_path": label,
            "location_meta": {
                "kind": "docx_estimated_page" if is_estimated else "docx_page",
                "page": page_num,
                "section": section_num,
                "is_estimated": is_estimated,
            },
        })
        page_num += 1
        cur_lines = []
        cur_tables = []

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
            # page_break_before starts a new explicit page before this paragraph.
            if para.paragraph_format.page_break_before and cur_lines:
                saw_explicit_break = True
                _flush(is_estimated=False)
            segments, found_br = _split_paragraph_on_page_breaks(child)
            if found_br:
                saw_explicit_break = True
            for seg_idx, seg in enumerate(segments):
                if seg_idx > 0:
                    _flush(is_estimated=False)
                for line in seg.splitlines():
                    cleaned = line.strip()
                    if cleaned:
                        cur_lines.append(cleaned)
            if _has_section_break(child):
                saw_explicit_break = True
                _flush(is_estimated=False)
                section_num += 1
        elif child.tag == qn("w:tbl"):
            tbl = Table(child, document)
            table_rows: list[list[str]] = []
            for row in tbl.rows:
                cells = [_guard_csv_cell(c.text.strip()) for c in row.cells]
                if any(cells):
                    cur_lines.append(" | ".join(cells))
                    table_rows.append(cells)
            if table_rows:
                cur_tables.append(table_rows)

    _flush(is_estimated=not saw_explicit_break)

    # If a long DOCX had no explicit page/section breaks, split on paragraph boundaries and label estimated_page.
    if not saw_explicit_break and len(units) == 1:
        raw_lines = [ln for ln in str(units[0]["text"]).splitlines() if ln.strip()]
        total_len = sum(len(ln) for ln in raw_lines)
        if total_len > DOCX_ESTIMATED_CHARS_PER_PAGE:
            estimated_units: list[dict[str, object]] = []
            buf: list[str] = []
            buf_len = 0
            epage = 1
            for ln in raw_lines:
                if buf and buf_len + len(ln) > DOCX_ESTIMATED_CHARS_PER_PAGE:
                    estimated_units.append({
                        "page": epage,
                        "text": "\n".join(buf),
                        "tables": [],
                        "section_path": f"صفحة تقديرية {epage}",
                        "location_meta": {
                            "kind": "docx_estimated_page",
                            "page": epage,
                            "estimated_page": epage,
                            "section": 1,
                            "is_estimated": True,
                        },
                    })
                    epage += 1
                    buf = []
                    buf_len = 0
                buf.append(ln)
                buf_len += len(ln) + 1
            if buf:
                estimated_units.append({
                    "page": epage,
                    "text": "\n".join(buf),
                    "tables": units[0].get("tables") or [],
                    "section_path": f"صفحة تقديرية {epage}",
                    "location_meta": {
                        "kind": "docx_estimated_page",
                        "page": epage,
                        "estimated_page": epage,
                        "section": 1,
                        "is_estimated": True,
                    },
                })
            units = estimated_units
            warnings.append("لا يحتوي ملف DOCX على فواصل صفحات صريحة؛ استُخدم ترقيم صفحات تقديرية (estimated_page).")
        else:
            units[0]["location_meta"] = {
                "kind": "docx_estimated_page",
                "page": 1,
                "estimated_page": 1,
                "section": 1,
                "is_estimated": True,
            }
            units[0]["section_path"] = "صفحة تقديرية 1"
    return units, warnings


def _extract_docx(data: bytes, filename: str) -> ExtractedFile:
    units, warnings = extract_docx_units(data)
    text = "\n".join(str(u["text"]) for u in units if str(u.get("text") or "").strip())
    all_tables: list[list[list[str]]] = []
    for u in units:
        all_tables.extend(u.get("tables") or [])  # type: ignore[arg-type]
    return ExtractedFile(
        filename=filename,
        ext="docx",
        text=text,
        pages=max(len(units), 1),
        tables=all_tables,
        warnings=warnings,
        units=units,
    )


def _extract_xlsx(data: bytes, filename: str) -> ExtractedFile:
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - ملف مشفّر/تالف
        raise IngestRejected(
            f"تعذّر قراءة XLSX ({type(exc).__name__}) — الملفات المحمية بكلمة مرور غير مدعومة") from exc

    lines: list[str] = []
    tables: list[list[list[str]]] = []
    units: list[dict[str, object]] = []
    for sheet_idx, ws in enumerate(wb.worksheets, start=1):
        sheet_title = str(ws.title or f"Sheet{sheet_idx}")
        sheet_lines: list[str] = [f"# ورقة: {sheet_title}"]
        table: list[list[str]] = []
        for row in ws.iter_rows(values_only=True):
            cells = [_guard_csv_cell("" if v is None else str(v)) for v in row]
            if not any(c.strip() for c in cells):
                continue
            sheet_lines.append(" | ".join(cells))
            table.append(cells)
        if table:
            lines.extend(sheet_lines)
            tables.append(table)
            units.append({
                "page": sheet_idx,
                "text": "\n".join(sheet_lines),
                "tables": [table],
                "section_path": f"ورقة {sheet_idx}: {sheet_title}",
                "location_meta": {
                    "kind": "xlsx_sheet",
                    "sheet_index": sheet_idx,
                    "sheet_name": sheet_title,
                },
            })
    wb.close()
    return ExtractedFile(
        filename=filename,
        ext="xlsx",
        text="\n".join(lines),
        pages=len(units) or 1,
        tables=tables,
        units=units,
    )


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
