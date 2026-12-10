"""
backend/app.py  ·  Agent 00 (تجميع) + Agent 02/03/04/05 (ملكية المسارات)
=========================================================================
تطبيق FastAPI واحد يجمّع البوابة والـ RAG والوكيل وسجل التدقيق،
مع ربط كل مكوّن عبر الـ Ports المُعرّفة في عقوده.

التشغيل المحلي (بلا Docker):
    cd backend && uvicorn app:app --port 8000
مع .env للتطوير (بلا مزوّدين حقيقيين) يعمل المزوّد الوهمي `demo` تلقائياً.
"""
from __future__ import annotations

import base64
import json
import os
import socket
from typing import Any, Iterator

from fastapi import (Depends, FastAPI, File, Form, HTTPException, Request,
                     Response, UploadFile)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from agents.graph import AgentEvent, SovereignAgent
from agents.hitl import HitlError, HitlQueue
from agents.pii import redact_for_llm, summarize_hits
from agents.tools.calc import CalcError, calculate
from audit.hash_chain import HashChainedLedger
from gateway.crypto import CryptoConfigError, generate_kek, load_kek
from gateway.engine import Route, SovereignModelGateway
from gateway.policy import PolicyViolation, Tier
from gateway.ssrf import SSRFError
from rag.acl import ACLPolicy, AclContext
from rag.pipeline import ArabicRagPipeline
from auth.oidc import AuthError, OidcValidator, demo_auth_enabled
from pg_state import boot_pg
from rag.ports import HashingEmbedder

DEMO_TENANT = "11111111-1111-1111-1111-111111111111"
DEMO_TENANT_SLUG = "demo-tenant"   # نفس معرّف seed.sql (uuid5) لتطابق طبعات القاعدة

# --------------------------------------------------------------------------
# الحالة (في الإنتاج: Dependency Injection + Postgres repos)
# --------------------------------------------------------------------------
class DemoTransport:
    """مزوّد وهمي حتمي: يجعل المنصة قابلة للتجربة بلا GPU ولا شبكة."""

    def list_models(self, url, api_key, extra_headers):
        return ([{"id": "demo-llm", "capabilities": ["tools", "json"], "context_window": 32768},
                 {"id": "demo-embed", "dim": 64}], 3.0)

    def chat_probe(self, url, api_key, model):
        return {"ok": True, "status": 200, "json": {}}

    def chat(self, url, api_key, payload):
        """مزوّد وهمي يعيد نصاً فارغاً: يُفعّل المُركّب الحتمي (بلا اختراع أرقام)."""
        return {"text": "", "tokens_in": 0, "tokens_out": 0, "latency_ms": 1,
                "model": payload.get("model")}

    def embed(self, url, api_key, model, inputs):
        import hashlib as _h
        vecs = []
        for text in inputs:
            h = _h.sha256(text.encode()).digest()
            vecs.append([(h[i % len(h)] / 255.0) for i in range(1024)])
        return {"vectors": vecs, "tokens": sum(len(t.split()) for t in inputs), "latency_ms": 1,
                "model": model}


class AppState:
    def __init__(self) -> None:
        try:
            kek = load_kek()
        except CryptoConfigError:
            # بيئة تطوير فقط: مفتاح عشوائي في الذاكرة (لا يُحفظ)
            kek = base64.b64decode(generate_kek())
        self.kek = kek
        self.ledger = HashChainedLedger()
        # وضع العرض: نطاقات وهمية تُحل إلى عنوان عام ثابت (بلا شبكة ولا DNS)
        demo_resolver = lambda host, *_a, **_k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ]
        self.gateway = SovereignModelGateway(
            kek, transport=DemoTransport(),
            audit_sink=lambda rec: self.ledger.append(**self._audit_fields(rec)),
            allow_private_hosts=False,
            resolver=demo_resolver,
        )
        self.rag = ArabicRagPipeline(
            collection_tag="demo", embedder=HashingEmbedder(dim=64),
            redact=lambda t: (redact_for_llm(t), None),
        )
        # WP-1: التخزين والتدقيق على PostgreSQL/pgvector إن أمكن (وإلا ذاكرة في التطوير)
        self.storage_backend = "memory"
        self.degraded_reason: str | None = None
        boot = boot_pg(existing_tenant_id=DEMO_TENANT,
                       tenant_slug=DEMO_TENANT_SLUG,
                       tenant_name_ar="شركة القاهرة المالية (عرض)")
        if boot is not None:
            self.pg = boot
            self.ledger = boot.ledger
            self.rag = boot.rag          # استرجاع حقيقي على pgvector (1024 بعداً)
            self.storage_backend = "postgres"
        self.policies = [
            ACLPolicy(resource_tag="hr", allow_roles=("dept_admin", "tenant_admin"), dept_id="dept-hr"),
            ACLPolicy(resource_tag="legal:contracts", allow_roles=("employee", "dept_admin"),
                      dept_id="dept-legal"),
            ACLPolicy(resource_tag="public"),
        ]
        from agents.narrator import GatewayNarrator
        from audit.hash_chain import HashChainedLedger as _L
        self.agent = SovereignAgent(
            gateway=self.gateway, retriever=self.rag, audit=self.ledger,
            narrator=GatewayNarrator(gateway=self.gateway),
        )
        self.hitl = HitlQueue(audit=self.ledger,
                              allow_self_approval=(os.getenv("APP_ENV", "development") != "production"))
        self.sql_ro = None
        if self.storage_backend == "postgres":
            from agents.tools.sql_ro import ReadOnlySql
            try:
                self.sql_ro = ReadOnlySql(
                    self.pg.factory,
                    allowed_views=os.getenv("SQL_RO_VIEWS", "v_documents_public,v_costs_by_day").split(","),
                    max_rows=int(os.getenv("SQL_RO_MAX_ROWS", "200")),
                    timeout_ms=int(os.getenv("SQL_RO_TIMEOUT_MS", "3000")))
            except Exception:  # noqa: BLE001 - التدهور الرشيق
                self.sql_ro = None
        from observability.tracing import Tracer
        self.tracer = Tracer.from_env()
        self.oidc = OidcValidator.from_env()      # None ⇒ وضع تطوير (محظور في الإنتاج)
        self._bootstrap_demo()

    @staticmethod
    def _audit_fields(rec: dict[str, Any]) -> dict[str, Any]:
        allowed = {"action", "tenant_id", "user_id", "provider_id", "model_name",
                   "sovereignty_tier", "doc_ids", "cost_egp", "payload_digest"}
        out = {k: v for k, v in rec.items() if k in allowed}
        out.setdefault("payload_digest", "")
        if not out.get("payload_digest"):
            from audit.hash_chain import payload_digest
            out["payload_digest"] = payload_digest(rec)
        out["doc_ids"] = tuple(out.get("doc_ids") or ())
        return out

    def _bootstrap_demo(self) -> None:
        """يزرع المستندات التجريبية في المتجر الحالي — idempotent في الحالتين."""
        if self.storage_backend == "postgres":
            self._audit_fields = type(self)._audit_fields  # لا تغيير

        demo = self.gateway.register_provider(
            slug="demo-onprem", display_name="Demo On-Prem (Offline)",
            base_url="https://demo.internal/v1", api_key="sk-demo-only-not-a-secret",
            tier=Tier.AIR_GAPPED, tenant_id=DEMO_TENANT, auto_discover=True,
        )
        self.demo_provider_id = demo.id
        self.gateway.set_routes([
            Route("chat_fast", 0, demo.id, "demo-llm", Tier.AIR_GAPPED),
            Route("chat_reasoning", 0, demo.id, "demo-llm", Tier.AIR_GAPPED),
        ])
        self.gateway.set_budget(DEMO_TENANT, 5_000.0)
        self.rag.ingest(
            "المادة 5: لكل موظف 21 يوم إجازة سنوية مدفوعة، وتُحسب بموافقة المدير المباشر.\n"
            "المادة 6: تُمنح إجازة وضع لمدة 90 يوماً وفقاً لقانون العمل المصري.\n".encode(),
            filename="لائحة_الموظفين.txt", tenant_id=DEMO_TENANT, document_id="doc-hr-demo",
            acl_tags=["hr"],
        )
        self.rag.ingest(
            "المادة 9: قيمة عقد التوريد 12,500,000 جنيه، والدفع على ثلاث دفعات.\n"
            "المادة 10: أي نزاع يُحال إلى التحكيم في القاهرة.\n".encode(),
            filename="عقد_التوريد.txt", tenant_id=DEMO_TENANT, document_id="doc-legal-demo",
            acl_tags=["legal:contracts"],
        )


    # -------------------- WP-4: حارس الإقلاع الصارم --------------------
    def startup_guard(self) -> None:
        """يفشل الإقلاع (exit 78) عند تهيئة إنتاج غير آمنة — لا 'تحذير ونكمل'."""
        from security_boot import check_environment, install_log_redaction

        report = check_environment(os.environ)
        install_log_redaction()
        if report.production and not report.ok:
            from security_boot import StartupGuardError
            raise StartupGuardError("; ".join(report.problems))


STATE = AppState()
STATE.startup_guard()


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
        return CurrentUser(tenant_id=ident.tenant_id, dept_id=ident.dept_id,
                           roles=ident.roles, user_id=ident.user_id)

    if not demo_auth_enabled():
        raise HTTPException(status_code=401, detail="authentication is not configured")

    who = request.headers.get("x-demo-user", "hr-admin")
    table = {
        "hr-admin": CurrentUser(tenant_id=DEMO_TENANT, dept_id="dept-hr",
                                roles=("employee", "dept_admin"), user_id="u-hr"),
        "legal-user": CurrentUser(tenant_id=DEMO_TENANT, dept_id="dept-legal",
                                  roles=("employee",), user_id="u-legal"),
        "fin-user": CurrentUser(tenant_id=DEMO_TENANT, dept_id="dept-finance",
                                roles=("employee",), user_id="u-fin"),
        "auditor": CurrentUser(tenant_id=DEMO_TENANT, dept_id=None,
                               roles=("tenant_admin", "auditor"), user_id="u-auditor"),
    }
    if who not in table:
        raise HTTPException(status_code=401, detail="unknown demo user")
    return table[who]


# --------------------------------------------------------------------------
app = FastAPI(
    title="Wosol AI — وصول · Enterprise AI Platform",
    version="1.0.0",
    description="عقود: contracts/openapi.yaml · الضوابط: security/GUARDRAILS.md",
)
def _demo_resolver():
    """محلّل نطاقات وهمي للتطوير: يمنع DNS حقيقي في وضع العرض."""
    return lambda host, *_a, **_k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]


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
    expose_headers=["X-Audit-Seq", "X-Audit-Hash", "Content-Disposition"],
)


# ------------------------------ الواجهة ---------------------------------
WEB_DIR = os.path.join(os.path.dirname(__file__), "web")


@app.get("/", include_in_schema=False)
def workspace_ui() -> FileResponse:
    """واجهة مساحة العمل (Vanilla RTL) — تُقدَّم من نفس الأصل فلا حاجة لـ CORS."""
    return FileResponse(os.path.join(WEB_DIR, "index.html"), media_type="text/html; charset=utf-8")


@app.get("/healthz", tags=["health"])
def healthz() -> dict[str, Any]:
    return {"status": "ok", "version": app.version,
            "egress_mode": os.getenv("EGRESS_MODE", "air_gapped")}


@app.get("/v1/admin/providers", tags=["gateway-admin"])
def list_providers(user: CurrentUser = Depends(current_user)) -> list[dict[str, Any]]:
    if not {"tenant_admin", "admin", "auditor"} & set(user.roles):
        raise HTTPException(status_code=403, detail="admin or auditor role required")
    return [p.public() for p in STATE.gateway.providers.values() if p.tenant_id in (None, user.tenant_id)]


class ProviderCreate(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9\-]{2,40}$")
    display_name: str
    base_url: str
    api_key: str = Field(min_length=8)
    sovereignty_tier: str
    allowed_hosts: list[str] = []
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
    except PermissionError as exc:
        raise HTTPException(status_code=422, detail={"code": "SSRF_BLOCKED", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"code": "INVALID_PROVIDER", "message": str(exc)}) from exc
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
    if provider is None or provider.tenant_id not in (None, user.tenant_id):
        raise HTTPException(status_code=404, detail="provider not found")
    from gateway.crypto import seal
    from gateway.ssrf import validate_base_url

    if body.base_url:
        try:
            validate_base_url(body.base_url, allow_private=False, resolver=_demo_resolver())
        except (SSRFError, ValueError) as exc:
            raise HTTPException(status_code=422, detail={"code": "SSRF_BLOCKED",
                                                        "message": str(exc)}) from exc
        provider.base_url = body.base_url
    if body.api_key:
        provider.sealed = seal(body.api_key, STATE.kek, provider_slug=provider.slug,
                               tenant_id=provider.tenant_id)
    if body.display_name:
        provider.display_name = body.display_name
    if body.sovereignty_tier:
        provider.tier = Tier.parse(body.sovereignty_tier)
    if body.status:
        provider.status = body.status
    if body.extra_body_defaults is not None:
        provider.extra_body = body.extra_body_defaults
    STATE.tracer.event("provider.updated", provider_id=provider.id, slug=provider.slug,
                       tier=provider.tier.label, status=provider.status)
    return provider.public()


@app.delete("/v1/admin/providers/{provider_id}", tags=["gateway-admin"])
def disable_provider(provider_id: str, user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    """تعطيل (لا حذف فيزيائي: يُحفظ أثر التدقيق) — يخرج فوراً من الترشيح."""
    if "tenant_admin" not in user.roles:
        raise HTTPException(status_code=403, detail="tenant_admin role required")
    provider = STATE.gateway.providers.get(provider_id)
    if provider is None or provider.tenant_id not in (None, user.tenant_id):
        raise HTTPException(status_code=404, detail="provider not found")
    provider.status = "disabled"
    STATE.tracer.event("provider.disabled", provider_id=provider.id)
    return {"id": provider.id, "status": provider.status}


@app.post("/v1/admin/providers/{provider_id}/test", tags=["gateway-admin"])
def test_provider(provider_id: str, user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    if not {"tenant_admin", "admin", "auditor"} & set(user.roles):
        raise HTTPException(status_code=403, detail="admin or auditor role required")
    if provider_id not in STATE.gateway.providers:
        raise HTTPException(status_code=404, detail="provider not found")
    with STATE.tracer.span("provider.test", provider_id=provider_id):
        result = STATE.gateway.test_provider(provider_id)
    STATE.tracer.event("provider.test.done", provider_id=provider_id,
                       ok=bool(result.get("ok", True)),
                       models=len(result.get("models") or []))
    return result


@app.get("/v1/admin/budget", tags=["gateway-admin"])
def budget(user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    if not {"tenant_admin", "admin", "auditor"} & set(user.roles):
        raise HTTPException(status_code=403, detail="admin or auditor role required")
    return {"month": "2026-12", **STATE.gateway.budget_status(user.tenant_id)}


# ------------------------------- RAG -------------------------------------
@app.post("/v1/search", tags=["rag"])
def search(body: dict[str, Any], user: CurrentUser = Depends(current_user)) -> list[dict[str, Any]]:
    hits = STATE.rag.search(
        str(body.get("query", "")), ctx=user.acl_ctx, policies=STATE.policies,
        top_k=int(body.get("top_k", 8)),
    )
    return [{
        "chunk_id": h.chunk_id, "document_id": h.document_id, "filename": h.filename,
        "page": h.page, "section_path": h.section_path, "snippet": h.snippet,
        "score": round(h.score, 4), "dense_score": round(h.dense_score, 4),
        "sparse_score": round(h.sparse_score, 4), "rerank_score": h.rerank_score,
    } for h in hits]


# ------------------------------- Chat (SSE) -------------------------------
@app.post("/v1/chat/stream", tags=["chat"])
def chat_stream(body: dict[str, Any], user: CurrentUser = Depends(current_user)) -> StreamingResponse:
    message = str(body.get("message", "")).strip()
    if not message:
        raise HTTPException(status_code=422, detail="message is required")
    tier = str(body.get("requested_tier", "air_gapped"))

    def gen() -> Iterator[str]:
        try:
            with STATE.tracer.span("chat.request", tenant_id=user.tenant_id,
                                   requested_tier=tier):
                events = list(STATE.agent.run(
                    message=message, ctx=user.acl_ctx, policies=STATE.policies,
                    tenant_id=user.tenant_id, requested_tier=tier,
                ))
            for ev in events:
                yield f"event: {ev.type}\ndata: {json.dumps(ev.data, ensure_ascii=False)}\n\n"
        except PolicyViolation as exc:
            payload = {"code": exc.code, "message": str(exc)}
            yield f"event: error\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"})


class CalcBody(BaseModel):
    expression: str = Field(max_length=2000)
    precision: int = 2


@app.post("/v1/tools/calc", tags=["chat"])
def calc(body: CalcBody, user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    try:
        return calculate(body.expression, body.precision).as_dict()
    except CalcError as exc:
        raise HTTPException(status_code=400, detail={"code": "CALC_REJECTED", "message": str(exc)}) from exc


# ---------------------- رفع المستندات (WP-7) -----------------------------
@app.post("/v1/documents", tags=["documents"], status_code=201)
async def upload_document(
    file: UploadFile = File(...),
    acl_tags: str = Form(""),
    effective_date: str = Form(""),
    status_: str = Form("active", alias="status"),
    user: CurrentUser = Depends(current_user),
) -> dict[str, Any]:
    """رفع وفهرسة على CPU: PDF نصي / DOCX / XLSX / CSV / TXT — مع وسوم ACL وحوكمة إصدار."""
    from datetime import date as _date

    from rag.ingest_api import IngestRejected, extract

    if status_ not in ("active", "superseded"):
        raise HTTPException(status_code=400, detail={"code": "BAD_STATUS",
                                                    "message": "status must be active|superseded"})
    tags = [t.strip() for t in acl_tags.split(",") if t.strip()]
    if not tags:
        # fail-closed: مستند بلا وسم لا يكون قابلاً للقراءة أصلاً
        raise HTTPException(status_code=400, detail={
            "code": "ACL_REQUIRED", "message": "acl_tags مطلوبة (fail-closed)"})
    # إدارات المستخدم: من الأدوار dept:* ومن dept_id (dept-hr → hr)
    depts = {r[5:] for r in user.roles if r.startswith("dept:")}
    if (user.dept_id or "").startswith("dept-"):
        depts.add(user.dept_id[5:])

    def _tag_allowed(tag: str) -> bool:
        return any(tag == d or tag.startswith(f"{d}:") for d in depts)

    if not ({"tenant_admin", "admin"} & set(user.roles)) and not all(_tag_allowed(t) for t in tags):
        raise HTTPException(status_code=403, detail={
            "code": "ACL_ESCALATION", "message": "لا تملك صلاحية وسم المستند بهذه الوسوم"})

    payload = await file.read()
    try:
        extracted = extract(payload, file.filename or "ملف", mime_type=file.content_type or "")
    except IngestRejected as exc:
        raise HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)}) from exc

    effective = None
    if effective_date:
        try:
            effective = _date.fromisoformat(effective_date)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail={
                "code": "BAD_DATE", "message": "effective_date يجب أن تكون YYYY-MM-DD"}) from exc

    rec = STATE.rag.ingest(payload, filename=file.filename or "ملف", tenant_id=user.tenant_id,
                           acl_tags=tags)
    if getattr(rec, "status", "") != "indexed":
        raise HTTPException(status_code=400, detail={
            "code": "INGEST_FAILED", "message": getattr(rec, "error", "فشل غير معروف")})

    doc_id = rec.id
    if STATE.storage_backend == "postgres":
        with STATE.pg.factory.transaction() as conn, conn.cursor() as cur:
            cur.execute("UPDATE documents SET effective_date = %s, lifecycle = %s WHERE id = %s",
                        (effective, status_, doc_id))
    return {"document_id": STATE.pg.rag.external_id(doc_id) if STATE.storage_backend == "postgres" else doc_id,
            "filename": file.filename, "status": "indexed", "chunks": rec.chunks,
            "pages": getattr(rec, "pages", 1), "acl_tags": tags,
            "effective_date": str(effective) if effective else None,
            "lifecycle": status_, "warnings": extracted.warnings}


@app.post("/v1/documents/{document_id}/supersede", tags=["documents"])
def supersede_document(document_id: str, user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    """WP-7.2: أرشفة إصدار قديم — يُستبعد من الاسترجاع الافتراضي فوراً."""
    if not {"tenant_admin", "admin"} & set(user.roles):
        raise HTTPException(status_code=403, detail="admin role required")
    if STATE.storage_backend != "postgres":
        raise HTTPException(status_code=503, detail="document governance requires PostgreSQL")
    internal = STATE.pg.rag.aliases.get(document_id, document_id)
    with STATE.pg.factory.transaction() as conn, conn.cursor() as cur:
        cur.execute("UPDATE documents SET lifecycle = 'superseded' WHERE id = %s AND tenant_id = %s",
                    (internal, user.tenant_id))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="document not found")
    return {"document_id": document_id, "lifecycle": "superseded"}


# --------------------------- HITL (WP-3) ---------------------------------
class HitlRequestBody(BaseModel):
    tool: str = Field(min_length=1, max_length=64)
    arguments: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""


class HitlDecisionBody(BaseModel):
    note: str = ""


@app.post("/v1/hitl/requests", tags=["hitl"], status_code=201)
def hitl_create(body: HitlRequestBody, user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    """إنشاء طلب موافقة بشرية لأي أداة ذات أثر خارجي."""
    req = STATE.hitl.request(tool=body.tool, arguments=body.arguments,
                             requested_by=user.user_id or "unknown",
                             tenant_id=user.tenant_id, reason=body.reason)
    return req.public()


@app.get("/v1/hitl/requests", tags=["hitl"])
def hitl_list(user: CurrentUser = Depends(current_user)) -> list[dict[str, Any]]:
    return [r.public() for r in STATE.hitl.pending(tenant_id=user.tenant_id)]


@app.post("/v1/hitl/requests/{request_id}/approve", tags=["hitl"])
def hitl_approve(request_id: str, body: HitlDecisionBody,
                 user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    if not {"tenant_admin", "admin"} & set(user.roles):
        raise HTTPException(status_code=403, detail="approver role required")
    try:
        req = STATE.hitl.approve(request_id, approver=user.user_id or "unknown", note=body.note)
    except HitlError as exc:
        raise HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)}) from exc
    return req.public()


@app.post("/v1/hitl/requests/{request_id}/reject", tags=["hitl"])
def hitl_reject(request_id: str, body: HitlDecisionBody,
                user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    if not {"tenant_admin", "admin"} & set(user.roles):
        raise HTTPException(status_code=403, detail="approver role required")
    try:
        req = STATE.hitl.reject(request_id, approver=user.user_id or "unknown", note=body.note)
    except HitlError as exc:
        raise HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)}) from exc
    return req.public()


# ------------------------ SQL Read-Only (WP-3) ---------------------------
class SqlBody(BaseModel):
    sql: str = Field(min_length=1, max_length=4000)


@app.post("/v1/tools/sql", tags=["chat"])
def sql_readonly(body: SqlBody, user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    """استعلام قراءة فقط على عروض معتمدة (SELECT فقط، LIMIT إجباري، timeout)."""
    if STATE.sql_ro is None:
        raise HTTPException(status_code=503, detail="SQL tool requires PostgreSQL backend")
    from agents.tools.sql_ro import SqlRejected

    try:
        result = STATE.sql_ro.run(body.sql)
    except SqlRejected as exc:
        # 400 مع السبب — بلا تفاصيل بنية القاعدة
        raise HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)}) from exc
    return {"columns": result.columns, "rows": [list(r) for r in result.rows],
            "truncated": result.truncated, "elapsed_ms": result.elapsed_ms}


# --------------------------- التصدير (WP-3) ------------------------------
class ExportBody(BaseModel):
    format: str = Field(pattern="^(xlsx|pdf)$")
    title: str = "تقرير موثّق"
    answer: str = ""
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    sources: list[dict[str, Any]] = Field(default_factory=list)
    cost_egp: float = 0.0


@app.post("/v1/export", tags=["export"])
def export_report(body: ExportBody, user: CurrentUser = Depends(current_user)):
    """يُعيد ملفاً حقيقياً (xlsx/pdf) مع ختم سجل التدقيق في رأس الاستجابة."""
    from agents.exporters import ExportBundle, export

    rows = STATE.ledger.to_rows(1)
    seq = rows[0].get("seq") if rows else None
    digest = rows[0].get("entry_hash") if rows else None
    bundle = ExportBundle(title=body.title, tenant_id=user.tenant_id,
                          generated_by=user.user_id or "unknown", answer=body.answer,
                          columns=body.columns, rows=body.rows, sources=body.sources,
                          audit_seq=seq, audit_hash=digest, cost_egp=body.cost_egp)
    data, mime, filename = export(bundle, body.format, audit=STATE.ledger)
    from urllib.parse import quote
    return Response(content=data, media_type=mime, headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
        "X-Audit-Seq": str(seq or ""),
        "X-Audit-Hash": (digest or "")[:32],
    })


# ------------------------------- Audit -----------------------------------
@app.get("/v1/audit/entries", tags=["audit"])
def audit_entries(limit: int = 100, user: CurrentUser = Depends(current_user)) -> list[dict[str, Any]]:
    if not {"auditor", "tenant_admin"} & set(user.roles):
        raise HTTPException(status_code=403, detail="auditor role required")
    # to_rows() مرتّب تنازلياً (seq DESC): نأخذ الأحدث، لا ذيل القائمة
    return STATE.ledger.to_rows()[:min(limit, 1000)]


@app.get("/v1/audit/verify", tags=["audit"])
def audit_verify(user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    if not {"auditor", "tenant_admin"} & set(user.roles):
        raise HTTPException(status_code=403, detail="auditor role required")
    valid, checked, broken = STATE.ledger.verify()
    return {"valid": valid, "entries_checked": checked, "first_broken_seq": broken}


@app.get("/v1/pii/preview", tags=["chat"])
def pii_preview(text: str, user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    """لعرض الفرق بين ما يكتبه الموظف وما يصل للمزوّد فعلياً."""
    from agents.pii import find_pii
    hits = find_pii(text)
    return {"original": text, "sent_to_llm": redact_for_llm(text), "detected": summarize_hits(hits)}
