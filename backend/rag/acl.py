"""
backend/rag/acl.py  ·  Agent 03
==============================
اشتقاق فلاتر الصلاحيات **من الـ JWT فقط** ثم دمجها في الاستعلام المتجهي قبل حسابه.

قاعدة Fail-Closed:
  • فقرة بلا acl_tags = محظورة.
  • مستخدم بلا مطابقة أي سياسة = يرى فقط ما هو عام صريحاً (public).
  • tenant_id مفقود = رفض فوري.

قاعدة الفصل:
  • هذا الملف لا يعرف شيئاً عن LLM. مجرد اشتقاق مجموعات وسيطة.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

PUBLIC_TAG = "public"
APPROVED_DEPARTMENT_CODES = frozenset({"finance", "hr", "legal"})


class ACLTagValidationError(ValueError):
    def __init__(self, code: str, message: str, status_code: int) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class ACLViolation(PermissionError):
    """طلب بلا سياق صلاحيات صالح — يُرفض قبل أي استعلام."""


@dataclass(frozen=True)
class AclContext:
    tenant_id: str
    dept_id: str | None
    roles: tuple[str, ...]
    user_id: str | None = None

    @staticmethod
    def from_claims(claims: dict) -> "AclContext":
        tenant = claims.get("tenant_id")
        if not tenant:
            raise ACLViolation("JWT has no tenant_id — refusing to search")
        roles = claims.get("roles") or []
        if isinstance(roles, str):
            roles = [r.strip() for r in roles.split(",") if r.strip()]
        return AclContext(
            tenant_id=str(tenant),
            dept_id=claims.get("dept_id"),
            roles=tuple(sorted(set(map(str, roles)))),
            user_id=claims.get("sub"),
        )


@dataclass(frozen=True)
class ACLPolicy:
    """صف من جدول acl_policies (محوّل إلى كائن)."""
    resource_tag: str
    allow_roles: tuple[str, ...] = ()
    deny_roles: tuple[str, ...] = ()
    dept_id: str | None = None


@dataclass
class AclFilter:
    tenant_id: str
    allowed_tags: list[str] = field(default_factory=list)
    department_scope: str | None = None

    def as_qdrant(self) -> dict:
        """صيغة Qdrant: filter.must — يُطبَّق قبل البحث."""
        must = [{"key": "tenant_id", "match": {"value": self.tenant_id}},
                {"key": "acl_tags", "match": {"any": self.allowed_tags}}]
        return {"must": must}

    def as_sql(self) -> tuple[str, list]:
        """صيغة SQL لقاعدة pgvector: شروط WHERE ملزمة (مع placeholders)."""
        if not self.allowed_tags:
            # fail-closed: شرط مستحيل
            return ("FALSE", [])
        placeholders = ",".join(["%s"] * len(self.allowed_tags))
        sql = (
            "tenant_id = %s AND acl_tags && ARRAY["
            f"{placeholders}]::text[]"
        )
        return sql, [self.tenant_id, *self.allowed_tags]


def derive_tags(ctx: AclContext, policies: Iterable[ACLPolicy]) -> list[str]:
    """يحسب الوسوم المسموحة للمستخدم — تقاطع الأدوار مع السياسات.

    * دور `auditor` المستقل يُحظر تماماً من استرجاع/قراءة أي نصوص أو مقاطع (Fail-Closed).
    * deny_roles يفوز دائماً على allow_roles.
    * الإدارة (dept_id) تحصل على وسوم سياساتها + وسوم مستوى المستأجر (dept_id=NULL).
    * tenant_admin غير المقيّد بإدارة يحصل على كل الوسوم (بما فيها public).
    """
    policies = list(policies)
    role_set = set(ctx.roles)
    if "auditor" in role_set and not (role_set - {"auditor"}):
        return []
    unrestricted_admin = ctx.dept_id is None and ("tenant_admin" in role_set)
    tags: set[str] = {PUBLIC_TAG}

    for p in policies:
        if set(p.deny_roles) & role_set:
            continue
        role_ok = unrestricted_admin or not p.allow_roles or bool(set(p.allow_roles) & role_set)
        if not role_ok:
            continue
        # سياسة إدارة محددة: لا تُمنح إلا لمن يخدم في هذه الإدارة
        if p.dept_id and p.dept_id != ctx.dept_id and not unrestricted_admin:
            continue
        tags.add(p.resource_tag)

    # مستخدم عادي بلا أدوار إدارية ولا إدارة: public فقط
    return sorted(tags)


def build_filter(ctx: AclContext, policies: Iterable[ACLPolicy]) -> AclFilter:
    tags = derive_tags(ctx, policies)
    return AclFilter(tenant_id=ctx.tenant_id, allowed_tags=tags, department_scope=ctx.dept_id)


_INJECTION_PATTERNS = re.compile(r"[;'\"]|--|/\*|union\s+select", re.IGNORECASE)


def assert_safe_tag(tag: str) -> None:
    """تحقق دفاعي على الوسوم (لا تأتي من المستخدم، لكن الحذر واجب)."""
    if not tag or _INJECTION_PATTERNS.search(tag):
        raise ACLViolation(f"invalid acl tag: {tag!r}")


def normalize_department_codes(values: Iterable[str]) -> list[str]:
    """Validate repeated or comma-separated upload fields and preserve first-seen order."""
    codes: list[str] = []
    for value in values:
        for item in str(value or "").split(","):
            code = item.strip().casefold()
            if not code:
                continue
            if code not in APPROVED_DEPARTMENT_CODES:
                raise ACLTagValidationError(
                    "ACL_TAG_INVALID", "القسم غير معتمد؛ اختر finance أو hr أو legal فقط.", 422)
            if code not in codes:
                codes.append(code)
    if not codes:
        raise ACLTagValidationError(
            "ACL_REQUIRED", "اختر قسماً واحداً على الأقل لإتاحة المستند للمستخدمين المخوّلين.", 400)
    return codes


def can_publish_departments(codes: Iterable[str], *, roles: Iterable[str],
                             dept_id: str | None,
                             upload_department_codes: Iterable[str] = ()) -> bool:
    """Check write scope without changing the identity's independently-derived read ACL."""
    requested = set(codes)
    if not requested.issubset(APPROVED_DEPARTMENT_CODES):
        return False
    role_set = set(roles)
    if role_set & {"dept_admin", "tenant_admin", "admin"}:
        return True

    user_departments = {role[5:] for role in role_set if role.startswith("dept:")}
    if dept_id and dept_id.startswith("dept-"):
        user_departments.add(dept_id[5:])
    user_departments.update(upload_department_codes)
    return requested.issubset(user_departments)


def resource_tags_for_departments(codes: Iterable[str],
                                 policies: Iterable[ACLPolicy]) -> list[str]:
    """Map UI department codes to the tenant's exact ACL resource tags."""
    policy_rows = list(policies)
    tags: list[str] = []
    for code in codes:
        dept_id = f"dept-{code}"
        matches = sorted({policy.resource_tag for policy in policy_rows
                          if policy.dept_id == dept_id and policy.resource_tag != PUBLIC_TAG})
        if not matches:
            raise ACLTagValidationError(
                "ACL_POLICY_UNCONFIGURED", "لا توجد سياسة صلاحيات مفعّلة للقسم المختار.", 422)
        tags.extend(tag for tag in matches if tag not in tags)
    return tags
