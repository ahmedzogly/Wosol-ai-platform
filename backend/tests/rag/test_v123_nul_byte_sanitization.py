"""v1.2.3 Red->Green tests: strip stray NUL (0x00) bytes from PDF/OCR text before PostgreSQL upsert."""
from __future__ import annotations

import io
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from rag.parsers import TextPdfParser  # noqa: E402
from rag.pg_store import IndexSpec, PgVectorStore  # noqa: E402
from rag.ports import Chunk, ParsedDocument, ParsedPage  # noqa: E402


def test_text_pdf_parser_strips_nul_bytes_from_extracted_text(monkeypatch):
    """PDFs with broken Arabic CMaps often emit 0x00 bytes that crash PostgreSQL TEXT inserts."""
    import pypdf

    class _FakePage:
        images = []

        def extract_text(self):
            return "الملخص التنفيذي:\x00 إيرادات عام 2026 بلغت\x00 48,500,000 جنيه مصري معتمد."

    class _FakeReader:
        pages = [_FakePage()]
        is_encrypted = False

        def __init__(self, _stream):
            pass

    monkeypatch.setattr(pypdf, "PdfReader", _FakeReader)
    parsed = TextPdfParser(ocr=None).parse(b"%PDF-1.7 fake", "الملخص التنفيذي.pdf", "application/pdf")
    assert len(parsed.pages) == 1
    assert "\x00" not in parsed.pages[0].text
    assert "48,500,000" in parsed.pages[0].text
    assert "الملخص التنفيذي:" in parsed.pages[0].text


def test_pg_vector_store_upsert_strips_nul_bytes_before_sql_execute():
    """Defense-in-depth: PgVectorStore must never pass 0x00 inside TEXT/tsvector params to psycopg."""
    executed_params: list[tuple] = []

    class _FakeCur:
        def execute(self, _sql, params=None):
            if params is not None:
                executed_params.append(tuple(params))

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    class _FakeConn:
        def cursor(self):
            return _FakeCur()

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    class _FakeFactory:
        def transaction(self):
            return _FakeConn()

    store = PgVectorStore(_FakeFactory())
    spec = IndexSpec(
        collection_id="4598bc6d-a0ca-4eb0-adff-257b768da86d",
        embedding_model_id="embeddinggemma-300m",
        embedding_dim=768,
    )
    chunk = Chunk(
        ordinal=0,
        content="عنوان\x00 القسم — مبلغ\x00 12,500 ج.م",
        page=1,
        section_path="صفحة\x00 1",
        acl_tags=("finance:2026",),
        embedding_model_id="embeddinggemma-300m",
        embedding=[0.0] * 768,
    )
    count = store.upsert([chunk], tenant_id="t-1", document_id="d-1", filename="f.pdf", collection=spec)
    assert count == 1
    assert executed_params
    for params in executed_params:
        for val in params:
            if isinstance(val, str):
                assert "\x00" not in val, f"NUL byte leaked into SQL param: {val!r}"
            elif isinstance(val, list):
                for item in val:
                    if isinstance(item, str):
                        assert "\x00" not in item


def test_pg_rag_ingest_strips_nul_bytes_before_embedding_and_upsert():
    from pg_state import PgRag

    seen_embed_texts: list[str] = []
    seen_chunk_texts: list[str] = []

    class _FakeDocs:
        def ensure_collection(self, **_kw):
            return "4598bc6d-a0ca-4eb0-adff-257b768da86d"

        def create_document(self, **kw):
            return kw["doc_id"]

        def update_ocr_meta(self, *_a, **_kw):
            return None

        def set_document_status(self, *_a, **_kw):
            return None

    class _FakeStore:
        def upsert(self, chunks, **_kw):
            seen_chunk_texts.extend(c.content for c in chunks)
            return len(chunks)

    class _FakeEmbedder:
        model_id = "embeddinggemma-300m"
        dim = 768

        def embed_documents(self, texts, **_kw):
            seen_embed_texts.extend(texts)
            return [[0.0] * 768 for _ in texts]

    rag = PgRag(factory=None, tenant_id="11111111-1111-1111-1111-111111111111", embedder=_FakeEmbedder())
    rag.docs = _FakeDocs()
    rag.store = _FakeStore()
    parsed = ParsedDocument(
        pages=[ParsedPage(page=1, text="ملخص تنفيذي:\x00 قيمة العقد 500,000\x00 جنيه مصري مع تفاصيل كاملة.", section_path="صفحة\x00 1")],
        mime_type="application/pdf",
    )
    rec = rag.ingest(b"%PDF", filename="t.pdf", tenant_id="11111111-1111-1111-1111-111111111111", acl_tags=["finance:2026"], parsed_doc=parsed)
    assert rec.status == "indexed"
    assert all("\x00" not in t for t in seen_embed_texts)
    assert all("\x00" not in t for t in seen_chunk_texts)
