"""v1.1.3 Red->Green tests: unified extraction, Arabic encodings, 8 formats, anti-spoofing, DOCX merges, table headers."""
from __future__ import annotations

import io
import struct
import sys
import zipfile
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2]
ROOT = Path(__file__).resolve().parents[3]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from rag.chunker import ChunkingConfig, chunk_document  # noqa: E402
from rag.ingest_api import SUPPORTED_EXT, IngestRejected, extract  # noqa: E402
from rag.parsers import PlainTextParser  # noqa: E402
from rag.ports import ParsedDocument, ParsedPage  # noqa: E402

ARABIC_TEXT = (
    "المادة العاشرة: تلتزم الشركة بسداد مبلغ 125,000.50 ج.م خلال ثلاثين يوماً من تاريخ الفاتورة "
    "وذلك بموجب التعاقد المبرم مع الإدارة القانونية."
)
# Text without qaf/kaf (0xDE/0xDF in cp1256) to stress ISO-8859-6 vs cp1256 disambiguation.
ARABIC_NO_QK = (
    "المادة الرابعة: تصدر الإدارة المالية بيانا سنويا شاملا عن إيرادات ومصروفات العام "
    "ومتابعة التزامات الموردين والعملاء بمواعيدها المحددة."
)


def _build_minimal_biff8_xls(sheets: list[tuple[str, list[list[str | float]]]]) -> bytes:
    """Build a valid minimal OLE2 Compound File + BIFF8 (.xls) workbook in pure Python."""

    def _rec(opcode: int, payload: bytes) -> bytes:
        return struct.pack("<HH", opcode, len(payload)) + payload

    def _utf16le_short_str(s: str) -> bytes:
        raw = s.encode("utf-16-le")
        return struct.pack("<BB", len(s), 1) + raw

    def _utf16le_long_str(s: str) -> bytes:
        raw = s.encode("utf-16-le")
        return struct.pack("<HB", len(s), 1) + raw

    # Build SST (Shared String Table)
    strings: list[str] = []
    str_index: dict[str, int] = {}
    for _, rows in sheets:
        for row in rows:
            for val in row:
                if isinstance(val, str) and val not in str_index:
                    str_index[val] = len(strings)
                    strings.append(val)

    sst_payload = struct.pack("<II", len(strings), len(strings))
    for s in strings:
        sst_payload += _utf16le_long_str(s)

    # Build worksheet streams first to know their byte lengths.
    sheet_streams: list[bytes] = []
    for _, rows in sheets:
        ws = bytearray()
        ws += _rec(0x0809, struct.pack("<HHHHII", 0x0600, 0x0010, 0x0DBB, 0x07CD, 0x00000000, 0x00000006))
        for r_idx, row in enumerate(rows):
            for c_idx, val in enumerate(row):
                if isinstance(val, (int, float)):
                    ws += _rec(0x0203, struct.pack("<HHHd", r_idx, c_idx, 0, float(val)))
                else:
                    ws += _rec(0x00FD, struct.pack("<HHHI", r_idx, c_idx, 0, str_index[val]))
        ws += _rec(0x000A, b"")  # EOF
        sheet_streams.append(bytes(ws))

    # Build workbook globals stream with placeholder BOUNDSHEET offsets.
    prefix = bytearray()
    prefix += _rec(0x0809, struct.pack("<HHHHII", 0x0600, 0x0005, 0x0DBB, 0x07CD, 0x00000000, 0x00000006))
    prefix += _rec(0x0042, struct.pack("<H", 0x04B0))  # CODEPAGE UTF-16LE
    prefix += _rec(0x0022, struct.pack("<H", 0))       # DATEMODE 1900

    bs_records_len = sum(4 + 6 + len(_utf16le_short_str(name)) for name, _ in sheets)
    sst_rec = _rec(0x00FC, sst_payload)
    eof_rec = _rec(0x000A, b"")
    globals_len = len(prefix) + bs_records_len + len(sst_rec) + len(eof_rec)

    bs_bytes = bytearray()
    cur_offset = globals_len
    for (name, _), ws_stream in zip(sheets, sheet_streams, strict=True):
        bs_payload = struct.pack("<IBB", cur_offset, 0, 0) + _utf16le_short_str(name)
        bs_bytes += _rec(0x0085, bs_payload)
        cur_offset += len(ws_stream)

    workbook_stream = bytes(prefix) + bytes(bs_bytes) + sst_rec + eof_rec + b"".join(sheet_streams)

    # Wrap workbook_stream in an OLE2 CFBF (512-byte sectors) container.
    sec_size = 512
    # Pad workbook to full 512-byte sectors; ensure >= 4096 bytes to avoid mini-stream complexity.
    wb_padded_len = max(4096, ((len(workbook_stream) + sec_size - 1) // sec_size) * sec_size)
    wb_padded = workbook_stream.ljust(wb_padded_len, b"\x00")
    wb_sectors = wb_padded_len // sec_size

    # Sector layout: 0 = FAT, 1 = Directory, 2..(2+wb_sectors-1) = Workbook
    fat_entries = [0xFFFFFFFD, 0xFFFFFFFE]  # sector 0: FATSECT, sector 1: ENDOFCHAIN (dir)
    for i in range(wb_sectors):
        fat_entries.append(0xFFFFFFFE if i == wb_sectors - 1 else (2 + i + 1))
    fat_entries.extend([0xFFFFFFFF] * (128 - len(fat_entries)))
    fat_sector = struct.pack("<128I", *fat_entries)

    def _dir_entry(name: str, obj_type: int, start_sec: int, size: int, child: int = 0xFFFFFFFF) -> bytes:
        raw_name = (name + "\x00").encode("utf-16-le") if name else b""
        raw_name = raw_name.ljust(64, b"\x00")
        name_len = len((name + "\x00").encode("utf-16-le")) if name else 0
        return struct.pack(
            "<64sHBBIII16sIQQIQ",
            raw_name, name_len, obj_type, 1,
            0xFFFFFFFF, 0xFFFFFFFF, child,
            b"\x00" * 16, 0, 0, 0,
            start_sec, size,
        )

    dir_sector = (
        _dir_entry("Root Entry", 5, 0xFFFFFFFE, 0, child=1)
        + _dir_entry("Workbook", 2, 2, len(wb_padded))
        + _dir_entry("", 0, 0, 0)
        + _dir_entry("", 0, 0, 0)
    )

    difat = [0] + [0xFFFFFFFF] * 108
    header = struct.pack(
        "<8s16sHHHHH6sIIIIIIIII109I",
        b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1",
        b"\x00" * 16,
        0x003E, 0x0003, 0xFFFE, 9, 6, b"\x00" * 6,
        0,          # num dir sectors (0 for v3)
        1,          # num FAT sectors
        1,          # first dir sector
        0,          # transaction sig
        4096,       # mini stream cutoff
        0xFFFFFFFE, 0,
        0xFFFFFFFE, 0,
        *difat,
    )
    assert len(header) == 512 and len(fat_sector) == 512 and len(dir_sector) == 512
    return header + fat_sector + dir_sector + wb_padded


def _zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 1) Arabic & English encodings across TXT, MD, CSV, TSV and PlainTextParser
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("encoding", [
    "utf-8",
    "utf-8-sig",
    "utf-16",
    "utf-16-le",
    "utf-16-be",
    "cp1256",
    "iso-8859-6",
])
@pytest.mark.parametrize("ext", ["txt", "md"])
def test_text_and_markdown_decode_all_arabic_encodings_cleanly(encoding: str, ext: str):
    payload = ARABIC_TEXT.encode(encoding)
    out = extract(payload, f"تقرير.{ext}")
    assert out.ext == ext
    assert "المادة العاشرة" in out.text
    assert "125,000.50" in out.text
    assert "\ufffd" not in out.text
    assert "\x00" not in out.text

    parsed = PlainTextParser().parse(payload, f"تقرير.{ext}", "text/plain")
    assert "المادة العاشرة" in parsed.pages[0].text
    assert "\ufffd" not in parsed.pages[0].text


@pytest.mark.parametrize("encoding", ["cp1256", "iso-8859-6"])
def test_encoding_disambiguates_iso_8859_6_and_cp1256_without_qaf_kaf(encoding: str):
    payload = ARABIC_NO_QK.encode(encoding)
    out = extract(payload, "مالية.txt")
    assert "الإدارة المالية" in out.text
    assert "إيرادات ومصروفات" in out.text
    assert "\ufffd" not in out.text
    assert "\x00" not in out.text
    assert not any(ch in out.text for ch in ("ç", "è", "é", "ê", "à", "â"))


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "utf-16-le", "cp1256", "iso-8859-6"])
@pytest.mark.parametrize("ext,delim", [("csv", ","), ("tsv", "\t")])
def test_csv_and_tsv_decode_all_arabic_encodings_and_guard_formulas(encoding: str, ext: str, delim: str):
    content = (
        f"البند{delim}القيمة{delim}ملاحظات\n"
        f"إيرادات{delim}2000000{delim}تقرير الربع الأول\n"
        f"=SUM(A1:A2){delim}48000{delim}صفحة المراجعة\n"
        f" =CMD|' /C calc'!A0{delim}10{delim}محاولة حقن بمسافة\n"
    )
    out = extract(content.encode(encoding), f"بيانات.{ext}")
    assert out.ext == ext
    assert "إيرادات" in out.text and "2000000" in out.text
    assert out.tables and len(out.tables[0]) == 4
    assert out.tables[0][2][0].startswith("'=")
    assert out.tables[0][3][0].lstrip().startswith("'")
    assert out.units and out.units[0]["location_meta"]["kind"] in ("csv_table", "tsv_table")


# ---------------------------------------------------------------------------
# 2) Supported extensions, browser MIMEs, XLS support, and anti-spoofing
# ---------------------------------------------------------------------------
def test_supported_extensions_include_all_eight_formats():
    assert set(SUPPORTED_EXT) == {"pdf", "docx", "xlsx", "xls", "csv", "tsv", "txt", "md"}


def test_xls_extracts_sheets_and_guards_formula_injection():
    xls_data = _build_minimal_biff8_xls([
        ("قائمة الدخل", [
            ["البند", "القيمة"],
            ["إيرادات النشاط", 2500000],
            ["=SUM(B2:B2)", 2500000],
        ]),
        ("المصروفات", [
            ["الوصف", "المبلغ"],
            ["مصروفات تشغيلية معتمدة لعام 2026", 450000],
        ]),
    ])
    out = extract(xls_data, "قوائم.xls", mime_type="application/vnd.ms-excel")
    assert out.ext == "xls"
    assert out.pages == 2
    assert "ورقة: قائمة الدخل" in out.text
    assert "إيرادات النشاط" in out.text
    assert "'=SUM(B2:B2)" in out.text
    assert len(out.units) == 2
    assert out.units[0]["location_meta"]["kind"] == "xls_sheet"
    assert out.units[1]["page"] == 2 and "المصروفات" in str(out.units[1]["section_path"])


@pytest.mark.parametrize("filename,mime", [
    ("data.csv", "application/vnd.ms-excel"),
    ("data.csv", "text/plain"),
    ("data.csv", "text/x-csv"),
    ("data.tsv", "text/tab-separated-values"),
    ("data.tsv", "text/plain"),
    ("notes.md", "text/markdown"),
    ("notes.md", "text/x-markdown"),
    ("notes.md", "text/plain"),
])
def test_common_browser_mime_types_are_accepted(filename: str, mime: str):
    body = ARABIC_TEXT.encode("utf-8")
    if filename.endswith(".csv"):
        body = ("البند,القيمة,ملاحظة\n" + f"إيرادات,125000,{ARABIC_TEXT}\n").encode("utf-8")
    elif filename.endswith(".tsv"):
        body = ("البند\tالقيمة\tملاحظة\n" + f"إيرادات\t125000\t{ARABIC_TEXT}\n").encode("utf-8")
    out = extract(body, filename, mime_type=mime)
    assert out.chars >= 40


@pytest.mark.parametrize("filename,spoofed_bytes,mime", [
    ("fake.pdf", b"<html><body>not a pdf at all" * 5 + b"</body></html>", "application/pdf"),
    ("fake.pdf", b"MZ\x90\x00" + b"X" * 200, "application/pdf"),
    ("fake.xls", b"<html><table><tr><td>not xls</td></tr></table></html>" * 2, "application/vnd.ms-excel"),
    ("fake.docx", _zip_bytes({"hello.txt": b"not a docx" * 10}), "application/zip"),
    ("fake.xlsx", _zip_bytes({"hello.txt": b"not an xlsx" * 10}), "application/zip"),
    ("fake.txt", b"%PDF-1.7\n" + b"1234567890" * 10, "text/plain"),
    ("fake.csv", b"MZ\x90\x00" + b"A,B\n1,2\n" * 20, "text/csv"),
    ("fake.md", b"\x89PNG\r\n\x1a\n" + b"a" * 100, "text/markdown"),
    ("fake.txt", b"hello\x00world\x00binary" * 10, "text/plain"),
])
def test_spoofed_or_binary_files_are_rejected(filename: str, spoofed_bytes: bytes, mime: str):
    with pytest.raises(IngestRejected):
        extract(spoofed_bytes, filename, mime_type=mime)


def test_zip_bomb_docx_is_rejected():
    # Compressed tiny payload inflating far beyond safe threshold.
    huge = b"A" * (60 * 1024 * 1024)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", b"<Types/>")
        zf.writestr("word/document.xml", huge)
    with pytest.raises(IngestRejected):
        extract(buf.getvalue(), "bomb.docx")


# ---------------------------------------------------------------------------
# 3) Unified extraction (no double parsing) in PgRag.ingest
# ---------------------------------------------------------------------------
def test_pg_rag_ingest_reuses_parsed_doc_without_reparsing(monkeypatch):
    import pg_state
    from pg_state import PgRag

    class _FakeDocs:
        def __init__(self):
            self.meta = None

        def ensure_collection(self, **_kw):
            return "11111111-1111-1111-1111-111111111111"

        def create_document(self, **kw):
            return kw["doc_id"]

        def update_ocr_meta(self, doc_id, **kw):
            self.meta = (doc_id, kw)

        def set_document_status(self, *_a, **_kw):
            return None

    class _FakeStore:
        def upsert(self, chunks, **_kw):
            self.chunks = list(chunks)
            return len(chunks)

    class _FakeEmbedder:
        model_id = "fake-m"
        dim = 768

        def embed_documents(self, texts, **_kw):
            return [[0.0] * 768 for _ in texts]

    rag = PgRag(factory=None, tenant_id="11111111-1111-1111-1111-111111111111", embedder=_FakeEmbedder())
    rag.docs = _FakeDocs()
    rag.store = _FakeStore()

    def _fail_if_called(*_a, **_kw):
        raise AssertionError("_parse_any must not be called when parsed_doc is supplied")

    monkeypatch.setattr(pg_state, "_parse_any", _fail_if_called)

    parsed = ParsedDocument(
        pages=[ParsedPage(page=1, text=ARABIC_TEXT, section_path="صفحة 1")],
        mime_type="text/plain",
        warnings=["تحذير اختباري"],
    )
    rec = rag.ingest(
        ARABIC_TEXT.encode("cp1256"),
        filename="ملف.txt",
        tenant_id="11111111-1111-1111-1111-111111111111",
        acl_tags=["hr"],
        parsed_doc=parsed,
    )
    assert rec.status == "indexed"
    assert "تحذير اختباري" in rec.warnings
    assert "المادة العاشرة" in rag.store.chunks[0].content


# ---------------------------------------------------------------------------
# 4) DOCX merged cells deduplication & accurate estimated-page table attribution
# ---------------------------------------------------------------------------
def test_docx_deduplicates_merged_cells_and_attaches_tables_to_right_estimated_page():
    import docx

    d = docx.Document()
    # Horizontal + vertical merged table on estimated page 1
    tbl = d.add_table(rows=3, cols=3)
    merged_h = tbl.cell(0, 0).merge(tbl.cell(0, 2))
    merged_h.text = "العنوان الموحّد"
    merged_v = tbl.cell(1, 0).merge(tbl.cell(2, 0))
    merged_v.text = "إدارة المالية"
    tbl.cell(1, 1).text = "بند 1"
    tbl.cell(1, 2).text = "1000"
    tbl.cell(2, 1).text = "بند 2"
    tbl.cell(2, 2).text = "2000"

    # Follow with enough paragraphs to force multiple estimated pages (> 2500 chars)
    for i in range(25):
        d.add_paragraph(f"فقرة تحليلية رقم {i}: " + ("تفاصيل العقود والالتزامات المالية لعام 2026 " * 4))

    buf = io.BytesIO()
    d.save(buf)

    out = extract(buf.getvalue(), "مدمج.docx")
    assert len(out.units) >= 2
    # Table must be attached to unit 1, NOT dumped onto the last estimated page.
    assert out.units[0]["tables"]
    assert not out.units[-1]["tables"]
    first_table = out.units[0]["tables"][0]
    # Horizontally merged row must not repeat "العنوان الموحّد" 3 times.
    assert first_table[0].count("العنوان الموحّد") == 1
    # Vertically merged continuation row must not repeat "إدارة المالية".
    assert first_table[1].count("إدارة المالية") == 1
    assert first_table[2].count("إدارة المالية") == 0


# ---------------------------------------------------------------------------
# 5) Table header preservation across chunk splits
# ---------------------------------------------------------------------------
def test_chunker_repeats_header_row_across_long_table_chunks():
    header = "البند | القيمة (ج.م) | السنة | الحالة"
    rows = [header] + [f"بند تشغيلي رقم {i} مع وصف تفصيلي للالتزام | {10000 + i} | 2026 | معتمد" for i in range(30)]
    doc = ParsedDocument(
        pages=[ParsedPage(page=1, text="\n".join(rows), section_path="ورقة 1: الميزانية")],
        mime_type="text/csv",
    )
    chunks = chunk_document(
        doc,
        acl_tags=("finance:2026",),
        embedding_model_id="m1",
        config=ChunkingConfig(max_chars=500, min_chars=80, overlap_chars=60),
    )
    assert len(chunks) >= 3
    for chunk in chunks:
        assert header in chunk.content, f"missing table header in chunk {chunk.ordinal}: {chunk.content[:120]}"


def test_chunker_repeats_markdown_table_header_and_separator():
    header = "| البند | القيمة | الملاحظة |"
    sep = "| --- | --- | --- |"
    rows = [header, sep] + [f"| بند رقم {i} تفصيلي للغاية | {2000 + i} | معتمد من اللجنة |" for i in range(25)]
    doc = ParsedDocument(
        pages=[ParsedPage(page=1, text="\n".join(rows))],
        mime_type="text/markdown",
    )
    chunks = chunk_document(
        doc,
        acl_tags=("legal:contracts",),
        embedding_model_id="m1",
        config=ChunkingConfig(max_chars=450, min_chars=80, overlap_chars=50),
    )
    assert len(chunks) >= 3
    for chunk in chunks:
        assert header in chunk.content
        assert sep in chunk.content


def test_frontend_accept_and_hint_include_all_eight_formats():
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    for ext in (".pdf", ".docx", ".xlsx", ".xls", ".csv", ".tsv", ".txt", ".md"):
        assert ext in html, f"{ext} missing from frontend/index.html"
    for label in ("PDF", "DOCX", "XLSX", "XLS", "CSV", "TSV", "TXT", "MD"):
        assert label in html, f"{label} missing from upload hint"
