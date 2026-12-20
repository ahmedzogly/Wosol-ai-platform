"""عزل SQL RO بين مستأجرين عبر views فعلية على PostgreSQL 16."""
from __future__ import annotations

import uuid

from tests.integration.conftest import requires_pg

pytestmark = requires_pg


def test_sql_ro_isolates_documents_and_costs_between_tenants(factory):
    from agents.tools.sql_ro import ReadOnlySql
    from db.audit_repo import AuditRepo
    from db.connection import ensure_tenant
    from db.repositories import DocumentRepo

    tenant_a, tenant_b = str(uuid.uuid4()), str(uuid.uuid4())
    ensure_tenant(factory, tenant_a, slug=f"sql-a-{tenant_a[:8]}", name_ar="مستأجر SQL أ")
    ensure_tenant(factory, tenant_b, slug=f"sql-b-{tenant_b[:8]}", name_ar="مستأجر SQL ب")

    docs = DocumentRepo(factory)
    for tenant_id, filename, resource_tag in (
        (tenant_a, "tenant-a-finance.txt", "finance"),
        (tenant_b, "tenant-b-finance.txt", "finance"),
    ):
        collection_id = docs.ensure_collection(
            tenant_id=tenant_id, name_ar="مجموعة مالية", resource_tag=resource_tag,
            embedding_model_id="integration-test-embedder", embedding_dim=768,
        )
        document_id = str(uuid.uuid4())
        docs.create_document(
            doc_id=document_id, tenant_id=tenant_id, collection_id=collection_id,
            filename=filename, mime_type="text/plain", sha256=uuid.uuid4().hex,
            pages=1, pii_redacted=True,
        )
        docs.set_document_status(document_id, "indexed")

    ledger = AuditRepo(factory)
    ledger.append(action="chat.completion", tenant_id=tenant_a, model_name="sql-test-a",
                  cost_egp=1.25, payload_digest="tenant-a-cost")
    ledger.append(action="chat.completion", tenant_id=tenant_b, model_name="sql-test-b",
                  cost_egp=9.75, payload_digest="tenant-b-cost")

    sql = ReadOnlySql(
        factory, allowed_views=("v_documents_public", "v_costs_by_day"),
        max_rows=100, timeout_ms=3000,
    )
    docs_a = sql.run("SELECT filename FROM v_documents_public", tenant_id=tenant_a).as_dicts()
    docs_b = sql.run("SELECT filename FROM v_documents_public", tenant_id=tenant_b).as_dicts()
    costs_a = sql.run(
        "SELECT model_name, total_egp FROM v_costs_by_day", tenant_id=tenant_a,
    ).as_dicts()
    costs_b = sql.run(
        "SELECT model_name, total_egp FROM v_costs_by_day", tenant_id=tenant_b,
    ).as_dicts()

    assert [row["filename"] for row in docs_a] == ["tenant-a-finance.txt"]
    assert [row["filename"] for row in docs_b] == ["tenant-b-finance.txt"]
    assert all(row["filename"] != "tenant-b-finance.txt" for row in docs_a)
    assert all(row["filename"] != "tenant-a-finance.txt" for row in docs_b)
    assert [(row["model_name"], row["total_egp"]) for row in costs_a] == [("sql-test-a", 1.25)]
    assert [(row["model_name"], row["total_egp"]) for row in costs_b] == [("sql-test-b", 9.75)]
