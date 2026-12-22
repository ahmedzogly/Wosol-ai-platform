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

import base64
import json
import logging
import os
import threading
import time
import uuid

logger = logging.getLogger(__name__)
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

import httpx

from .crypto import SealedKey, open_sealed, seal
from .policy import (
    PolicyViolation,

    ProviderRef,
    Tier,
    estimate_cost_egp,
    is_budget_exceeded,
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
        return ProviderRef(
            id=self.id,
            slug=self.slug,
            tier=self.tier,
            is_active=(self.status == "active" and self.sealed is not None),
        )

    def public(self) -> dict[str, Any]:
        """الشكل الذي يُعاد للواجهة: never the key."""
        return {
            "id": self.id,
            "slug": self.slug,
            "display_name": self.display_name,
            "base_url": self.base_url,
            "api_key_masked": "",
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
    tenant_id: str | None = None
    automatic: bool = False


# --------------------------------------------------------------------------
# اكتشاف النماذج (HTTP قابل للاستبدال في الاختبارات)
# --------------------------------------------------------------------------
class DiscoveryTransport(Protocol):
    def list_models(self, url: str, api_key: str, extra_headers: dict[str, str]) -> tuple[list[dict], float]: ...


    def embed(self, url: str, api_key: str, model: str, inputs: list[str]) -> dict: ...

    def chat(self, url: str, api_key: str, payload: dict) -> dict: ...


class HttpDiscovery:
    """عميل حقيقي: بلا متابعة إعادة توجيه، بمهل صارمة، وقيد حجم."""

    MAX_BYTES = 2 * 1024 * 1024

    def __init__(
        self,
        timeout: float = 5.0,
        *,
        embed_timeout: float | None = None,
        chat_timeout: float | None = None,
    ) -> None:
        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout, connect=3.0),
            follow_redirects=False,
            headers={"User-Agent": "sovereign-gateway/1.0"},
        )
        if embed_timeout is None:
            try:
                raw_et = float(os.getenv("EMBEDDING_TIMEOUT_S", "30.0"))
            except ValueError:
                raw_et = 30.0
        else:
            raw_et = float(embed_timeout)
        self._embed_timeout = max(5.0, min(120.0, raw_et))
        if chat_timeout is None:
            try:
                raw_ct = float(os.getenv("CHAT_TIMEOUT_S", "45.0"))
            except ValueError:
                raw_ct = 45.0
        else:
            raw_ct = float(chat_timeout)
        self._chat_timeout_s = max(5.0, min(120.0, raw_ct))
        self._chat_timeout = httpx.Timeout(
            connect=5.0,
            read=self._chat_timeout_s,
            write=15.0,
            pool=5.0,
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
        r = self._client.post(
            url,
            headers={"Authorization": f"Bearer {api_key}"},
            json=payload,
            timeout=self._chat_timeout,
        )
        if r.status_code in (301, 302, 307, 308):
            raise SSRFError("provider attempted a redirect — refused")
        r.raise_for_status()
        body = r.json() or {}
        usage = body.get("usage")
        if not isinstance(usage, dict) or not {
                "prompt_tokens", "completion_tokens"}.issubset(usage):
            raise ValueError("provider response is missing actual token usage")
        text = ""
        if body.get("choices"):
            text = (body["choices"][0].get("message") or {}).get("content") or ""
        tokens_in = int(usage["prompt_tokens"])
        tokens_out = int(usage["completion_tokens"])
        if tokens_in < 0 or tokens_out < 0:
            raise ValueError("provider returned invalid token usage")
        return {"text": text,
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "model": body.get("model", payload.get("model"))}

    def chat_stream(self, url: str, api_key: str, payload: dict):
        """نداء محادثة متدفّق (SSE) متوافق مع OpenAI: يبث كل delta فور وصوله."""
        started = time.perf_counter()
        stream_payload = {**payload, "stream": True}
        stream_payload.setdefault("stream_options", {"include_usage": True})
        model_name = payload.get("model")
        tokens_in = 0
        tokens_out = 0
        has_usage = False
        saw_done = False

        with self._client.stream(
            "POST",
            url,
            headers={"Authorization": f"Bearer {api_key}"},
            json=stream_payload,
            timeout=self._chat_timeout,
        ) as response:
            if response.status_code in (301, 302, 307, 308):
                raise SSRFError("provider attempted a redirect — refused")
            response.raise_for_status()
            for raw_line in response.iter_lines():
                if not raw_line:
                    continue
                line = raw_line.strip()
                if line.startswith(":"):
                    continue
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    saw_done = True
                    break
                try:
                    event = json.loads(data_str)
                except json.JSONDecodeError:
                    continue
                if isinstance(event.get("model"), str) and event["model"]:
                    model_name = event["model"]
                usage = event.get("usage")
                if isinstance(usage, dict) and {"prompt_tokens", "completion_tokens"}.issubset(usage):
                    tokens_in = int(usage["prompt_tokens"])
                    tokens_out = int(usage["completion_tokens"])
                    has_usage = True
                choices = event.get("choices") or []
                if choices:
                    delta_obj = choices[0].get("delta") or {}
                    content = delta_obj.get("content")
                    if isinstance(content, str) and content:
                        yield {"delta": content, "model": model_name}
        yield {
            "done": True,
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "has_usage": has_usage,
            "saw_done": saw_done,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "model": model_name,
        }


    def embed(self, url: str, api_key: str, model: str, inputs: list[str]) -> dict:
        started = time.perf_counter()
        r = self._client.post(
            url,
            headers={"Authorization": f"Bearer {api_key}"},
            json={"model": model, "input": inputs},
            timeout=httpx.Timeout(self._embed_timeout, connect=5.0),
        )
        elapsed = (time.perf_counter() - started) * 1000
        if r.status_code in (301, 302, 307, 308):
            raise SSRFError("provider attempted a redirect — refused")
        r.raise_for_status()
        body = r.json()
        data_rows = list(body.get("data") or [])
        if any(isinstance(row, dict) and "index" in row for row in data_rows):
            data_rows.sort(key=lambda row: int(row.get("index", 0)))
        vectors = [row["embedding"] for row in data_rows]
        if len(vectors) != len(inputs):
            raise ValueError(f"provider returned {len(vectors)} vectors for {len(inputs)} inputs")
        usage = body.get("usage")
        if not isinstance(usage, dict):
            raise ValueError("embedding provider response is missing token usage")
        tokens = usage.get("prompt_tokens", usage.get("total_tokens"))
        if tokens is None or int(tokens) < 0:
            raise ValueError("embedding provider returned invalid token usage")
        return {"vectors": vectors, "tokens": int(tokens),
                "latency_ms": int(elapsed), "model": body.get("model", model)}

    def vision_ocr(self, url: str, api_key: str, payload: dict) -> dict:
        """نداء رؤية/OCR متوافق مع OpenAI يعيد النص + درجة الثقة + usage."""
        started = time.perf_counter()
        r = self._client.post(url, headers={"Authorization": f"Bearer {api_key}"}, json=payload)
        if r.status_code in (301, 302, 307, 308):
            raise SSRFError("provider attempted a redirect — refused")
        r.raise_for_status()
        body = r.json() or {}
        usage = body.get("usage")
        if not isinstance(usage, dict) or not {"prompt_tokens", "completion_tokens"}.issubset(usage):
            raise ValueError("vision_ocr provider response is missing actual token usage")
        text = ""
        confidence = body.get("confidence")
        if body.get("choices"):
            message = body["choices"][0].get("message") or {}
            content = message.get("content")
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                text = "\n".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
        if confidence is None and text.strip().startswith("{"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict) and "text" in parsed:
                    text = str(parsed.get("text") or "")
                    confidence = parsed.get("confidence")
            except json.JSONDecodeError:
                pass
        tokens_in = int(usage["prompt_tokens"])
        tokens_out = int(usage["completion_tokens"])
        if tokens_in < 0 or tokens_out < 0:
            raise ValueError("vision_ocr provider returned invalid token usage")
        conf_val = 0.85 if confidence is None else max(0.0, min(1.0, float(confidence)))
        return {
            "text": text.strip(),
            "confidence": conf_val,
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "model": body.get("model", payload.get("model")),
        }

    def rerank(self, url: str, api_key: str, model: str, query: str, documents: list[str]) -> dict:
        """نداء rerank متوافق مع نقاط نهاية Cohere/TEI/OpenAI-compatible."""
        started = time.perf_counter()
        r = self._client.post(
            url,
            headers={"Authorization": f"Bearer {api_key}"},
            json={"model": model, "query": query, "documents": documents, "texts": documents},
        )
        elapsed = (time.perf_counter() - started) * 1000
        if r.status_code in (301, 302, 307, 308):
            raise SSRFError("provider attempted a redirect — refused")
        r.raise_for_status()
        body = r.json()
        scores = [0.0] * len(documents)
        if isinstance(body, dict) and isinstance(body.get("scores"), list):
            if len(body["scores"]) != len(documents):
                raise ValueError("rerank provider returned mismatched score count")
            scores = [float(x) for x in body["scores"]]
            model_out = body.get("model", model)
            usage = body.get("usage") or {}
        elif isinstance(body, dict) and isinstance(body.get("results"), list):
            for row in body["results"]:
                idx = int(row["index"])
                if 0 <= idx < len(documents):
                    scores[idx] = float(row.get("relevance_score", row.get("score", 0.0)))
            model_out = body.get("model", model)
            usage = body.get("usage") or {}
        elif isinstance(body, list):
            for row in body:
                idx = int(row["index"])
                if 0 <= idx < len(documents):
                    scores[idx] = float(row.get("relevance_score", row.get("score", 0.0)))
            model_out = model
            usage = {}
        else:
            raise ValueError("rerank provider returned malformed payload")
        tokens = int(usage.get("prompt_tokens", usage.get("total_tokens", 0)) or 0)
        return {"scores": scores, "tokens": max(0, tokens), "latency_ms": int(elapsed), "model": model_out}


def _retry_after_seconds(exc: httpx.HTTPStatusError, *, default: float = 1.5, max_s: float = 3.0) -> float:
    """Parse numeric Retry-After header conservatively, capped to max_s seconds."""
    resp = getattr(exc, "response", None)
    raw = (resp.headers.get("Retry-After") if resp is not None else None) or ""
    raw = raw.strip()
    if raw:
        try:
            return max(0.0, min(max_s, float(raw)))
        except ValueError:
            pass
    return max(0.0, min(max_s, default))


def provider_failure_code(exc: Exception) -> str:
    """إرجاع تصنيف آمن للعطل دون تضمين URL أو نص استجابة أو أسرار."""
    if isinstance(exc, httpx.HTTPStatusError):
        status = getattr(getattr(exc, "response", None), "status_code", None)
        return f"HTTP_{status}" if isinstance(status, int) else "HTTP_STATUS_ERROR"
    if isinstance(exc, httpx.TimeoutException):
        return "TIMEOUT"
    if isinstance(exc, httpx.ConnectError):
        return "CONNECT_ERROR"
    if isinstance(exc, httpx.TransportError):
        return "TRANSPORT_ERROR"
    if isinstance(exc, OSError):
        return "IO_ERROR"
    if isinstance(exc, ValueError):
        return "INVALID_RESPONSE"
    return "PROVIDER_ERROR"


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

    def chat_cost(self, tokens_in: int, tokens_out: int, *,
                  cost_in_per_1k: float | None = None,
                  cost_out_per_1k: float | None = None) -> float:
        rate_in = self.input_per_1m / 1000 if cost_in_per_1k is None else cost_in_per_1k
        rate_out = self.output_per_1m / 1000 if cost_out_per_1k is None else cost_out_per_1k
        return estimate_cost_egp(tokens_in, tokens_out, rate_in, rate_out)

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
        repo: Any | None = None,
        budget_repository: Any | None = None,
        budget_lock_wait_sink: Callable[[float], None] | None = None,
        state_sync: Any | None = None,
        egress_mode: str | None = None,
    ) -> None:
        self._kek = kek
        self._transport = transport or HttpDiscovery()
        self._audit = audit_sink or (lambda _rec: None)
        self._allow_private = allow_private_hosts
        self.egress_mode = (egress_mode or os.getenv("EGRESS_MODE") or "global_cloud").strip().lower()
        self._assert_valid_egress_mode()
        # resolver قابل للحقن: يُستخدم فقط في الاختبارات، وفي الإنتاج يبقى socket.getaddrinfo.
        self._resolver = resolver
        self.cost_model = cost_model or CostModel()
        self._repo = repo
        self._state_sync = state_sync
        self._snapshot_lock = threading.Lock()
        self.providers: dict[str, Provider] = {}
        self.routes: list[Route] = []
        self.spent_egp: dict[str, float] = {}     # tenant_id -> استهلاك الشهر
        self.budget_cap_egp: dict[str, float] = {}
        self.tenant_max_tiers: dict[str, Tier] = {}
        self._seq = 0
        self._memory_budget_locks: dict[str, threading.Lock] = {}
        self._memory_budget_locks_guard = threading.Lock()
        self._memory_reservations: dict[str, dict[str, Any]] = {}
        self._memory_budget_warnings: set[tuple[str, str]] = set()
        self._budget_lock_wait_sink = budget_lock_wait_sink
        self._budget_repo = budget_repository
        if self._budget_repo is None and self._repo is not None:
            from db.repositories import BudgetRepo
            self._budget_repo = BudgetRepo(self._repo.f)
        if self._repo is not None:
            self._load_from_repo()

    def reload_from_repo(self) -> None:
        """Reload providers, routes, tenant tiers, and budgets atomically from PostgreSQL."""
        if self._repo is None:
            return
        self._load_from_repo()

    def _notify_state_changed(self, event: str, *, tenant_id: str | None = None,
                              entity_id: str | None = None) -> None:
        if self._repo is None or self._state_sync is None:
            return
        try:
            self._state_sync.publish(event, tenant_id=tenant_id, entity_id=entity_id)
        except Exception:  # noqa: BLE001 - DB commit already succeeded
            pass

    def _load_from_repo(self) -> None:
        new_tiers = {
            tenant_id: Tier.parse(tier)
            for tenant_id, tier in self._repo.tenant_max_tiers().items()
        }
        models_by_pid = self._repo.all_models()
        new_providers: dict[str, Provider] = {}
        for row in self._repo.list_all():
            pid = str(row["id"])
            sealed = None
            if row.get("api_key_ct") and row.get("api_key_nonce") and row.get("api_key_tag"):
                sealed = SealedKey(
                    ct=bytes(row["api_key_ct"]),
                    nonce=bytes(row["api_key_nonce"]),
                    tag=bytes(row["api_key_tag"]),
                    fingerprint=row.get("key_fingerprint") or "",
                )
            stored_model_names = {m.get("model_name") for m in models_by_pid.get(pid, [])}
            stale_demo = row["slug"] == "demo-onprem" or bool(
                stored_model_names & {"demo-llm", "demo-embed"})
            last_at = row.get("last_check_at")
            unverified = sealed is None or last_at is None
            prov_models = [
                ProviderModel(
                    model_name=m["model_name"],
                    supports_tools=bool(m.get("supports_tools")),
                    supports_vision=bool(m.get("supports_vision")),
                    supports_json=bool(m.get("supports_json")),
                    context_window=m.get("context_window"),
                    dim=m.get("dim"),
                )
                for m in models_by_pid.get(pid, [])
                if not (stale_demo or unverified)
            ]
            tier = Tier.parse(row["sovereignty_tier"])
            tenant_id = str(row["tenant_id"]) if row.get("tenant_id") else None
            tenant_max = new_tiers.get(tenant_id) if tenant_id else None
            blocked_by_egress = int(tier) > int(self._EGRESS_MAX_TIER[self.egress_mode])
            blocked_by_tenant = tenant_id is not None and tenant_max is None
            blocked_by_tier_cap = tenant_max is not None and int(tier) > int(tenant_max)
            new_providers[pid] = Provider(
                id=pid,
                slug=row["slug"],
                display_name=row["display_name"],
                base_url=row["base_url"],
                tier=tier,
                tenant_id=tenant_id,
                status="failed" if stale_demo or unverified or blocked_by_egress or blocked_by_tenant or blocked_by_tier_cap else row["status"],
                sealed=sealed,
                allowed_hosts=tuple(row.get("allowed_hosts") or ()),
                extra_body=dict(row.get("extra_body") or {}),
                models=prov_models,
                last_check_at=last_at.timestamp() if last_at else None,
                last_check_error=(
                    "stored discovery data is not from an HTTP provider response" if stale_demo
                    else "provider has no sealed key or successful HTTP discovery record" if unverified
                    else f"provider tier {tier.label} is forbidden by EGRESS_MODE={self.egress_mode}"
                    if blocked_by_egress else
                    f"provider tenant is inactive or missing: {tenant_id}" if blocked_by_tenant else
                    f"provider tier {tier.label} exceeds tenant max_tier={tenant_max.label}" if blocked_by_tier_cap else
                    row.get("last_check_error")),
            )
        loaded_routes: list[Route] = []
        for r in self._repo.all_routes():
            loaded_routes.append(Route(
                task_profile=r["task_profile"],
                priority=int(r["priority"]),
                provider_id=str(r["provider_id"]),
                model_name=r["model_name"],
                min_tier=Tier.parse(r["min_tier"]),
                is_enabled=bool(r["is_enabled"]),
                cost_in_per_1k=float(r.get("cost_in_per_1k") or 0.0),
                cost_out_per_1k=float(r.get("cost_out_per_1k") or 0.0),
                tenant_id=str(r["tenant_id"]) if r.get("tenant_id") else None,
            ))
        new_routes = sorted(loaded_routes, key=lambda r: (r.task_profile, r.priority))
        new_budgets = self._repo.tenant_budgets()
        new_spend = self._repo.all_month_spend()
        with self._snapshot_lock:
            self.tenant_max_tiers = new_tiers
            self.providers = new_providers
            # PostgreSQL model_routes is the sole source of truth (no silent in-memory derivation).
            self.routes = new_routes
            self.budget_cap_egp.update(new_budgets)
            self.spent_egp.update(new_spend)

    @staticmethod
    def _route_model_alias(provider: Provider, configured_name: str) -> str:
        """Resolve a persisted short model id only when discovery has one unique match."""
        model_names = [model.model_name for model in provider.models]
        if configured_name in model_names:
            return configured_name
        suffix = configured_name.rsplit("/", 1)[-1].casefold()
        matches = [name for name in model_names if name.rsplit("/", 1)[-1].casefold() == suffix]
        return matches[0] if len(matches) == 1 else configured_name

    @staticmethod
    def _automatic_model_rank(provider: Provider, task_profile: str, model_name: str) -> int | None:
        """Rank only discovered, task-appropriate open-weight models for automatic routes."""
        name = model_name.rsplit("/", 1)[-1].casefold()
        if provider.tier is Tier.EGYPT_SOVEREIGN and name.startswith(("gpt-", "claude-", "gemini-")):
            return None
        if task_profile == "embedding":
            if "embeddinggemma" in name:
                return 0
            if "bge-m3" in name:
                return 1
            if "multilingual-e5-large" in name:
                return 2
            return None
        if task_profile not in {"chat_fast", "chat_reasoning"}:
            return None
        if any(part in name for part in ("image", "rerank", "embedding", "-vl", "vision", "coder")):
            return None
        if name.startswith("qwen3.8-27b-fp8"):
            return 0
        if name.startswith("qwen"):
            return 1
        if name.startswith(("deepseek", "glm", "llama", "mistral", "gemma", "granite", "nemotron")):
            return 2
        return None

    def _route_is_usable(self, route: Route, tenant_id: str | None) -> bool:
        provider = self.providers.get(route.provider_id)
        if (provider is None or not route.is_enabled or provider.status != "active"
                or provider.sealed is None or route.model_name not in {m.model_name for m in provider.models}
                or route.tenant_id not in (None, tenant_id)
                or provider.tenant_id not in (None, tenant_id)
                or int(provider.tier) > int(route.min_tier)):
            return False
        try:
            self._assert_provider_tier_allowed(provider.tier, provider.tenant_id or tenant_id)
        except PolicyViolation:
            return False
        return True

    def _reconcile_runtime_routes(self) -> None:
        """Repair aliases and derive safe routes in memory; never rewrite stored route rows."""
        configured = [route for route in self.routes if not route.automatic]
        for route in configured:
            provider = self.providers.get(route.provider_id)
            if provider is not None:
                route.model_name = self._route_model_alias(provider, route.model_name)

        scopes = {route.tenant_id for route in configured}
        generated: list[Route] = []
        for tenant_id in scopes:
            task_profiles = {route.task_profile for route in configured
                             if route.tenant_id == tenant_id}
            if "chat_fast" in task_profiles:
                task_profiles.add("chat_reasoning")
            for task_profile in ("chat_fast", "chat_reasoning", "embedding"):
                if task_profile not in task_profiles:
                    continue
                task_routes = [route for route in configured
                               if route.task_profile == task_profile and route.tenant_id == tenant_id]
                if any(self._route_is_usable(route, tenant_id) for route in task_routes):
                    continue

                source_routes = task_routes
                if task_profile == "chat_reasoning":
                    source_routes = [route for route in configured
                                     if route.task_profile == "chat_fast"
                                     and route.tenant_id == tenant_id] + task_routes
                ranked: list[tuple[int, int, int, str, Provider, Route, str]] = []
                for source in source_routes:
                    provider = self.providers.get(source.provider_id)
                    if (provider is None or provider.status != "active" or provider.sealed is None
                            or provider.tier is Tier.GLOBAL_CLOUD
                            or provider.tenant_id not in (None, tenant_id)):
                        continue
                    try:
                        self._assert_provider_tier_allowed(provider.tier, provider.tenant_id or tenant_id)
                    except PolicyViolation:
                        continue
                    for model in provider.models:
                        rank = self._automatic_model_rank(provider, task_profile, model.model_name)
                        if rank is not None:
                            ranked.append((rank, source.priority, int(provider.tier),
                                           provider.slug, provider, source, model.model_name))
                if not ranked:
                    continue
                _, _, _, _, provider, source, model_name = min(ranked, key=lambda item: item[:4])
                priority = max((route.priority for route in task_routes), default=-1) + 1
                generated.append(Route(
                    task_profile=task_profile,
                    priority=priority,
                    provider_id=provider.id,
                    model_name=model_name,
                    min_tier=provider.tier,
                    is_enabled=True,
                    cost_in_per_1k=source.cost_in_per_1k,
                    cost_out_per_1k=source.cost_out_per_1k,
                    tenant_id=tenant_id,
                    automatic=True,
                ))
        self.routes = sorted(configured + generated, key=lambda route: (route.task_profile, route.priority))

    def save_provider(self, provider: Provider) -> None:
        if self._repo is None:
            return
        saved_id = self._repo.upsert_provider(
            provider_id=provider.id,
            tenant_id=provider.tenant_id,
            slug=provider.slug,
            display_name=provider.display_name,
            base_url=provider.base_url,
            sovereignty_tier=provider.tier.label,
            sealed_ct=provider.sealed.ct if provider.sealed else None,
            sealed_nonce=provider.sealed.nonce if provider.sealed else None,
            sealed_tag=provider.sealed.tag if provider.sealed else None,
            key_fingerprint=provider.sealed.fingerprint if provider.sealed else None,
            allowed_hosts=provider.allowed_hosts,
            extra_body=provider.extra_body,
            status=provider.status,
        )
        if saved_id != provider.id:
            self.providers.pop(provider.id, None)
            provider.id = saved_id
            self.providers[saved_id] = provider
        self._notify_state_changed("provider.updated", tenant_id=provider.tenant_id, entity_id=provider.id)

    # ------------------------- إدارة المزوّدين ------------------------
    def _next_id(self) -> str:
        if self._repo is not None:
            return str(uuid.uuid4())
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
        self._assert_provider_tier_allowed(tier, tenant_id)
        normalized = normalize_openai_base_url(base_url)
        verdict = validate_base_url(
            normalized,
            allow_private=self._private_allowed_for(tier),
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
        self.save_provider(provider)
        self._audit({"action": "provider.create", "provider_id": provider.id, "tenant_id": tenant_id,
                     "sovereignty_tier": tier.label, "slug": slug})

        if auto_discover:
            self.test_provider(provider.id)
        return provider

    def test_provider(self, provider_id: str) -> dict[str, Any]:
        """يختبر GET /models بعد تطبيق السيادة وفحص DNS/SSRF في كل مرة."""
        p = self.providers[provider_id]
        started = time.perf_counter()
        key: str | None = None
        try:
            self._assert_provider_tier_allowed(p.tier, p.tenant_id)
            if p.sealed is None:
                raise ValueError("provider has no sealed key")
            normalized = normalize_openai_base_url(p.base_url)
            verdict = validate_base_url(
                normalized,
                allow_private=self._private_allowed_for(p.tier),
                allowed_hosts=p.allowed_hosts,
                resolver=self._resolver,
            )
            models_url = assert_provider_endpoint(verdict, path="/models")
            key = open_sealed(p.sealed, self._kek, provider_slug=p.slug, tenant_id=p.tenant_id)
            raw_models, latency = self._transport.list_models(models_url, key, p.extra_body)
            p.models = [self._map_model(m) for m in raw_models if isinstance(m, dict)]
            p.status = "active" if p.models else "failed"
            p.last_check_error = None if p.models else "provider returned no models"
            result = {
                "ok": bool(p.models),
                "error_code": None if p.models else "NO_MODELS",
                "latency_ms": int(latency),
                "models": [m.__dict__ for m in p.models],
                "capabilities_probe": {
                    "tools": any(m.supports_tools for m in p.models),
                    "json_mode": any(m.supports_json for m in p.models),
                    "vision": any(m.supports_vision for m in p.models),
                },
                "error": p.last_check_error,
            }
        except (PolicyViolation, SSRFError, httpx.HTTPError, ValueError, OSError) as exc:
            p.models = []
            p.status = "failed"
            p.last_check_error = str(exc)
            result = {"ok": False,
                      "error_code": getattr(exc, "code", type(exc).__name__).upper(),
                      "latency_ms": int((time.perf_counter() - started) * 1000), "models": [],
                      "capabilities_probe": {}, "error": p.last_check_error}
        finally:
            if key is not None:
                del key
            p.last_check_at = time.time()

        if self._repo is not None:
            self._repo.set_status(p.id, p.status, p.last_check_error)
            self._repo.replace_models(p.id, [m.__dict__ for m in p.models])
            self._notify_state_changed("provider.tested", tenant_id=p.tenant_id, entity_id=p.id)
        else:
            self._reconcile_runtime_routes()
        model_names = [m.model_name for m in p.models]
        action = ("provider.test.success" if result["ok"] else
                  f"provider.test.failed:{result.get('error_code', 'UNKNOWN_ERROR')}")
        self._audit({"action": action, "provider_id": p.id, "tenant_id": p.tenant_id,
                     "model_name": model_names[0] if model_names else None,
                     "sovereignty_tier": p.tier.label, "cost_egp": 0.0,
                     "latency_ms": int((time.perf_counter() - started) * 1000),
                     "ok": result["ok"], "models": model_names,
                     "error": result.get("error")})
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

    # ------------------------- السيادة والمسارات -----------------------
    _EGRESS_MAX_TIER = {
        "air_gapped": Tier.AIR_GAPPED,
        "restricted": Tier.EGYPT_SOVEREIGN,
        "egypt_sovereign": Tier.EGYPT_SOVEREIGN,
        "global_cloud": Tier.GLOBAL_CLOUD,
    }

    def _assert_valid_egress_mode(self) -> None:
        if self.egress_mode not in self._EGRESS_MAX_TIER:
            raise ValueError(f"unsupported EGRESS_MODE: {self.egress_mode!r}")

    def _assert_tier_allowed(self, tier: Tier) -> None:
        ceiling = self._EGRESS_MAX_TIER[self.egress_mode]
        if int(tier) > int(ceiling):
            raise PolicyViolation(
                f"provider tier {tier.label} is forbidden by EGRESS_MODE={self.egress_mode}",
                requested_tier=ceiling, code="EGRESS_MODE_BLOCKED")

    def _assert_provider_tier_allowed(self, tier: Tier, tenant_id: str | None) -> None:
        self._assert_tier_allowed(tier)
        if tenant_id is None:
            return
        tenant_max = None
        if self._repo is not None:
            value = self._repo.tenant_max_tier(tenant_id)
            if value is None:
                raise PolicyViolation(
                    f"tenant {tenant_id} is missing or inactive",
                    requested_tier=Tier.AIR_GAPPED, code="TENANT_NOT_FOUND")
            tenant_max = Tier.parse(value)
            self.tenant_max_tiers[tenant_id] = tenant_max
        else:
            tenant_max = self.tenant_max_tiers.get(tenant_id)
        if tenant_max is not None and int(tier) > int(tenant_max):
            raise PolicyViolation(
                f"provider tier {tier.label} exceeds tenant max_tier={tenant_max.label}",
                requested_tier=tenant_max, code="TENANT_TIER_BLOCKED")

    def _tenant_ceiling(self, tenant_id: str | None) -> Tier:
        egress_ceiling = self._EGRESS_MAX_TIER[self.egress_mode]
        if tenant_id is None:
            return egress_ceiling
        tenant_max = self.tenant_max_tiers.get(tenant_id)
        if self._repo is not None:
            value = self._repo.tenant_max_tier(tenant_id)
            if value is None:
                raise PolicyViolation(
                    f"tenant {tenant_id} is missing or inactive",
                    requested_tier=Tier.AIR_GAPPED, code="TENANT_NOT_FOUND")
            tenant_max = Tier.parse(value)
            self.tenant_max_tiers[tenant_id] = tenant_max
        return min(egress_ceiling, tenant_max) if tenant_max is not None else egress_ceiling

    def resolve_chat_tier(self, tenant_id: str | None,
                          requested_tier: Tier | str | None = None) -> Tier:
        """Default chat to the effective tenant ceiling; reject any relaxation."""
        ceiling = self._tenant_ceiling(tenant_id)
        if requested_tier is None:
            return ceiling

        requested = Tier.parse(requested_tier)
        self._assert_tier_allowed(requested)
        if int(requested) > int(ceiling):
            raise PolicyViolation(
                f"requested tier {requested.label} exceeds tenant ceiling={ceiling.label}",
                requested_tier=ceiling, code="TENANT_TIER_BLOCKED")
        return requested

    def _private_allowed_for(self, tier: Tier) -> bool:
        return self._allow_private and tier is Tier.AIR_GAPPED

    def _provider_endpoint(self, provider: Provider, path: str) -> str:
        verdict = validate_base_url(
            provider.base_url,
            allow_private=self._private_allowed_for(provider.tier),
            allowed_hosts=provider.allowed_hosts,
            resolver=self._resolver,
        )
        return assert_provider_endpoint(verdict, path=path)

    def set_routes(self, routes: list[Route]) -> None:
        """يتحقق من السيادة والمالك ووجود النموذج الحقيقي قبل حفظ أي مسار."""
        routes = [route for route in routes if not route.automatic]
        previous_tenants = {r.tenant_id for r in self.routes}
        new_tenants: set[str | None] = set()
        seen_priorities: set[tuple[str | None, str, int]] = set()
        for r in routes:
            prov = self.providers.get(r.provider_id)
            if prov is None:
                raise ValueError(f"unknown provider in route: {r.provider_id}")
            route_tenant_id = r.tenant_id if r.tenant_id is not None else prov.tenant_id
            if prov.tenant_id is not None and route_tenant_id != prov.tenant_id:
                raise ValueError("route tenant does not own provider")
            r.tenant_id = route_tenant_id
            self._assert_provider_tier_allowed(prov.tier, route_tenant_id)
            new_tenants.add(route_tenant_id)
            unique = (route_tenant_id, r.task_profile, r.priority)
            if unique in seen_priorities:
                raise ValueError(f"duplicate route priority: {r.task_profile}/{r.priority}")
            seen_priorities.add(unique)
            if int(prov.tier) > int(r.min_tier):
                raise PolicyViolation(
                    f"route {r.task_profile}/{r.model_name} requires tier {r.min_tier.label} "
                    f"but provider {prov.slug} is {prov.tier.label}",
                    requested_tier=r.min_tier,
                    code="ROUTE_PROVIDER_TIER_MISMATCH",
                )
            if r.is_enabled and prov.status != "active":
                raise PolicyViolation(f"provider {prov.slug} is not active after a successful test",
                                      requested_tier=r.min_tier, code="PROVIDER_NOT_VERIFIED")
            if r.is_enabled and r.model_name not in {m.model_name for m in prov.models}:
                raise PolicyViolation(f"model {r.model_name!r} was not returned by provider discovery",
                                      requested_tier=r.min_tier, code="ROUTE_MODEL_UNAVAILABLE")
        self.routes = sorted(routes, key=lambda r: (r.task_profile, r.priority))
        if self._repo is not None:
            by_tenant: dict[str | None, list[dict[str, Any]]] = {}
            for tid in previous_tenants | new_tenants:
                by_tenant[tid] = []
            for r in self.routes:
                tid = r.tenant_id
                by_tenant.setdefault(tid, []).append({
                    "task_profile": r.task_profile,
                    "priority": r.priority,
                    "provider_id": r.provider_id,
                    "model_name": r.model_name,
                    "min_tier": r.min_tier.label,
                    "is_enabled": r.is_enabled,
                    "cost_in_per_1k": r.cost_in_per_1k,
                    "cost_out_per_1k": r.cost_out_per_1k,
                })
            for tid, items in by_tenant.items():
                self._repo.replace_routes(tid, items)
                self._notify_state_changed("routes.replaced", tenant_id=tid)

    def candidates(self, task_profile: str, tenant_id: str | None) -> list[ProviderRef]:
        chained = [r for r in self.routes if r.task_profile == task_profile and r.is_enabled
                   and r.tenant_id in (None, tenant_id)]
        ceiling = self._tenant_ceiling(tenant_id)
        return [
            self.providers[r.provider_id].ref()
            for r in chained
            if r.tenant_id in (None, tenant_id)
            and r.provider_id in self.providers
            and self.providers[r.provider_id].tenant_id in (None, tenant_id)
            and int(self.providers[r.provider_id].tier) <= int(ceiling)
        ]

    def routes_for_tenant(self, tenant_id: str) -> list[dict[str, Any]]:
        """المسارات الفعالة في الذاكرة، بما فيها الإصلاحات المؤقتة غير المكتوبة للقاعدة."""
        routes = []
        for route in self.routes:
            provider = self.providers.get(route.provider_id)
            if (provider is None or route.tenant_id not in (None, tenant_id)
                    or provider.tenant_id not in (None, tenant_id)):
                continue
            routes.append({"task_profile": route.task_profile, "priority": route.priority,
                           "provider_id": provider.id, "provider_slug": provider.slug,
                           "provider_name": provider.display_name, "model_name": route.model_name,
                           "min_tier": route.min_tier.label, "is_enabled": route.is_enabled,
                           "provider_status": provider.status})
        return routes

    def decide(self, task_profile: str, requested_tier: Tier | str, tenant_id: str | None = None) -> tuple[Provider, Route]:
        requested = Tier.parse(requested_tier)
        self._assert_tier_allowed(requested)
        refs = self.candidates(task_profile, tenant_id)
        decision = select_provider(requested, refs)
        route = next(r for r in self.routes if r.provider_id == decision.provider.id
                     and r.task_profile == task_profile and r.tenant_id in (None, tenant_id))
        return self.providers[decision.provider.id], route

    def has_enabled_route(self, task_profile: str, tenant_id: str | None = None) -> bool:
        """Read-only check for an enabled route without emitting route.denied audit events."""
        return any(
            r.task_profile == task_profile
            and r.is_enabled
            and (tenant_id is None or r.tenant_id in (None, tenant_id))
            for r in self.routes
        )

    def set_budget(self, tenant_id: str, cap_egp: float) -> None:
        self.budget_cap_egp[tenant_id] = cap_egp
        if self._repo is not None:
            self._repo.set_tenant_budget(tenant_id, cap_egp)

    def budget_status(self, tenant_id: str) -> dict[str, Any]:
        if self._budget_repo is not None:
            month_key = datetime.now(timezone.utc).strftime("%Y-%m")
            status = self._budget_repo.status(tenant_id, month_key)
            if status.pop("warning_event", False):
                self._audit({"action": "budget.warning", "tenant_id": tenant_id,
                             "cost_egp": 0.0, "threshold_pct": 80,
                             "month_key": month_key})
            return status

        lock = self._memory_budget_lock(tenant_id)
        with lock:
            now = time.time()
            for reservation in self._memory_reservations.values():
                if reservation["tenant_id"] == tenant_id and reservation["expires_at"] <= now:
                    reservation["status"] = "expired"
            spent = self.spent_egp.get(tenant_id, 0.0)
            cap = self.budget_cap_egp.get(tenant_id, 0.0)
            reserved = sum(r["reserved_egp"] for r in self._memory_reservations.values()
                           if r["tenant_id"] == tenant_id and r["status"] == "reserved")
            return {
                "spent_egp": round(spent, 6), "reserved_egp": round(reserved, 6),
                "cap_egp": cap,
                "remaining_egp": None if cap <= 0 else round(max(cap - spent - reserved, 0.0), 6),
                "is_blocked": is_budget_exceeded(spent + reserved, cap),
                "warning": cap > 0 and spent / cap >= 0.8,
                "utilization_pct": None if cap <= 0 else round(spent / cap * 100, 2),
            }

    def _memory_budget_lock(self, tenant_id: str) -> threading.Lock:
        with self._memory_budget_locks_guard:
            return self._memory_budget_locks.setdefault(tenant_id, threading.Lock())

    def _reserve_budget(self, *, tenant_id: str | None, estimated_cost_egp: float,
                        provider: Provider, route: Route, requested: Tier) -> dict[str, str] | None:
        month_key = datetime.now(timezone.utc).strftime("%Y-%m")
        if self._budget_repo is not None:
            if tenant_id is None:
                raise PolicyViolation(
                    "تعذّر التحقق من سقف الميزانية دون هوية مستأجر.",
                    requested_tier=requested, code="TENANT_NOT_FOUND")
            outcome = self._budget_repo.reserve(tenant_id, month_key, estimated_cost_egp)
            if self._budget_lock_wait_sink is not None:
                self._budget_lock_wait_sink(float(outcome["lock_wait_ms"]))
            if outcome["warning_event"]:
                self._audit({"action": "budget.warning", "tenant_id": tenant_id,
                             "cost_egp": 0.0, "threshold_pct": 80,
                             "month_key": month_key})
            if outcome["blocked"]:
                self._audit({"action": "budget.blocked", "tenant_id": tenant_id,
                             "provider_id": provider.id, "model_name": route.model_name,
                             "sovereignty_tier": requested.label, "cost_egp": 0.0,
                             "projected_cost_egp": estimated_cost_egp})
                raise PolicyViolation(
                    "تجاوزت تكلفة هذا الطلب سقف الميزانية الشهرية؛ رُفض قبل الاتصال بالمزوّد.",
                    requested_tier=requested, code="BUDGET_EXCEEDED")
            if outcome["reservation_id"] is None:
                raise RuntimeError("budget reservation was not created")
            return {"reservation_id": outcome["reservation_id"], "month_key": month_key}

        key = tenant_id or ""
        lock = self._memory_budget_lock(key)
        with lock:
            now = time.time()
            for item in self._memory_reservations.values():
                if (item["tenant_id"] == key and item["status"] == "reserved"
                        and item["expires_at"] <= now):
                    item["status"] = "expired"
            active = sum(r["reserved_egp"] for r in self._memory_reservations.values()
                         if r["tenant_id"] == key and r["status"] == "reserved"
                         and r["expires_at"] > now)
            cap = self.budget_cap_egp.get(key, 0.0)
            spent = self.spent_egp.get(key, 0.0)
            reservation_id = None
            if is_budget_exceeded(spent + active, cap, estimated_cost_egp):
                blocked = True
            else:
                blocked = False
                reservation_id = str(uuid.uuid4())
                self._memory_reservations[reservation_id] = {
                    "tenant_id": key, "month_key": month_key,
                    "reserved_egp": estimated_cost_egp,
                    "expires_at": now + 300, "status": "reserved",
                }
        if blocked:
            self._audit({"action": "budget.blocked", "tenant_id": tenant_id,
                         "provider_id": provider.id, "model_name": route.model_name,
                         "sovereignty_tier": requested.label, "cost_egp": 0.0,
                         "projected_cost_egp": estimated_cost_egp})
            raise PolicyViolation(
                "تجاوزت تكلفة هذا الطلب سقف الميزانية الشهرية؛ رُفض قبل الاتصال بالمزوّد.",
                requested_tier=requested, code="BUDGET_EXCEEDED")
        if reservation_id is None:
            raise RuntimeError("in-memory budget reservation was not created")
        return {"reservation_id": reservation_id, "month_key": month_key}

    def _settle_budget(self, reservation: dict[str, str] | None, tenant_id: str | None,
                       actual_cost_egp: float) -> None:
        if reservation is None:
            self.spent_egp[tenant_id or ""] = self.spent_egp.get(tenant_id or "", 0.0) + actual_cost_egp
            return
        reservation_id, month_key = reservation["reservation_id"], reservation["month_key"]
        if self._budget_repo is not None:
            result = self._budget_repo.settle(reservation_id, tenant_id or "", month_key,
                                              actual_cost_egp)
            self.spent_egp[tenant_id or ""] = result["spent_egp"]
            if result["warning_event"]:
                self._audit({"action": "budget.warning", "tenant_id": tenant_id,
                             "cost_egp": 0.0, "threshold_pct": 80,
                             "month_key": month_key})
            return
        key = tenant_id or ""
        with self._memory_budget_lock(key):
            item = self._memory_reservations.get(reservation_id)
            if item is None or item["status"] == "settled":
                return
            item["status"] = "settled"
            item["actual_egp"] = actual_cost_egp
            item["settled_at"] = time.time()
            self.spent_egp[key] = self.spent_egp.get(key, 0.0) + actual_cost_egp
            cap = self.budget_cap_egp.get(key, 0.0)
            warning_key = (key, month_key)
            warn = cap > 0 and self.spent_egp[key] / cap >= 0.8
            if warn and warning_key not in self._memory_budget_warnings:
                self._memory_budget_warnings.add(warning_key)
                emit_warning = True
            else:
                emit_warning = False
        if emit_warning:
            self._audit({"action": "budget.warning", "tenant_id": tenant_id,
                         "cost_egp": 0.0, "threshold_pct": 80,
                         "month_key": month_key})

    def _release_budget(self, reservation: dict[str, str] | None,
                        tenant_id: str | None) -> None:
        if reservation is None:
            return
        reservation_id, month_key = reservation["reservation_id"], reservation["month_key"]
        if self._budget_repo is not None:
            self._budget_repo.release(reservation_id, tenant_id or "", month_key)
            return
        with self._memory_budget_lock(tenant_id or ""):
            item = self._memory_reservations.get(reservation_id)
            if item and item["status"] == "reserved":
                item["status"] = "released" if item["expires_at"] > time.time() else "expired"

    # --------------------- تضمين (WP-2) -------------------------------
    def embed(self, *, model: str, inputs: list[str],
              requested_tier: Tier | str | None = None,
              tenant_id: str | None = None) -> list[list[float]]:
        return self._embed(model=model, inputs=inputs,
                           requested_tier=requested_tier, tenant_id=tenant_id)

    def _embed(self, *, model: str, inputs: list[str],
               requested_tier: Tier | str | None,
               tenant_id: str | None) -> list[list[float]]:
        """تضمين فعلي عبر البوابة، والسيادة الافتراضية مشتقة من EGRESS_MODE."""
        requested = (Tier.parse(requested_tier) if requested_tier is not None
                     else self._EGRESS_MAX_TIER[self.egress_mode])
        self._assert_tier_allowed(requested)
        provider, route = self._decide_embedding(model, requested, tenant_id)
        estimate_tokens = sum(len(text.encode("utf-8")) + 4 for text in inputs)
        projected_cost = estimate_cost_egp(estimate_tokens, 0,
                                           route.cost_in_per_1k, route.cost_out_per_1k)
        if provider.sealed is None:
            raise PolicyViolation("provider has no sealed API key", requested_tier=requested,
                                  code="NO_ELIGIBLE_PROVIDER")
        key = open_sealed(provider.sealed, self._kek, provider_slug=provider.slug,
                          tenant_id=provider.tenant_id)
        reservation = None
        embed_started = time.perf_counter()
        try:
            reservation = self._reserve_budget(
                tenant_id=tenant_id, estimated_cost_egp=projected_cost,
                provider=provider, route=route, requested=requested)
            result = self._transport.embed(self._provider_endpoint(provider, "/embeddings"),
                                           key, route.model_name, inputs)
        except Exception as exc:  # noqa: BLE001 - release even on unexpected transport failures
            self._release_budget(reservation, tenant_id)
            if not isinstance(exc, PolicyViolation):
                elapsed_s = time.perf_counter() - embed_started
                failure_code = provider_failure_code(exc)
                status = getattr(getattr(exc, "response", None), "status_code", None)
                total_chars = sum(len(t) for t in inputs)
                logger.warning(
                    "EMBEDDING_FAILED provider=%s model=%s exc=%s code=%s status=%s elapsed_s=%.3f batch_size=%d chars=%d",
                    provider.slug, route.model_name, type(exc).__name__, failure_code,
                    status, elapsed_s, len(inputs), total_chars,
                )
                self._audit({"action": f"embed.provider_failed:{failure_code}",
                             "tenant_id": tenant_id, "provider_id": provider.id,
                             "model_name": route.model_name,
                             "sovereignty_tier": provider.tier.label, "cost_egp": 0.0,
                             "batch_size": len(inputs), "chars": total_chars,
                             "elapsed_ms": int(elapsed_s * 1000)})
            raise
        finally:
            del key
        try:
            vectors = result.get("vectors") or []
            if len(vectors) != len(inputs) or any(not isinstance(v, list) for v in vectors):
                raise ValueError("provider returned malformed embedding vectors")
            if result.get("model") and result["model"] != route.model_name:
                raise ValueError(
                    f"provider returned model {result['model']!r}, expected {route.model_name!r}")
            cost = estimate_cost_egp(result["tokens"], 0,
                                      route.cost_in_per_1k, route.cost_out_per_1k)
        except Exception:
            # The provider may have billed a malformed response; settle conservatively.
            self._settle_budget(reservation, tenant_id, projected_cost)
            raise
        self._settle_budget(reservation, tenant_id, cost)
        self._audit({"action": "embed.completion", "tenant_id": tenant_id,
                     "provider_id": provider.id, "model_name": route.model_name,
                     "sovereignty_tier": provider.tier.label, "cost_egp": cost,
                     "usage": {"tokens": result.get("tokens", 0)}})
        return vectors

    def _decide_embedding(self, model: str, requested: Tier,
                          tenant_id: str | None) -> tuple[Provider, Route]:
        """مسارات التضمين: يطابق model_name مع tenant والسيادة قبل الاختيار."""
        self._assert_tier_allowed(requested)
        ceiling = self._tenant_ceiling(tenant_id)
        eligible = [r for r in self.routes if r.task_profile == "embedding" and r.is_enabled
                    and r.tenant_id in (None, tenant_id)
                    and r.provider_id in self.providers
                    and self.providers[r.provider_id].tenant_id in (None, tenant_id)
                    and int(self.providers[r.provider_id].tier) <= int(ceiling)]
        exact = [r for r in eligible if r.model_name == model]
        if exact:
            candidates = exact
        else:
            short_name = model.rsplit("/", 1)[-1]
            suffix_matches = [r for r in eligible
                              if r.model_name.rsplit("/", 1)[-1] == short_name]
            # Accept a short configured ID only when it resolves to one full model ID.
            full_names = {r.model_name for r in suffix_matches}
            candidates = suffix_matches if len(full_names) == 1 else []
        if candidates:
            refs = [self.providers[r.provider_id].ref() for r in candidates]
            decision = select_provider(requested, refs)
            return self.providers[decision.provider.id], next(
                r for r in candidates if r.provider_id == decision.provider.id)
        raise PolicyViolation(f"no eligible explicit embedding route for model {model!r}",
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
        return self._complete_text(
            task_profile=task_profile, messages=messages, requested_tier=requested_tier,
            tenant_id=tenant_id, max_tokens=max_tokens, temperature=temperature)

    def _complete_text(
        self, *, task_profile: str, messages: list[dict[str, str]],
        requested_tier: Tier | str, tenant_id: str | None, max_tokens: int, temperature: float,
    ) -> dict[str, Any]:
        requested = Tier.parse(requested_tier)
        try:
            provider, route = self.decide(task_profile, requested, tenant_id)
        except PolicyViolation as exc:
            self._audit({"action": "route.denied", "tenant_id": tenant_id,
                         "sovereignty_tier": requested.label, "code": exc.code,
                         "task_profile": task_profile})
            raise

        estimated_input_tokens = sum(
            len(m.get("content", "").encode("utf-8")) + 4 for m in messages)
        projected_cost = self.cost_model.chat_cost(
            estimated_input_tokens, max_tokens,
            cost_in_per_1k=route.cost_in_per_1k,
            cost_out_per_1k=route.cost_out_per_1k)

        if provider.sealed is None:
            raise PolicyViolation("provider has no sealed API key", requested_tier=requested,
                                  code="NO_ELIGIBLE_PROVIDER")
        key = open_sealed(provider.sealed, self._kek, provider_slug=provider.slug,
                          tenant_id=provider.tenant_id)  # type: ignore[arg-type]
        payload = {"model": route.model_name, "messages": messages,
                   "max_tokens": max_tokens, "temperature": temperature,
                   **{k: v for k, v in provider.extra_body.items() if k != "reasoning_effort"}}
        if "reasoning_effort" in provider.extra_body:
            payload["reasoning_effort"] = provider.extra_body["reasoning_effort"].get(
                task_profile, provider.extra_body["reasoning_effort"].get("default", "medium"))
        reservation = None
        try:
            reservation = self._reserve_budget(
                tenant_id=tenant_id, estimated_cost_egp=projected_cost,
                provider=provider, route=route, requested=requested)
            result = self._transport.chat(self._provider_endpoint(provider, "/chat/completions"),
                                          key, payload)
        except Exception as exc:  # noqa: BLE001 - release even on unexpected transport failures
            self._release_budget(reservation, tenant_id)
            if not isinstance(exc, PolicyViolation):
                self._audit({"action": f"chat.provider_failed:{provider_failure_code(exc)}",
                             "tenant_id": tenant_id, "provider_id": provider.id,
                             "model_name": route.model_name,
                             "sovereignty_tier": provider.tier.label, "cost_egp": 0.0})
            raise
        finally:
            del key

        if result.get("model") != route.model_name:
            self._settle_budget(reservation, tenant_id, projected_cost)
            error = f"provider returned model {result.get('model')!r}, expected {route.model_name!r}"
            self._audit({"action": "chat.provider_failed", "tenant_id": tenant_id,
                         "provider_id": provider.id, "model_name": route.model_name,
                         "sovereignty_tier": provider.tier.label, "cost_egp": 0.0,
                         "error": error})
            raise ValueError(error)
        if not str(result.get("text") or "").strip():
            self._settle_budget(reservation, tenant_id, projected_cost)
            error = "provider returned an empty completion"
            self._audit({"action": "chat.provider_failed", "tenant_id": tenant_id,
                         "provider_id": provider.id, "model_name": route.model_name,
                         "sovereignty_tier": provider.tier.label, "cost_egp": 0.0,
                         "error": error})
            raise ValueError(error)

        try:
            cost = self.cost_model.chat_cost(
                result["tokens_in"], result["tokens_out"],
                cost_in_per_1k=route.cost_in_per_1k,
                cost_out_per_1k=route.cost_out_per_1k)
        except Exception:
            # A malformed HTTP response may already be billable; settle the estimate.
            self._settle_budget(reservation, tenant_id, projected_cost)
            raise
        self._settle_budget(reservation, tenant_id, cost)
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

    def stream_text(
        self,
        *,
        task_profile: str,
        messages: list[dict[str, str]],
        requested_tier: Tier | str,
        tenant_id: str | None = None,
        max_tokens: int = 700,
        temperature: float = 0.1,
    ):
        """نداء محادثة متدفّق عبر البوابة مع حجز الميزانية قبل فتح البث وتسويتها عند الإتمام."""
        requested = Tier.parse(requested_tier)
        try:
            provider, route = self.decide(task_profile, requested, tenant_id)
        except PolicyViolation as exc:
            self._audit({"action": "route.denied", "tenant_id": tenant_id,
                         "sovereignty_tier": requested.label, "code": exc.code,
                         "task_profile": task_profile})
            raise

        estimated_input_tokens = sum(
            len(m.get("content", "").encode("utf-8")) + 4 for m in messages)
        projected_cost = self.cost_model.chat_cost(
            estimated_input_tokens, max_tokens,
            cost_in_per_1k=route.cost_in_per_1k,
            cost_out_per_1k=route.cost_out_per_1k)

        if provider.sealed is None:
            raise PolicyViolation("provider has no sealed API key", requested_tier=requested,
                                  code="NO_ELIGIBLE_PROVIDER")
        key = open_sealed(provider.sealed, self._kek, provider_slug=provider.slug,
                          tenant_id=provider.tenant_id)  # type: ignore[arg-type]
        payload = {"model": route.model_name, "messages": messages,
                   "max_tokens": max_tokens, "temperature": temperature,
                   **{k: v for k, v in provider.extra_body.items() if k != "reasoning_effort"}}
        if "reasoning_effort" in provider.extra_body:
            payload["reasoning_effort"] = provider.extra_body["reasoning_effort"].get(
                task_profile, provider.extra_body["reasoning_effort"].get("default", "medium"))

        reservation = None
        emitted_any = False
        settled = False
        tokens_in = estimated_input_tokens
        tokens_out = 0
        latency_ms = 0
        started = time.perf_counter()
        try:
            reservation = self._reserve_budget(
                tenant_id=tenant_id, estimated_cost_egp=projected_cost,
                provider=provider, route=route, requested=requested)
            endpoint = self._provider_endpoint(provider, "/chat/completions")
            if hasattr(self._transport, "chat_stream"):
                for attempt in range(2):
                    try:
                        for event in self._transport.chat_stream(endpoint, key, payload):
                            if event.get("done"):
                                latency_ms = int(event.get("latency_ms") or (time.perf_counter() - started) * 1000)
                                if event.get("has_usage"):
                                    tokens_in = int(event["tokens_in"])
                                    tokens_out = int(event["tokens_out"])
                                break
                            delta = event.get("delta")
                            if delta:
                                emitted_any = True
                                yield {"delta": str(delta), "model": route.model_name}
                        break
                    except httpx.HTTPStatusError as exc:
                        status = getattr(getattr(exc, "response", None), "status_code", None)
                        if attempt == 0 and status == 429 and not emitted_any:
                            delay = _retry_after_seconds(exc)
                            if delay > 0:
                                time.sleep(delay)
                            continue
                        raise
            else:
                result = self._transport.chat(endpoint, key, payload)
                text = str(result.get("text") or "")
                tokens_in = int(result["tokens_in"])
                tokens_out = int(result["tokens_out"])
                latency_ms = int(result.get("latency_ms") or 0)
                if text:
                    emitted_any = True
                    yield {"delta": text, "model": route.model_name}

            cost = self.cost_model.chat_cost(
                tokens_in, tokens_out,
                cost_in_per_1k=route.cost_in_per_1k,
                cost_out_per_1k=route.cost_out_per_1k)
            self._settle_budget(reservation, tenant_id, cost)
            settled = True
            self._audit({"action": "chat.completion", "tenant_id": tenant_id,
                         "provider_id": provider.id, "model_name": route.model_name,
                         "sovereignty_tier": provider.tier.label, "cost_egp": cost,
                         "usage": {"prompt_tokens": tokens_in, "completion_tokens": tokens_out},
                         "latency_ms": latency_ms})
            yield {"done": True, "provider_id": provider.id,
                   "provider_slug": provider.slug, "model": route.model_name,
                   "sovereignty_tier": provider.tier.label, "cost_egp": cost,
                   "usage": {"prompt_tokens": tokens_in, "completion_tokens": tokens_out},
                   "latency_ms": latency_ms}
        except GeneratorExit:
            # Caller aborted stream mid-flight (e.g. NumberGateStream blocked hallucination).
            if not settled:
                if emitted_any:
                    self._settle_budget(reservation, tenant_id, projected_cost)
                else:
                    self._release_budget(reservation, tenant_id)
                settled = True
            raise
        except Exception as exc:  # noqa: BLE001
            if not settled:
                if emitted_any:
                    self._settle_budget(reservation, tenant_id, projected_cost)
                else:
                    self._release_budget(reservation, tenant_id)
                settled = True
            if not isinstance(exc, PolicyViolation):
                self._audit({"action": f"chat.provider_failed:{provider_failure_code(exc)}",
                             "tenant_id": tenant_id, "provider_id": provider.id,
                             "model_name": route.model_name,
                             "sovereignty_tier": provider.tier.label, "cost_egp": 0.0})
            raise
        finally:
            del key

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
        """التوافق القديم يمر عبر مسار الإكمال الحقيقي نفسه؛ لا chat-probe بديل."""
        return self.complete_text(
            task_profile=task_profile, messages=messages,
            requested_tier=requested_tier, tenant_id=tenant_id,
            max_tokens=max_tokens, temperature=temperature)

    # --------------------- WP-6: vision_ocr و rerank ---------------------
    def vision_ocr(
        self,
        *,
        image_bytes: bytes,
        mime_type: str = "image/png",
        prompt: str = (
            "استخرج النص العربي والأرقام من هذه الصورة حرفياً دون اختصار أو إضافة. "
            "أعد JSON بالشكل {\"text\": \"...\", \"confidence\": 0.95} إن أمكن."
        ),
        requested_tier: Tier | str | None = None,
        tenant_id: str | None = None,
        filename: str = "",
        max_tokens: int = 2048,
    ) -> dict[str, Any]:
        """استخراج نص من صورة PDF عبر مسار `vision_ocr` مع احترام السيادة والميزانية الذرّية."""
        requested = (Tier.parse(requested_tier) if requested_tier is not None
                     else self._tenant_ceiling(tenant_id))
        try:
            provider, route = self.decide("vision_ocr", requested, tenant_id)
        except PolicyViolation as exc:
            self._audit({"action": "route.denied", "tenant_id": tenant_id,
                         "sovereignty_tier": requested.label, "code": exc.code,
                         "task_profile": "vision_ocr"})
            raise
        if provider.sealed is None:
            raise PolicyViolation("provider has no sealed API key", requested_tier=requested,
                                  code="NO_ELIGIBLE_PROVIDER")
        estimated_in = max(256, len(image_bytes) // 32 + len(prompt.encode("utf-8")) // 3)
        projected_cost = self.cost_model.chat_cost(
            estimated_in, max_tokens,
            cost_in_per_1k=route.cost_in_per_1k,
            cost_out_per_1k=route.cost_out_per_1k)
        b64 = base64.b64encode(image_bytes).decode("ascii")
        payload = {
            "model": route.model_name,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64}"}},
                ],
            }],
            "max_tokens": max_tokens,
            "temperature": 0.0,
        }
        key = open_sealed(provider.sealed, self._kek, provider_slug=provider.slug,
                          tenant_id=provider.tenant_id)
        reservation = None
        try:
            reservation = self._reserve_budget(
                tenant_id=tenant_id, estimated_cost_egp=projected_cost,
                provider=provider, route=route, requested=requested)
            endpoint = self._provider_endpoint(provider, "/chat/completions")
            result = self._transport.vision_ocr(endpoint, key, payload)
        except Exception as exc:  # noqa: BLE001
            self._release_budget(reservation, tenant_id)
            if not isinstance(exc, PolicyViolation):
                self._audit({"action": f"vision_ocr.provider_failed:{provider_failure_code(exc)}",
                             "tenant_id": tenant_id, "provider_id": provider.id,
                             "model_name": route.model_name,
                             "sovereignty_tier": provider.tier.label, "cost_egp": 0.0,
                             "filename": filename})
            raise
        finally:
            del key

        try:
            cost = self.cost_model.chat_cost(
                int(result["tokens_in"]), int(result["tokens_out"]),
                cost_in_per_1k=route.cost_in_per_1k,
                cost_out_per_1k=route.cost_out_per_1k)
        except Exception:
            self._settle_budget(reservation, tenant_id, projected_cost)
            raise
        self._settle_budget(reservation, tenant_id, cost)
        self._audit({"action": "vision_ocr.completion", "tenant_id": tenant_id,
                     "provider_id": provider.id, "model_name": route.model_name,
                     "sovereignty_tier": provider.tier.label, "cost_egp": cost,
                     "usage": {"prompt_tokens": result["tokens_in"],
                               "completion_tokens": result["tokens_out"]},
                     "confidence": result.get("confidence", 0.0),
                     "latency_ms": result.get("latency_ms", 0),
                     "filename": filename})
        return {
            "text": str(result.get("text") or ""),
            "confidence": float(result.get("confidence", 0.0)),
            "provider_id": provider.id,
            "provider_slug": provider.slug,
            "model": route.model_name,
            "sovereignty_tier": provider.tier.label,
            "cost_egp": cost,
            "usage": {"prompt_tokens": result["tokens_in"], "completion_tokens": result["tokens_out"]},
            "latency_ms": result.get("latency_ms", 0),
        }

    def rerank(
        self,
        *,
        query: str,
        documents: list[str],
        requested_tier: Tier | str | None = None,
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        """إعادة ترتيب دلالية عبر مسار `rerank` في البوابة مع احترام السيادة والميزانية."""
        requested = (Tier.parse(requested_tier) if requested_tier is not None
                     else self._tenant_ceiling(tenant_id))
        try:
            provider, route = self.decide("rerank", requested, tenant_id)
        except PolicyViolation as exc:
            self._audit({"action": "route.denied", "tenant_id": tenant_id,
                         "sovereignty_tier": requested.label, "code": exc.code,
                         "task_profile": "rerank"})
            raise
        if provider.sealed is None:
            raise PolicyViolation("provider has no sealed API key", requested_tier=requested,
                                  code="NO_ELIGIBLE_PROVIDER")
        estimate_tokens = sum(len(d.encode("utf-8")) + 4 for d in documents) + len(query.encode("utf-8"))
        projected_cost = estimate_cost_egp(estimate_tokens, 0,
                                           route.cost_in_per_1k, route.cost_out_per_1k)
        key = open_sealed(provider.sealed, self._kek, provider_slug=provider.slug,
                          tenant_id=provider.tenant_id)
        reservation = None
        try:
            reservation = self._reserve_budget(
                tenant_id=tenant_id, estimated_cost_egp=projected_cost,
                provider=provider, route=route, requested=requested)
            endpoint = self._provider_endpoint(provider, "/rerank")
            result = self._transport.rerank(endpoint, key, route.model_name, query, documents)
        except Exception as exc:  # noqa: BLE001
            self._release_budget(reservation, tenant_id)
            if not isinstance(exc, PolicyViolation):
                self._audit({"action": f"rerank.provider_failed:{provider_failure_code(exc)}",
                             "tenant_id": tenant_id, "provider_id": provider.id,
                             "model_name": route.model_name,
                             "sovereignty_tier": provider.tier.label, "cost_egp": 0.0})
            raise
        finally:
            del key

        scores = list(result.get("scores") or [])
        if len(scores) != len(documents):
            self._settle_budget(reservation, tenant_id, projected_cost)
            raise ValueError(f"rerank returned {len(scores)} scores for {len(documents)} documents")
        cost = estimate_cost_egp(int(result.get("tokens") or 0), 0,
                                 route.cost_in_per_1k, route.cost_out_per_1k)
        self._settle_budget(reservation, tenant_id, cost)
        self._audit({"action": "rerank.completion", "tenant_id": tenant_id,
                     "provider_id": provider.id, "model_name": route.model_name,
                     "sovereignty_tier": provider.tier.label, "cost_egp": cost,
                     "usage": {"tokens": int(result.get("tokens") or 0)},
                     "latency_ms": result.get("latency_ms", 0)})
        return {
            "scores": [float(s) for s in scores],
            "provider_id": provider.id,
            "provider_slug": provider.slug,
            "model": route.model_name,
            "sovereignty_tier": provider.tier.label,
            "cost_egp": cost,
            "latency_ms": result.get("latency_ms", 0),
        }
