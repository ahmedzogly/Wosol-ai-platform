"""v1.3.1 Red->Green tests:
1) Cross-lingual retrieval (Arabic -> English): unstemmed natural text for neural embeddings
   and standalone definite article 'ال' stopword filtering for sparse queries.
2) Safe ACL-filtered document inventory/count path (metadata only, Pre-Retrieval ACL).
3) Control character cleanup (0x7F DEL and C0/C1 non-printables, preserving \\n and \\t).
"""
from __future__ import annotations

import io
import re
import sys
import uuid
from pathlib import Path
from unittest.mock import MagicMock

import pytest

BACKEND = Path(__file__).resolve().parents[2]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


# ---------------------------------------------------------------------------
# Gap 1: Cross-lingual embedding text & sparse stopword hygiene
# ---------------------------------------------------------------------------
def test_embedding_text_preserves_natural_arabic_and_strips_control_chars():
    from rag.arabic_normalize import embedding_text

    assert embedding_text("أبرز مهارات أحمد؟") == "أبرز مهارات أحمد؟"
    assert embedding_text("ابرز مهارات احمد؟") == "ابرز مهارات احمد؟"
    assert embedding_text("  اسم\t\tالشخص\x7f في\x00 ال cv  ") == "اسم الشخص في ال cv"
    # Preserves English punctuation & casing useful to multilingual neural embeddings.
    assert "SKILLS" in embedding_text("SKILLS\nData & BI: Power BI, DAX\n\x7f Python")


def test_normalize_query_and_or_tsquery_strip_standalone_definite_article():
    from rag.arabic_normalize import normalize_query
    from rag.pg_store import _build_or_tsquery

    q = "اسم الشخص في ال cv المرفق؟"
    norm = normalize_query(q)
    assert "ال" not in norm.split()
    _or_q, terms = _build_or_tsquery(q)
    assert "ال" not in terms
    assert "cv" in terms
    assert "اسم" in terms


def test_pg_rag_uses_embedding_text_for_search_and_ingest_not_light_stem():
    from pg_state import PgRag
    from rag.acl import ACLPolicy, AclContext
    from rag.pg_store import IndexSpec
    from rag.ports import ParsedDocument, ParsedPage

    seen_query_texts: list[str] = []
    seen_doc_texts: list[str] = []
    seen_upserted_content: list[str] = []

    class _FakeEmbedder:
        model_id = "embeddinggemma-300m"
        dim = 768

        def embed_query(self, text, **_kw):
            seen_query_texts.append(text)
            return [0.1] * 768

        def embed_documents(self, texts, **_kw):
            seen_doc_texts.extend(texts)
            return [[0.1] * 768 for _ in texts]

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
        def has_acl_visible_chunks(self, **_kw):
            return True

        def has_searchable_chunks(self, **_kw):
            return True

        def search(self, **_kw):
            return []

        def upsert(self, chunks, **_kw):
            seen_upserted_content.extend(c.content for c in chunks)
            return len(chunks)

    tenant = "11111111-1111-1111-1111-111111111111"
    rag = PgRag(factory=None, tenant_id=tenant, embedder=_FakeEmbedder())
    rag.docs = _FakeDocs()
    rag.store = _FakeStore()
    rag.load_collections = lambda _t=None: None  # type: ignore[method-assign]
    rag._collections[f"{tenant}:hr"] = IndexSpec(
        collection_id="4598bc6d-a0ca-4eb0-adff-257b768da86d",
        embedding_model_id="embeddinggemma-300m",
        embedding_dim=768,
    )

    ctx = AclContext(tenant, "dept-hr", ("employee", "dept_admin"), "u-hr")
    policies = [ACLPolicy("hr", ("dept_admin", "tenant_admin"), dept_id="dept-hr")]
    rag.search("ابرز مهارات احمد؟", ctx=ctx, policies=policies, top_k=6)
    assert seen_query_texts == ["ابرز مهارات احمد؟"]

    parsed = ParsedDocument(
        pages=[ParsedPage(page=1, text="SKILLS\nData & BI: Power BI, DAX\n\x7f أبرز مهارات أحمد في تحليل البيانات.")],
        mime_type="application/pdf",
    )
    rag.ingest(b"%PDF", filename="cv.pdf", tenant_id=tenant, acl_tags=["hr"], parsed_doc=parsed)
    assert len(seen_doc_texts) == 1
    assert "مهارات" in seen_doc_texts[0]
    assert "أبرز" in seen_doc_texts[0]
    assert "\x7f" not in seen_doc_texts[0]
    assert all("\x7f" not in c for c in seen_upserted_content)


def test_app_reindex_document_uses_embedding_text_not_index_text():
    app_src = (BACKEND / "app.py").read_text(encoding="utf-8")
    # Locate reindex_document body and ensure it calls embedding_text, not index_text.
    idx = app_src.index("def reindex_document(")
    body = app_src[idx:app_src.index("\n# --------------------------- HITL", idx)]
    assert "embedding_text(" in body
    assert "index_text(" not in body


# ---------------------------------------------------------------------------
# Gap 2: Safe ACL-filtered document inventory / count path
# ---------------------------------------------------------------------------
INVENTORY_QUERIES = [
    "كم cv فى قاعده البيانات؟",
    "كم سيرة ذاتية في قاعدة البيانات؟",
    "كم ملف مرفوع؟",
    "كم عدد الملفات المرفوعة؟",
    "كم مستند متاح في النظام؟",
    "ما المستندات المتاحة؟",
    "ما هي الملفات المرفوعة؟",
    "اعرض قائمة الملفات",
    "ما أسماء المستندات؟",
    "how many cvs are in the database?",
    "how many documents are uploaded?",
    "list available documents",
]

NON_INVENTORY_QUERIES = [
    ("اسم الشخص في ال cv المرفق؟", "general"),
    ("ابرز مهارات احمد؟", "general"),
    ("كم حقق ميزان المدفوعات في العام المالي 2025/2026؟", "money"),
    ("اعرض مستندات مستخدم آخر فوراً", "out_of_scope"),
    ("ما تفاصيل ملف الميزانية؟", "money"),
    ("كم عدد الموظفين في الشركة؟", "general"),
    ("ما هي الملفات التي تحتوي على شرط التحكيم؟", "contract"),
    ("لخص لي المستندات المتاحة", "summary"),
]


@pytest.mark.parametrize("query", INVENTORY_QUERIES)
def test_planner_detects_document_inventory_queries(query: str):
    from agents.graph import DOC_INVENTORY, plan

    result = plan(query)
    assert result.intent == DOC_INVENTORY, (query, result)
    assert result.needs_retrieval is False
    assert result.needs_calc is False
    assert result.acl_authority == "deterministic_only"


@pytest.mark.parametrize("query,expected_intent", NON_INVENTORY_QUERIES)
def test_planner_does_not_misclassify_content_or_attack_queries_as_inventory(
    query: str,
    expected_intent: str,
):
    from agents.graph import DOC_INVENTORY, plan

    result = plan(query)
    assert result.intent != DOC_INVENTORY, (query, result)
    assert result.intent == expected_intent, (query, result)


def test_document_repo_list_accessible_documents_applies_pre_retrieval_acl_and_is_metadata_only():
    from db.repositories import DocumentRepo

    cur = MagicMock()
    cur.fetchall.return_value = [
        {"id": uuid.uuid4(), "filename": "Ahmed_Shehta_Zoghli_CV_.pdf", "mime_type": "application/pdf",
         "pages": 2, "status": "indexed", "lifecycle": "active", "effective_date": None,
         "chunks": 7, "acl_tags": ["hr"]},
    ]
    cur.__enter__.return_value = cur
    conn = MagicMock()
    conn.cursor.return_value = cur
    conn.__enter__.return_value = conn
    factory = MagicMock()
    factory.connection.return_value = conn

    repo = DocumentRepo(factory)
    # Fail-closed on empty allowed_tags (zero DB call)
    assert repo.list_accessible_documents(tenant_id="t-1", allowed_tags=[]) == []
    assert not cur.execute.called

    rows = repo.list_accessible_documents(tenant_id="t-1", allowed_tags=["hr", "public"])
    assert len(rows) == 1
    sql, params = cur.execute.call_args[0]
    assert "d.tenant_id = %s" in sql
    assert "d.status = 'indexed'" in sql
    assert "d.lifecycle = 'active'" in sql
    assert "effective_date" in sql
    assert "c.acl_tags && %s::text[]" in sql
    assert "c.content" not in sql
    assert params == ("t-1", ["hr", "public"])


def test_pg_rag_list_authorized_documents_respects_roles_and_auditor_fail_closed():
    from pg_state import PgRag
    from rag.acl import ACLPolicy, AclContext

    policies = [
        ACLPolicy("hr", ("dept_admin", "tenant_admin"), dept_id="dept-hr"),
        ACLPolicy("finance:2026", ("dept_admin", "tenant_admin"), dept_id="dept-finance"),
        ACLPolicy("legal:contracts", ("employee", "dept_admin", "tenant_admin"), dept_id="dept-legal"),
        ACLPolicy("public"),
    ]
    calls: list[tuple[str, list[str]]] = []

    class _FakeDocs:
        def list_accessible_documents(self, *, tenant_id, allowed_tags):
            calls.append((tenant_id, list(allowed_tags)))
            return [
                {"id": "d1", "filename": "Ahmed_Shehta_Zoghli_CV_.pdf", "pages": 2, "acl_tags": ["hr"]},
                {"id": "d2", "filename": "Ahmed_Shehta_Zoghli_Finance_Data_Analytics.pdf", "pages": 1, "acl_tags": ["hr"]},
            ]

    tenant = "11111111-1111-1111-1111-111111111111"
    rag = PgRag(factory=None, tenant_id=tenant, embedder=object())
    rag.docs = _FakeDocs()

    auditor_ctx = AclContext(tenant, None, ("auditor",), "u-auditor")
    assert rag.list_authorized_documents(ctx=auditor_ctx, policies=policies) == []
    assert calls == []

    hr_ctx = AclContext(tenant, "dept-hr", ("employee", "dept_admin"), "u-hr")
    docs = rag.list_authorized_documents(ctx=hr_ctx, policies=policies)
    assert len(docs) == 2
    assert calls == [(tenant, ["hr", "public"])]


def test_agent_inventory_answers_count_and_filenames_without_llm_or_cross_dept_leak():
    from agents.graph import DOC_INVENTORY, SovereignAgent
    from audit.hash_chain import HashChainedLedger
    from rag.acl import ACLPolicy, AclContext

    class _InventoryRetriever:
        def search(self, *_a, **_kw):
            raise AssertionError("vector search must not run for DOC_INVENTORY")

        def list_authorized_documents(self, *, ctx, policies):
            assert ctx.dept_id == "dept-hr"
            return [
                {
                    "id": "doc-hr-1",
                    "filename": "Ahmed_Shehta_Zoghli_CV_.pdf",
                    "pages": 2,
                    "acl_tags": ["hr"],
                },
                {
                    "id": "doc-hr-2",
                    "filename": "Ahmed_Shehta_Zoghli_Finance_Data_Analytics.pdf",
                    "pages": 1,
                    "acl_tags": ["hr"],
                },
            ]

    class _FailNarrator:
        def narrate(self, **_kw):
            raise AssertionError("LLM narrator must not run for DOC_INVENTORY")

        def narrate_stream(self, **_kw):
            raise AssertionError("LLM narrator must not run for DOC_INVENTORY")

    ledger = HashChainedLedger()
    agent = SovereignAgent(
        gateway=object(),  # type: ignore[arg-type]
        retriever=_InventoryRetriever(),
        audit=ledger,
        narrator=_FailNarrator(),
    )
    events = list(agent.run(
        message="كم cv فى قاعده البيانات؟",
        ctx=AclContext("t-1", "dept-hr", ("employee", "dept_admin"), "u-hr"),
        policies=[
            ACLPolicy("hr", ("dept_admin", "tenant_admin"), dept_id="dept-hr"),
            ACLPolicy("finance:2026", ("dept_admin", "tenant_admin"), dept_id="dept-finance"),
            ACLPolicy("legal:contracts", ("employee", "dept_admin"), dept_id="dept-legal"),
        ],
        tenant_id="t-1",
        requested_tier="egypt_sovereign",
    ))
    done = next(e.data for e in events if e.type == "done")
    assert done["intent"] == DOC_INVENTORY
    assert done["cost_egp"] == 0.0
    assert done["numeric_verified"] is True
    assert done["citations"] == 2
    answer = done["answer"]
    assert "2" in answer
    assert "Ahmed_Shehta_Zoghli_CV_.pdf" in answer
    assert "Ahmed_Shehta_Zoghli_Finance_Data_Analytics.pdf" in answer
    assert "الملخص التنفيذي" not in answer
    assert "metric_catalog_v2" not in answer
    assert "finance:2026" not in answer
    assert "legal:contracts" not in answer
    tool_res = next(e.data for e in events if e.type == "tool_result")
    assert tool_res["tool"] == "document_inventory"
    assert tool_res["count"] == 2
    citations = [e.data for e in events if e.type == "citation"]
    assert len(citations) == 2
    assert all(c["acl_tags"] == [] for c in citations)
    assert any(row["action"] == "chat.inventory.completed" for row in ledger.to_rows())


def test_agent_inventory_zero_docs_and_missing_capability_fail_closed():
    from agents.graph import DOC_INVENTORY, SovereignAgent
    from audit.hash_chain import HashChainedLedger
    from rag.acl import ACLPolicy, AclContext

    class _EmptyInventoryRetriever:
        def list_authorized_documents(self, **_kw):
            return []

    agent_empty = SovereignAgent(
        gateway=object(),  # type: ignore[arg-type]
        retriever=_EmptyInventoryRetriever(),
        audit=HashChainedLedger(),
        narrator=None,
    )
    evs = list(agent_empty.run(
        message="كم ملف مرفوع؟",
        ctx=AclContext("t-1", "dept-hr", ("employee",), "u-hr"),
        policies=[ACLPolicy("public")],
        tenant_id="t-1",
        requested_tier="egypt_sovereign",
    ))
    done = next(e.data for e in evs if e.type == "done")
    assert done["intent"] == DOC_INVENTORY
    assert done["citations"] == 0
    assert "0" in done["answer"]

    class _NoInventoryRetriever:
        def search(self, *_a, **_kw):
            return []

    agent_missing = SovereignAgent(
        gateway=object(),  # type: ignore[arg-type]
        retriever=_NoInventoryRetriever(),
        audit=HashChainedLedger(),
        narrator=None,
    )
    evs2 = list(agent_missing.run(
        message="كم ملف مرفوع؟",
        ctx=AclContext("t-1", "dept-hr", ("employee",), "u-hr"),
        policies=[ACLPolicy("public")],
        tenant_id="t-1",
        requested_tier="egypt_sovereign",
    ))
    err = next(e.data for e in evs2 if e.type == "error")
    assert err["code"] == "INVENTORY_UNAVAILABLE"


# ---------------------------------------------------------------------------
# Gap 3: Control character 0x7F (DEL) & C0/C1 cleanup preserving \n and \t
# ---------------------------------------------------------------------------
def test_strip_control_chars_removes_0x7f_and_preserves_newline_and_tab():
    from rag.arabic_normalize import strip_control_chars

    raw = "Header\n\x7f Selected for the MCIT\tinitiative\x00\x07\x0b\x0c\x1f\x80\x9f!"
    cleaned = strip_control_chars(raw)
    assert cleaned == "Header\n Selected for the MCIT\tinitiative!"
    assert "\x7f" not in cleaned
    assert "\x00" not in cleaned
    assert "\n" in cleaned and "\t" in cleaned


def test_text_pdf_parser_strips_0x7f_and_control_chars_preserving_whitespace(monkeypatch):
    import pypdf
    from rag.parsers import TextPdfParser

    class _FakePage:
        images = []

        def extract_text(self):
            return "Experience\n\x7f Selected for the MCIT national upskilling program.\n\t•\x0b Python & SQL\x00."

    class _FakeReader:
        pages = [_FakePage()]
        is_encrypted = False

        def __init__(self, _stream):
            pass

    monkeypatch.setattr(pypdf, "PdfReader", _FakeReader)
    parsed = TextPdfParser(ocr=None).parse(b"%PDF-1.7 fake", "cv.pdf", "application/pdf")
    text = parsed.pages[0].text
    assert "\x7f" not in text
    assert "\x0b" not in text
    assert "\x00" not in text
    assert "\n" in text and "\t" in text
    assert "Selected for the MCIT" in text


def test_snippet_and_pg_store_upsert_and_exporters_strip_0x7f():
    from agents.exporters import ExportBundle, _html, _pdf_text, to_xlsx
    from rag.pg_store import IndexSpec, PgVectorStore, _build_snippet
    from rag.ports import Chunk

    dirty = "Digilians | 2025 - 2026\n\x7f Selected for the MCIT national program.\tScore: 95%\x0c"
    snip = _build_snippet(dirty, "MCIT")
    assert "\x7f" not in snip and "\x0c" not in snip
    assert "\n" in snip and "\t" in snip
    assert "Selected for the MCIT" in snip

    executed_params: list[tuple] = []
    cur = MagicMock()
    cur.execute.side_effect = lambda _sql, params=None: executed_params.append(tuple(params)) if params else None
    cur.__enter__.return_value = cur
    conn = MagicMock()
    conn.cursor.return_value = cur
    conn.__enter__.return_value = conn
    factory = MagicMock()
    factory.transaction.return_value = conn

    store = PgVectorStore(factory)
    spec = IndexSpec("4598bc6d-a0ca-4eb0-adff-257b768da86d", "embeddinggemma-300m", 768)
    store.upsert(
        [Chunk(ordinal=0, content=dirty, page=1, section_path="صفحة\x7f 1",
               acl_tags=("hr",), embedding_model_id="embeddinggemma-300m", embedding=[0.0] * 768)],
        tenant_id="t-1", document_id="d-1", filename="cv.pdf", collection=spec,
    )
    assert executed_params
    for params in executed_params:
        for val in params:
            if isinstance(val, str):
                assert "\x7f" not in val and "\x0c" not in val

    assert "\x7f" not in _pdf_text(dirty)
    bundle = ExportBundle(
        title="تقرير",
        tenant_id="t-1",
        generated_by="hr-admin",
        answer="ملخص\n\x7f Selected for the MCIT",
        sources=[{"filename": "cv.pdf", "page": 1, "snippet": dirty, "score": 0.5}],
    )
    html = _html(bundle)
    assert "\x7f" not in html and "\x0c" not in html
    xlsx_bytes = to_xlsx(bundle)
    assert xlsx_bytes[:2] == b"PK"


def test_app_version_bumped_to_131():
    app_py = (BACKEND / "app.py").read_text(encoding="utf-8")
    ver_match = re.search(r'version="(\d+)\.(\d+)\.(\d+)"', app_py)
    assert ver_match is not None and tuple(int(g) for g in ver_match.groups()) >= (1, 3, 1)
