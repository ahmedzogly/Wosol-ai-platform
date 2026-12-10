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

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from agents.graph import AgentEvent, SovereignAgent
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
        from agents.narrator import GatewayNarrator
        from audit.hash_chain import HashChainedLedger as _L
        self.agent = SovereignAgent(
            gateway=self.gateway, retriever=self.rag, audit=self.ledger,
            narrator=GatewayNarrator(gateway=self.gateway),
        )
        self.policies = [
            ACLPolicy(resource_tag="hr", allow_roles=("dept_admin", "tenant_admin"), dept_id="dept-hr"),
            ACLPolicy(resource_tag="legal:contracts", allow_roles=("employee", "dept_admin"),
                      dept_id="dept-legal"),
            ACLPolicy(resource_tag="public"),
        ]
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
    title="Sovereign B2B AI Agent Platform",
    version="1.0.0",
    description="عقود: contracts/openapi.yaml · الضوابط: security/GUARDRAILS.md",
)
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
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


@app.post("/v1/admin/providers/{provider_id}/test", tags=["gateway-admin"])
def test_provider(provider_id: str, user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    if provider_id not in STATE.gateway.providers:
        raise HTTPException(status_code=404, detail="provider not found")
    return STATE.gateway.test_provider(provider_id)


@app.get("/v1/admin/budget", tags=["gateway-admin"])
def budget(user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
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
            for ev in STATE.agent.run(
                message=message, ctx=user.acl_ctx, policies=STATE.policies,
                tenant_id=user.tenant_id, requested_tier=tier,
            ):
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


# ------------------------------- Audit -----------------------------------
@app.get("/v1/audit/entries", tags=["audit"])
def audit_entries(limit: int = 100, user: CurrentUser = Depends(current_user)) -> list[dict[str, Any]]:
    if not {"auditor", "tenant_admin"} & set(user.roles):
        raise HTTPException(status_code=403, detail="auditor role required")
    return STATE.ledger.to_rows()[-min(limit, 1000):]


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
