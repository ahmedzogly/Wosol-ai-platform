from __future__ import annotations

from rag.acl import (
    ACLPolicy,
    AclContext,
    can_publish_departments,
    derive_tags,
)


POLICIES = [
    ACLPolicy("finance:2026", ("dept_admin", "tenant_admin"), dept_id="dept-finance"),
    ACLPolicy("hr", ("dept_admin", "tenant_admin"), dept_id="dept-hr"),
    ACLPolicy("legal:contracts", ("employee", "dept_admin", "tenant_admin"),
              dept_id="dept-legal"),
]


def test_department_admin_can_publish_to_multiple_approved_departments_without_read_expansion():
    assert can_publish_departments(
        ["finance", "hr", "legal"], roles=("employee", "dept_admin"),
        dept_id="dept-finance")

    finance_context = AclContext(
        "tenant", "dept-finance", ("employee", "dept_admin"), "fin-user")
    visible_tags = derive_tags(finance_context, POLICIES)
    assert "finance:2026" in visible_tags
    assert "hr" not in visible_tags
    assert "legal:contracts" not in visible_tags


def test_unrestricted_tenant_admin_can_read_cross_department_documents():
    from rag.acl import derive_tags

    admin_context = AclContext("tenant", None, ("tenant_admin", "auditor"), "u-auditor")
    assert set(derive_tags(admin_context, POLICIES)) == {
        "finance:2026", "hr", "legal:contracts", "public",
    }

    denied = [*POLICIES, ACLPolicy(
        "sensitive:legal", ("tenant_admin",), deny_roles=("auditor",), dept_id="dept-legal")]
    assert "sensitive:legal" not in derive_tags(admin_context, denied)


def test_tenant_admin_can_publish_all_approved_departments():
    assert can_publish_departments(
        ["finance", "hr", "legal"], roles=("tenant_admin",), dept_id=None)


def test_employee_cannot_publish_outside_existing_scope_or_use_unknown_tags():
    assert not can_publish_departments(
        ["hr"], roles=("employee",), dept_id="dept-legal")
    assert can_publish_departments(
        ["legal"], roles=("employee",), dept_id="dept-legal")
    assert not can_publish_departments(
        ["finance", "unknown"], roles=("tenant_admin",), dept_id=None)
