"""WP-2: تسجيل SovereignEG، مسارات WO، قفل الأبعاد، تكلفة EGP في سجل التدقيق، وحرمان السيادة."""
from __future__ import annotations

import base64
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from gateway.engine import (  # noqa: E402
    CostModel,
    ProviderModel,
    Route,
    SovereignModelGateway,
)
from gateway.policy import PolicyViolation, Tier  # noqa: E402
from rag.pg_store import EmbeddingModelMismatch, IndexSpec  # noqa: E402

TENANT = "tenant-eg-test"
KEK = base64.b64decode(base64.b64encode(os.urandom(32)))  # 32 بايت خام


# ----------------------------- نقل مزيّف -----------------------------
class MockTransport:
    """نقل بلا شبكة: يسجّل كل طلب ويردّ ببيانات متوافقة مع عقد OpenAI."""

    def __init__(self, *, dim: int = 1024, text: str = "نص تجريبي") -> None:
        self.dim = dim
        self.text = text
        self.calls: list[tuple[str, dict]] = []

    def list_models(self, url, api_key, extra_headers):
        return ([{"id": "Qwen3.8-27B-FP8"}, {"id": "embeddinggemma-300m"}], 3.0)

    def chat_probe(self, url, api_key, model):
        return {"ok": True, "status": 200, "json": {}}

    def chat(self, url, api_key, payload):
        self.calls.append((url, payload))
        return {"text": self.text, "tokens_in": 1000, "tokens_out": 2000,
                "latency_ms": 120, "model": payload.get("model")}

    def embed(self, url, api_key, model, inputs):
        self.calls.append((url, {"model": model, "inputs": inputs}))
        return {"vectors": [[0.01] * self.dim for _ in inputs],
                "tokens": 1_000_000, "latency_ms": 40, "model": model}


def _gateway(transport=None, *, dim=1024, audits=None):
    audits = audits if audits is not None else []
    gw = SovereignModelGateway(
        KEK, transport=transport or MockTransport(dim=dim),
        audit_sink=lambda rec: audits.append(rec), cost_model=CostModel(),
        egress_mode="global_cloud")
    eg = gw.register_provider(
        slug="sovereigneg", display_name="SovereignEG",
        base_url="https://93.184.216.34/v1", api_key="sk-sovereigneg-xyz-123456",
        tier=Tier.EGYPT_SOVEREIGN, tenant_id=TENANT, auto_discover=False,
        extra_body={"reasoning_effort": {"chat_reasoning": "medium", "chat_fast": "low",
                                         "default": "low"}})
    eg.models += [ProviderModel("Qwen3.8-27B-FP8", supports_tools=True, supports_json=True),
                  ProviderModel("embeddinggemma-300m", dim=dim)]
    eg.status = "active"

    cloud = gw.register_provider(
        slug="global-cloud", display_name="Global Cloud",
        base_url="https://93.184.216.34/v1", api_key="sk-global-abcdef-999999",
        tier=Tier.GLOBAL_CLOUD, tenant_id=TENANT, auto_discover=False)
    cloud.models.append(ProviderModel("gpt-x"))
    cloud.status = "active"

    gw.set_routes([
        Route("chat_reasoning", 0, eg.id, "Qwen3.8-27B-FP8", Tier.EGYPT_SOVEREIGN,
              cost_in_per_1k=0.005, cost_out_per_1k=0.010),
        Route("chat_fast", 0, eg.id, "Qwen3.8-27B-FP8", Tier.EGYPT_SOVEREIGN,
              cost_in_per_1k=0.005, cost_out_per_1k=0.010),
        Route("embedding", 0, eg.id, "embeddinggemma-300m", Tier.EGYPT_SOVEREIGN,
              cost_in_per_1k=0.0001, cost_out_per_1k=0.0),
    ])
    return gw, eg, cloud


# ------------------------- 1) تسجيل المزوّد -------------------------
def test_sovereigneg_registered_sealed_with_aes_gcm():
    gw, eg, _ = _gateway()
    assert eg.slug == "sovereigneg" and eg.tier is Tier.EGYPT_SOVEREIGN
    # لا مفتاح صريح في الحالة الداخلية
    assert "sk-sovereigneg-xyz-123456" not in repr(eg.__dict__)
    # AES-256-GCM: ciphertext + nonce(12B) + tag(16B) فقط — لا مفتاح ولا نص صريح
    assert eg.sealed is not None
    assert eg.sealed.nonce and eg.sealed.tag and eg.sealed.ct
    assert b"sk-sovereigneg" not in eg.sealed.ct
    assert len(eg.sealed.nonce) == 12 and len(eg.sealed.tag) == 16
    public = eg.public()
    assert "sk-sovereigneg" not in str(public)
    assert public["key_fingerprint"]


def test_routes_match_work_order():
    gw, eg, _ = _gateway()
    routes = {(r.task_profile, r.model_name): r for r in gw.routes}
    assert ("chat_reasoning", "Qwen3.8-27B-FP8") in routes          # chat-reasoning
    assert ("embedding", "embeddinggemma-300m") in routes            # embed-ar
    assert all(r.provider_id == eg.id for r in gw.routes)


def test_runtime_routes_use_discovered_ids_and_avoid_cloud_models_automatically():
    gw, eg, cloud = _gateway()
    eg.models = [
        ProviderModel("SovereignEG/Qwen3.8-27B-FP8"),
        ProviderModel("SovereignEG/embeddinggemma-300m", dim=768),
        ProviderModel("bge-m3-multi-8k"),
        ProviderModel("multilingual-e5-large"),
        ProviderModel("gpt-6.3-astra"),
        ProviderModel("claude-sonnet-5.5"),
        ProviderModel("gemini-4-neon"),
        ProviderModel("deepseek-v4.1-flash"),
    ]
    cloud.status = "disabled"
    gw.routes = [
        Route("chat_fast", 0, eg.id, "Qwen3.8-27B-FP8", Tier.EGYPT_SOVEREIGN,
              cost_in_per_1k=0.05, cost_out_per_1k=0.15, tenant_id=TENANT),
        Route("chat_reasoning", 0, cloud.id, "gpt-x", Tier.GLOBAL_CLOUD,
              tenant_id=TENANT),
        Route("embedding", 0, eg.id, "embeddinggemma-300m", Tier.EGYPT_SOVEREIGN,
              cost_in_per_1k=0.0001, tenant_id=TENANT),
    ]

    gw._reconcile_runtime_routes()

    routes = {(route.task_profile, route.provider_id): route for route in gw.routes}
    assert routes[("chat_fast", eg.id)].model_name == "SovereignEG/Qwen3.8-27B-FP8"
    assert routes[("embedding", eg.id)].model_name == "SovereignEG/embeddinggemma-300m"
    reasoning = next(route for route in gw.routes if route.task_profile == "chat_reasoning"
                     and route.provider_id == eg.id)
    assert reasoning.model_name == "SovereignEG/Qwen3.8-27B-FP8"
    assert reasoning.automatic is True
    assert reasoning.cost_in_per_1k == 0.05 and reasoning.cost_out_per_1k == 0.15
    assert gw._automatic_model_rank(eg, "chat_reasoning", "gpt-6.3-astra") is None
    assert gw._automatic_model_rank(eg, "chat_reasoning", "claude-sonnet-5.5") is None
    assert gw._automatic_model_rank(eg, "chat_reasoning", "gemini-4-neon") is None
    qwen_rank = gw._automatic_model_rank(eg, "chat_reasoning", "SovereignEG/Qwen3.8-27B-FP8")
    deepseek_rank = gw._automatic_model_rank(eg, "chat_reasoning", "deepseek-v4.1-flash")
    embeddinggemma_rank = gw._automatic_model_rank(eg, "embedding", "SovereignEG/embeddinggemma-300m")
    bge_rank = gw._automatic_model_rank(eg, "embedding", "bge-m3-multi-8k")
    assert qwen_rank is not None and deepseek_rank is not None and qwen_rank < deepseek_rank
    assert embeddinggemma_rank is not None and bge_rank is not None and embeddinggemma_rank < bge_rank


def test_reasoning_effort_extra_body_passed_to_provider():
    transport = MockTransport()
    gw, _, _ = _gateway(transport)
    out = gw.complete_text(task_profile="chat_reasoning",
                           messages=[{"role": "user", "content": "اختبار"}],
                           requested_tier=Tier.EGYPT_SOVEREIGN, tenant_id=TENANT)
    _, payload = transport.calls[-1]
    assert payload["reasoning_effort"] == "medium"
    assert payload["model"] == "Qwen3.8-27B-FP8"
    assert out["sovereignty_tier"] == "egypt_sovereign"


# --------------------- 2) تكلفة EGP في سجل التدقيق ---------------------
def test_egp_cost_written_to_audit_log():
    audits: list[dict] = []
    gw, _, _ = _gateway(audits=audits)
    gw.complete_text(task_profile="chat_reasoning",
                     messages=[{"role": "user", "content": "س"}],
                     requested_tier=Tier.EGYPT_SOVEREIGN, tenant_id=TENANT)
    completions = [a for a in audits if a.get("action") == "chat.completion"]
    assert len(completions) == 1
    rec = completions[0]
    # 1000 توكن داخلاً × 5.00/1M + 2000 توكن خارجاً × 10.00/1M = 0.025 ج.م
    assert rec["cost_egp"] == pytest.approx(0.025, rel=1e-6)
    assert rec["usage"]["prompt_tokens"] == 1000 and rec["usage"]["completion_tokens"] == 2000
    assert rec["sovereignty_tier"] == "egypt_sovereign"


def test_embedding_cost_per_million_tokens():
    audits: list[dict] = []
    gw, _, _ = _gateway(audits=audits)
    vecs = gw.embed(model="embeddinggemma-300m", inputs=["نص"], tenant_id=TENANT)
    assert len(vecs[0]) == 1024
    rec = [a for a in audits if a.get("action") == "embed.completion"][-1]
    assert rec["cost_egp"] == pytest.approx(0.10, rel=1e-6)   # 1M توكن × 0.10


# ------------------------ 3) قفل بُعد المتجهات ------------------------
def test_embedding_dimension_mismatch_raises():
    from rag.sovereign_embedder import SovereignEmbedder
    gw, _, _ = _gateway(MockTransport(dim=768))
    embedder = SovereignEmbedder(gw, model_id="embeddinggemma-300m",
                                 expected_dim=1024, tenant_id=TENANT)
    with pytest.raises(EmbeddingModelMismatch) as exc:
        embedder.embed_query("ما هي مدة الإجازة؟")
    assert exc.value.code == "EMBEDDING_MODEL_MISMATCH"


def test_index_spec_rejects_other_model():
    spec = IndexSpec(collection_id="c1", embedding_model_id="embeddinggemma-300m",
                     embedding_dim=1024)
    spec.assert_matches("embeddinggemma-300m", 1024)          # لا يرفع
    with pytest.raises(EmbeddingModelMismatch):
        spec.assert_matches("other-model", 1024)
    with pytest.raises(EmbeddingModelMismatch):
        spec.assert_matches("embeddinggemma-300m", 768)


# --------------------- 4) حرمان السيادة (fail-closed) ---------------------
def test_sovereignty_denial_with_global_cloud_active():
    audits: list[dict] = []
    gw, eg, cloud = _gateway(audits=audits)
    eg.status = "disabled"          # المزوّد المصري معطّل — والسحابة العالمية نشطة
    with pytest.raises(PolicyViolation) as exc:
        gw.complete_text(task_profile="chat_reasoning",
                         messages=[{"role": "user", "content": "س"}],
                         requested_tier=Tier.EGYPT_SOVEREIGN, tenant_id=TENANT)
    assert exc.value.code == "NO_ELIGIBLE_PROVIDER"
    denied = [a for a in audits if a.get("action") == "route.denied"]
    assert denied and denied[-1]["code"] == "NO_ELIGIBLE_PROVIDER"
    assert cloud.status == "active"     # لم يُستخدم، ولم يُخفَّض المستوى


def test_air_gapped_never_falls_back_to_egypt_cloud():
    gw, _, _ = _gateway()
    with pytest.raises(PolicyViolation) as exc:
        gw.complete_text(task_profile="chat_reasoning",
                         messages=[{"role": "user", "content": "س"}],
                         requested_tier=Tier.AIR_GAPPED, tenant_id=TENANT)
    assert exc.value.code == "NO_ELIGIBLE_PROVIDER"
