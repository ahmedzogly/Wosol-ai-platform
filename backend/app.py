"""
backend/app.py  ·  Agent 00 (تجميع) + Agent 02/03/04/05 (ملكية المسارات)
=========================================================================
تطبيق FastAPI واحد يجمّع البوابة والـ RAG والوكيل وسجل التدقيق،
مع ربط كل مكوّن عبر الـ Ports المُعرّفة في عقوده.

التشغيل المحلي (بلا Docker):
    cd backend && uvicorn app:app --port 8000
يتطلب PostgreSQL ومزوّداً حقيقياً مُهيّأً؛ لا يوجد وضع تشغيل وهمي.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import threading
from typing import Any, AsyncIterator, NoReturn

logger = logging.getLogger(__name__)

from fastapi import (Depends, FastAPI, File, Form, HTTPException, Request,
                     Response, UploadFile)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from agents.graph import AgentEvent, SovereignAgent
from agents.hitl import HitlError, HitlQueue
from agents.pii import redact_for_llm, summarize_hits
from agents.tools.calc import CalcError, calculate
from audit.hash_chain import HashChainedLedger
from gateway.crypto import load_kek
from gateway.engine import Route, SovereignModelGateway, provider_failure_code
from gateway.policy import PolicyViolation, Tier
from gateway.ssrf import SSRFError
from rag.acl import ACLPolicy, AclContext, build_filter
from auth.oidc import AuthError, OidcValidator, demo_auth_enabled
from common.tenant_rate_limit import TenantRateLimiter
from pg_state import EMBED_DIM, EMBED_MODEL, boot_pg
from rag.sovereign_embedder import SovereignEmbedder

DEMO_TENANT = "11111111-1111-1111-1111-111111111111"
DEMO_TENANT_SLUG = "demo-tenant"   # نفس معرّف seed.sql (uuid5) لتطابق طبعات القاعدة

# --------------------------------------------------------------------------
# الحالة الفعلية: PostgreSQL + HTTP عبر البوابة فقط
# --------------------------------------------------------------------------
DEFAULT_POLICIES = [
    ACLPolicy(resource_tag="finance:2026", allow_roles=("dept_admin", "tenant_admin"),
              dept_id="dept-finance"),
    ACLPolicy(resource_tag="hr", allow_roles=("dept_admin", "tenant_admin"), dept_id="dept-hr"),
    ACLPolicy(resource_tag="legal:contracts", allow_roles=("employee", "dept_admin"),
              dept_id="dept-legal"),
    ACLPolicy(resource_tag="public"),
]


def _is_production_env() -> bool:
    return (os.getenv("APP_ENV") or "development").strip().lower() == "production"


def _is_auditor_content_blocked(user: "CurrentUser") -> bool:
    """Enforce WP-0 owner decision: auditor cannot retrieve/read/export document text."""
    roles = set(user.roles)
    return "auditor" in roles and "tenant_admin" not in roles


def _enforce_no_auditor_content(user: "CurrentUser", endpoint: str) -> None:
    if not _is_auditor_content_blocked(user):
        return
    STATE.ledger.append(**STATE._audit_fields({
        "action": "access.denied.auditor_content",
        "tenant_id": user.tenant_id,
        "user_id": user.user_id,
        "endpoint": endpoint,
        "reason_code": "AUDITOR_CONTENT_FORBIDDEN",
    }))
    raise HTTPException(status_code=403, detail={
        "code": "AUDITOR_CONTENT_FORBIDDEN",
        "message": "دور المراجع (auditor) مقتصر على التدقيق والامتثال والبيانات الوصفية فقط ولا يُسمح له بقراءة أو استرجاع أو تصدير محتوى المستندات.",
    })


def _require_export_hitl() -> bool:
    if _is_production_env():
        return True
    return bool(STATE.require_export_hitl) or (
        os.getenv("REQUIRE_EXPORT_HITL", "false").strip().lower() in ("1", "true", "yes")
    )


def _provider_id_for_slug(slug: str | None, tenant_id: str) -> str | None:
    if not slug:
        return None
    for p in STATE.gateway.providers.values():
        if p.slug == slug and p.tenant_id in (None, tenant_id):
            return p.id
    return None


class AppState:
    def __init__(self) -> None:
        self.startup_guard()
        self.kek = load_kek()
        self.allow_private_hosts = os.getenv("ALLOW_PRIVATE_PROVIDERS", "false").lower() in ("1", "true", "yes")
        self.require_export_hitl = _is_production_env() or (
            os.getenv("REQUIRE_EXPORT_HITL", "false").lower() in ("1", "true", "yes")
        )

        self.demo_auth_enabled = demo_auth_enabled()
        tenant_id = DEMO_TENANT if self.demo_auth_enabled else os.getenv("DEFAULT_TENANT_ID")
        if not tenant_id:
            raise RuntimeError("DEFAULT_TENANT_ID is required when demo authentication is disabled")
        self.tenant_id: str = tenant_id

        self.storage_backend = "postgres"
        self.degraded_reason: str | None = None
        self.pg = boot_pg(
            existing_tenant_id=self.tenant_id,
            tenant_slug=DEMO_TENANT_SLUG if self.demo_auth_enabled else "configured-default",
            tenant_name_ar="شركة القاهرة المالية" if self.demo_auth_enabled else "المستأجر الافتراضي",
            create_tenant=self.demo_auth_enabled,
        )
        self.ledger = self.pg.ledger
        self.rag = self.pg.rag
        self.pg.acl_policies.ensure_defaults(self.tenant_id, DEFAULT_POLICIES)

        def append_gateway_audit(rec: dict[str, Any]) -> None:
            self.ledger.append(**self._audit_fields(rec))

        self.state_sync = None
        redis_url = os.getenv("REDIS_URL", "").strip()
        if redis_url:
            from common.state_sync import RedisStateSync

            self.state_sync = RedisStateSync(redis_url)

        self.gateway = SovereignModelGateway(
            self.kek,
            audit_sink=append_gateway_audit,
            allow_private_hosts=self.allow_private_hosts,
            repo=self.pg.providers,
            state_sync=self.state_sync,
            egress_mode=os.getenv("EGRESS_MODE", "air_gapped"),
        )
        if self.state_sync is not None:
            self.state_sync.start(lambda _payload: self.gateway.reload_from_repo())
        self.rag.embedder = SovereignEmbedder(
            self.gateway, model_id=EMBED_MODEL, expected_dim=EMBED_DIM, tenant_id=self.tenant_id)
        from rag.ocr import CompositeOCRBackend
        from rag.reranker import CompositeReranker
        self.rag.ocr = CompositeOCRBackend.from_env(self.gateway)
        self.rag.reranker = CompositeReranker.from_env(self.gateway)
        from agents.narrator import GatewayNarrator
        self.agent = SovereignAgent(
            gateway=self.gateway, retriever=self.rag, audit=self.ledger,
            narrator=GatewayNarrator(gateway=self.gateway),
        )
        self.hitl = HitlQueue(
            audit=self.ledger,
            allow_self_approval=False,
            repo=self.pg.hitl,
        )
        from agents.tools.sql_ro import ReadOnlySql
        self.sql_ro = ReadOnlySql(
            self.pg.factory,
            allowed_views=os.getenv("SQL_RO_VIEWS", "v_documents_public,v_costs_by_day").split(","),
            max_rows=int(os.getenv("SQL_RO_MAX_ROWS", "200")),
            timeout_ms=int(os.getenv("SQL_RO_TIMEOUT_MS", "3000")))
        from observability.tracing import Tracer
        self.tracer = Tracer.from_env()
        self.oidc = OidcValidator.from_env()      # None ⇒ DEMO_AUTH_ENABLED فقط خارج الإنتاج

    def policies_for(self, tenant_id: str) -> list[ACLPolicy]:
        return self.pg.acl_policies.list_for_tenant(tenant_id)

    @staticmethod
    def _json_safe_digest_value(val: Any) -> Any:
        import uuid as _uuid
        from decimal import Decimal as _Decimal

        if isinstance(val, _uuid.UUID):
            return str(val)
        if isinstance(val, _Decimal):
            return float(val)
        if isinstance(val, dict):
            return {k: AppState._json_safe_digest_value(v) for k, v in val.items()}
        if isinstance(val, (list, tuple)):
            return [AppState._json_safe_digest_value(v) for v in val]
        return val

    @staticmethod
    def _audit_fields(rec: dict[str, Any]) -> dict[str, Any]:
        allowed = {"action", "tenant_id", "user_id", "provider_id", "model_name",
                   "sovereignty_tier", "doc_ids", "cost_egp", "payload_digest"}
        out = {k: v for k, v in rec.items() if k in allowed}
        out.setdefault("payload_digest", "")
        if not out.get("payload_digest"):
            from audit.hash_chain import payload_digest
            out["payload_digest"] = payload_digest(AppState._json_safe_digest_value(rec))
        out["doc_ids"] = tuple(str(doc_id) for doc_id in (out.get("doc_ids") or ()))
        return out


    # -------------------- WP-4: حارس الإقلاع الصارم --------------------
    def startup_guard(self) -> None:
        """يفشل الإقلاع (exit 78) عند تهيئة إنتاج غير آمنة — لا 'تحذير ونكمل'."""
        from security_boot import check_environment, install_log_redaction

        report = check_environment(dict(os.environ))
        install_log_redaction()
        if report.production and not report.ok:
            from security_boot import StartupGuardError
            raise StartupGuardError("; ".join(report.problems))


STATE = AppState()
STATE.startup_guard()

# Enforce tenant quotas only after current_user has verified the identity.
TENANT_RATE_LIMITER = TenantRateLimiter.from_env(rate_per_second=20, burst=40)
SSE_HEARTBEAT_SECONDS = float(os.getenv("SSE_HEARTBEAT_SECONDS", "15.0"))


# --------------------------------------------------------------------------
# المصادقة (تطوير): ترويسات JWT مبسّطة — في الإنتاج Keycloak OIDC حقيقي
# --------------------------------------------------------------------------
def make_claims(national_id: str) -> dict[str, Any]:
    return {"sub": national_id, "national_id": national_id}


class CurrentUser(BaseModel):
    tenant_id: str
    dept_id: str | None
    roles: tuple[str, ...]
    user_id: str | None
    upload_department_codes: tuple[str, ...] = ()

    @property
    def acl_ctx(self) -> AclContext:
        return AclContext(tenant_id=self.tenant_id, dept_id=self.dept_id,
                          roles=self.roles, user_id=self.user_id)


def current_user(request: Request) -> CurrentUser:
    """المصادقة: OIDC/JWT إن كان مُهيّأً، وإلا الهوية التجريبية (تطوير فقط).

    في الإنتاج: `X-Demo-User` مرفوض دائماً، وغياب OIDC يعني 401 — لا هوية افتراضية.
    """
    oidc: OidcValidator | None = getattr(STATE, "oidc", None)
    authorization = request.headers.get("authorization", "")

    if oidc is not None:
        if not authorization.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="bearer token required",
                                headers={"WWW-Authenticate": "Bearer"})
        try:
            ident = oidc.validate(authorization.split(" ", 1)[1].strip())
        except AuthError:
            # لا تفاصيل: سبب الفشل لا يُكشف للمُهاجم
            raise HTTPException(status_code=401, detail="invalid token",
                                headers={"WWW-Authenticate": "Bearer"}) from None
        user = CurrentUser(tenant_id=ident.tenant_id, dept_id=ident.dept_id,
                           roles=ident.roles, user_id=ident.user_id)
        if not TENANT_RATE_LIMITER.allow(user.tenant_id):
            raise HTTPException(status_code=429, detail="tenant rate limit exceeded")
        return user

    if not demo_auth_enabled():
        raise HTTPException(status_code=401, detail="authentication is not configured")

    who = request.headers.get("x-demo-user")
    if not who:
        raise HTTPException(status_code=401, detail="x-demo-user is required in explicit demo-auth mode")
    table = {
        "hr-admin": CurrentUser(tenant_id=DEMO_TENANT, dept_id="dept-hr",
                                roles=("employee", "dept_admin"), user_id="u-hr"),
        "legal-user": CurrentUser(tenant_id=DEMO_TENANT, dept_id="dept-legal",
                                  roles=("employee",), user_id="u-legal"),
        "fin-user": CurrentUser(tenant_id=DEMO_TENANT, dept_id="dept-finance",
                                roles=("employee", "dept_admin"), user_id="u-fin",
                                upload_department_codes=("legal",)),
        "tenant-admin": CurrentUser(tenant_id=DEMO_TENANT, dept_id=None,
                                    roles=("tenant_admin",), user_id="u-admin"),
        "auditor": CurrentUser(tenant_id=DEMO_TENANT, dept_id=None,
                               roles=("auditor",), user_id="u-auditor"),
    }
    if who not in table:
        raise HTTPException(status_code=401, detail="unknown demo user")
    user = table[who]
    if not TENANT_RATE_LIMITER.allow(user.tenant_id):
        raise HTTPException(status_code=429, detail="tenant rate limit exceeded")
    return user


# --------------------------------------------------------------------------
app = FastAPI(
    title="Wosol AI — وصول · Enterprise AI Platform",
    version="1.3.3",
    description="عقود: contracts/openapi.yaml · الضوابط: security/GUARDRAILS.md",
)


def _cors_origins() -> list[str]:
    """WP-7.3: الأصل المسموح من البيئة؛ التطوير يسمح بـ localhost فقط (لا "*")."""
    raw = os.getenv("CORS_ORIGINS", "")
    if raw.strip():
        return [o.strip() for o in raw.split(",") if o.strip()]
    # يشمل منافذ التطوير/المعاينة الفعلية (5173 vite dev، 4173 vite preview)
    return [f"{scheme}://{host}:{port}"
            for host in ("localhost", "127.0.0.1")
            for port in (8420, 4173, 5173, 3000)
            for scheme in ("http",)]


app.add_middleware(
    CORSMiddleware, allow_origins=_cors_origins(), allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Demo-User"],
    expose_headers=["X-Audit-Seq", "X-Audit-Hash", "X-Message-Id", "X-Content-SHA256", "Content-Disposition"],
)


@app.get("/", include_in_schema=False)
def api_root() -> dict[str, str]:
    """هوية API فقط؛ الواجهة الفعلية تُقدّمها حاوية frontend المستقلة."""
    return {"service": "wosol-api"}


@app.get("/healthz", tags=["health"])
def healthz() -> dict[str, Any]:
    try:
        with STATE.pg.factory.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail="PostgreSQL غير متاح") from exc
    return {"status": "ok", "version": app.version,
            "storage_backend": STATE.storage_backend,
            "egress_mode": STATE.gateway.egress_mode,
            "auth_mode": "oidc" if STATE.oidc is not None else
                         "demo" if STATE.demo_auth_enabled else "not_configured"}


@app.get("/v1/admin/providers", tags=["gateway-admin"])
def list_providers(user: CurrentUser = Depends(current_user)) -> list[dict[str, Any]]:
    if not {"tenant_admin", "admin", "auditor"} & set(user.roles):
        raise HTTPException(status_code=403, detail="admin or auditor role required")
    return [p.public() for p in STATE.gateway.providers.values()
            if p.tenant_id in (None, user.tenant_id)]


@app.get("/v1/admin/routes", tags=["gateway-admin"])
def list_routes(user: CurrentUser = Depends(current_user)) -> list[dict[str, Any]]:
    if not {"tenant_admin", "admin", "auditor"} & set(user.roles):
        raise HTTPException(status_code=403, detail="admin or auditor role required")
    return STATE.gateway.routes_for_tenant(user.tenant_id)


class RouteSpecBody(BaseModel):
    task_profile: str = Field(pattern="^(chat_reasoning|chat_fast|vision_ocr|embedding|rerank)$")
    priority: int = Field(ge=0)
    provider_id: str
    model_name: str = Field(min_length=1, max_length=256)
    min_tier: str
    is_enabled: bool = True
    cost_in_per_1k: float = Field(default=0.0, ge=0)
    cost_out_per_1k: float = Field(default=0.0, ge=0)


class RouteReplaceBody(BaseModel):
    routes: list[RouteSpecBody]


@app.put("/v1/admin/routes", tags=["gateway-admin"])
def replace_routes(body: RouteReplaceBody,
                   user: CurrentUser = Depends(current_user)) -> list[dict[str, Any]]:
    if "tenant_admin" not in user.roles:
        raise HTTPException(status_code=403, detail="tenant_admin role required")
    tenant_routes = []
    for item in body.routes:
        provider = STATE.gateway.providers.get(item.provider_id)
        if provider is None or provider.tenant_id not in (None, user.tenant_id):
            raise HTTPException(status_code=404, detail="provider not found")
        tenant_routes.append(Route(
            task_profile=item.task_profile, priority=item.priority,
            provider_id=item.provider_id, model_name=item.model_name,
            min_tier=Tier.parse(item.min_tier), is_enabled=item.is_enabled,
            cost_in_per_1k=item.cost_in_per_1k, cost_out_per_1k=item.cost_out_per_1k,
            tenant_id=user.tenant_id))
    other_routes = [route for route in STATE.gateway.routes
                    if route.tenant_id != user.tenant_id]
    try:
        STATE.gateway.set_routes(other_routes + tenant_routes)
    except PolicyViolation as exc:
        raise HTTPException(status_code=422, detail={"code": exc.code, "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"code": "INVALID_ROUTE", "message": str(exc)}) from exc
    STATE.tracer.event("routes.replaced", tenant_id=user.tenant_id, count=len(tenant_routes))
    return STATE.gateway.routes_for_tenant(user.tenant_id)


class ProviderCreate(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9\-]{2,40}$")
    display_name: str
    base_url: str
    api_key: str = Field(min_length=8)
    sovereignty_tier: str
    allowed_hosts: list[str] = Field(default_factory=list)
    auto_discover: bool = True


@app.post("/v1/admin/providers", status_code=201, tags=["gateway-admin"])
def create_provider(body: ProviderCreate, user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    if "tenant_admin" not in user.roles:
        raise HTTPException(status_code=403, detail="tenant_admin role required")
    try:
        p = STATE.gateway.register_provider(
            slug=body.slug, display_name=body.display_name, base_url=body.base_url,
            api_key=body.api_key, tier=body.sovereignty_tier, tenant_id=user.tenant_id,
            allowed_hosts=tuple(body.allowed_hosts), auto_discover=body.auto_discover,
        )
    except SSRFError as exc:                      # قبل ValueError لأنها وريثة لها
        raise HTTPException(status_code=422, detail={"code": "SSRF_BLOCKED", "message": str(exc)}) from exc
    except PolicyViolation as exc:
        STATE.ledger.append(action="provider.create.denied", tenant_id=user.tenant_id,
                            sovereignty_tier=body.sovereignty_tier,
                            payload_digest=STATE._audit_fields({"reason": str(exc), "code": exc.code})["payload_digest"])
        raise HTTPException(status_code=403, detail={"code": exc.code, "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"code": "INVALID_PROVIDER", "message": str(exc)}) from exc
    if body.auto_discover and p.status != "active":
        raise HTTPException(status_code=502, detail={
            "code": "PROVIDER_TEST_FAILED", "message": p.last_check_error or "لم تُكتشف نماذج فعلية"})
    return p.public()


class ProviderPatch(BaseModel):
    display_name: str | None = None
    base_url: str | None = None
    api_key: str | None = Field(default=None, min_length=8)
    sovereignty_tier: str | None = None
    status: str | None = Field(default=None, pattern="^(active|disabled|draft)$")
    extra_body_defaults: dict[str, Any] | None = None


@app.patch("/v1/admin/providers/{provider_id}", tags=["gateway-admin"])
def update_provider(provider_id: str, body: ProviderPatch,
                    user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    """تعديل مزوّد قائم (اسم/رابط/مفتاح/مستوى سيادة/حالة/extra_body) — المفتاح يُعاد ختمه."""
    if "tenant_admin" not in user.roles:
        raise HTTPException(status_code=403, detail="tenant_admin role required")
    provider = STATE.gateway.providers.get(provider_id)
    if provider is None or provider.tenant_id != user.tenant_id:
        raise HTTPException(status_code=404, detail="provider not found")
    from gateway.crypto import seal
    from gateway.ssrf import normalize_openai_base_url, validate_base_url

    changed_connection = False
    next_tier = Tier.parse(body.sovereignty_tier) if body.sovereignty_tier else provider.tier
    try:
        STATE.gateway._assert_provider_tier_allowed(next_tier, provider.tenant_id)
    except PolicyViolation as exc:
        raise HTTPException(status_code=403, detail={"code": exc.code, "message": str(exc)}) from exc
    if body.base_url:
        try:
            normalized = normalize_openai_base_url(body.base_url)
            validate_base_url(
                normalized,
                allow_private=STATE.gateway._private_allowed_for(next_tier),
                allowed_hosts=provider.allowed_hosts,
            )
        except (SSRFError, ValueError) as exc:
            raise HTTPException(status_code=422, detail={"code": "SSRF_BLOCKED",
                                                        "message": str(exc)}) from exc
        changed_connection = normalized != provider.base_url
        provider.base_url = normalized
    if body.api_key:
        provider.sealed = seal(body.api_key, STATE.kek, provider_slug=provider.slug,
                               tenant_id=provider.tenant_id)
        changed_connection = True
    if body.display_name:
        provider.display_name = body.display_name
    if body.sovereignty_tier:
        changed_connection = changed_connection or next_tier != provider.tier
        provider.tier = next_tier
    if changed_connection:
        provider.models = []
        provider.status = "draft"
        provider.last_check_error = "تم تغيير إعداد الاتصال؛ يلزم اختبار مزوّد حقيقي قبل التفعيل"
    if body.status == "active" and (not provider.models or not provider.last_check_at
                                     or provider.last_check_error):
        STATE.gateway.save_provider(provider)
        if changed_connection and STATE.gateway._repo is not None:
            STATE.gateway._repo.replace_models(provider.id, [])
        raise HTTPException(status_code=409, detail={
            "code": "PROVIDER_TEST_REQUIRED", "message": "لا يمكن التفعيل قبل نجاح اختبار HTTP حقيقي"})
    if body.status:
        provider.status = body.status
    if body.extra_body_defaults is not None:
        provider.extra_body = body.extra_body_defaults
    STATE.gateway.save_provider(provider)
    if changed_connection and STATE.gateway._repo is not None:
        STATE.gateway._repo.replace_models(provider.id, [])
    STATE.tracer.event("provider.updated", provider_id=provider.id, slug=provider.slug,
                       tier=provider.tier.label, status=provider.status)
    return provider.public()


@app.delete("/v1/admin/providers/{provider_id}", tags=["gateway-admin"])
def disable_provider(provider_id: str, user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    """تعطيل (لا حذف فيزيائي: يُحفظ أثر التدقيق) — يخرج فوراً من الترشيح."""
    if "tenant_admin" not in user.roles:
        raise HTTPException(status_code=403, detail="tenant_admin role required")
    provider = STATE.gateway.providers.get(provider_id)
    if provider is None or provider.tenant_id != user.tenant_id:
        raise HTTPException(status_code=404, detail="provider not found")
    provider.status = "disabled"
    STATE.gateway.save_provider(provider)
    STATE.tracer.event("provider.disabled", provider_id=provider.id)
    return {"id": provider.id, "status": provider.status}


@app.post("/v1/admin/providers/{provider_id}/test", tags=["gateway-admin"])
def test_provider(provider_id: str, user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    if not {"tenant_admin", "admin"} & set(user.roles):
        raise HTTPException(status_code=403, detail="tenant_admin role required")
    provider = STATE.gateway.providers.get(provider_id)
    if provider is None or provider.tenant_id != user.tenant_id:
        raise HTTPException(status_code=404, detail="provider not found")
    try:
        with STATE.tracer.span("provider.test", provider_id=provider_id,
                               tenant_id=user.tenant_id):
            result = STATE.gateway.test_provider(provider_id)
    except Exception as exc:  # noqa: BLE001 - خطأ غير متوقع، يسجّل ثم يفشل بوضوح
        code = getattr(exc, "code", type(exc).__name__).upper()
        STATE.ledger.append(action=f"provider.test.error:{code}", tenant_id=user.tenant_id,
                            provider_id=provider_id,
                            payload_digest=STATE._audit_fields({"reason": str(exc)})["payload_digest"])
        raise HTTPException(status_code=502, detail={
            "code": "PROVIDER_TEST_FAILED", "message": f"فشل اختبار المزوّد: {type(exc).__name__}"
        }) from exc
    STATE.tracer.event("provider.test.done", provider_id=provider_id, tenant_id=user.tenant_id,
                       ok=bool(result.get("ok")), models=result.get("models") or [],
                       error=result.get("error"), latency_ms=result.get("latency_ms", 0))
    if not result.get("ok"):
        code = str(result.get("error_code") or "PROVIDER_TEST_FAILED")
        status = 403 if code in {"EGRESS_MODE_BLOCKED", "TENANT_TIER_BLOCKED", "TENANT_NOT_FOUND"} else (
            422 if code == "SSRF_BLOCKED" else 502)
        raise HTTPException(status_code=status, detail={
            "code": code, "message": result.get("error") or "فشل اختبار HTTP للمزوّد"})
    return result


@app.get("/v1/admin/budget", tags=["gateway-admin"])
def budget(user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    if not {"tenant_admin", "admin", "auditor"} & set(user.roles):
        raise HTTPException(status_code=403, detail="admin or auditor role required")
    from datetime import datetime, timezone
    return {"month": datetime.now(timezone.utc).strftime("%Y-%m"),
            **STATE.gateway.budget_status(user.tenant_id)}


# ------------------------------- RAG -------------------------------------
@app.post("/v1/search", tags=["rag"])
def search(body: dict[str, Any], user: CurrentUser = Depends(current_user)) -> list[dict[str, Any]]:
    _enforce_no_auditor_content(user, "/v1/search")
    try:
        hits = STATE.rag.search(
            str(body.get("query", "")), ctx=user.acl_ctx, policies=STATE.policies_for(user.tenant_id),
            top_k=int(body.get("top_k", 8)),
            use_rerank=body.get("use_rerank"),
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail={
            "code": getattr(exc, "code", "RETRIEVAL_FAILED"),
            "message": f"فشل البحث في المستندات: {type(exc).__name__}"}) from exc
    return [{
        "chunk_id": h.chunk_id, "document_id": h.document_id, "filename": h.filename,
        "page": h.page, "section_path": h.section_path, "snippet": h.snippet,
        "acl_tags": list(h.acl_tags),
        "score": round(h.score, 4), "dense_score": round(h.dense_score, 4),
        "sparse_score": round(h.sparse_score, 4), "rerank_score": h.rerank_score,
    } for h in hits]


# ------------------------------- Chat & History --------------------------
def _prepare_conversation_turn(
    user: CurrentUser,
    message: str,
    requested_conversation_id: str | None,
) -> str:
    try:
        conv_id = STATE.pg.conversations.ensure_conversation(
            user.tenant_id,
            user.user_id or "unknown",
            conversation_id=requested_conversation_id,
            title=message[:120],
        )
        STATE.pg.conversations.append_message(
            conv_id,
            user.tenant_id,
            user.user_id or "unknown",
            role="user",
            content=message,
        )
        return conv_id
    except LookupError as exc:
        raise HTTPException(status_code=404, detail={
            "code": "CONVERSATION_NOT_FOUND",
            "message": str(exc),
        }) from exc


def _record_agent_event(
    *,
    ev: AgentEvent,
    conv_id: str,
    user: CurrentUser,
    citations: list[dict[str, Any]],
) -> AgentEvent:
    """Persist tool results and verified assistant answers; never persist blocked answers."""
    if ev.type == "citation":
        citations.append(dict(ev.data))
        return ev
    if ev.type == "tool_result":
        STATE.pg.conversations.append_message(
            conv_id,
            user.tenant_id,
            user.user_id or "unknown",
            role="tool",
            content=json.dumps(ev.data, ensure_ascii=False),
            tool_calls=[dict(ev.data)],
        )
        return ev
    if ev.type == "done":
        saved = STATE.pg.conversations.append_message(
            conv_id,
            user.tenant_id,
            user.user_id or "unknown",
            role="assistant",
            content=str(ev.data.get("answer") or ""),
            citations=citations,
            model_used=ev.data.get("model_used"),
            provider_id=_provider_id_for_slug(ev.data.get("provider"), user.tenant_id),
            cost_egp=float(ev.data.get("cost_egp") or 0.0),
            latency_ms=ev.data.get("elapsed_ms"),
        )
        enriched = {
            **ev.data,
            "conversation_id": conv_id,
            "message_id": saved["id"],
            "content_sha256": saved["content_sha256"],
        }
        return AgentEvent("done", enriched)
    return ev


@app.get("/v1/conversations", tags=["chat"])
def list_conversations(limit: int = 50, user: CurrentUser = Depends(current_user)) -> list[dict[str, Any]]:
    _enforce_no_auditor_content(user, "/v1/conversations")
    return STATE.pg.conversations.list_conversations(
        user.tenant_id, user.user_id or "unknown", limit=limit,
    )


@app.get("/v1/conversations/{conversation_id}", tags=["chat"])
def get_conversation_detail(
    conversation_id: str,
    user: CurrentUser = Depends(current_user),
) -> dict[str, Any]:
    _enforce_no_auditor_content(user, "/v1/conversations/{id}")
    conv = STATE.pg.conversations.get_conversation(
        conversation_id, user.tenant_id, user.user_id or "unknown",
    )
    if conv is None:
        raise HTTPException(status_code=404, detail={
            "code": "CONVERSATION_NOT_FOUND",
            "message": "المحادثة غير موجودة أو غير مصرح بالوصول إليها.",
        })
    return conv


@app.post("/v1/chat", tags=["chat"])
async def chat_sync(body: dict[str, Any], user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    """مسار المحادثة غير المتدفق مع حفظ كامل في جدولي conversations وmessages."""
    _enforce_no_auditor_content(user, "/v1/chat")
    message = str(body.get("message", "")).strip()
    if not message:
        raise HTTPException(status_code=422, detail="message is required")
    try:
        tier = STATE.gateway.resolve_chat_tier(user.tenant_id, body.get("requested_tier")).label
    except PolicyViolation as exc:
        STATE.ledger.append(
            action="route.denied", tenant_id=user.tenant_id,
            sovereignty_tier=exc.requested_tier.label,
            payload_digest=STATE._audit_fields({"code": exc.code})["payload_digest"])
        raise HTTPException(status_code=403, detail={"code": exc.code,
                                                     "message": "رُفض الطلب وفق سياسة السيادة."}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"code": "INVALID_POLICY",
                                                    "message": "مستوى السيادة المطلوب غير صالح."}) from exc

    conv_id = await asyncio.to_thread(
        _prepare_conversation_turn, user, message, body.get("conversation_id"),
    )
    policies = await asyncio.to_thread(STATE.policies_for, user.tenant_id)

    def _run_turn() -> tuple[dict[str, Any] | None, dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]]]:
        citations: list[dict[str, Any]] = []
        tools: list[dict[str, Any]] = []
        done_data: dict[str, Any] | None = None
        err_data: dict[str, Any] | None = None
        with STATE.tracer.span("chat.request", tenant_id=user.tenant_id, requested_tier=tier):
            for ev in STATE.agent.run(
                message=message, ctx=user.acl_ctx, policies=policies,
                tenant_id=user.tenant_id, requested_tier=tier,
            ):
                processed = _record_agent_event(ev=ev, conv_id=conv_id, user=user, citations=citations)
                if processed.type == "tool_result":
                    tools.append(dict(processed.data))
                elif processed.type == "done":
                    done_data = dict(processed.data)
                elif processed.type == "error":
                    err_data = dict(processed.data)
        return done_data, err_data, citations, tools

    try:
        done_data, err_data, citations, tools = await asyncio.to_thread(_run_turn)
    except Exception as exc:  # noqa: BLE001
        STATE.ledger.append(
            action=f"chat.request.error:{type(exc).__name__}",
            tenant_id=user.tenant_id,
            payload_digest=STATE._audit_fields({"reason": str(exc)})["payload_digest"],
        )
        raise HTTPException(status_code=502, detail={
            "code": "CHAT_FAILED",
            "message": "تعذّر إكمال طلب المحادثة الآن؛ حاول مرة أخرى لاحقاً.",
        }) from exc

    if err_data is not None:
        code = str(err_data.get("code") or "CHAT_FAILED")
        status_code = 429 if code in {"BUDGET_EXCEEDED", "UPSTREAM_RATE_LIMITED"} else (
            504 if code == "UPSTREAM_TIMEOUT" else (
                403 if code in {"EGRESS_MODE_BLOCKED", "TENANT_TIER_BLOCKED", "OUT_OF_SCOPE"} else (
                    400 if code == "CALC_REJECTED" else 422
                )
            )
        )
        raise HTTPException(status_code=status_code, detail={
            "code": code,
            "message": str(err_data.get("message") or "تعذّر إكمال طلب المحادثة."),
            "conversation_id": conv_id,
        })
    if done_data is None:
        raise HTTPException(status_code=502, detail={
            "code": "CHAT_FAILED", "message": "لم يُرجع الوكيل إجابة صالحة."})
    return {
        **done_data,
        "conversation_id": conv_id,
        "citations_list": citations,
        "tool_results": tools,
    }


@app.post("/v1/chat/stream", tags=["chat"])
async def chat_stream(body: dict[str, Any], user: CurrentUser = Depends(current_user)) -> StreamingResponse:
    _enforce_no_auditor_content(user, "/v1/chat/stream")
    message = str(body.get("message", "")).strip()
    if not message:
        raise HTTPException(status_code=422, detail="message is required")
    try:
        requested = body.get("requested_tier")
        tier = STATE.gateway.resolve_chat_tier(user.tenant_id, requested).label
    except PolicyViolation as exc:
        STATE.ledger.append(
            action="route.denied", tenant_id=user.tenant_id,
            sovereignty_tier=exc.requested_tier.label,
            payload_digest=STATE._audit_fields({"code": exc.code})["payload_digest"])
        raise HTTPException(status_code=403, detail={"code": exc.code,
                                                     "message": "رُفض الطلب وفق سياسة السيادة."}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"code": "INVALID_POLICY",
                                                    "message": "مستوى السيادة المطلوب غير صالح."}) from exc

    conv_id = await asyncio.to_thread(
        _prepare_conversation_turn, user, message, body.get("conversation_id"),
    )
    policies = await asyncio.to_thread(STATE.policies_for, user.tenant_id)
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[AgentEvent | None] = asyncio.Queue()
    stop_event = threading.Event()
    _sentinel = None

    def produce() -> None:
        citations: list[dict[str, Any]] = []
        try:
            with STATE.tracer.span("chat.request", tenant_id=user.tenant_id,
                                   requested_tier=tier):
                gen = STATE.agent.run(
                    message=message, ctx=user.acl_ctx, policies=policies,
                    tenant_id=user.tenant_id, requested_tier=tier,
                )
                try:
                    for ev in gen:
                        if stop_event.is_set():
                            break
                        processed = _record_agent_event(
                            ev=ev, conv_id=conv_id, user=user, citations=citations,
                        )
                        loop.call_soon_threadsafe(queue.put_nowait, processed)
                finally:
                    close = getattr(gen, "close", None)
                    if callable(close):
                        close()
        except ValueError as exc:
            loop.call_soon_threadsafe(
                queue.put_nowait,
                AgentEvent("error", {"code": "INVALID_POLICY", "message": str(exc)}),
            )
        except Exception as exc:  # noqa: BLE001 - لا نحوّل فشل قاعدة/بوابة إلى نجاح SSE
            STATE.ledger.append(
                action=f"chat.request.error:{type(exc).__name__}",
                tenant_id=user.tenant_id,
                payload_digest=STATE._audit_fields({"reason": str(exc)})["payload_digest"],
            )
            loop.call_soon_threadsafe(
                queue.put_nowait,
                AgentEvent("error", {
                    "code": "CHAT_FAILED",
                    "message": "تعذّر إكمال طلب المحادثة الآن؛ حاول مرة أخرى لاحقاً.",
                }),
            )
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, _sentinel)

    worker = threading.Thread(target=produce, name="sse-chat-producer", daemon=True)
    worker.start()

    async def event_stream() -> AsyncIterator[str]:
        heartbeat_interval = max(0.05, SSE_HEARTBEAT_SECONDS)
        try:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=heartbeat_interval)
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"
                    continue
                if item is None:
                    break
                yield f"event: {item.type}\ndata: {json.dumps(item.data, ensure_ascii=False)}\n\n"
        finally:
            stop_event.set()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
    )


class CalcBody(BaseModel):
    expression: str = Field(max_length=2000)
    precision: int = 2


@app.post("/v1/tools/calc", tags=["chat"])
def calc(body: CalcBody, user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    from agents.graph import format_calc_error_ar

    try:
        return calculate(body.expression, body.precision).as_dict()
    except CalcError as exc:
        raise HTTPException(status_code=400, detail={
            "code": "CALC_REJECTED",
            "message": format_calc_error_ar(exc),
        }) from exc


# ---------------------- رفع المستندات (WP-7) -----------------------------
@app.get("/v1/documents", tags=["documents"])
def list_documents(user: CurrentUser = Depends(current_user)) -> list[dict[str, Any]]:
    """Return document metadata only (never chunk text/snippets).

    * `auditor` and unrestricted `tenant_admin`/`admin` see all tenant document metadata
      (including quarantined/failed/superseded) without any chunk text.
    * Department users see only active, indexed documents allowed by their ACL.
    """
    if STATE.storage_backend != "postgres":
        raise HTTPException(status_code=503, detail="document listing requires PostgreSQL")

    policies = STATE.policies_for(user.tenant_id)
    role_set = set(user.roles)
    is_meta_oversight = (user.dept_id is None and bool(role_set & {"auditor", "tenant_admin", "admin"}))

    if is_meta_oversight:
        with STATE.pg.factory.connection() as conn, conn.cursor() as cur:
            cur.execute("""
                SELECT d.id, d.filename, d.mime_type, d.pages, d.status, d.error,
                       d.pii_redacted, d.created_at, d.effective_date, d.lifecycle,
                       d.ocr_used, d.ocr_confidence, d.ocr_engine, d.quality_warnings,
                       COUNT(DISTINCT c.id)::int AS chunks,
                       COALESCE(
                           array_agg(DISTINCT doc_tag.tag ORDER BY doc_tag.tag)
                               FILTER (WHERE doc_tag.tag IS NOT NULL),
                           ARRAY[col.resource_tag]::text[]
                       ) AS acl_tags
                FROM documents d
                LEFT JOIN collections col ON col.id = d.collection_id
                LEFT JOIN chunks c ON c.document_id = d.id AND c.tenant_id = d.tenant_id
                LEFT JOIN LATERAL unnest(c.acl_tags) AS doc_tag(tag) ON TRUE
                WHERE d.tenant_id = %s
                GROUP BY d.id, col.resource_tag
                ORDER BY d.created_at DESC, d.filename
            """, (user.tenant_id,))
            rows = cur.fetchall()
    else:
        acl = build_filter(user.acl_ctx, policies)
        if not acl.allowed_tags:
            return []
        with STATE.pg.factory.connection() as conn, conn.cursor() as cur:
            cur.execute("""
                SELECT d.id, d.filename, d.mime_type, d.pages, d.status, d.error,
                       d.pii_redacted, d.created_at, d.effective_date, d.lifecycle,
                       d.ocr_used, d.ocr_confidence, d.ocr_engine, d.quality_warnings,
                       COUNT(DISTINCT c.id)::int AS chunks,
                       array_agg(DISTINCT doc_tag.tag ORDER BY doc_tag.tag) AS acl_tags
                FROM documents d
                JOIN chunks c ON c.document_id = d.id AND c.tenant_id = d.tenant_id
                CROSS JOIN LATERAL unnest(c.acl_tags) AS doc_tag(tag)
                WHERE d.tenant_id = %s AND d.status = 'indexed' AND d.lifecycle = 'active'
                  AND (d.effective_date IS NULL OR d.effective_date <= CURRENT_DATE)
                  AND c.acl_tags && %s::text[]
                GROUP BY d.id
                ORDER BY d.created_at DESC, d.filename
            """, (user.tenant_id, acl.allowed_tags))
            rows = cur.fetchall()

    tag_departments = {
        policy.resource_tag: policy.dept_id.removeprefix("dept-")
        for policy in policies
        if policy.dept_id and policy.dept_id.startswith("dept-")
    }
    documents: list[dict[str, Any]] = []
    for row in rows:
        raw_warnings = row.get("quality_warnings")
        warnings = list(raw_warnings) if isinstance(raw_warnings, list) else []
        raw_tags = [t for t in (row.get("acl_tags") or []) if t]
        documents.append({
            "id": STATE.pg.rag.external_id(row["id"], user.tenant_id),
            "filename": row["filename"], "mime_type": row["mime_type"],
            "pages": row["pages"], "status": row["status"],
            "error": row.get("error"),
            "pii_redacted": bool(row["pii_redacted"]),
            "ocr_used": bool(row.get("ocr_used", False)),
            "ocr_confidence": (
                None if row.get("ocr_confidence") is None else float(row["ocr_confidence"])
            ),
            "ocr_engine": row.get("ocr_engine"),
            "warnings": warnings,
            "created_at": row["created_at"].isoformat(),
            "effective_date": str(row["effective_date"]) if row["effective_date"] else None,
            "lifecycle": row["lifecycle"], "chunks": int(row["chunks"] or 0),
            "departments": sorted({tag_departments[tag] for tag in raw_tags
                                    if tag in tag_departments}),
        })
    return documents


@app.post("/v1/documents", tags=["documents"], status_code=201)
async def upload_document(
    file: UploadFile = File(...),
    acl_tags: list[str] = Form(default=[]),
    tags: list[str] = Form(default=[]),
    effective_date: str = Form(""),
    status_: str = Form("active", alias="status"),
    user: CurrentUser = Depends(current_user),
) -> dict[str, Any]:
    """رفع وفهرسة على CPU: PDF نصي / DOCX / XLSX / XLS / CSV / TSV / TXT / MD — بتحليل واحد ووسوم ACL وحوكمة إصدار."""
    from datetime import date as _date

    from rag.ingest_api import (
        MAX_UPLOAD_MB,
        IngestRejected,
        _assert_pdf_header,
        extract,
        extracted_to_parsed,
        validate_upload_header,
    )
    from rag.parsers import TextPdfParser

    if status_ not in ("active", "superseded"):
        raise HTTPException(status_code=400, detail={"code": "BAD_STATUS",
                                                    "message": "status must be active|superseded"})
    from rag.acl import (ACLTagValidationError, normalize_department_codes,
                         resource_tags_for_departments)

    try:
        departments = normalize_department_codes([*acl_tags, *tags])
        policies = STATE.policies_for(user.tenant_id)
        resource_tags = resource_tags_for_departments(departments, policies)
    except ACLTagValidationError as exc:
        raise HTTPException(status_code=exc.status_code,
                            detail={"code": exc.code, "message": str(exc)}) from exc

    # Publishing scope is independent from read ACLs; a publication never expands
    # the uploader's own retrieval tags.
    from rag.acl import can_publish_departments

    if not can_publish_departments(
            departments, roles=user.roles, dept_id=user.dept_id,
            upload_department_codes=user.upload_department_codes):
        raise HTTPException(status_code=403, detail={
            "code": "ACL_ESCALATION", "message": "لا تملك صلاحية وسم المستند بهذه الأقسام"})

    payload = await file.read(MAX_UPLOAD_MB * 1024 * 1024 + 1)
    if len(payload) > MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(status_code=400, detail={
            "code": "FILE_TOO_LARGE", "message": f"حجم الملف يتجاوز الحد المسموح ({MAX_UPLOAD_MB} ميجابايت)"})
    filename = file.filename or "ملف"
    content_type = file.content_type or ""
    extracted_warnings: list[str] = []
    parsed_doc = None
    try:
        ext = validate_upload_header(payload, filename, mime_type=content_type)
        if ext == "pdf":
            import io as _io
            from pypdf import PdfReader
            from pypdf.errors import FileNotDecryptedError

            _assert_pdf_header(payload)
            try:
                reader = PdfReader(_io.BytesIO(payload))
                if reader.is_encrypted and reader.decrypt("") == 0:
                    raise IngestRejected("ملف PDF مشفّر بكلمة مرور — أزل الحماية ثم أعد الرفع")
            except IngestRejected:
                raise
            except FileNotDecryptedError as exc:
                raise IngestRejected("ملف PDF مشفّر بكلمة مرور — أزل الحماية ثم أعد الرفع") from exc
            except Exception as exc:  # noqa: BLE001
                raise IngestRejected(f"تعذّر قراءة PDF: {type(exc).__name__}") from exc
            # Parse PDF once with OCR backend wired so scanned/hybrid PDFs never trigger a second PdfReader pass.
            parsed_doc = TextPdfParser(ocr=getattr(STATE.rag, "ocr", None)).parse(
                payload, filename, content_type or "application/pdf", tenant_id=user.tenant_id
            )
            extracted_warnings = list(parsed_doc.warnings or [])
            total_chars = sum(len(p.text) for p in parsed_doc.pages)
            ocr_obj = getattr(STATE.rag, "ocr", None)
            ocr_avail = bool(
                ocr_obj is not None and (
                    ocr_obj.available_for(user.tenant_id)
                    if callable(getattr(ocr_obj, "available_for", None))
                    else getattr(ocr_obj, "available", False)
                )
            )
            if total_chars < 40 and not ocr_avail:
                raise IngestRejected(
                    f"لا يوجد نص كافٍ في الملف ({total_chars} حرفاً) — قد يكون مصوّراً أو محمياً؛ راجع الملف قبل الرفع"
                )
        else:
            extracted = extract(
                payload, filename, mime_type=content_type,
                ocr=getattr(STATE.rag, "ocr", None), tenant_id=user.tenant_id,
            )
            extracted_warnings = list(extracted.warnings)
            parsed_doc = extracted_to_parsed(extracted, mime_type=content_type)
    except IngestRejected as exc:
        raise HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)}) from exc

    effective = None
    if effective_date:
        try:
            effective = _date.fromisoformat(effective_date)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail={
                "code": "BAD_DATE", "message": "effective_date يجب أن تكون YYYY-MM-DD"}) from exc

    def _raise_ingest_failure(code: str, exc: Exception, status_code: int, message: str,
                              failure_code: str | None = None,
                              audit_reason: str | None = None) -> NoReturn:
        action = f"document.ingest.failed:{code}"
        if failure_code:
            action = f"{action}:{failure_code}"
        fields = STATE._audit_fields({
            "action": action, "tenant_id": user.tenant_id,
            "filename": filename,
            "reason": audit_reason or failure_code or type(exc).__name__,
        })
        STATE.ledger.append(**fields)
        raise HTTPException(status_code=status_code, detail={"code": code, "message": message}) from exc

    from httpx import HTTPError
    from rag.pg_store import EmbeddingModelMismatch, format_embedding_mismatch

    try:
        rec = STATE.rag.ingest(
            payload,
            filename=filename,
            tenant_id=user.tenant_id,
            acl_tags=resource_tags,
            parsed_doc=parsed_doc,
        )
    except PolicyViolation as exc:
        code = exc.code
        status_code = 429 if code == "BUDGET_EXCEEDED" else 503
        messages = {
            "NO_ELIGIBLE_PROVIDER": "لا يوجد مزوّد تضمين فعلي ومسموح به لفهرسة المستند.",
            "EGRESS_MODE_BLOCKED": "سياسة الخروج تمنع مزوّد التضمين المطلوب.",
            "TENANT_TIER_BLOCKED": "مستوى مزوّد التضمين يتجاوز حد سيادة المستأجر.",
            "TENANT_NOT_FOUND": "المستأجر غير موجود أو غير مفعّل.",
            "BUDGET_EXCEEDED": "تجاوزت تكلفة التضمين الميزانية الشهرية.",
        }
        _raise_ingest_failure(code, exc, status_code,
                              messages.get(code, f"رُفض تضمين المستند وفق السياسة ({code})."))
    except EmbeddingModelMismatch as exc:
        mismatch_msg, mismatch_reason = format_embedding_mismatch(exc)
        logger.warning("EMBEDDING_MODEL_MISMATCH endpoint=/v1/documents %s", mismatch_reason)
        _raise_ingest_failure(exc.code, exc, 409, mismatch_msg, audit_reason=mismatch_reason)
    except (HTTPError, OSError) as exc:
        failure_code = provider_failure_code(exc)
        if failure_code.startswith("HTTP_"):
            message = f"أعاد مزوّد التضمين حالة {failure_code.replace('_', ' ')}؛ لم يُفهرس المستند."
        elif failure_code == "TIMEOUT":
            message = "انتهت مهلة الاتصال بمزوّد التضمين؛ لم يُفهرس المستند."
        elif failure_code == "CONNECT_ERROR":
            message = "تعذر إنشاء اتصال بمزوّد التضمين؛ لم يُفهرس المستند."
        else:
            message = f"تعذر الاتصال بمزوّد التضمين ({failure_code})؛ لم يُفهرس المستند."
        _raise_ingest_failure("EMBEDDING_PROVIDER_HTTP_ERROR", exc, 502, message,
                              failure_code=failure_code)
    except ValueError as exc:
        _raise_ingest_failure("EMBEDDING_PROVIDER_INVALID_RESPONSE", exc, 502,
                              "أعاد مزوّد التضمين استجابة غير صالحة؛ لم يُفهرس المستند.")
    if getattr(rec, "status", "") != "indexed":
        status_val = getattr(rec, "status", "failed")
        if status_val == "quarantined":
            STATE.ledger.append(**STATE._audit_fields({
                "action": "document.quarantined", "tenant_id": user.tenant_id,
                "filename": file.filename or "ملف",
                "reason": getattr(rec, "error", "ocr_unavailable"),
            }))
        raise HTTPException(status_code=400, detail={
            "code": "DOCUMENT_QUARANTINED" if status_val == "quarantined" else "INGEST_FAILED",
            "message": getattr(rec, "error", "فشل غير معروف")})

    doc_id = str(rec.id)
    all_warnings = list(dict.fromkeys([*extracted_warnings, *(getattr(rec, "warnings", None) or [])]))
    if getattr(rec, "ocr_used", False):
        STATE.ledger.append(**STATE._audit_fields({
            "action": "document.ocr.used", "tenant_id": user.tenant_id,
            "doc_ids": (doc_id,), "filename": file.filename or "ملف",
            "ocr_engine": getattr(rec, "ocr_engine", None),
            "ocr_confidence": getattr(rec, "ocr_confidence", None),
        }))
        if any("تحذير جودة OCR" in w for w in all_warnings):
            STATE.ledger.append(**STATE._audit_fields({
                "action": "document.ocr.low_confidence", "tenant_id": user.tenant_id,
                "doc_ids": (doc_id,), "filename": file.filename or "ملف",
                "ocr_confidence": getattr(rec, "ocr_confidence", None),
            }))
    if STATE.storage_backend == "postgres":
        with STATE.pg.factory.transaction() as conn, conn.cursor() as cur:
            cur.execute("UPDATE documents SET effective_date = %s, lifecycle = %s "
                        "WHERE id = %s AND tenant_id = %s",
                        (effective, status_, doc_id, user.tenant_id))
    return {"document_id": STATE.pg.rag.external_id(doc_id, user.tenant_id),
            "filename": file.filename, "status": "indexed", "chunks": rec.chunks,
            "pages": getattr(rec, "pages", 1), "departments": departments,
            "acl_tags": resource_tags,
            "ocr_used": bool(getattr(rec, "ocr_used", False)),
            "ocr_confidence": getattr(rec, "ocr_confidence", None),
            "ocr_engine": getattr(rec, "ocr_engine", None),
            "effective_date": str(effective) if effective else None,
            "lifecycle": status_, "warnings": all_warnings}


def _resolve_doc_uuid(document_id: str, tenant_id: str) -> str:
    import uuid as _uuid

    internal = STATE.pg.rag.internal_id(document_id, tenant_id)
    try:
        return str(_uuid.UUID(str(internal)))
    except (ValueError, AttributeError, TypeError) as exc:
        raise HTTPException(status_code=404, detail="document not found") from exc


@app.post("/v1/documents/{document_id}/supersede", tags=["documents"])
def supersede_document(document_id: str, user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    """WP-7.2: أرشفة إصدار قديم — يُستبعد من الاسترجاع الافتراضي فوراً."""
    if not {"tenant_admin", "admin"} & set(user.roles):
        raise HTTPException(status_code=403, detail="admin role required")
    if STATE.storage_backend != "postgres":
        raise HTTPException(status_code=503, detail="document governance requires PostgreSQL")
    internal = _resolve_doc_uuid(document_id, user.tenant_id)
    with STATE.pg.factory.transaction() as conn, conn.cursor() as cur:
        cur.execute("UPDATE documents SET lifecycle = 'superseded' WHERE id = %s AND tenant_id = %s",
                    (internal, user.tenant_id))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="document not found")
    STATE.ledger.append(**STATE._audit_fields({
        "action": "document.superseded", "tenant_id": user.tenant_id,
        "user_id": user.user_id, "doc_ids": (internal,),
    }))
    return {"document_id": document_id, "lifecycle": "superseded"}


@app.delete("/v1/documents/{document_id}", tags=["documents"])
def delete_document(document_id: str, user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    """WP-7 (AC-P3-14): حذف مستند ومقاطعه مع تسجيل تدقيق (tenant_admin فقط، محظور على auditor)."""
    if not {"tenant_admin", "admin"} & set(user.roles):
        raise HTTPException(status_code=403, detail="admin role required")
    if STATE.storage_backend != "postgres":
        raise HTTPException(status_code=503, detail="document governance requires PostgreSQL")
    internal = _resolve_doc_uuid(document_id, user.tenant_id)
    with STATE.pg.factory.transaction() as conn, conn.cursor() as cur:
        cur.execute("SELECT filename FROM documents WHERE id = %s AND tenant_id = %s",
                    (internal, user.tenant_id))
        doc = cur.fetchone()
        if doc is None:
            raise HTTPException(status_code=404, detail="document not found")
        cur.execute("DELETE FROM documents WHERE id = %s AND tenant_id = %s",
                    (internal, user.tenant_id))
    STATE.pg.rag.aliases.pop((user.tenant_id, str(document_id)), None)
    STATE.pg.rag.reverse_aliases.pop((user.tenant_id, str(internal)), None)
    STATE.ledger.append(**STATE._audit_fields({
        "action": "document.deleted", "tenant_id": user.tenant_id,
        "user_id": user.user_id, "doc_ids": (internal,), "filename": doc["filename"],
    }))
    return {"document_id": document_id, "deleted": True}


@app.post("/v1/documents/{document_id}/reindex", tags=["documents"])
def reindex_document(document_id: str, user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    """WP-7 (AC-P3-14): إعادة تضمين وفهرسة مقاطع المستند القائمة داخل المجموعة نفسها."""
    if not {"tenant_admin", "admin"} & set(user.roles):
        raise HTTPException(status_code=403, detail="admin role required")
    if STATE.storage_backend != "postgres":
        raise HTTPException(status_code=503, detail="document governance requires PostgreSQL")
    internal = _resolve_doc_uuid(document_id, user.tenant_id)
    with STATE.pg.factory.connection() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT d.id, d.filename, d.collection_id, d.status,
                   col.embedding_model_id, col.embedding_dim
              FROM documents d
              JOIN collections col ON col.id = d.collection_id
             WHERE d.id = %s AND d.tenant_id = %s""", (internal, user.tenant_id))
        doc = cur.fetchone()
        if doc is None:
            raise HTTPException(status_code=404, detail="document not found")
        cur.execute("""
            SELECT ordinal, page, section_path, content, acl_tags
              FROM chunks
             WHERE document_id = %s AND tenant_id = %s
             ORDER BY ordinal ASC""", (internal, user.tenant_id))
        chunk_rows = cur.fetchall()
    if not chunk_rows:
        raise HTTPException(status_code=409, detail={
            "code": "REINDEX_REQUIRES_SOURCE_FILE",
            "message": "المستند لا يحتوي مقاطع نصية قابلة لإعادة الفهرسة؛ يرجى إعادة رفع الملف الأصلي.",
        })

    from rag.arabic_normalize import embedding_text
    from rag.pg_store import EmbeddingModelMismatch, IndexSpec, format_embedding_mismatch
    from rag.ports import Chunk

    embedder = STATE.pg.rag._require_embedder()
    spec = IndexSpec(
        collection_id=str(doc["collection_id"]),
        embedding_model_id=str(doc["embedding_model_id"]),
        embedding_dim=int(doc["embedding_dim"]),
    )
    try:
        spec.assert_matches(embedder.model_id, embedder.dim)
        vectors = embedder.embed_documents(
            [embedding_text(r["content"]) for r in chunk_rows], tenant_id=user.tenant_id,
        )
    except EmbeddingModelMismatch as exc:
        mismatch_msg, mismatch_reason = format_embedding_mismatch(exc)
        logger.warning("EMBEDDING_MODEL_MISMATCH endpoint=/v1/documents/reindex %s", mismatch_reason)
        raise HTTPException(status_code=409, detail={
            "code": exc.code,
            "message": mismatch_msg,
        }) from exc
    if len(vectors) != len(chunk_rows):
        raise HTTPException(status_code=502, detail={
            "code": "EMBEDDING_PROVIDER_INVALID_RESPONSE",
            "message": "عدد المتجهات المُعادة لا يطابق عدد المقاطع.",
        })
    rows = [
        Chunk(
            ordinal=int(r["ordinal"]), content=str(r["content"]),
            page=r["page"], section_path=r["section_path"],
            acl_tags=tuple(r["acl_tags"] or ()),
            embedding_model_id=embedder.model_id, embedding=vec,
        )
        for r, vec in zip(chunk_rows, vectors, strict=True)
    ]
    STATE.pg.rag.store.upsert(
        rows, tenant_id=user.tenant_id, document_id=internal,
        filename=str(doc["filename"]), collection=spec,
    )
    STATE.pg.rag.docs.set_document_status(internal, "indexed")
    STATE.ledger.append(**STATE._audit_fields({
        "action": "document.reindexed", "tenant_id": user.tenant_id,
        "user_id": user.user_id, "doc_ids": (internal,), "chunks": len(rows),
    }))
    return {"document_id": document_id, "status": "indexed", "chunks": len(rows)}


# --------------------------- HITL (WP-3) ---------------------------------
class HitlRequestBody(BaseModel):
    tool: str = Field(min_length=1, max_length=64)
    arguments: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""


class HitlDecisionBody(BaseModel):
    note: str = ""


@app.post("/v1/hitl/requests", tags=["hitl"], status_code=201)
async def hitl_create(body: HitlRequestBody, user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    """إنشاء طلب موافقة بشرية لأي أداة ذات أثر خارجي."""
    req = await asyncio.to_thread(
        STATE.hitl.request, tool=body.tool, arguments=body.arguments,
        requested_by=user.user_id or "unknown",
        tenant_id=user.tenant_id, reason=body.reason,
    )
    return req.public()


@app.get("/v1/hitl/requests", tags=["hitl"])
async def hitl_list(user: CurrentUser = Depends(current_user)) -> list[dict[str, Any]]:
    rows = await asyncio.to_thread(STATE.hitl.pending, tenant_id=user.tenant_id)
    return [r.public() for r in rows]


@app.post("/v1/hitl/requests/{request_id}/approve", tags=["hitl"])
async def hitl_approve(request_id: str, body: HitlDecisionBody,
                       user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    if not {"tenant_admin", "admin"} & set(user.roles):
        raise HTTPException(status_code=403, detail="approver role required")
    try:
        req = await asyncio.to_thread(STATE.hitl.get, request_id)
        if req.tenant_id != user.tenant_id:
            raise HTTPException(status_code=404, detail="request not found")
        req = await asyncio.to_thread(
            STATE.hitl.approve, request_id, approver=user.user_id or "unknown", note=body.note)
    except HitlError as exc:
        raise HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)}) from exc
    return req.public()


@app.post("/v1/hitl/requests/{request_id}/reject", tags=["hitl"])
async def hitl_reject(request_id: str, body: HitlDecisionBody,
                      user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    if not {"tenant_admin", "admin"} & set(user.roles):
        raise HTTPException(status_code=403, detail="approver role required")
    try:
        req = await asyncio.to_thread(STATE.hitl.get, request_id)
        if req.tenant_id != user.tenant_id:
            raise HTTPException(status_code=404, detail="request not found")
        req = await asyncio.to_thread(
            STATE.hitl.reject, request_id, approver=user.user_id or "unknown", note=body.note)
    except HitlError as exc:
        raise HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)}) from exc
    return req.public()


# ------------------------ SQL Read-Only (WP-3) ---------------------------
class SqlBody(BaseModel):
    sql: str = Field(min_length=1, max_length=4000)


@app.post("/v1/tools/sql", tags=["chat"])
def sql_readonly(body: SqlBody, user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    """استعلام قراءة فقط على عروض معتمدة (SELECT فقط، LIMIT إجباري، timeout)."""
    if not {"tenant_admin", "admin", "auditor"} & set(user.roles):
        raise HTTPException(status_code=403, detail="admin or auditor role required")
    if STATE.sql_ro is None:
        raise HTTPException(status_code=503, detail="SQL tool requires PostgreSQL backend")
    from agents.tools.sql_ro import SqlRejected

    try:
        result = STATE.sql_ro.run(body.sql, tenant_id=user.tenant_id)
    except SqlRejected as exc:
        # 400 مع السبب — بلا تفاصيل بنية القاعدة
        raise HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)}) from exc
    return {"columns": result.columns, "rows": [list(r) for r in result.rows],
            "truncated": result.truncated, "elapsed_ms": result.elapsed_ms}


# --------------------------- التصدير (WP-3/WP-7) -------------------------
class ExportBody(BaseModel):
    format: str = Field(pattern="^(xlsx|pdf)$")
    title: str = "تقرير موثّق"
    message_id: str | None = None
    answer: str = ""
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    sources: list[dict[str, Any]] = Field(default_factory=list)
    cost_egp: float = 0.0
    hitl_request_id: str | None = None


@app.post("/v1/export", tags=["export"])
async def export_report(body: ExportBody, user: CurrentUser = Depends(current_user)):
    """يُعيد ملفاً حقيقياً (xlsx/pdf) مع ختم سجل التدقيق وبصمة المحتوى المخزّن عند تمرير message_id."""
    _enforce_no_auditor_content(user, "/v1/export")
    from agents.exporters import ExportBundle, export

    if _is_production_env() and not (body.message_id or "").strip():
        raise HTTPException(status_code=422, detail={
            "code": "MESSAGE_ID_REQUIRED",
            "message": "في بيئة الإنتاج يجب تمرير معرّف الرسالة (message_id) المخزّن على الخادم؛ يُرفض تصدير نص حر.",
        })

    answer = body.answer
    columns = body.columns
    rows_data = [tuple(row) for row in body.rows]
    sources = body.sources
    cost_egp = body.cost_egp
    bound_message_id: str | None = None
    content_sha256: str | None = None

    if body.message_id:
        msg = await asyncio.to_thread(
            STATE.pg.conversations.get_message,
            body.message_id, user.tenant_id, user.user_id or "unknown",
        )
        if msg is None:
            raise HTTPException(status_code=404, detail={
                "code": "MESSAGE_NOT_FOUND",
                "message": "الرسالة المطلوبة غير موجودة أو غير مصرح بتصديرها.",
            })
        if msg["role"] != "assistant":
            raise HTTPException(status_code=400, detail={
                "code": "INVALID_EXPORT_MESSAGE",
                "message": "لا يمكن تصدير إلا رسالة إجابة معتمدة من المساعد.",
            })
        # Always trust server-persisted content, citations, cost, and hash — never client text.
        answer = str(msg["content"])
        sources = list(msg.get("citations") or [])
        columns = ["#", "المستند", "الصفحة", "المقطع"]
        rows_data = [
            (i + 1, s.get("filename", ""), s.get("page", ""), s.get("snippet", ""))
            for i, s in enumerate(sources)
        ]
        cost_egp = float(msg.get("cost_egp") or 0.0)
        bound_message_id = str(msg["id"])
        content_sha256 = str(msg["content_sha256"])

    rows = await asyncio.to_thread(STATE.ledger.to_rows, 1, tenant_id=user.tenant_id)
    seq = rows[0].get("seq") if rows else None
    digest = rows[0].get("entry_hash") if rows else None
    bundle = ExportBundle(title=body.title, tenant_id=user.tenant_id,
                          generated_by=user.user_id or "unknown", answer=answer,
                          columns=columns, rows=rows_data,
                          sources=sources,
                          audit_seq=seq, audit_hash=digest, cost_egp=cost_egp,
                          message_id=bound_message_id, content_sha256=content_sha256)

    if _require_export_hitl() and not body.hitl_request_id:
        raise HTTPException(status_code=403, detail={
            "code": "HITL_REQUIRED",
            "message": "التصدير يتطلب موافقة بشرية معتمدة (hitl_request_id)",
        })

    if body.hitl_request_id:
        try:
            req = await asyncio.to_thread(STATE.hitl.get, body.hitl_request_id)
            if req.tenant_id != user.tenant_id or req.tool != "export":
                raise HitlError("طلب الموافقة لا يطابق المستأجر أو أداة التصدير.")
            data, mime, filename = await asyncio.to_thread(
                STATE.hitl.execute,
                body.hitl_request_id,
                runner=lambda _r: export(bundle, body.format, audit=STATE.ledger),
                actor=user.user_id or "unknown",
            )
        except HitlError as exc:
            raise HTTPException(status_code=403, detail={"code": exc.code, "message": str(exc)}) from exc
    else:
        data, mime, filename = await asyncio.to_thread(export, bundle, body.format, audit=STATE.ledger)
    from urllib.parse import quote
    resp_headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
        "X-Audit-Seq": str(seq or ""),
        "X-Audit-Hash": (digest or "")[:32],
    }
    if bound_message_id:
        resp_headers["X-Message-Id"] = bound_message_id
    if content_sha256:
        resp_headers["X-Content-SHA256"] = content_sha256
    return Response(content=data, media_type=mime, headers=resp_headers)


# ------------------------------- Audit -----------------------------------
@app.get("/v1/audit/entries", tags=["audit"])
def audit_entries(limit: int = 100, user: CurrentUser = Depends(current_user)) -> list[dict[str, Any]]:
    if not {"auditor", "tenant_admin"} & set(user.roles):
        raise HTTPException(status_code=403, detail="auditor role required")
    return STATE.ledger.to_rows(min(limit, 1000), tenant_id=user.tenant_id)


@app.get("/v1/audit/verify", tags=["audit"])
def audit_verify(user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    if not {"auditor", "tenant_admin"} & set(user.roles):
        raise HTTPException(status_code=403, detail="auditor role required")
    valid, checked, broken = STATE.ledger.verify(user.tenant_id)
    return {"valid": valid, "entries_checked": checked, "first_broken_seq": broken}


@app.get("/v1/pii/preview", tags=["chat"])
def pii_preview(text: str, user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    """لعرض الفرق بين ما يكتبه الموظف وما يصل للمزوّد فعلياً."""
    from agents.pii import find_pii
    hits = find_pii(text)
    return {"original": text, "sent_to_llm": redact_for_llm(text), "detected": summarize_hits(hits)}
