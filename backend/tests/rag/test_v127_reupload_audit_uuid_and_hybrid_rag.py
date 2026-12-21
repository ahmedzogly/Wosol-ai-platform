"""v1.2.7 Red->Green tests: UUID audit serialization, re-upload hygiene, hybrid OR tsquery,
relevance floor, and query-centered verbatim snippets.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path
from unittest.mock import MagicMock

import pytest

BACKEND = Path(__file__).resolve().parents[2]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from rag.acl import AclFilter  # noqa: E402
from rag.arabic_normalize import normalize_query  # noqa: E402
from rag.pg_store import (  # noqa: E402
    IndexSpec,
    PgVectorStore,
    _build_or_tsquery,
    _build_snippet,
)
from rag.ports import Chunk  # noqa: E402


def test_audit_fields_serializes_uuid_and_decimal_without_type_error():
    import ast
    from decimal import Decimal
    from typing import Any
    from audit.hash_chain import payload_digest

    # Extract AppState._json_safe_digest_value and _audit_fields without importing live DB_DSN app state.
    app_src = (BACKEND / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(app_src)
    app_state_cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "AppState")
    helper_methods = [
        m for m in app_state_cls.body
        if isinstance(m, ast.FunctionDef) and m.name in ("_json_safe_digest_value", "_audit_fields")
    ]
    cls_ast = ast.ClassDef(name="AppState", bases=[], keywords=[], body=helper_methods, decorator_list=[])
    mod = ast.fix_missing_locations(ast.Module(body=[cls_ast], type_ignores=[]))
    ns: dict[str, Any] = {"Any": Any, "payload_digest": payload_digest}
    exec(compile(mod, "app_audit_helpers", "exec"), ns)
    audit_fields = ns["AppState"]._audit_fields

    doc_uuid = uuid.UUID("5d925218-eabc-4c45-a8e5-902efcdebcd9")
    fields = audit_fields({
        "action": "document.ocr.used",
        "tenant_id": "11111111-1111-1111-1111-111111111111",
        "doc_ids": (doc_uuid,),
        "filename": "الملخص التنفيذي.pdf",
        "ocr_engine": "local-tesseract",
        "ocr_confidence": Decimal("0.8655"),
    })
    assert fields["doc_ids"] == (str(doc_uuid),)
    assert len(fields["payload_digest"]) == 64


def test_document_repo_create_document_and_ensure_collection_return_str_and_clear_error():
    from db.repositories import DocumentRepo

    raw_id = uuid.UUID("5d925218-eabc-4c45-a8e5-902efcdebcd9")
    cur = MagicMock()
    cur.fetchone.return_value = {"id": raw_id}
    cur.__enter__.return_value = cur
    conn = MagicMock()
    conn.cursor.return_value = cur
    conn.__enter__.return_value = conn
    factory = MagicMock()
    factory.transaction.return_value = conn

    repo = DocumentRepo(factory)
    doc_id = repo.create_document(
        doc_id=str(raw_id),
        tenant_id="11111111-1111-1111-1111-111111111111",
        collection_id=str(uuid.uuid4()),
        filename="الملخص التنفيذي.pdf",
        mime_type="application/pdf",
        sha256="a" * 64,
        pages=25,
        pii_redacted=True,
    )
    assert type(doc_id) is str
    assert doc_id == str(raw_id)
    sql = cur.execute.call_args[0][0]
    assert "mime_type = EXCLUDED.mime_type" in sql
    assert "error = NULL" in sql

    col_id = repo.ensure_collection(
        tenant_id="11111111-1111-1111-1111-111111111111",
        name_ar="مالية",
        resource_tag="finance:2026",
        embedding_model_id="embeddinggemma-300m",
        embedding_dim=768,
    )
    assert type(col_id) is str
    assert col_id == str(raw_id)


def test_pg_vector_store_upsert_updates_page_section_model_and_prunes_stale_ordinals():
    executed: list[tuple[str, object]] = []
    cur = MagicMock()
    cur.execute.side_effect = lambda sql, params=None: executed.append((sql, params))
    cur.__enter__.return_value = cur
    conn = MagicMock()
    conn.cursor.return_value = cur
    conn.__enter__.return_value = conn
    factory = MagicMock()
    factory.transaction.return_value = conn

    store = PgVectorStore(factory)
    spec = IndexSpec("col-1", "embeddinggemma-300m", 768)
    chunks = [
        Chunk(
            ordinal=0,
            content="مقطع اول",
            page=1,
            section_path="صفحة 1 (OCR)",
            acl_tags=("finance:2026",),
            embedding_model_id="embeddinggemma-300m",
            embedding=[0.1] * 768,
        ),
        Chunk(
            ordinal=1,
            content="مقطع ثاني",
            page=2,
            section_path="صفحة 2 (OCR)",
            acl_tags=("finance:2026",),
            embedding_model_id="embeddinggemma-300m",
            embedding=[0.2] * 768,
        ),
    ]
    count = store.upsert(chunks, tenant_id="t-1", document_id="doc-1", collection=spec)
    assert count == 2
    chunk_insert_sql = executed[0][0]
    assert "page = EXCLUDED.page" in chunk_insert_sql
    assert "section_path = EXCLUDED.section_path" in chunk_insert_sql
    vec_insert_sql = executed[1][0]
    assert "embedding_model_id = EXCLUDED.embedding_model_id" in vec_insert_sql
    assert any("DELETE FROM chunks" in sql and "ordinal >= %s" in sql for sql, _ in executed)


def test_normalize_query_strips_question_stopwords_and_builds_safe_or_tsquery():
    q = "كم حقق ميزان المدفوعات خلال العام المالي 2026/2025 وفقاً للملخص؟"
    norm = normalize_query(q)
    tokens = norm.split()
    assert "كم" not in tokens
    assert "خلال" not in tokens
    assert "وفقا" not in tokens

    en_norm = normalize_query("What certifications and ROC-AUC score does Ahmed have in BankProphet?")
    en_tokens = en_norm.split()
    assert "what" not in en_tokens
    assert "does" not in en_tokens
    assert "have" not in en_tokens
    assert "certifications" in en_tokens
    assert "bankprophet" in en_tokens

    or_q, terms = _build_or_tsquery(q)
    assert " | " in or_q
    assert terms
    assert all("'" not in t and ";" not in t and "|" not in t for t in terms)


def test_snippet_window_preserves_late_numbers_and_csv_rows_verbatim():
    long_chunk = (
        "فقرة تمهيدية طويلة عن الأداء الاقتصادي الكلي في الربع الأول والثاني والثالث من العام السابق "
        * 6
        + " وتحول ميزان المدفوعات إلى تحقيق فائضاً كلياً بلغ نحو 2.8 مليار دولار خلال العام المالي 2025/2026."
    )
    snip = _build_snippet(long_chunk, "كم حقق ميزان المدفوعات في العام المالي 2026/2025 فائضا كليا؟", max_chars=420)
    assert "2.8" in snip
    assert snip in long_chunk  # exact verbatim substring

    csv_chunk = (
        "metric_id | v05_engine_active | domain | label_ar | label_en | canonical_unit | expected_sign | "
        "primary_source_id | secondary_source_id | accounting_basis_default | calendar_type_default | "
        "synonyms_ar | synonyms_en | target_sheet_or_series_code | validation_range\n"
        "overall_balance_pct_gdp | yes | fiscal_balance | الرصيد الكلي كنسبة من الناتج المحلي الإجمالي | "
        "Overall Fiscal Balance (% of GDP) | percent_of_GDP | negative_for_deficit | MOF_MONTHLY_XLS | "
        "IMF_SDMX_API | national_budget | egypt_fy | العجز الكلي | Overall balance | "
        "MoF: ملخص المؤشرات المالية | IMF WEO: GGXCNL_NGDP | [-20.0, 10.0]"
    )
    csv_snip = _build_snippet(
        csv_chunk,
        "ما هو رمز السلسلة والمدى المقبول لمؤشر overall_balance_pct_gdp الرصيد الكلي كنسبة من الناتج المحلي الإجمالي؟",
    )
    assert "overall_balance_pct_gdp" in csv_snip
    assert "GGXCNL_NGDP" in csv_snip
    assert "[-20.0, 10.0]" in csv_snip


def test_pg_vector_store_search_applies_relevance_floor_and_keeps_strong_lexical_hits(monkeypatch):
    monkeypatch.setenv("RAG_MIN_DENSE_SCORE", "0.30")
    monkeypatch.setenv("RAG_MIN_SPARSE_SCORE", "0.40")

    def _make_store(dense_rows, sparse_rows):
        cur = MagicMock()
        cur.fetchall.side_effect = [dense_rows, sparse_rows]
        cur.__enter__.return_value = cur
        conn = MagicMock()
        conn.cursor.return_value = cur
        conn.__enter__.return_value = conn
        factory = MagicMock()
        factory.connection.return_value = conn
        return PgVectorStore(factory)

    acl = AclFilter(tenant_id="t-1", allowed_tags=["hr"])
    # Cross-department noise: low dense (0.22) + weak sparse (0.20) -> MUST be filtered to 0 hits.
    noise_store = _make_store(
        dense_rows=[{
            "chunk_id": "c-noise", "document_id": "d-hr", "page": 1, "section_path": None,
            "content": "Ahmed Shehta CV 2026", "acl_tags": ["hr"], "filename": "cv.pdf",
            "dense_score": 0.2219,
        }],
        sparse_rows=[{
            "chunk_id": "c-noise", "document_id": "d-hr", "page": 1, "section_path": None,
            "content": "Ahmed Shehta CV 2026", "acl_tags": ["hr"], "filename": "cv.pdf",
            "sparse_score": 0.20,
        }],
    )
    assert noise_store.search(query_vector=[0.1] * 4, query_text="ميزان المدفوعات 2026", acl=acl, top_k=6) == []

    # Pure lexical hit with orthogonal dense_score=0.0 but strong sparse_score=1.0 -> MUST pass!
    lex_store = _make_store(
        dense_rows=[],
        sparse_rows=[{
            "chunk_id": "c-lex", "document_id": "d-fin", "page": 1, "section_path": None,
            "content": "التزامات ضريبية 163,500 ج.م", "acl_tags": ["finance:2026"], "filename": "fin.txt",
            "sparse_score": 1.0,
        }],
    )
    hits = lex_store.search(
        query_vector=[0.1] * 4,
        query_text="التزامات ضريبية",
        acl=AclFilter(tenant_id="t-1", allowed_tags=["finance:2026"]),
        top_k=5,
    )
    assert len(hits) == 1
    assert hits[0].score == pytest.approx(0.35, abs=1e-9)
