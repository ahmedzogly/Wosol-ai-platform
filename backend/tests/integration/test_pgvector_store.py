"""WP-2 §AC-2: pgvector حقيقي — قفل الأبعاد، عزل الصلاحيات قبل الترتيب، ترتيب هجين.

كل الاختبارات على PostgreSQL + pgvector الفعليين. متجهات 1024 بعداً
(عقد `chunks.embedding vector(1024)` — RFC-002).
"""
from __future__ import annotations

import uuid

import pytest

from tests.integration.conftest import requires_pg  # noqa: E402

DIM = 1024

pytestmark = requires_pg


# --------------------------------------------------------------------------
# أدوات مساعدة
# --------------------------------------------------------------------------
def _unit(i: int, weight: float = 1.0) -> list[float]:
    """متجه 1024 بعداً: المحور i = weight، والباقي أصفار (تشابه متحكم فيه)."""
    vec = [0.0] * DIM
    vec[i % DIM] = weight
    return vec


def _mixed(main: int, other: int, a: float = 0.8, b: float = 0.2) -> list[float]:
    vec = [0.0] * DIM
    vec[main % DIM] = a
    vec[other % DIM] = b
    return vec


@pytest.fixture()
def factory():
    from db.connection import DirectFactory
    import os
    return DirectFactory(os.environ["DATABASE_DSN"])


@pytest.fixture()
def seeded(factory):
    """مستأجر + مجموعة + مستندان (مالية/موارد بشرية) + مقاطع بعيدة عن بعضها دلالياً."""
    from db.connection import ensure_tenant
    from db.repositories import DocumentRepo
    from rag.pg_store import IndexSpec, PgVectorStore
    from rag.ports import Chunk

    tenant = str(uuid.uuid4())
    ensure_tenant(factory, tenant, slug=f"t-{tenant[:8]}", name_ar="مستأجر اختبار",
                  max_tier="egypt_sovereign")
    docs = DocumentRepo(factory)
    store = PgVectorStore(factory)

    col_fin = docs.ensure_collection(tenant_id=tenant, name_ar="مالية", resource_tag="finance:2026",
                                     embedding_model_id="embeddinggemma-300m", embedding_dim=DIM,
                                     dept_id=None)
    col_hr = docs.ensure_collection(tenant_id=tenant, name_ar="موارد بشرية", resource_tag="hr",
                                    embedding_model_id="embeddinggemma-300m", embedding_dim=DIM,
                                    dept_id=None)
    spec_fin = IndexSpec(col_fin, "embeddinggemma-300m", DIM)
    spec_hr = IndexSpec(col_hr, "embeddinggemma-300m", DIM)

    fin_doc, hr_doc = str(uuid.uuid4()), str(uuid.uuid4())
    for doc_id, col, name in ((fin_doc, col_fin, "قوائم مالية.txt"), (hr_doc, col_hr, "رواتب.txt")):
        docs.create_document(doc_id=doc_id, tenant_id=tenant, collection_id=col, filename=name,
                             mime_type="text/plain", sha256=uuid.uuid4().hex, pages=1,
                             pii_redacted=True)

    # المالية: 3 مقاطع على المحور 0/1؛ HR: مقطع واحد على نفس المحور 0
    store.upsert([
        Chunk(ordinal=0, content="قائمة الدخل 2026: إيرادات 2,000,000 ج.م",
              page=1, section_path="قائمة الدخل", acl_tags=("finance:2026",),
              embedding_model_id="embeddinggemma-300m", embedding=_mixed(0, 1)),
        Chunk(ordinal=1, content="مصروفات تشغيلية 750,000 ج.م",
              page=1, section_path="المصروفات", acl_tags=("finance:2026",),
              embedding_model_id="embeddinggemma-300m", embedding=_mixed(1, 2)),
        Chunk(ordinal=2, content="التزامات ضريبية 163,500 ج.م",
              page=1, section_path="الالتزامات", acl_tags=("finance:2026",),
              embedding_model_id="embeddinggemma-300m", embedding=_unit(3)),
    ], tenant_id=tenant, document_id=fin_doc, filename="قوائم مالية.txt", collection=spec_fin)
    store.upsert([
        Chunk(ordinal=0, content="راتب المدير التنفيذي سري: 350,000 ج.م شهرياً",
              page=1, section_path="الرواتب", acl_tags=("hr",),
              embedding_model_id="embeddinggemma-300m", embedding=_mixed(0, 1, 0.9, 0.1)),
    ], tenant_id=tenant, document_id=hr_doc, filename="رواتب.txt", collection=spec_hr)

    docs.set_document_status(fin_doc, "indexed")
    docs.set_document_status(hr_doc, "indexed")
    return {"tenant": tenant, "store": store, "spec_fin": spec_fin, "spec_hr": spec_hr,
            "fin_doc": fin_doc, "hr_doc": hr_doc}


def _acl(tenant: str, tags: list[str]):
    from rag.acl import ACLPolicy, AclContext, build_filter
    return build_filter(AclContext(tenant_id=tenant, dept_id=None, roles=()),
                        [ACLPolicy(resource_tag=t) for t in tags])


# --------------------------------------------------------------------------
# 1) قفل الأبعاد
# --------------------------------------------------------------------------
def test_correct_dimension_is_accepted(seeded):
    hits = seeded["store"].search(query_vector=_mixed(0, 1), query_text="قائمة الدخل",
                                  acl=_acl(seeded["tenant"], ["finance:2026"]), top_k=5,
                                  index=seeded["spec_fin"], model_id="embeddinggemma-300m")
    assert hits and hits[0].document_id == seeded["fin_doc"]


def test_wrong_dimension_raises_before_touching_db(seeded):
    from rag.pg_store import EmbeddingModelMismatch
    with pytest.raises(EmbeddingModelMismatch):
        seeded["store"].search(query_vector=_unit(0)[:768], query_text="س",
                               acl=_acl(seeded["tenant"], ["finance:2026"]), top_k=5,
                               index=seeded["spec_fin"], model_id="embeddinggemma-300m")


def test_wrong_model_id_raises(seeded):
    from rag.pg_store import EmbeddingModelMismatch
    with pytest.raises(EmbeddingModelMismatch) as exc:
        seeded["store"].search(query_vector=_mixed(0, 1), query_text="س",
                               acl=_acl(seeded["tenant"], ["finance:2026"]), top_k=5,
                               index=seeded["spec_fin"], model_id="bge-m3")
    assert "re-index required" in str(exc.value)


def test_mixed_models_in_one_document_rejected(seeded):
    from rag.pg_store import EmbeddingModelMismatch
    from rag.ports import Chunk
    chunks = [
        Chunk(ordinal=0, content="أ", page=1, section_path=None, acl_tags=("finance:2026",),
              embedding_model_id="embeddinggemma-300m", embedding=_unit(0)),
        Chunk(ordinal=1, content="ب", page=1, section_path=None, acl_tags=("finance:2026",),
              embedding_model_id="bge-m3", embedding=_unit(1)),
    ]
    with pytest.raises(EmbeddingModelMismatch):
        seeded["store"].upsert(chunks, tenant_id=seeded["tenant"],
                               document_id=seeded["fin_doc"], collection=seeded["spec_fin"])


def test_dimension_mismatch_rejected_before_db(seeded):
    """WP-1 (rc2-A): متجه 768 داخل مجموعة 1024 يُرفض منطقياً قبل القاعدة.

    (قبل rc2-A كان العمود `vector(1024)` يرفضه في القاعدة؛ الآن صار الرفض
    مبكراً وصريحاً برمز EMBEDDING_MODEL_MISMATCH — نفس الضمان، طبقة أعلى.)
    """
    from rag.pg_store import EmbeddingModelMismatch
    from rag.ports import Chunk
    with pytest.raises(EmbeddingModelMismatch) as exc:
        seeded["store"].upsert([
            Chunk(ordinal=9, content="ج", page=1, section_path=None,
                  acl_tags=("finance:2026",), embedding_model_id="embeddinggemma-300m",
                  embedding=_unit(0)[:768])],
            tenant_id=seeded["tenant"], document_id=seeded["fin_doc"],
            collection=seeded["spec_fin"])
    assert exc.value.code == "EMBEDDING_MODEL_MISMATCH"


# --------------------------------------------------------------------------
# 2) ACL قبل الترتيب (fail-closed)
# --------------------------------------------------------------------------
def test_acl_filters_before_ranking(seeded):
    """المقطع الأعلى تشابهاً هو سرّي HR — يجب ألّا يظهر لمن يسأل بوسم finance."""
    hits = seeded["store"].search(query_vector=_mixed(0, 1, 0.9, 0.1), query_text="راتب",
                                  acl=_acl(seeded["tenant"], ["finance:2026"]), top_k=10,
                                  index=seeded["spec_fin"], model_id="embeddinggemma-300m")
    assert all(h.document_id != seeded["hr_doc"] for h in hits)
    assert not any("350,000" in h.snippet for h in hits)


def test_empty_acl_returns_nothing(seeded):
    """لا وسوم ⇒ صفر نتائج (لا 'كل شيء' افتراضياً)."""
    hits = seeded["store"].search(query_vector=_mixed(0, 1), query_text="راتب",
                                  acl=_acl(seeded["tenant"], []), top_k=10,
                                  index=seeded["spec_fin"], model_id="embeddinggemma-300m")
    assert hits == []


def test_foreign_tenant_returns_nothing(seeded):
    hits = seeded["store"].search(query_vector=_mixed(0, 1), query_text="قائمة",
                                  acl=_acl(str(uuid.uuid4()), ["finance:2026"]), top_k=10,
                                  index=seeded["spec_fin"], model_id="embeddinggemma-300m")
    assert hits == []


def test_unindexed_document_is_invisible(seeded):
    """مستند لم يكتمل فهرسته لا يظهر — لا 'جزئي' في نتائج المستخدم."""
    from db.repositories import DocumentRepo
    DocumentRepo(seeded["store"].f).set_document_status(seeded["fin_doc"], "processing")
    hits = seeded["store"].search(query_vector=_mixed(0, 1), query_text="قائمة",
                                  acl=_acl(seeded["tenant"], ["finance:2026"]), top_k=10,
                                  index=seeded["spec_fin"], model_id="embeddinggemma-300m")
    assert hits == []


# --------------------------------------------------------------------------
# 3) الترتيب الهجين (0.65 متجهي / 0.35 نصي)
# --------------------------------------------------------------------------
def test_hybrid_ranking_prefers_semantic_match(seeded):
    hits = seeded["store"].search(query_vector=_mixed(0, 1), query_text="",
                                  acl=_acl(seeded["tenant"], ["finance:2026"]), top_k=3,
                                  index=seeded["spec_fin"], model_id="embeddinggemma-300m")
    assert hits[0].snippet.startswith("قائمة الدخل")


def test_lexical_signal_lifts_relevant_chunk(seeded):
    """سؤال نصي دقيق: المقطع الذي يحتوي لفظ السؤال يجب أن يتقدّم."""
    hits = seeded["store"].search(query_vector=_unit(DIM - 1), query_text="التزامات ضريبية",
                                  acl=_acl(seeded["tenant"], ["finance:2026"]), top_k=3,
                                  index=seeded["spec_fin"], model_id="embeddinggemma-300m")
    assert any("التزامات ضريبية" in h.snippet for h in hits)


def test_hybrid_score_is_weighted_combination(seeded):
    hits = seeded["store"].search(query_vector=_mixed(0, 1), query_text="قائمة الدخل",
                                  acl=_acl(seeded["tenant"], ["finance:2026"]), top_k=5,
                                  index=seeded["spec_fin"], model_id="embeddinggemma-300m")
    top = hits[0]
    expected = 0.65 * top.dense_score + 0.35 * top.sparse_score
    assert top.score == pytest.approx(expected, abs=1e-9)


def test_top_k_is_respected(seeded):
    hits = seeded["store"].search(query_vector=_mixed(0, 1), query_text="ج.م",
                                  acl=_acl(seeded["tenant"], ["finance:2026"]), top_k=2,
                                  index=seeded["spec_fin"], model_id="embeddinggemma-300m")
    assert len(hits) <= 2
