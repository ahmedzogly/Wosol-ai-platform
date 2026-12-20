"""WP-1 — دعم 768 و1024 فعلياً على PostgreSQL (RFC-002)، مع عزل الأبعاد ومنع الخلط."""
from __future__ import annotations

import uuid

import pytest

from tests.integration.conftest import requires_pg  # noqa: E402

pytestmark = requires_pg


def _vec(dim: int, i: int, weight: float = 1.0) -> list[float]:
    v = [0.0] * dim
    v[i % dim] = weight
    return v


@pytest.fixture()
def env768():
    from db.connection import DirectFactory, ensure_tenant
    from db.repositories import DocumentRepo
    from rag.pg_store import IndexSpec, PgVectorStore
    from rag.ports import Chunk
    import os

    factory = DirectFactory(os.environ["DATABASE_DSN"])
    tenant = str(uuid.uuid4())
    ensure_tenant(factory, tenant, slug=f"t768-{tenant[:8]}", name_ar="مستأجر 768",
                  max_tier="egypt_sovereign")
    docs = DocumentRepo(factory)
    store = PgVectorStore(factory)

    col = docs.ensure_collection(tenant_id=tenant, name_ar="مالية 768", resource_tag="finance:2026",
                                 embedding_model_id="embeddinggemma-300m", embedding_dim=768,
                                 dept_id=None)
    spec = IndexSpec(col, "embeddinggemma-300m", 768)
    fin = str(uuid.uuid4())
    hr = str(uuid.uuid4())
    for doc_id, name in ((fin, "قوائم.txt"), (hr, "رواتب.txt")):
        docs.create_document(doc_id=doc_id, tenant_id=tenant, collection_id=col, filename=name,
                             mime_type="text/plain", sha256=uuid.uuid4().hex, pages=1,
                             pii_redacted=True)
    store.upsert([
        Chunk(ordinal=0, content="إيرادات 2,000,000 ج.م", page=1, section_path="الإيرادات",
              acl_tags=("finance:2026",), embedding_model_id="embeddinggemma-300m",
              embedding=_vec(768, 0, 0.9)),
    ], tenant_id=tenant, document_id=fin, filename="قوائم.txt", collection=spec)
    store.upsert([
        Chunk(ordinal=0, content="راتب سري 350,000 ج.م", page=1, section_path="الرواتب",
              acl_tags=("hr",), embedding_model_id="embeddinggemma-300m",
              embedding=_vec(768, 0, 0.95)),
    ], tenant_id=tenant, document_id=hr, filename="رواتب.txt", collection=spec)
    for d in (fin, hr):
        docs.set_document_status(d, "indexed")
    return {"factory": factory, "tenant": tenant, "store": store, "spec": spec,
            "fin": fin, "hr": hr}


def _acl(tenant: str, tags: list[str]):
    from rag.acl import ACLPolicy, AclContext, build_filter
    return build_filter(AclContext(tenant_id=tenant, dept_id=None, roles=()),
                        [ACLPolicy(resource_tag=t) for t in tags])


def test_768_index_and_search_works(env768):
    hits = env768["store"].search(query_vector=_vec(768, 0, 0.9), query_text="إيرادات",
                                  acl=_acl(env768["tenant"], ["finance:2026"]), top_k=5,
                                  index=env768["spec"], model_id="embeddinggemma-300m")
    assert hits and hits[0].document_id == env768["fin"]


def test_768_acl_isolated(env768):
    """المقطع الأعلى تشابهاً (HR) لا يظهر لسائل المالية — الفلترة في SQL."""
    hits = env768["store"].search(query_vector=_vec(768, 0, 0.95), query_text="راتب",
                                  acl=_acl(env768["tenant"], ["finance:2026"]), top_k=10,
                                  index=env768["spec"], model_id="embeddinggemma-300m")
    assert all(h.document_id != env768["hr"] for h in hits)


def test_1024_and_768_coexist_without_mixing(env768):
    """الخلط مرفوض منطقياً قبل الوصول للقاعدة."""
    from rag.pg_store import EmbeddingModelMismatch
    with pytest.raises(EmbeddingModelMismatch) as exc:
        env768["store"].search(query_vector=_vec(1024, 0), query_text="إيرادات",
                               acl=_acl(env768["tenant"], ["finance:2026"]), top_k=5,
                               index=env768["spec"], model_id="embeddinggemma-300m")
    assert exc.value.code == "EMBEDDING_MODEL_MISMATCH"


def test_unsupported_dimension_rejected_at_spec():
    from rag.pg_store import EmbeddingModelMismatch, IndexSpec
    with pytest.raises(EmbeddingModelMismatch):
        IndexSpec("c", "m", 1536)


def test_768_vector_stored_in_own_table(env768):
    with env768["factory"].connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM chunks_768 WHERE tenant_id = %s",
                    (env768["tenant"],))
        assert cur.fetchone()["n"] == 2
        # ولا شيء منها في عمود 1024
        cur.execute("SELECT count(*) AS n FROM chunks WHERE tenant_id = %s AND embedding IS NOT NULL",
                    (env768["tenant"],))
        assert cur.fetchone()["n"] == 0


def test_superseded_documents_excluded_by_default(env768):
    """WP-7.2: المستند المؤرشف لا يظهر في البحث الاعتيادي."""
    with env768["factory"].transaction() as conn, conn.cursor() as cur:
        cur.execute("UPDATE documents SET lifecycle = 'superseded' WHERE id = %s",
                    (env768["fin"],))
    hits = env768["store"].search(query_vector=_vec(768, 0, 0.9), query_text="إيرادات",
                                  acl=_acl(env768["tenant"], ["finance:2026"]), top_k=5,
                                  index=env768["spec"], model_id="embeddinggemma-300m")
    assert hits == []
    # البحث التاريخي الصريح يراه
    hits2 = env768["store"].search(query_vector=_vec(768, 0, 0.9), query_text="إيرادات",
                                   acl=_acl(env768["tenant"], ["finance:2026"]), top_k=5,
                                   index=env768["spec"], model_id="embeddinggemma-300m",
                                   include_superseded=True)
    assert hits2 and hits2[0].document_id == env768["fin"]
