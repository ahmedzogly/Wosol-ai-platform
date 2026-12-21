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

import base64
import datetime as _dt
import functools
import io
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from rag.arabic_normalize import strip_control_chars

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
BRAND_LOGO_LIGHT_PATH = Path(__file__).resolve().parents[1] / "assets" / "brand" / "wosol-logo-light.png"


@functools.lru_cache(maxsize=1)
def _brand_logo_data_uri() -> str:
    """Load the cropped light Wosol logo locally as a base64 data URI (100% offline)."""
    if not BRAND_LOGO_LIGHT_PATH.is_file():
        raise RuntimeError(f"لم يُعثر على شعار المنصة لتقارير PDF: {BRAND_LOGO_LIGHT_PATH}")
    encoded = base64.b64encode(BRAND_LOGO_LIGHT_PATH.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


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
    text = strip_control_chars("" if value is None else str(value))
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

    ws["A2"] = strip_control_chars(bundle.title)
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
        ("الإجابة", strip_control_chars(bundle.answer)),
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
def _is_duplicate_sources_table(bundle: ExportBundle) -> bool:
    """True when bundle.rows mirrors bundle.sources (avoids two consecutive Sources sections in PDF)."""
    if not bundle.sources or not bundle.rows:
        return False
    cols = [str(c).strip() for c in (bundle.columns or [])]
    if len(cols) < 3:
        return False
    joined_cols = " ".join(cols).casefold()
    looks_like_sources_cols = ("المستند" in joined_cols or "filename" in joined_cols) and (
        "الصفحة" in joined_cols or "page" in joined_cols
    )
    if not looks_like_sources_cols:
        return False
    if len(bundle.rows) != len(bundle.sources):
        return False
    # Identify column indices dynamically.
    fn_idx = next((i for i, c in enumerate(cols) if "المستند" in c or "filename" in c.casefold()), -1)
    pg_idx = next((i for i, c in enumerate(cols) if "الصفحة" in c or "page" in c.casefold()), -1)
    if fn_idx < 0:
        return False
    for row, src in zip(bundle.rows, bundle.sources):
        if fn_idx >= len(row) or str(row[fn_idx] or "").strip() != str(src.get("filename") or "").strip():
            return False
        if pg_idx >= 0 and pg_idx < len(row):
            if str(row[pg_idx] if row[pg_idx] is not None else "").strip() != str(src.get("page") if src.get("page") is not None else "").strip():
                return False
    return True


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
            f'<td dir="auto" style="unicode-bidi:plaintext;text-align:start">{_pdf_text(_truncate_at_word(value, 180))}</td>'
            if index in snippet_columns
            else f"<td>{_pdf_text(value)}</td>"
            for index, value in enumerate(row)) + "</tr>"
        for row in bundle.rows) or "<tr><td colspan='9'>لا توجد صفوف جدولية</td></tr>"
    head_html = "".join(f"<th>{_pdf_text(c)}</th>" for c in cols)
    src_rows = "".join(
        f"<li><b>{_pdf_text(s.get('filename', ''))}</b> — ص{_pdf_text(s.get('page', '?'))} · "
        f'<span dir="auto" style="unicode-bidi:plaintext">{_pdf_text(_truncate_at_word(s.get("snippet", ""), 220))}</span></li>'
        for s in bundle.sources
    ) or "<li>لا مصادر مرافقة</li>"

    if _is_duplicate_sources_table(bundle):
        tables_and_sources_html = f"<h3>المصادر</h3><table><thead><tr>{head_html}</tr></thead><tbody>{rows_html}</tbody></table>"
    else:
        tables_and_sources_html = (
            f"<table><thead><tr>{head_html}</tr></thead><tbody>{rows_html}</tbody></table>"
            f"<h3>المصادر</h3><ul>{src_rows}</ul>"
        )

    stamp_parts: list[str] = []
    if bundle.audit_hash:
        seq_str = str(bundle.audit_seq if bundle.audit_seq is not None else "—")
        stamp_parts.append(
            f'<span class="stamp-item">سجل التدقيق: {_ltr_bdi("#" + seq_str)} · {_ltr_bdi(bundle.audit_hash[:24] + "…")}</span>'
        )
    else:
        stamp_parts.append('<span class="stamp-item">ختم التدقيق: غير متاح</span>')
    if bundle.message_id:
        stamp_parts.append(f'<span class="stamp-item">رسالة: {_ltr_bdi(bundle.message_id)}</span>')
    if bundle.content_sha256:
        stamp_parts.append(
            f'<span class="stamp-item"><span dir="ltr" style="unicode-bidi:isolate">SHA-256: {_ltr_bdi(bundle.content_sha256[:24] + "…")}</span></span>'
        )
    stamp_html = ' <span class="stamp-sep">·</span> '.join(stamp_parts)

    raw_title = (bundle.title or "").strip()
    heading_title = "نتائج التحليل الموثّقة" if (not raw_title or raw_title == "تقرير موثّق") else raw_title

    meta_html = (
        f'<span class="meta-item">المستأجر: {_ltr_bdi(bundle.tenant_id)}</span> · '
        f'<span class="meta-item">بواسطة: {_ltr_bdi(bundle.generated_by)}</span> · '
        f'<span class="meta-item">التاريخ: <bdi dir="ltr" style="unicode-bidi:isolate">{_esc(bundle.generated_at.strftime("%Y-%m-%d %H:%M"))}</bdi> UTC</span> · '
        f'<span class="meta-item">تكلفة الاستعلام: {_pdf_text(f"{_format_cost_egp(bundle.cost_egp)} ج.م")}</span>'
    )
    answer_html = _render_markdown_pdf(bundle.answer)
    logo_uri = _brand_logo_data_uri()

    return f"""<!doctype html><html dir="rtl" lang="ar"><head><meta charset="utf-8">
<style>
{font_face}
@page {{ size: A4; margin: 18mm 16mm; }}
body {{ font-family: 'Arabic', 'DejaVu Sans', sans-serif; font-size: 11.5pt; color:#1b1b1b; line-height:1.55; }}
h1 {{ font-size: 16.5pt; color:#0B1221; border-bottom:1.5pt solid #CBD5E1; padding-bottom:6px; margin:10px 0 8px; }}
.letterhead {{ display:table; width:100%; border-collapse:collapse;
  border-bottom:2pt solid #0B1221; padding-bottom:8pt; margin-bottom:10pt; }}
.letterhead-brand {{ display:table-cell; vertical-align:middle; text-align:right; padding-bottom:8pt; }}
.brand-logo {{ display:block; height:34pt; width:auto; }}
.letterhead-tag-cell {{ display:table-cell; vertical-align:middle; text-align:left; width:1%; white-space:nowrap; padding-bottom:8pt; }}
.letterhead-tag {{ display:inline-block; font-size:8.6pt; font-weight:700; color:#0B1221; letter-spacing:.2px;
  background:#F4F8FB; border:0.75pt solid #D4E2EC; border-radius:3pt; padding:3.5pt 9pt; white-space:nowrap; }}
.meta {{ font-size:9.3pt; color:#475569; margin-bottom:12px; line-height:1.8; }}
.meta-item {{ display:inline-block; white-space:nowrap; }}
.answer {{ background:#F4F8FB; border-right:3.5pt solid #06B0D0; padding:10px 14px; margin:12px 0; white-space:normal; }}
.answer p {{ margin:0 0 8px; }}
.answer p:last-child {{ margin-bottom:0; }}
.answer h2, .answer h3, .answer h4 {{ color:#0B1221; margin:10px 0 6px; border:0; padding:0; }}
.answer h2 {{ font-size:13pt; }}
.answer h3 {{ font-size:11.8pt; }}
.answer h4 {{ font-size:11pt; }}
.answer ul {{ margin:4px 0 8px; padding-right:20px; }}
.answer ol.md-ol {{ margin:4px 0 8px; padding-right:4px; list-style:none; }}
.answer ol.md-ol li {{ margin:3px 0; }}
.answer .ol-num {{ display:inline-block; min-width:1.4em; font-weight:700; color:#0B1221; direction:ltr; unicode-bidi:isolate; margin-left:4px; }}
.answer li {{ margin:2px 0; }}
.answer pre {{ background:#eaf1f7; border:1px solid #c7d6e4; border-radius:4px; padding:8px 10px; direction:ltr; text-align:left; white-space:pre-wrap; overflow-wrap:anywhere; font-size:9.5pt; }}
.answer code {{ background:#eaf1f7; padding:1px 4px; border-radius:3px; font-size:9.8pt; direction:ltr; unicode-bidi:isolate; font-family:'DejaVu Sans Mono', monospace; }}
.answer pre code {{ background:transparent; padding:0; }}
.answer hr {{ border:0; border-top:1px solid #c7d6e4; margin:10px 0; }}
.answer a {{ color:#0B5F7A; text-decoration:underline; }}
table {{ width:100%; border-collapse:collapse; margin:10px 0; }}
th {{ background:#0B1221; color:#fff; padding:6px; font-size:10.5pt; text-align:right; }}
td {{ border:1px solid #CBD5E1; padding:6px; text-align:right; }}
bdi {{ direction:ltr; unicode-bidi:isolate; }}
ul {{ padding-right:18px; }}
.stamp {{ margin-top:18px; font-size:8.6pt; color:#555; border-top:1px dashed #94A3B8; padding-top:6px; line-height:1.8; }}
.stamp-item {{ display:inline-block; white-space:nowrap; margin-left:8px; }}
.stamp-sep {{ padding:0 4px 0 0; color:#94A3B8; }}
</style></head><body>
<div class="letterhead"><div class="letterhead-brand"><img class="brand-logo" src="{logo_uri}" alt="" /></div><div class="letterhead-tag-cell"><span class="letterhead-tag">{_esc(REPORT_LETTERHEAD)}</span></div></div>
<h1>{_pdf_text(heading_title)}</h1>
<div class="meta">{meta_html}</div>
<div class="answer">{answer_html}</div>
{tables_and_sources_html}
<div class="stamp">{stamp_html}</div>
</body></html>"""


def _esc(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _esc_attr(value: Any) -> str:
    return _esc(value).replace('"', "&quot;").replace("'", "&#39;")


def _ltr_bdi(value: Any) -> str:
    return f'<bdi dir="ltr" style="display: inline-block; direction: ltr; unicode-bidi: isolate">{_esc(value)}</bdi>'


_LTR_TOKEN = re.compile(
    r"(?P<uuid>\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b)"
    r"|(?P<iso_dt>\b\d{4}[-/]\d{2}[-/]\d{2}(?:[T\s]\d{2}:\d{2}(?::\d{2})?(?:\s*(?:UTC|GMT|EET|EEST|Z)|[+-]\d{2}:\d{2})?)?\b)"
    r"|(?P<dmy_dt>\b\d{1,2}[-/]\d{1,2}[-/]\d{4}\b)"
    r"|(?P<time_tz>\b\d{1,2}:\d{2}(?::\d{2})?(?:\s+(?:UTC|GMT|EET|EEST)|Z)?\b)"
    r"|(?P<hex>(?<![\w])(?=[0-9a-fA-F]*\d)[0-9a-fA-F]{16,64}(?:…|\.\.\.)?(?![\w]))"
    r"|(?P<code_id>\b[A-Za-z][A-Za-z0-9._-]*(?:-[A-Za-z0-9._-]+)+(?:\.[A-Za-z0-9]+)?\b)"
    r"|(?P<num>(?<![\w\-\u2212\ufe63\uff0d])(?:[\-\u2212\ufe63\uff0d\u2013]|\u2212\s+|\+)?(?:[0-9٠-٩]+(?:[.,٬٫][0-9٠-٩]+)*)(?:\s*%)?)",
    re.IGNORECASE,
)
_MINUS_TRANSLATION = str.maketrans("\u2212\ufe63\uff0d", "---")
_LTR_NUMERAL_TRANSLATION = str.maketrans("٠١٢٣٤٥٦٧٨٩٬٫\u2212\ufe63\uff0d\u2013", "0123456789,.----")


def _pdf_text(value: Any) -> str:
    """Escape text and render UUIDs, dates, hashes, codes, and numeric runs atomically in LTR."""
    raw = strip_control_chars("" if value is None else str(value))
    raw = re.sub(r"(?<=[0-9٠-٩])\s*(ج\.م)", r" \1", raw)
    parts: list[str] = []
    offset = 0
    for match in _LTR_TOKEN.finditer(raw):
        parts.append(_esc(raw[offset:match.start()]))
        token = match.group()
        if match.group("num"):
            token = re.sub(r"^-\s+", "-", token.translate(_LTR_NUMERAL_TRANSLATION))
        parts.append(_ltr_bdi(token))
        offset = match.end()
    parts.append(_esc(raw[offset:]))
    return "".join(parts)


_INLINE_MD_RE = re.compile(
    r"(?P<code>`[^`\n]+`)"
    r"|(?P<link>\[(?P<label>[^\]\n]+)\]\((?P<url>(?:[^()\s]+|\([^()\s]*\))+)\))"
    r"|(?P<bold>\*\*(?=\S)(.+?)(?<=\S)\*\*|__(?=\S)(.+?)(?<=\S)__)"
    r"|(?P<italic>(?<!\*)\*(?=\S)([^*\n]+?)(?<=\S)\*(?!\*))",
)
_SAFE_URL_RE = re.compile(r"^https?://[^\s<>\"']+$", re.IGNORECASE)
_MD_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$")
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$")
_MD_UL_RE = re.compile(r"^\s*[-*•]\s+(.+)$")
_MD_OL_RE = re.compile(r"^\s*(?:\*\*)?(\d+)[.)](?:\*\*)?\s+(.+)$")
_MD_HR_RE = re.compile(r"^\s*(?:---+|\*\*\*+)\s*$")


def _render_inline_md_pdf(text: str) -> str:
    parts: list[str] = []
    offset = 0
    for match in _INLINE_MD_RE.finditer(text):
        parts.append(_pdf_text(text[offset:match.start()]))
        if match.group("code"):
            inner = match.group("code")[1:-1].translate(_MINUS_TRANSLATION)
            parts.append(f'<code dir="ltr">{_esc(inner)}</code>')
        elif match.group("link"):
            label = match.group("label")
            url = match.group("url")
            if _SAFE_URL_RE.match(url):
                parts.append(f'<a href="{_esc_attr(url)}">{_render_inline_md_pdf(label)}</a>')
            else:
                parts.append(_render_inline_md_pdf(label))
        elif match.group("bold"):
            raw_b = match.group("bold")
            inner = raw_b[2:-2]
            parts.append(f"<strong>{_render_inline_md_pdf(inner)}</strong>")
        elif match.group("italic"):
            inner = match.group("italic")[1:-1]
            parts.append(f"<em>{_render_inline_md_pdf(inner)}</em>")
        offset = match.end()
    parts.append(_pdf_text(text[offset:]))
    return "".join(parts)


def _split_md_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _render_markdown_pdf(text: str) -> str:
    """Strict, escape-first Markdown subset renderer for WeasyPrint PDF (zero XSS)."""
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        # Fenced code block
        if stripped.startswith("```"):
            code_lines: list[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            if i < n:
                i += 1
            out.append(f'<pre dir="ltr"><code>{_esc(chr(10).join(code_lines).translate(_MINUS_TRANSLATION))}</code></pre>')
            continue
        # Horizontal rule
        if _MD_HR_RE.match(line):
            out.append("<hr />")
            i += 1
            continue
        # Heading
        hm = _MD_HEADING_RE.match(stripped)
        if hm:
            lvl = min(max(len(hm.group(1)), 2), 4)
            out.append(f"<h{lvl}>{_render_inline_md_pdf(hm.group(2).strip())}</h{lvl}>")
            i += 1
            continue
        # Markdown table
        if "|" in line and i + 1 < n and _MD_TABLE_SEP_RE.match(lines[i + 1]):
            headers = _split_md_row(line)
            i += 2
            body_rows: list[list[str]] = []
            while i < n and "|" in lines[i] and lines[i].strip():
                body_rows.append(_split_md_row(lines[i]))
                i += 1
            thead = "".join(f"<th>{_render_inline_md_pdf(h)}</th>" for h in headers)
            tbody = "".join(
                "<tr>" + "".join(f"<td>{_render_inline_md_pdf(c)}</td>" for c in r) + "</tr>"
                for r in body_rows
            )
            out.append(f"<table><thead><tr>{thead}</tr></thead><tbody>{tbody}</tbody></table>")
            continue
        # Unordered list
        if _MD_UL_RE.match(line):
            items: list[str] = []
            while i < n:
                um = _MD_UL_RE.match(lines[i])
                if not um:
                    break
                items.append(f"<li>{_render_inline_md_pdf(um.group(1))}</li>")
                i += 1
            out.append("<ul>" + "".join(items) + "</ul>")
            continue
        # Ordered list (keep items separated by blank lines inside ONE <ol> with explicit RTL-safe numbering)
        if _MD_OL_RE.match(line):
            items = []
            start_num = int(_MD_OL_RE.match(line).group(1))  # type: ignore[union-attr]
            seq_num = start_num
            while i < n:
                om = _MD_OL_RE.match(lines[i])
                if om:
                    items.append(
                        f'<li><bdi dir="ltr" class="ol-num">{seq_num}.</bdi> {_render_inline_md_pdf(om.group(2))}</li>'
                    )
                    seq_num += 1
                    i += 1
                    continue
                if not lines[i].strip():
                    look = i + 1
                    while look < n and not lines[look].strip():
                        look += 1
                    if look < n and _MD_OL_RE.match(lines[look]):
                        i = look
                        continue
                break
            start_attr = f' start="{start_num}"' if start_num != 1 else ""
            out.append(f'<ol class="md-ol"{start_attr}>' + "".join(items) + "</ol>")
            continue
        # Paragraph
        para_lines: list[str] = []
        while i < n:
            cur = lines[i]
            cur_s = cur.strip()
            if (
                not cur_s
                or cur_s.startswith("```")
                or _MD_HR_RE.match(cur)
                or _MD_HEADING_RE.match(cur_s)
                or _MD_UL_RE.match(cur)
                or _MD_OL_RE.match(cur)
                or ("|" in cur and i + 1 < n and _MD_TABLE_SEP_RE.match(lines[i + 1]))
            ):
                break
            para_lines.append(_render_inline_md_pdf(cur_s))
            i += 1
        if para_lines:
            out.append("<p>" + "<br />".join(para_lines) + "</p>")
    return "".join(out) or "<p></p>"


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
