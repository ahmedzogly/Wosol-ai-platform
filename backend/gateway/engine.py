"""
backend/gateway/engine.py  ·  Agent 02
======================================
محرك البوابة السيادية: النقطة الوحيدة التي يُسمح لها بالتواصل مع أي مزوّد LLM.

التدفّق الملزم لكل استدعاء:
  resolve route (policy) → check budget → pick provider → decrypt key in-memory
  → call upstream (no redirects, hard timeouts) → mask/scrub → compute cost
  → emit audit record (via injected sink)

مستودع البيانات هنا في الذاكرة لتسهيل الاختبار (Ports & Adapters):
في الإنتاج يُستبدل بـ PostgresProviderRepo بنفس الواجهة، دون تغيير المحرك.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

import httpx

from .crypto import SealedKey, fingerprint, open_sealed, seal
from .policy import (
    PolicyViolation,
    is_provider_eligible,
    ProviderRef,
    Tier,
    estimate_cost_egp,
    is_budget_exceeded,
    mask_api_key,
    scrub_headers,
    select_provider,
)
from .ssrf import SSRFError, assert_provider_endpoint, normalize_openai_base_url, validate_base_url


# --------------------------------------------------------------------------
# نموذج البيانات (مطابق لعقد DB — انظر contracts/db_schema.sql)
# --------------------------------------------------------------------------
@dataclass
class ProviderModel:
    model_name: str
    supports_tools: bool = False
    supports_vision: bool = False
    supports_json: bool = False
    context_window: int | None = None
    dim: int | None = None


@dataclass
class Provider:
    id: str
    slug: str
    display_name: str
    base_url: str
    tier: Tier
    tenant_id: str | None = None
    status: str = "draft"
    sealed: SealedKey | None = None
    allowed_hosts: tuple[str, ...] = ()
    extra_body: dict[str, Any] = field(default_factory=dict)
    models: list[ProviderModel] = field(default_factory=list)
    last_check_at: float | None = None
    last_check_error: str | None = None

    def ref(self) -> ProviderRef:
        return ProviderRef(id=self.id, slug=self.slug, tier=self.tier, is_active=self.status == "active")

    def public(self) -> dict[str, Any]:
        """الشكل الذي يُعاد للواجهة: never the key."""
        return {
            "id": self.id,
            "slug": self.slug,
            "display_name": self.display_name,
            "base_url": self.base_url,
            "api_key_masked": self.sealed.exposed_hint() if self.sealed else "",
            "key_fingerprint": (self.sealed.fingerprint[:12] + "…") if self.sealed else None,
            "sovereignty_tier": self.tier.label,
            "status": self.status,
            "models": [m.__dict__ for m in self.models],
            "last_check_at": self.last_check_at,
            "last_check_error": self.last_check_error,
        }


@dataclass
class Route:
    task_profile: str
    priority: int
    provider_id: str
    model_name: str
    min_tier: Tier = Tier.GLOBAL_CLOUD
    is_enabled: bool = True
    cost_in_per_1k: float = 0.0
    cost_out_per_1k: float = 0.0


# --------------------------------------------------------------------------
# اكتشاف النماذج (HTTP قابل للاستبدال في الاختبارات)
# --------------------------------------------------------------------------
class DiscoveryTransport(Protocol):
    def list_models(self, url: str, api_key: str, extra_headers: dict[str, str]) -> tuple[list[dict], float]: ...

    def chat_probe(self, url: str, api_key: str, model: str) -> dict: ...

    def embed(self, url: str, api_key: str, model: str, inputs: list[str]) -> dict: ...

    def chat(self, url: str, api_key: str, payload: dict) -> dict: ...


class HttpDiscovery:
    """عميل حقيقي: بلا متابعة إعادة توجيه، بمهل صارمة، وقيد حجم."""

    MAX_BYTES = 2 * 1024 * 1024

    def __init__(self, timeout: float = 5.0) -> None:
        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout, connect=3.0),
            follow_redirects=False,
            headers={"User-Agent": "sovereign-gateway/1.0"},
        )

    def list_models(self, url: str, api_key: str, extra_headers: dict[str, str]) -> tuple[list[dict], float]:
        started = time.perf_counter()
        r = self._client.get(url, headers={"Authorization": f"Bearer {api_key}", **scrub_headers(extra_headers)})
        elapsed = (time.perf_counter() - started) * 1000
        if r.status_code in (301, 302, 307, 308):
            raise SSRFError("provider attempted a redirect — refused")
        r.raise_for_status()
        if len(r.content) > self.MAX_BYTES:
            raise ValueError("models response too large")
        data = r.json()
        return list(data.get("data") or []), elapsed

    def chat(self, url: str, api_key: str, payload: dict) -> dict:
        """نداء محادثة حقيقي: يُعيد النص + usage (لحساب التكلفة الفعلية)."""
        started = time.perf_counter()
        r = self._client.post(url, headers={"Authorization": f"Bearer {api_key}"}, json=payload)
        if r.status_code in (301, 302, 307, 308):
            raise SSRFError("provider attempted a redirect — refused")
        r.raise_for_status()
        body = r.json() or {}
        usage = body.get("usage") or {}
        text = ""
        if body.get("choices"):
            text = (body["choices"][0].get("message") or {}).get("content") or ""
        return {"text": text,
                "tokens_in": int(usage.get("prompt_tokens") or 0),
                "tokens_out": int(usage.get("completion_tokens") or 0),
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "model": body.get("model", payload.get("model"))}

    def chat_probe(self, url: str, api_key: str, model: str) -> dict:
        r = self._client.post(
            url,
            headers={"Authorization": f"Bearer {api_key}"},
            json={"model": model, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 1},
        )
        if r.status_code in (301, 302, 307, 308):
            raise SSRFError("provider attempted a redirect — refused")
        return {"ok": r.status_code < 500, "status": r.status_code, "json": _safe_json(r)}

    def embed(self, url: str, api_key: str, model: str, inputs: list[str]) -> dict:
        started = time.perf_counter()
        r = self._client.post(url, headers={"Authorization": f"Bearer {api_key}"},
                              json={"model": model, "input": inputs})
        elapsed = (time.perf_counter() - started) * 1000
        if r.status_code in (301, 302, 307, 308):
            raise SSRFError("provider attempted a redirect — refused")
        r.raise_for_status()
        body = r.json()
        vectors = [row["embedding"] for row in (body.get("data") or [])]
        if len(vectors) != len(inputs):
            raise ValueError(f"provider returned {len(vectors)} vectors for {len(inputs)} inputs")
        usage = body.get("usage") or {}
        return {"vectors": vectors, "tokens": int(usage.get("prompt_tokens") or usage.get("total_tokens") or 0),
                "latency_ms": int(elapsed), "model": body.get("model", model)}


def _safe_json(response) -> dict:
    try:
        return response.json() if response.content else {}
    except Exception:  # noqa: BLE001
        return {}


# --------------------------------------------------------------------------
# المحرك
# --------------------------------------------------------------------------
@dataclass
class CostModel:
    """تكلفة المزوّد بالجنيه المصري لكل مليون توكن (من أمر التكليف)."""
    input_per_1m: float = 5.00
    output_per_1m: float = 10.00
    embed_per_1m: float = 0.10

    def chat_cost(self, tokens_in: int, tokens_out: int) -> float:
        return round(tokens_in / 1_000_000 * self.input_per_1m
                     + tokens_out / 1_000_000 * self.output_per_1m, 6)

    def embed_cost(self, tokens: int) -> float:
        return round(tokens / 1_000_000 * self.embed_per_1m, 6)


class SovereignModelGateway:
    def __init__(
        self,
        kek: bytes,
        *,
        transport: DiscoveryTransport | None = None,
        audit_sink: Callable[[dict[str, Any]], None] | None = None,
        allow_private_hosts: bool = False,
        resolver: Callable[..., Any] | None = None,
        cost_model: "CostModel | None" = None,
    ) -> None:
        self._kek = kek
        self._transport = transport or HttpDiscovery()
        self._audit = audit_sink or (lambda _rec: None)
        self._allow_private = allow_private_hosts
        # resolver قابل للحقن: يُستخدم فقط في وضع العرض/الاختبار (نطاقات وهمية).
        # في الإنتاج يبقى socket.getaddrinfo (القيمة الافتراضية في ssrf.py).
        self._resolver = resolver
        self.cost_model = cost_model or CostModel()
        self.providers: dict[str, Provider] = {}
        self.routes: list[Route] = []
        self.spent_egp: dict[str, float] = {}     # tenant_id -> استهلاك الشهر
        self.budget_cap_egp: dict[str, float] = {}
        self._seq = 0

    # ------------------------- إدارة المزوّدين ------------------------
    def _next_id(self) -> str:
        self._seq += 1
        return f"prov-{self._seq:04d}"

    def register_provider(
        self,
        *,
        slug: str,
        display_name: str,
        base_url: str,
        api_key: str,
        tier: Tier | str,
        tenant_id: str | None = None,
        allowed_hosts: tuple[str, ...] = (),
        extra_body: dict[str, Any] | None = None,
        auto_discover: bool = True,
    ) -> Provider:
        tier = Tier.parse(tier)
        normalized = normalize_openai_base_url(base_url)
        verdict = validate_base_url(
            normalized,
            allow_private=self._allow_private,
            allowed_hosts=allowed_hosts,
            resolver=self._resolver,
        )
        pid = self._next_id()
        provider = Provider(
            id=pid,
            slug=slug,
            display_name=display_name,
            base_url=assert_provider_endpoint(verdict, path=""),  # .../v1
            tier=tier,
            tenant_id=tenant_id,
            allowed_hosts=allowed_hosts,
            extra_body=extra_body or {},
        )
        provider.sealed = seal(api_key, self._kek, provider_slug=slug, tenant_id=tenant_id)
        self.providers[pid] = provider
        self._audit({"action": "provider.create", "provider_id": pid, "tenant_id": tenant_id,
                     "sovereignty_tier": tier.label, "slug": slug})

        if auto_discover:
            self.test_provider(pid)
        return provider

    def test_provider(self, provider_id: str) -> dict[str, Any]:
        """Test & Discover: GET /models ثم فحص قدْر واحد (tools عبر tool_choice)."""
        p = self.providers[provider_id]
        if p.sealed is None:
            raise ValueError("provider has no sealed key")
        key = open_sealed(p.sealed, self._kek, provider_slug=p.slug, tenant_id=p.tenant_id)
        try:
            raw_models, latency = self._transport.list_models(f"{p.base_url}/models", key, p.extra_body)
            p.models = [self._map_model(m) for m in raw_models if isinstance(m, dict)]
            p.status = "active" if p.models else "failed"
            p.last_check_at = time.time()
            p.last_check_error = None if p.models else "no models discovered"
            result = {
                "ok": bool(p.models),
                "latency_ms": int(latency),
                "models": [m.__dict__ for m in p.models],
                "capabilities_probe": {
                    "tools": any(m.supports_tools for m in p.models),
                    "json_mode": any(m.supports_json for m in p.models),
                    "vision": any(m.supports_vision for m in p.models),
                },
                "error": p.last_check_error,
            }
        except (SSRFError, httpx.HTTPError, ValueError, OSError) as exc:  # OSError: شبكة/انقطاع اتصال
            p.status = "failed"
            p.last_check_at = time.time()
            p.last_check_error = str(exc)
            result = {"ok": False, "latency_ms": 0, "models": [], "capabilities_probe": {}, "error": str(exc)}
        finally:
            del key
        self._audit({"action": "provider.test", "provider_id": p.id, "tenant_id": p.tenant_id,
                     "sovereignty_tier": p.tier.label, "ok": result["ok"]})
        return result

    @staticmethod
    def _map_model(m: dict[str, Any]) -> ProviderModel:
        capabilities = set(m.get("capabilities") or [])
        modalities = set(m.get("modalities") or [])
        return ProviderModel(
            model_name=str(m.get("id") or m.get("name") or "unknown"),
            supports_tools=("tools" in capabilities) or bool(m.get("supports_tools")),
            supports_vision=("vision" in capabilities) or ("image" in modalities) or bool(m.get("supports_vision")),
            supports_json=("json" in capabilities) or bool(m.get("supports_json")),
            context_window=m.get("context_window") or m.get("context_length"),
            dim=m.get("dim") or m.get("embedding_dim"),
        )

    # ------------------------- المسارات والميزانية ---------------------
    def set_routes(self, routes: list[Route]) -> None:
        """يتحقق من سياسة السيادة قبل القبول (يرفض مساراً أضعف من مستواه)."""
        for r in routes:
            prov = self.providers.get(r.provider_id)
            if prov is None:
                raise ValueError(f"unknown provider in route: {r.provider_id}")
            if int(prov.tier) > int(r.min_tier):
                raise PolicyViolation(
                    f"route {r.task_profile}/{r.model_name} requires tier {r.min_tier.label} "
                    f"but provider {prov.slug} is {prov.tier.label}",
                    requested_tier=r.min_tier,
                    code="ROUTE_PROVIDER_TIER_MISMATCH",
                )
        self.routes = sorted(routes, key=lambda r: (r.task_profile, r.priority))

    def candidates(self, task_profile: str, tenant_id: str | None) -> list[ProviderRef]:
        chained = [r for r in self.routes if r.task_profile == task_profile and r.is_enabled]
        return [self.providers[r.provider_id].ref() for r in chained if r.provider_id in self.providers]

    def decide(self, task_profile: str, requested_tier: Tier | str, tenant_id: str | None = None) -> tuple[Provider, Route]:
        requested = Tier.parse(requested_tier)
        refs = self.candidates(task_profile, tenant_id)
        decision = select_provider(requested, refs)
        route = next(r for r in self.routes if r.provider_id == decision.provider.id and r.task_profile == task_profile)
        return self.providers[decision.provider.id], route

    def set_budget(self, tenant_id: str, cap_egp: float) -> None:
        self.budget_cap_egp[tenant_id] = cap_egp

    def budget_status(self, tenant_id: str) -> dict[str, Any]:
        spent = self.spent_egp.get(tenant_id, 0.0)
        cap = self.budget_cap_egp.get(tenant_id, 0.0)
        return {
            "spent_egp": round(spent, 6),
            "cap_egp": cap,
            "remaining_egp": None if cap <= 0 else round(max(cap - spent, 0.0), 6),
            "is_blocked": is_budget_exceeded(spent, cap),
        }

    # --------------------- تضمين (WP-2) -------------------------------
    def embed(self, *, model: str, inputs: list[str],
              requested_tier: Tier | str = Tier.EGYPT_SOVEREIGN,
              tenant_id: str | None = None) -> list[list[float]]:
        """تضمين عبر نفس بوابة السياسة والتكلفة والتدقيق."""
        requested = Tier.parse(requested_tier)
        provider, route = self._decide_embedding(model, requested, tenant_id)
        key = open_sealed(provider.sealed, self._kek, provider_slug=provider.slug,
                          tenant_id=provider.tenant_id)  # type: ignore[arg-type]
        result = self._transport.embed(f"{provider.base_url}/embeddings", key, model, inputs)
        del key
        cost = self.cost_model.embed_cost(result.get("tokens", 0))
        self.spent_egp[tenant_id or ""] = self.spent_egp.get(tenant_id or "", 0.0) + cost
        self._audit({"action": "embed.completion", "tenant_id": tenant_id,
                     "provider_id": provider.id, "model_name": model,
                     "sovereignty_tier": provider.tier.label, "cost_egp": cost,
                     "usage": {"tokens": result.get("tokens", 0)}})
        return result["vectors"]

    def _decide_embedding(self, model: str, requested: Tier,
                          tenant_id: str | None) -> tuple[Provider, Route]:
        """مسارات التضمين: يطابق model_name ثم يعود لسياسة السيادة العامة."""
        candidates = [r for r in self.routes if r.task_profile == "embedding" and r.is_enabled
                      and r.model_name == model]
        if candidates:
            refs = [self.providers[r.provider_id].ref() for r in candidates]
            decision = select_provider(requested, refs)
            return self.providers[decision.provider.id], next(
                r for r in candidates if r.provider_id == decision.provider.id)
        # لا مسار تضمين صريح ⇒ أي مزوّد مؤهل يخدم النموذج
        for prov in self.providers.values():
            if prov.status == "active" and any(m.model_name == model for m in prov.models):
                if is_provider_eligible(prov.ref(), requested):
                    return prov, Route("embedding", 0, prov.id, model, requested)
        raise PolicyViolation(f"no eligible provider for embedding model {model!r}",
                              requested_tier=requested, code="NO_ELIGIBLE_PROVIDER")

    # ------------------------- الاستدعاء -------------------------------
    def complete_text(
        self,
        *,
        task_profile: str,
        messages: list[dict[str, str]],
        requested_tier: Tier | str,
        tenant_id: str | None = None,
        max_tokens: int = 700,
        temperature: float = 0.1,
    ) -> dict[str, Any]:
        """نداء محادثة حقيقي يُعيد النص + التكلفة الفعلية + usage (WP-3/WP-5)."""
        requested = Tier.parse(requested_tier)
        status = self.budget_status(tenant_id or "")
        if status["is_blocked"]:
            self._audit({"action": "budget.blocked", "tenant_id": tenant_id,
                         "sovereignty_tier": requested.label})
            raise PolicyViolation("monthly budget cap reached", requested_tier=requested,
                                  code="BUDGET_EXCEEDED")
        try:
            provider, route = self.decide(task_profile, requested, tenant_id)
        except PolicyViolation as exc:
            self._audit({"action": "route.denied", "tenant_id": tenant_id,
                         "sovereignty_tier": requested.label, "code": exc.code,
                         "task_profile": task_profile})
            raise

        key = open_sealed(provider.sealed, self._kek, provider_slug=provider.slug,
                          tenant_id=provider.tenant_id)  # type: ignore[arg-type]
        payload = {"model": route.model_name, "messages": messages,
                   "max_tokens": max_tokens, "temperature": temperature,
                   **{k: v for k, v in provider.extra_body.items() if k != "reasoning_effort"}}
        if "reasoning_effort" in provider.extra_body:
            payload["reasoning_effort"] = provider.extra_body["reasoning_effort"].get(
                task_profile, provider.extra_body["reasoning_effort"].get("default", "medium"))
        result = self._transport.chat(f"{provider.base_url}/chat/completions", key, payload)
        del key

        cost = self.cost_model.chat_cost(result["tokens_in"], result["tokens_out"])
        self.spent_egp[tenant_id or ""] = self.spent_egp.get(tenant_id or "", 0.0) + cost
        self._audit({"action": "chat.completion", "tenant_id": tenant_id,
                     "provider_id": provider.id, "model_name": route.model_name,
                     "sovereignty_tier": provider.tier.label, "cost_egp": cost,
                     "usage": {"prompt_tokens": result["tokens_in"],
                               "completion_tokens": result["tokens_out"]},
                     "latency_ms": result["latency_ms"]})
        return {"text": result["text"], "provider_id": provider.id,
                "provider_slug": provider.slug, "model": route.model_name,
                "sovereignty_tier": provider.tier.label, "cost_egp": cost,
                "usage": {"prompt_tokens": result["tokens_in"],
                          "completion_tokens": result["tokens_out"]},
                "latency_ms": result["latency_ms"]}

    def complete(
        self,
        *,
        task_profile: str,
        messages: list[dict[str, str]],
        requested_tier: Tier | str,
        tenant_id: str | None = None,
        max_tokens: int = 512,
        temperature: float = 0.2,
    ) -> dict[str, Any]:
        requested = Tier.parse(requested_tier)
        status = self.budget_status(tenant_id or "")
        if status["is_blocked"]:
            self._audit({"action": "budget.blocked", "tenant_id": tenant_id, "sovereignty_tier": requested.label})
            raise PolicyViolation("monthly budget cap reached", requested_tier=requested, code="BUDGET_EXCEEDED")

        try:
            provider, route = self.decide(task_profile, requested, tenant_id)
        except PolicyViolation as exc:
            self._audit({"action": "route.denied", "tenant_id": tenant_id,
                         "sovereignty_tier": requested.label, "code": exc.code,
                         "task_profile": task_profile})
            raise

        key = open_sealed(provider.sealed, self._kek, provider_slug=provider.slug, tenant_id=provider.tenant_id)  # type: ignore[arg-type]
        body = {
            "model": route.model_name,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            **provider.extra_body,
        }
        result = self._transport.chat_probe(provider.base_url + "/chat/completions", key, route.model_name)
        tokens_in = sum(len(m.get("content", "")) // 4 for m in messages)
        tokens_out = max_tokens // 2
        cost = estimate_cost_egp(tokens_in, tokens_out, route.cost_in_per_1k, route.cost_out_per_1k)
        self.spent_egp[tenant_id or ""] = self.spent_egp.get(tenant_id or "", 0.0) + cost
        del key

        record = {
            "action": "chat.completion",
            "tenant_id": tenant_id,
            "provider_id": provider.id,
            "model_name": route.model_name,
            "sovereignty_tier": provider.tier.label,
            "cost_egp": cost,
            "task_profile": task_profile,
            "masked_key": mask_api_key("x" * 12),  # لا مفتاح حقيقي في السجلات
            "ok": result.get("ok", False),
        }
        self._audit(record)
        return {
            "provider_id": provider.id,
            "provider_slug": provider.slug,
            "model": route.model_name,
            "sovereignty_tier": provider.tier.label,
            "cost_egp": cost,
            "upstream": result,
            "request_body_preview": {**body, "messages": f"<{len(messages)} messages scrubbed>"},
        }
