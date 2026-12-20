"""PostgreSQL 16 + pgvector integration tests for multi-department ACL tags."""
from __future__ import annotations

import uuid

import pytest

from tests.integration.conftest import requires_pg

pytestmark = requires_pg


def _vec(dim: int = 768) -> list[float]:
    vector = [0.0] * dim
    vector[0] = 1.0
    return vector


def test_shared_document_is_visible_to_finance_and_legal_but_not_hr(factory):
    from db.connection import ensure_tenant
    from db.repositories import DocumentRepo
    from rag.acl import ACLPolicy, AclContext, build_filter
    from rag.pg_store import IndexSpec, PgVectorStore
    from rag.ports import Chunk

    tenant = str(uuid.uuid4())
    ensure_tenant(factory, tenant, slug=f"acl-{tenant[:8]}", name_ar="اختبار صلاحيات متعدد الأقسام",
                  max_tier="egypt_sovereign")
    docs = DocumentRepo(factory)
    store = PgVectorStore(factory)
    collection_id = docs.ensure_collection(
        tenant_id=tenant, name_ar="وثيقة مشتركة", resource_tag="finance:2026",
        embedding_model_id="embeddinggemma-300m", embedding_dim=768, dept_id=None)
    index = IndexSpec(collection_id, "embeddinggemma-300m", 768)
    document_id = str(uuid.uuid4())
    docs.create_document(
        doc_id=document_id, tenant_id=tenant, collection_id=collection_id,
        filename="shared-finance-legal.txt", mime_type="text/plain",
        sha256=uuid.uuid4().hex, pages=1, pii_redacted=True)
    expected_tags = ("finance:2026", "legal:contracts")
    store.upsert([
        Chunk(ordinal=0, content="الإيرادات المسجلة في التقرير المشترك هي 48,000 ج.م.",
              page=1, section_path="الإيرادات", acl_tags=expected_tags,
              embedding_model_id="embeddinggemma-300m", embedding=_vec()),
    ], tenant_id=tenant, document_id=document_id, filename="shared-finance-legal.txt",
       collection=index)
    docs.set_document_status(document_id, "indexed")

    policies = [
        ACLPolicy("finance:2026", ("dept_admin", "tenant_admin"), dept_id="dept-finance"),
        ACLPolicy("legal:contracts", ("employee", "dept_admin", "tenant_admin"),
                  dept_id="dept-legal"),
        ACLPolicy("hr", ("dept_admin", "tenant_admin"), dept_id="dept-hr"),
        ACLPolicy("public"),
    ]
    identities = {
        "finance": AclContext(tenant, "dept-finance", ("employee", "dept_admin"), "fin-user"),
        "legal": AclContext(tenant, "dept-legal", ("employee",), "legal-user"),
        "hr": AclContext(tenant, "dept-hr", ("employee", "dept_admin"), "hr-admin"),
    }
    visible_by: dict[str, list] = {}
    for department, context in identities.items():
        acl = build_filter(context, policies)
        visible_by[department] = store.search(
            query_vector=_vec(), query_text="الإيرادات 48,000",
            acl=acl, top_k=5, index=index, model_id="embeddinggemma-300m")

    assert any(hit.document_id == document_id for hit in visible_by["finance"])
    assert any(hit.document_id == document_id for hit in visible_by["legal"])
    assert visible_by["hr"] == []
    assert store.has_acl_visible_chunks(
        acl=build_filter(identities["hr"], policies), index=index) is False
    assert tuple(visible_by["finance"][0].acl_tags) == expected_tags

    with factory.connection() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT count(*) AS rows, min(vector_dims(embedding)) AS min_dim,
                   max(vector_dims(embedding)) AS max_dim
            FROM chunks_768 WHERE document_id = %s""", (document_id,))
        stored = cur.fetchone()
    assert stored["rows"] == 1
    assert stored["min_dim"] == stored["max_dim"] == 768

    from agents.graph import SovereignAgent
    from audit.hash_chain import HashChainedLedger
    from pg_state import PgRag

    class NoEmbeddingCall:
        model_id = "embeddinggemma-300m"
        dim = 768

        def __init__(self):
            self.calls = 0

        def embed_query(self, *_args, **_kwargs):
            self.calls += 1
            raise AssertionError("HR no-context path must not call the embedding provider")

    no_embedding = NoEmbeddingCall()
    rag = PgRag(factory, tenant_id=tenant, embedder=no_embedding)
    ledger = HashChainedLedger()
    agent = SovereignAgent(gateway=object(), retriever=rag, audit=ledger, narrator=None)
    events = list(agent.run(
        message="ما الإجراء المذكور للمراجعة؟", ctx=identities["hr"], policies=policies,
        tenant_id=tenant, requested_tier="egypt_sovereign"))
    failure = next(event for event in events if event.type == "error")
    assert failure.data["code"] == "NO_CONTEXT"
    assert no_embedding.calls == 0
    assert any(entry["action"] == "chat.no_context.pre_retrieval_acl"
               for entry in ledger.to_rows())


def test_department_code_normalization_is_allowlisted_and_deduplicated():
    from rag.acl import ACLPolicy, ACLTagValidationError, normalize_department_codes
    from rag.acl import resource_tags_for_departments

    codes = normalize_department_codes(["finance,legal", "legal", "hr"])
    assert codes == ["finance", "legal", "hr"]
    policies = [
        ACLPolicy("finance:2026", dept_id="dept-finance"),
        ACLPolicy("legal:contracts", dept_id="dept-legal"),
        ACLPolicy("hr", dept_id="dept-hr"),
    ]
    assert resource_tags_for_departments(codes, policies) == [
        "finance:2026", "legal:contracts", "hr"]
    with pytest.raises(ACLTagValidationError) as exc:
        normalize_department_codes(["finanace"])
    assert exc.value.code == "ACL_TAG_INVALID"
    with pytest.raises(ACLTagValidationError) as exc:
        normalize_department_codes(["", "  "])
    assert exc.value.code == "ACL_REQUIRED"
