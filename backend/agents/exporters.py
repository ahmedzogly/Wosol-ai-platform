"""
backend/agents/exporters.py  ·  Agent-04 (WP-3)
================================================
تصدير الإجابات الموثّقة إلى ملفات حقيقية:

  • **Excel (.xlsx):** ورقة نتائج (RTL، رؤوس مؤكدة، صفوف مُرقّمة) + ورقة مصادر +
    ورقة بيانات وصفية تحمل ختم سجل التدقيق (seq/hash) وتاريخ التوليد.
  • **PDF عربي سليم:** بواسطة WeasyPrint وخط عربي موجود فعلياً. أي خطأ في
    المحرّك أو الخط يفشل صراحةً؛ لا يُنشأ ملف بديل بصمت.

قاعدة أمنية: المُصدِّر لا يقرأ من القاعدة مباشرة؛ يستلم بيانات جاهزة ومُنقّاة،
ويسجّل كل تصدير في سجل التدقيق عبر `audit` إن مُرِّر.
"""
from __future__ import annotations

import datetime as _dt
import io
import os
import re
from dataclasses import dataclass, field
from typing import Any, Sequence

ARABIC_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf",
    "/usr/share/fonts/truetype/amiri/Amiri-Regular.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "C:/Windows/Fonts/arial.ttf",
    os.path.join(os.path.dirname(__file__), "..", "..", "assets", "fonts", "NotoNaskhArabic-Regular.ttf"),
)


# هوية المنصة في مخرجات التصدير (لا اسم أي مزوّد — المزوّد شأن لوحة الإدارة)
REPORT_LETTERHEAD = "منصة وصول — تقرير موثّق"


@dataclass
class ExportBundle:
    """كل ما يحتاجه ملف التصدير — بلا أي اتصال بقاعدة البيانات."""
    title: str
    tenant_id: str
    generated_by: str
    answer: str
    columns: list[str] = field(default_factory=list)
    rows: list[Sequence[Any]] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)
    audit_seq: int | None = None
    audit_hash: str | None = None
    cost_egp: float = 0.0
    generated_at: _dt.datetime = field(default_factory=_dt.datetime.utcnow)
    message_id: str | None = None
    content_sha256: str | None = None


def _font_path() -> str | None:
    for path in ARABIC_FONT_CANDIDATES:
        resolved = os.path.abspath(path)
        if os.path.exists(resolved):
            return resolved
    return None


def _format_cost_egp(value: float) -> str:
    """Use the UI's two-place display, retaining up to six places for sub-piaster costs."""
    from decimal import Decimal

    amount = Decimal(str(value or 0))
    if amount.is_zero():
        return f"{amount:.2f}"
    if abs(amount) < Decimal("0.01"):
        whole, fractional = f"{amount:.6f}".split(".")
        return f"{whole}.{fractional.rstrip('0').ljust(4, '0')}"
    return f"{amount:.2f}"


def _truncate_at_word(value: Any, limit: int) -> str:
    """Truncate only at whitespace; never leave a partial word in an export."""
    text = "" if value is None else str(value)
    if len(text) <= limit:
        return text

    boundary = text.rfind(" ", 0, limit + 1)
    if boundary > 0:
        return text[:boundary].rstrip() + "…"

    next_boundary = re.search(r"\s", text[limit:])
    if next_boundary:
        end = limit + next_boundary.start()
        return text[:end].rstrip() + "…"
    return text


def _snippet_columns(columns: Sequence[Any]) -> set[int]:
    return {index for index, column in enumerate(columns)
            if "مقطع" in str(column).casefold() or "snippet" in str(column).casefold()}


# ===========================================================================
# 1) Excel
# ===========================================================================
def to_xlsx(bundle: ExportBundle) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "النتائج"
    ws.sheet_view.rightToLeft = True

    header_fill = PatternFill("solid", fgColor="1F4E79")
    header_font = Font(bold=True, color="FFFFFF", size=12)
    thin = Side(style="thin", color="B7C9DB")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    ncols = max(len(bundle.columns), 4)
    # الصف 1: ترويسة المنصة · الصف 2: عنوان التقرير · الصف 3: البيانات الوصفية
    ws["A1"] = REPORT_LETTERHEAD
    ws["A1"].font = Font(bold=True, size=10, color="1F4E79")
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncols)
    ws["A1"].alignment = Alignment(horizontal="right")

    ws["A2"] = bundle.title
    ws["A2"].font = Font(bold=True, size=15, color="1F4E79")
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=ncols)
    ws["A2"].alignment = Alignment(horizontal="right")

    ws["A3"] = (f"المستأجر: {bundle.tenant_id} · بواسطة: {bundle.generated_by} · "
                f"التاريخ: {bundle.generated_at:%Y-%m-%d %H:%M} UTC")
    ws["A3"].font = Font(size=10, color="555555")
    ws.merge_cells(start_row=3, start_column=1, end_row=3, end_column=ncols)
    ws["A3"].alignment = Alignment(horizontal="right")

    # جدول النتائج
    start = 5
    columns = bundle.columns or ["البند", "القيمة"]
    snippet_columns = _snippet_columns(columns)
    for j, col in enumerate(columns, start=1):
        c = ws.cell(row=start, column=j, value=col)
        c.fill, c.font, c.border = header_fill, header_font, border
        c.alignment = Alignment(horizontal="center", vertical="center")
    for i, row in enumerate(bundle.rows, start=1):
        for j, value in enumerate(row, start=1):
            if j - 1 in snippet_columns:
                value = _truncate_at_word(value, 180)
            c = ws.cell(row=start + i, column=j, value=value)
            c.border = border
            c.alignment = Alignment(horizontal="right", vertical="center")

    for j in range(1, max(len(bundle.columns), 2) + 1):
        ws.column_dimensions[get_column_letter(j)].width = 26

    # ورقة المصادر
    src = wb.create_sheet("المصادر")
    src.sheet_view.rightToLeft = True
    headers = ["#", "المستند", "الصفحة", "المقطع", "الدرجة"]
    for j, h in enumerate(headers, start=1):
        c = src.cell(row=1, column=j, value=h)
        c.fill, c.font, c.border = header_fill, header_font, border
    for i, s in enumerate(bundle.sources, start=1):
        values = [i, s.get("filename", ""), s.get("page", ""),
                  _truncate_at_word(s.get("snippet", ""), 220), round(float(s.get("score") or 0), 4)]
        for j, v in enumerate(values, start=1):
            c = src.cell(row=1 + i, column=j, value=v)
            c.border = border
            c.alignment = Alignment(horizontal="right", wrap_text=(j == 4))
    for j, w in enumerate([5, 28, 8, 70, 10], start=1):
        src.column_dimensions[get_column_letter(j)].width = w

    # ورقة البيانات الوصفية + ختم التدقيق
    meta = wb.create_sheet("بيانات وصفية")
    meta.sheet_view.rightToLeft = True
    rows = [
        ("العنوان", bundle.title),
        ("المستأجر", bundle.tenant_id),
        ("أُنشئ بواسطة", bundle.generated_by),
        ("تاريخ التوليد (UTC)", bundle.generated_at.strftime("%Y-%m-%d %H:%M:%S")),
        ("رقم سجل التدقيق", bundle.audit_seq if bundle.audit_seq is not None else "—"),
        ("تجزئة سجل التدقيق", bundle.audit_hash or "—"),
        ("تكلفة الاستعلام (ج.م)", _format_cost_egp(bundle.cost_egp)),
        ("الإجابة", bundle.answer),
    ]
    if bundle.message_id:
        rows.append(("معرّف الرسالة", bundle.message_id))
    if bundle.content_sha256:
        rows.append(("بصمة المحتوى (SHA-256)", bundle.content_sha256))
    for i, (k, v) in enumerate(rows, start=1):
        meta.cell(row=i, column=1, value=k).font = Font(bold=True)
        cell = meta.cell(row=i, column=2, value=v)
        cell.alignment = Alignment(horizontal="right", wrap_text=True)
    meta.column_dimensions["A"].width = 26
    meta.column_dimensions["B"].width = 80

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ===========================================================================
# 2) PDF عربي
# ===========================================================================
def _html(bundle: ExportBundle) -> str:
    font = _font_path()
    if not font:
        raise RuntimeError("لم يُعثر على خط عربي؛ يلزم تثبيت DejaVuSans أو ضبط SOVEREIGN_ARABIC_FONT")
    font_face = (f"@font-face {{ font-family: 'Arabic'; "
                 f"src: url('file://{font}'); }}")
    cols = bundle.columns or ["البند", "القيمة"]
    snippet_columns = _snippet_columns(cols)
    rows_html = "".join(
        "<tr>" + "".join(
            f"<td>{_pdf_text(_truncate_at_word(value, 180) if index in snippet_columns else value)}</td>"
            for index, value in enumerate(row)) + "</tr>"
        for row in bundle.rows) or "<tr><td colspan='9'>لا توجد صفوف جدولية</td></tr>"
    head_html = "".join(f"<th>{_pdf_text(c)}</th>" for c in cols)
    src_rows = "".join(
        f"<li><b>{_pdf_text(s.get('filename', ''))}</b> — ص{_pdf_text(s.get('page', '?'))} · "
        f"{_pdf_text(_truncate_at_word(s.get('snippet', ''), 220))}</li>" for s in bundle.sources
    ) or "<li>لا مصادر مرافقة</li>"
    stamp = (f"سجل التدقيق: #{bundle.audit_seq} · {bundle.audit_hash[:24]}…"
             if bundle.audit_hash else "ختم التدقيق: غير متاح")
    if bundle.message_id:
        stamp += f" · رسالة: {bundle.message_id}"
    if bundle.content_sha256:
        stamp += f" · SHA-256: {bundle.content_sha256[:24]}…"
    return f"""<!doctype html><html dir="rtl" lang="ar"><head><meta charset="utf-8">
<style>
{font_face}
@page {{ size: A4; margin: 18mm 16mm; }}
body {{ font-family: 'Arabic', 'DejaVu Sans', sans-serif; font-size: 11.5pt; color:#1b1b1b; }}
h1 {{ font-size: 17pt; color:#1F4E79; border-bottom:2px solid #1F4E79; padding-bottom:6px; }}
.letterhead {{ font-size:10pt; color:#1F4E79; letter-spacing:.2px;
  border-bottom:1px solid #B7C9DB; padding-bottom:4px; margin-bottom:10px; }}
.meta {{ font-size:9.5pt; color:#555; margin-bottom:12px; }}
.answer {{ background:#F2F7FB; border-right:4px solid #1F4E79; padding:10px 12px; margin:12px 0; white-space:pre-wrap; }}
table {{ width:100%; border-collapse:collapse; margin:10px 0; }}
th {{ background:#1F4E79; color:#fff; padding:6px; font-size:10.5pt; }}
td {{ border:1px solid #B7C9DB; padding:6px; text-align:right; }}
bdi {{ direction:ltr; unicode-bidi:isolate; }}
ul {{ padding-right:18px; }}
.stamp {{ margin-top:18px; font-size:9pt; color:#666; border-top:1px dashed #bbb; padding-top:6px; }}
</style></head><body>
<div class="letterhead">{_esc(REPORT_LETTERHEAD)}</div>
<h1>{_pdf_text(bundle.title)}</h1>
<div class="meta">المستأجر: {_pdf_text(bundle.tenant_id)} · بواسطة: {_pdf_text(bundle.generated_by)} ·
التاريخ: <bdi dir="ltr" style="unicode-bidi:isolate">{_esc(bundle.generated_at.strftime('%Y-%m-%d %H:%M'))}</bdi> UTC · تكلفة الاستعلام: {_pdf_text(f'{_format_cost_egp(bundle.cost_egp)} ج.م')}</div>
<div class="answer">{_pdf_text(bundle.answer)}</div>
<table><thead><tr>{head_html}</tr></thead><tbody>{rows_html}</tbody></table>
<h3>المصادر</h3><ul>{src_rows}</ul>
<div class="stamp">{_pdf_text(stamp)}</div>
</body></html>"""


def _esc(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


_NUMERIC_AMOUNT = re.compile(
    r"(?<![\w])[-+]?(?:[0-9٠-٩]+(?:[.,٬٫][0-9٠-٩]+)*)(?:\s*%)?",
    re.IGNORECASE,
)
_LTR_NUMERAL_TRANSLATION = str.maketrans("٠١٢٣٤٥٦٧٨٩٬٫", "0123456789,.")


def _pdf_text(value: Any) -> str:
    """Escape text and render numeric runs in an isolated, unambiguous LTR form."""
    raw = "" if value is None else str(value)
    raw = re.sub(r"(?<=[0-9٠-٩])\s*(ج\.م)", r" \1", raw)
    parts: list[str] = []
    offset = 0
    for match in _NUMERIC_AMOUNT.finditer(raw):
        parts.append(_esc(raw[offset:match.start()]))
        # Arabic-Indic digits and separators are transliterated only in PDF output;
        # the actual value is preserved while readers and extractors keep LTR order.
        numeric = match.group().translate(_LTR_NUMERAL_TRANSLATION)
        parts.append(f'<bdi dir="ltr" style="display: inline-block; direction: ltr; unicode-bidi: isolate">{_esc(numeric)}</bdi>')
        offset = match.end()
    parts.append(_esc(raw[offset:]))
    return "".join(parts)


def to_pdf(bundle: ExportBundle) -> tuple[bytes, str]:
    """يُعيد PDF حقيقياً عبر WeasyPrint أو يرفع سبب الفشل دون محرّك بديل."""
    html = _html(bundle)
    import weasyprint

    data = weasyprint.HTML(string=html).write_pdf()
    if not data.startswith(b"%PDF-"):
        raise RuntimeError("WeasyPrint لم يُنتج ملف PDF صالحاً")
    return data, "weasyprint"


# ===========================================================================
# 3) واجهة موحّدة تُسجّل التصدير في سجل التدقيق
# ===========================================================================
def export(bundle: ExportBundle, fmt: str, *, audit=None) -> tuple[bytes, str, str]:
    """يُعيد (البايتات، نوع MIME، اسم الملف). يسجّل `export.*` في سجل التدقيق."""
    fmt = fmt.lower().strip()
    if fmt == "xlsx":
        data = to_xlsx(bundle)
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ext = "xlsx"
    elif fmt == "pdf":
        data, engine = to_pdf(bundle)
        mime, ext = "application/pdf", "pdf"
    else:
        raise ValueError("unsupported format; use 'xlsx' or 'pdf'")

    if audit is not None:
        from audit.hash_chain import payload_digest

        digest_payload: dict[str, Any] = {
            "fmt": fmt, "bytes": len(data), "audit_seq": bundle.audit_seq,
        }
        if bundle.message_id:
            digest_payload["message_id"] = bundle.message_id
        if bundle.content_sha256:
            digest_payload["content_sha256"] = bundle.content_sha256
        audit.append(action=f"export.{ext}", tenant_id=bundle.tenant_id,
                     user_id=bundle.generated_by,
                     payload_digest=payload_digest(digest_payload))
    stamp = bundle.generated_at.strftime("%Y%m%d-%H%M%S")
    return data, mime, f"تقرير-{stamp}.{ext}"
