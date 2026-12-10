"""
backend/agents/exporters.py  ·  Agent-04 (WP-3)
================================================
تصدير الإجابات الموثّقة إلى ملفات حقيقية:

  • **Excel (.xlsx):** ورقة نتائج (RTL، رؤوس مؤكدة، صفوف مُرقّمة) + ورقة مصادر +
    ورقة بيانات وصفية تحمل ختم سجل التدقيق (seq/hash) وتاريخ التوليد.
  • **PDF عربي سليم:** بواسطة WeasyPrint (محرّك تخطيط + تشكيل عربي حقيقي عبر
    HarfBuzz)، فلا حروف مقطّعة ولا معكوسة. عند غياب WeasyPrint يقع إلى
    ReportLab + arabic-reshaper + python-bidi (تشكيل يدوي) — تدهور رشيق
    موثّق بدل فشل صامت أو ملف تالف.

قاعدة أمنية: المُصدِّر لا يقرأ من القاعدة مباشرة؛ يستلم بيانات جاهزة ومُنقّاة،
ويسجّل كل تصدير في سجل التدقيق عبر `audit` إن مُرِّر.
"""
from __future__ import annotations

import datetime as _dt
import io
import os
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


def _font_path() -> str | None:
    for path in ARABIC_FONT_CANDIDATES:
        resolved = os.path.abspath(path)
        if os.path.exists(resolved):
            return resolved
    return None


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
    for j, col in enumerate(bundle.columns or ["البند", "القيمة"], start=1):
        c = ws.cell(row=start, column=j, value=col)
        c.fill, c.font, c.border = header_fill, header_font, border
        c.alignment = Alignment(horizontal="center", vertical="center")
    for i, row in enumerate(bundle.rows, start=1):
        for j, value in enumerate(row, start=1):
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
                  (s.get("snippet") or "")[:200], round(float(s.get("score") or 0), 4)]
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
        ("تكلفة الاستعلام (ج.م)", f"{bundle.cost_egp:.6f}"),
        ("الإجابة", bundle.answer),
    ]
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
    font_face = ""
    if font:
        font_face = (f"@font-face {{ font-family: 'Arabic'; "
                     f"src: url('file://{font}'); }}")
    rows_html = "".join(
        "<tr>" + "".join(f"<td>{_esc(v)}</td>" for v in row) + "</tr>"
        for row in bundle.rows) or "<tr><td colspan='9'>لا توجد صفوف جدولية</td></tr>"
    cols = bundle.columns or ["البند", "القيمة"]
    head_html = "".join(f"<th>{_esc(c)}</th>" for c in cols)
    src_rows = "".join(
        f"<li><b>{_esc(s.get('filename', ''))}</b> — ص{s.get('page', '?')} · "
        f"{_esc((s.get('snippet') or '')[:220])}</li>" for s in bundle.sources
    ) or "<li>لا مصادر مرافقة</li>"
    stamp = (f"سجل التدقيق: #{bundle.audit_seq} · {bundle.audit_hash[:24]}…"
             if bundle.audit_hash else "ختم التدقيق: غير متاح")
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
ul {{ padding-right:18px; }}
.stamp {{ margin-top:18px; font-size:9pt; color:#666; border-top:1px dashed #bbb; padding-top:6px; }}
</style></head><body>
<div class="letterhead">{_esc(REPORT_LETTERHEAD)}</div>
<h1>{_esc(bundle.title)}</h1>
<div class="meta">المستأجر: {_esc(bundle.tenant_id)} · بواسطة: {_esc(bundle.generated_by)} ·
التاريخ: {bundle.generated_at:%Y-%m-%d %H:%M} UTC · تكلفة الاستعلام: {bundle.cost_egp:.4f} ج.م</div>
<div class="answer">{_esc(bundle.answer)}</div>
<table><thead><tr>{head_html}</tr></thead><tbody>{rows_html}</tbody></table>
<h3>المصادر</h3><ul>{src_rows}</ul>
<div class="stamp">{_esc(stamp)}</div>
</body></html>"""


def _esc(value: Any) -> str:
    text = "" if value is None else str(value)
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def to_pdf(bundle: ExportBundle) -> tuple[bytes, str]:
    """يُعيد (البايتات، اسم المحرّك المستخدم) — الشفافية جزء من العقد."""
    html = _html(bundle)
    try:
        import weasyprint                       # تشكيل عربي حقيقي + RTL
        return weasyprint.HTML(string=html).write_pdf(), "weasyprint"
    except Exception:  # noqa: BLE001 - تدهور رشيق
        return _pdf_fallback(bundle), "reportlab+reshaper"


def _pdf_fallback(bundle: ExportBundle) -> bytes:
    """تشكيل يدوي: arabic-reshaper + python-bidi، ثم ReportLab بخط عربي مضمّن."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    font = _font_path()
    if not font:
        raise RuntimeError("no Arabic-capable TTF font found (set SOVEREIGN_ARABIC_FONT)")
    pdfmetrics.registerFont(TTFont("Arabic", font))

    def shape(text: str) -> str:
        import arabic_reshaper
        from bidi.algorithm import get_display
        return get_display(arabic_reshaper.reshape(str(text)))

    styles = getSampleStyleSheet()
    title = ParagraphStyle("t", parent=styles["Title"], fontName="Arabic",
                           fontSize=16, alignment=2)
    body = ParagraphStyle("b", parent=styles["BodyText"], fontName="Arabic",
                          fontSize=10.5, alignment=2, leading=16)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, rightMargin=16 * mm, leftMargin=16 * mm,
                            topMargin=16 * mm, bottomMargin=16 * mm)
    letterhead = ParagraphStyle("lh", parent=body, fontSize=9, textColor="#1F4E79")
    story = [Paragraph(shape(REPORT_LETTERHEAD), letterhead), Spacer(1, 4),
             Paragraph(shape(bundle.title), title), Spacer(1, 6)]
    story.append(Paragraph(shape(f"المستأجر: {bundle.tenant_id} — بواسطة: {bundle.generated_by}"), body))
    story.append(Spacer(1, 8))
    for chunk in (bundle.answer or "").split("\n"):
        story.append(Paragraph(shape(chunk), body))
    if bundle.rows:
        cols = bundle.columns or ["البند", "القيمة"]
        data = [[shape(c) for c in cols]] + [[shape("" if v is None else v) for v in row]
                                             for row in bundle.rows]
        table = Table(data, repeatRows=1)
        table.setStyle(TableStyle([
            ("FONT", (0, 0), (-1, -1), "Arabic", 9.5),
            ("BACKGROUND", (0, 0), (-1, 0), (0.12, 0.31, 0.47)),
            ("TEXTCOLOR", (0, 0), (-1, 0), (1, 1, 1)),
            ("GRID", (0, 0), (-1, -1), 0.5, (0.72, 0.79, 0.86)),
            ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ]))
        story += [Spacer(1, 8), table]
    if bundle.audit_hash:
        story += [Spacer(1, 10),
                  Paragraph(shape(f"سجل التدقيق #{bundle.audit_seq} — {bundle.audit_hash[:32]}…"), body)]
    doc.build(story)
    return buf.getvalue()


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

        audit.append(action=f"export.{ext}", tenant_id=bundle.tenant_id,
                     user_id=bundle.generated_by,
                     payload_digest=payload_digest({"fmt": fmt, "bytes": len(data),
                                                    "audit_seq": bundle.audit_seq}))
    stamp = bundle.generated_at.strftime("%Y%m%d-%H%M%S")
    return data, mime, f"تقرير-{stamp}.{ext}"
