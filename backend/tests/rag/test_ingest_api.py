"""WP-7.1: معالج ملفات CPU (PDF نصي/DOCX/XLSX/CSV/TXT) + رفض واضح للمشفّر وغير المدعوم."""
from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from rag.ingest_api import (  # noqa: E402
    MAX_UPLOAD_MB,
    IngestRejected,
    extract,
)

ARABIC = "المادة التاسعة: قيمة عقد التوريد 12,500,000 جنيه، والدفع على ثلاث دفعات معلومة."


def _pdf_bytes(text: str = ARABIC) -> bytes:
    import weasyprint
    html = f"<html dir='rtl'><head><meta charset='utf-8'></head><body><p>{text}</p></body></html>"
    return weasyprint.HTML(string=html).write_pdf()


def _docx_bytes(text: str = ARABIC) -> bytes:
    import docx
    d = docx.Document()
    d.add_paragraph(text)
    table = d.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "البند"
    table.cell(0, 1).text = "القيمة"
    table.cell(1, 0).text = "=SUM(A1:A2)"     # محاولة CSV injection
    table.cell(1, 1).text = "48000"
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _xlsx_bytes() -> bytes:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "قائمة الدخل"
    ws.append(["البند", "القيمة"])
    ws.append(["إيرادات", 2000000])
    ws.append(["@SUM(1)", 12345])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ------------------------------- القبول -------------------------------
def test_txt_arabic_accepted():
    out = extract(ARABIC.encode("utf-8"), "عقد.txt")
    assert out.ext == "txt" and "12,500,000" in out.text


def test_txt_cp1256_accepted():
    out = extract(ARABIC.encode("cp1256"), "قديم.txt")
    assert "12,500,000" in out.text


def test_csv_extracts_table_and_blocks_formula_injection():
    data = "البند,القيمة\nإيرادات,2000000\n=cmd|' /C calc'!A0,1\n".encode("utf-8")
    out = extract(data, "بيانات.csv")
    assert out.tables and len(out.tables[0]) == 3
    assert out.tables[0][2][0].startswith("'=")     # أُبطلت الصيغة


def test_csv_cp1256_is_decoded_without_replacement_characters():
    data = "البند,القيمة\nإيرادات,2000000\nالإجراءات,تقديم الطلب ومواعيد الصرف والاستحقاقات السنوية\n".encode("cp1256")
    out = extract(data, "قديم.csv")
    assert "إيرادات" in out.text
    assert "�" not in out.text


def test_docx_paragraphs_and_tables():
    out = extract(_docx_bytes(), "عقد.docx")
    assert "12,500,000" in out.text
    assert "'=SUM" in out.text or out.text.count("|") >= 2


def test_xlsx_sheets_extracted():
    out = extract(_xlsx_bytes(), "قوائم.xlsx")
    assert "ورقة: قائمة الدخل" in out.text and "2000000" in out.text
    assert out.tables


def test_pdf_with_text_layer():
    out = extract(_pdf_bytes(), "تقرير.pdf")
    assert out.ext == "pdf" and "12,500,000" in out.text.replace(" ", "")
    assert out.pages >= 1


# ------------------------------- الرفض -------------------------------
def test_unsupported_format_rejected():
    with pytest.raises(IngestRejected) as exc:
        extract(b"x" * 100, "صورة.png")
    assert "صيغة غير مدعومة" in str(exc.value)


def test_oversized_file_rejected():
    big = b"a" * (MAX_UPLOAD_MB * 1024 * 1024 + 10)
    with pytest.raises(IngestRejected) as exc:
        extract(big, "ضخم.txt")
    assert "يتجاوز الحد" in str(exc.value)


def test_empty_file_rejected():
    with pytest.raises(IngestRejected):
        extract(b"", "فارغ.txt")


def test_pdf_without_text_rejected():
    """PDF بلا طبقة نصية (مصوّر) ⇒ رفض واضح بدل فهرسة فارغة."""
    import weasyprint
    data = weasyprint.HTML(string="<html><body><div style='height:500px'></div></body></html>")\
        .write_pdf()
    with pytest.raises(IngestRejected) as exc:
        extract(data, "ممسوح.pdf")
    assert "لا يوجد نص كافٍ" in str(exc.value)


def test_encrypted_pdf_rejected():
    """PDF مشفّر: نبني ملفاً محمياً ونؤكد الرفض برسالة عربية."""
    import pypdf
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.append(pypdf.PdfReader(io.BytesIO(_pdf_bytes())))
    writer.encrypt(user_password="secret123", owner_password="owner123", algorithm="AES-128")
    buf = io.BytesIO()
    writer.write(buf)
    with pytest.raises(IngestRejected) as exc:
        extract(buf.getvalue(), "سري.pdf")
    assert "مشفّر" in str(exc.value)


def test_corrupt_docx_rejected():
    with pytest.raises(IngestRejected) as exc:
        extract(b"not a zip at all" * 20, "تالف.docx")
    assert "DOCX" in str(exc.value)


def test_mime_mismatch_rejected():
    with pytest.raises(IngestRejected) as exc:
        extract(ARABIC.encode(), "عقد.txt", mime_type="application/pdf")
    assert "لا يطابق" in str(exc.value)


def test_octet_stream_mime_allowed():
    out = extract(ARABIC.encode(), "عقد.txt", mime_type="application/octet-stream")
    assert out.ext == "txt"
