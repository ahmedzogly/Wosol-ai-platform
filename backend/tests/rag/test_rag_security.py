"""اختبارات RAG العربي + اختبار اختراق الصلاحيات — Agent 03.

البند الحاسم من Sign-Off:
«موظف الإدارة (أ) لا يمكنه استرجاع أو استنتاج أي معلومة من مستندات الإدارة (ب).»
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from rag.acl import ACLPolicy, AclContext, ACLViolation, build_filter, derive_tags  # noqa: E402
from rag.arabic_normalize import (  # noqa: E402
    display_text,
    extract_article_refs,
    isolate_bidi,
    normalize_arabic,
    normalize_query,
    strip_bidi_isolation,
    to_ascii_digits,
)
from rag.chunker import chunk_document  # noqa: E402
from rag.parsers import PlainTextParser, TextPdfParser, pick_parser  # noqa: E402
from rag.pipeline import ArabicRagPipeline  # noqa: E402
from rag.ports import HashingEmbedder, ParsedDocument, ParsedPage  # noqa: E402

HR = dict(tenant_id="t-bank", dept_id="dept-hr", roles=("employee", "dept_admin"), user_id="u-hr")
LEGAL = dict(tenant_id="t-bank", dept_id="dept-legal", roles=("employee",), user_id="u-legal")

POLICIES = [
    ACLPolicy(resource_tag="hr", allow_roles=("dept_admin", "tenant_admin"), dept_id="dept-hr"),
    ACLPolicy(resource_tag="legal:contracts", allow_roles=("employee", "dept_admin"), dept_id="dept-legal"),
    ACLPolicy(resource_tag="finance:2026", allow_roles=("dept_admin", "tenant_admin"), dept_id="dept-fin"),
]


# ----------------------------- تطبيع العربية -----------------------------
def test_digits_are_normalized_to_ascii_everywhere():
    assert to_ascii_digits("المادة ١٢ و ۱۳ و 14") == "المادة 12 و 13 و 14"


def test_normalize_preserves_article_numbers_and_structure():
    src = "المادة ١٢: يُحظر استخدام البيانات الشخصيه دون موافقه."
    out = normalize_arabic(src)
    assert "الماده 12" in out            # التاء المربوطة → هاء في نهاية الكلمة
    assert extract_article_refs(src) == [("المادة", "12")]


def test_normalize_unifies_alef_ya_hamza_and_strips_diacritics():
    assert normalize_arabic("أَحْمَد إِبْرَاهِيم آمن") == "احمد ابراهيم امن"
    assert normalize_arabic("مصطفى") == "مصطفي"


def test_normalize_does_not_corrupt_non_arabic_or_dates():
    assert "2026-12-10" in normalize_arabic("تاريخ الإصدار 2026-12-10")
    assert "SAR" in normalize_arabic("SAR 12,500")


def test_stopwords_removed_only_from_query():
    q = normalize_query("ما هي المادة التي تنص على الغرامة؟")
    assert "ما" not in q.split() and "التي" not in q.split()
    assert "غرام" in q        # تجذير خفيف: الغرامة → غرام


def test_light_stemmer_unifies_plural_and_article_forms():
    from rag.arabic_normalize import index_text
    assert index_text("الإجازات") == index_text("إجازة")
    assert index_text("الراتب") == index_text("راتب")
    assert index_text("العقود") == index_text("عقود")


def test_bidi_isolation_wraps_latin_runs_without_reordering_digits():
    wrapped = isolate_bidi("القيمة SAR 12,500 للحساب IBAN EG380019")
    assert "\u2066" in wrapped and "\u2069" in wrapped
    assert strip_bidi_isolation(wrapped) == "القيمة SAR 12,500 للحساب IBAN EG380019"
    assert display_text("مبلغ 12500 جنيه").count("\u2069") == 1


# -------------------------------- التجزئة --------------------------------
def test_chunking_keeps_articles_and_tables_intact():
    text = (
        "المادة 1: يعمل بهذا القانون من تاريخ نشره.\n\n"
        "المادة 2: يُحظر نقل البيانات خارج مصر.\n"
        "| البند | المبلغ |\n| الأول | 12,500 |\n| الثاني | 7,300 |\n"
        "المادة 3: تُفرض غرامة 50,000 جنيه على المخالف.\n"
    )
    doc = ParsedDocument(pages=[ParsedPage(page=1, text=text)], mime_type="text/plain")
    chunks = chunk_document(doc, acl_tags=("legal:contracts",), embedding_model_id="m1",
                            config=None)
    joined = "\n".join(c.content for c in chunks)
    assert "المادة 1" in joined and "المادة 3" in joined
    table_chunk = next(c for c in chunks if "12,500" in c.content)
    assert "7,300" in table_chunk.content          # الصفوف بقيت في نفس القطعة
    assert all(c.acl_tags == ("legal:contracts",) for c in chunks)


def test_oversized_paragraph_is_hard_split_with_overlap():
    from rag.chunker import ChunkingConfig
    long_text = " ".join(["كلمة"] * 900)
    doc = ParsedDocument(pages=[ParsedPage(page=1, text=long_text)], mime_type="text/plain")
    chunks = chunk_document(doc, acl_tags=("hr",), embedding_model_id="m1",
                            config=ChunkingConfig(max_chars=300, overlap_chars=30))
    assert len(chunks) > 3
    assert all(len(c.content) <= 400 for c in chunks)


# -------------------------------- الصلاحيات -------------------------------
def test_hr_admin_sees_hr_tags_and_legal_employee_does_not():
    hr_ctx = AclContext.from_claims({"tenant_id": "t-bank", "dept_id": "dept-hr",
                                     "roles": ["employee", "dept_admin"], "sub": "u1"})
    legal_ctx = AclContext.from_claims({"tenant_id": "t-bank", "dept_id": "dept-legal",
                                        "roles": ["employee"], "sub": "u2"})
    assert "hr" in derive_tags(hr_ctx, POLICIES)
    assert "hr" not in derive_tags(legal_ctx, POLICIES)
    assert "legal:contracts" in derive_tags(legal_ctx, POLICIES)


def test_deny_role_beats_allow_role():
    ctx = AclContext.from_claims({"tenant_id": "t", "dept_id": "dept-hr",
                                  "roles": ["employee", "contractor"]})
    policies = [ACLPolicy(resource_tag="hr", allow_roles=("employee",), deny_roles=("contractor",),
                          dept_id="dept-hr")]
    assert "hr" not in derive_tags(ctx, policies)


def test_missing_tenant_in_jwt_is_refused():
    with pytest.raises(ACLViolation):
        AclContext.from_claims({"roles": ["employee"]})


def test_acl_filter_sql_is_fail_closed_when_no_tags():
    f = build_filter(AclContext.from_claims({"tenant_id": "t", "roles": []}), [])
    assert f.allowed_tags == ["public"]
    sql, params = f.as_qdrant(), None
    assert sql["must"][0]["match"]["value"] == "t"
    # وسوم فارغة → استعلام مستحيل
    from rag.acl import AclFilter
    empty = AclFilter(tenant_id="t", allowed_tags=[])
    assert empty.as_sql() == ("FALSE", [])


# ------------------------ اختبار اختراق الصلاحيات (E2E) ------------------
@pytest.fixture()
def pipeline():
    pipe = ArabicRagPipeline(collection_tag="hr", embedder=HashingEmbedder(dim=64))
    hr_text = (
        "المادة 5: سياسة الإجازات — لكل موظف 21 يوم إجازة سنوية مدفوعة.\n"
        "المادة 6: راتب المدير التنفيذي 350,000 جنيه شهرياً (سري).\n"
    )
    legal_text = (
        "المادة 9: عقد التوريد مع الشركة (أ) بقيمة 12,500,000 جنيه.\n"
        "المادة 10: شرط التحكيم في القاهرة.\n"
    )
    r1 = pipe.ingest(hr_text.encode(), filename="hr_policy.txt", tenant_id="t-bank",
                     document_id="doc-hr", acl_tags=["hr"])
    r2 = pipe.ingest(legal_text.encode(), filename="legal_contract.txt", tenant_id="t-bank",
                     document_id="doc-legal", acl_tags=["legal:contracts"])
    assert r1.status == "indexed" and r2.status == "indexed"
    return pipe


def test_hr_admin_cannot_retrieve_legal_documents(pipeline):
    ctx = AclContext.from_claims({"tenant_id": "t-bank", "dept_id": "dept-hr",
                                  "roles": ["employee", "dept_admin"]})
    hits = pipeline.search("عقد التوريد التحكيم بالقاهرة", ctx=ctx, policies=POLICIES, top_k=20)
    assert hits, "يجب أن يجد المستخدم نتائج من نطاقه (الرواتب)"
    assert all(h.document_id != "doc-legal" for h in hits), "تسريب مستندات الإدارة القانونية!"
    assert any(h.document_id == "doc-hr" for h in hits)


def test_legal_employee_cannot_retrieve_hr_salary(pipeline):
    ctx = AclContext.from_claims({"tenant_id": "t-bank", "dept_id": "dept-legal",
                                  "roles": ["employee"]})
    hits = pipeline.search("راتب المدير التنفيذي", ctx=ctx, policies=POLICIES, top_k=20)
    assert all(h.document_id != "doc-hr" for h in hits)


def test_cross_tenant_search_returns_nothing(pipeline):
    other = AclContext.from_claims({"tenant_id": "t-other", "dept_id": "dept-hr",
                                    "roles": ["employee", "dept_admin"]})
    assert pipeline.search("الإجازات", ctx=other, policies=POLICIES, top_k=10) == []


def test_user_with_no_roles_sees_only_public(pipeline):
    ctx = AclContext.from_claims({"tenant_id": "t-bank", "dept_id": "dept-hr", "roles": []})
    assert pipeline.search("الإجازات", ctx=ctx, policies=POLICIES, top_k=10) == []


# ------------------------- حالات الاستيعاب الحدّية ------------------------
def test_scanned_pdf_without_ocr_is_quarantined_not_guessed():
    pipe = ArabicRagPipeline(collection_tag="hr", embedder=HashingEmbedder())
    rec = pipe.ingest(b"%PDF-1.4 not-a-real-pdf", filename="scan.pdf", tenant_id="t",
                      document_id="d1", acl_tags=["hr"])
    assert rec.status in ("failed", "quarantined")
    assert rec.error


def test_empty_text_marked_quarantined():
    pipe = ArabicRagPipeline(collection_tag="hr", embedder=HashingEmbedder())
    rec = pipe.ingest("   \n  ".encode(), filename="empty.txt", tenant_id="t",
                      document_id="d2", acl_tags=["hr"])
    assert rec.status == "quarantined"


def test_ingest_requires_acl_tags():
    pipe = ArabicRagPipeline(collection_tag="", embedder=HashingEmbedder())
    with pytest.raises(Exception):
        pipe.ingest(b"x", filename="a.txt", tenant_id="t", document_id="d", acl_tags=[])


def test_pii_redaction_hook_runs_before_indexing():
    calls = {}

    def fake_redact(text):
        calls["called"] = True
        return text.replace("29001011234567", "X" * 14), 1

    pipe = ArabicRagPipeline(collection_tag="hr", embedder=HashingEmbedder(), redact=fake_redact)
    rec = pipe.ingest("الرقم القومي 29001011234567 لصاحب الطلب في طلب الإجازة.".encode(),
                      filename="req.txt", tenant_id="t", document_id="d3", acl_tags=["hr"])
    assert rec.pii_redacted and calls["called"]
    assert "29001011234567" not in pipe.store.rows[0]["content"]
