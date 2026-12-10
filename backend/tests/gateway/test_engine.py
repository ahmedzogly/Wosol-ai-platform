"""اختبارات محرك البوابة — Agent 02 (النقطة الوحيدة المسموح لها بنداء المزوّدين)."""
import base64
import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from gateway.crypto import generate_kek  # noqa: E402
from gateway.engine import Route, SovereignModelGateway  # noqa: E402
from gateway.policy import PolicyViolation, Tier  # noqa: E402

KEK = base64.b64decode(generate_kek())
TENANT = "11111111-1111-1111-1111-111111111111"


def _resolver(host, *_a, **_k):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]


class FakeTransport:
    def __init__(self, models=None, fail=False):
        self.models = models if models is not None else [
            {"id": "Qwen3.8-27B-FP8", "capabilities": ["tools", "json"], "context_window": 32768},
            {"id": "embeddinggemma-300m", "dim": 768},
        ]
        self.fail = fail
        self.calls: list[str] = []

    def list_models(self, url, api_key, extra_headers):
        self.calls.append(url)
        if self.fail:
            raise OSError("connection refused")
        return self.models, 12.5

    def chat_probe(self, url, api_key, model):
        self.calls.append(url)
        return {"ok": True, "status": 200}


@pytest.fixture()
def gw(monkeypatch):
    import gateway.ssrf as ssrf
    monkeypatch.setattr(ssrf.socket, "getaddrinfo", _resolver)
    import gateway.engine as engine
    monkeypatch.setattr(engine, "validate_base_url", lambda *a, **k: ssrf.validate_base_url(*a, **k))
    g = SovereignModelGateway(KEK, transport=FakeTransport(), audit_sink=lambda r: audit.append(r))
    return g


audit: list[dict] = []


def _providers(gw, *, onprem_tier=Tier.AIR_GAPPED):
    onprem = gw.register_provider(
        slug="onprem-vllm", display_name="On-Prem vLLM",
        base_url="https://vllm.internal.example/v1", api_key="sk-onprem-1111",
        tier=onprem_tier, tenant_id=TENANT,
    )
    cloud = gw.register_provider(
        slug="openai", display_name="OpenAI",
        base_url="https://api.openai.com/v1", api_key="sk-cloud-2222",
        tier=Tier.GLOBAL_CLOUD, tenant_id=TENANT,
    )
    return onprem, cloud


def test_register_normalizes_url_and_discovers_models(gw):
    p, _ = _providers(gw)
    assert p.base_url.endswith("/v1")
    assert p.status == "active"
    assert {m.model_name for m in p.models} == {"Qwen3.8-27B-FP8", "embeddinggemma-300m"}
    assert p.public()["api_key_masked"] == ""          # لا يُعاد أي جزء من المفتاح
    assert "sk-onprem-1111" not in str(p.public())


def test_air_gapped_route_never_uses_cloud(gw):
    onprem, cloud = _providers(gw)
    gw.set_routes([Route("chat_fast", 0, onprem.id, "Qwen3.8-27B-FP8", Tier.AIR_GAPPED)])
    out = gw.complete(task_profile="chat_fast", messages=[{"role": "user", "content": "مرحبا"}],
                      requested_tier=Tier.AIR_GAPPED, tenant_id=TENANT)
    assert out["provider_id"] == onprem.id
    assert out["sovereignty_tier"] == "air_gapped"


def test_route_pointing_to_weaker_provider_is_rejected_at_config_time(gw):
    onprem, cloud = _providers(gw)
    with pytest.raises(PolicyViolation) as exc:
        gw.set_routes([Route("chat_fast", 0, cloud.id, "gpt-x", Tier.AIR_GAPPED)])
    assert exc.value.code == "ROUTE_PROVIDER_TIER_MISMATCH"


def test_denied_route_is_audited(gw):
    onprem, cloud = _providers(gw)
    gw.set_routes([Route("chat_fast", 0, cloud.id, "gpt-x", Tier.GLOBAL_CLOUD)])
    audit.clear()
    with pytest.raises(PolicyViolation):
        gw.complete(task_profile="chat_fast", messages=[{"role": "user", "content": "سري"}],
                    requested_tier=Tier.AIR_GAPPED, tenant_id=TENANT)
    assert any(a["action"] == "route.denied" and a["code"] == "NO_ELIGIBLE_PROVIDER" for a in audit)


def test_budget_cap_blocks_call_and_audits(gw):
    onprem, _ = _providers(gw)
    gw.set_routes([Route("chat_fast", 0, onprem.id, "Qwen3.8-27B-FP8", Tier.AIR_GAPPED,
                         cost_in_per_1k=100.0, cost_out_per_1k=100.0)])
    gw.set_budget(TENANT, 0.5)
    gw.complete(task_profile="chat_fast", messages=[{"role": "user", "content": "x" * 4000}],
                requested_tier=Tier.AIR_GAPPED, tenant_id=TENANT, max_tokens=100)
    assert gw.budget_status(TENANT)["spent_egp"] > 0
    audit.clear()
    with pytest.raises(PolicyViolation) as exc:
        gw.complete(task_profile="chat_fast", messages=[{"role": "user", "content": "x" * 4000}],
                    requested_tier=Tier.AIR_GAPPED, tenant_id=TENANT, max_tokens=100)
    assert exc.value.code == "BUDGET_EXCEEDED"
    assert any(a["action"] == "budget.blocked" for a in audit)


def test_fallback_order_is_respected_within_same_tier(gw):
    onprem, _ = _providers(gw)
    second = gw.register_provider(slug="vllm-backup", display_name="vLLM Backup",
                                  base_url="https://vllm2.internal.example/v1",
                                  api_key="sk-backup-3333", tier=Tier.AIR_GAPPED, tenant_id=TENANT)
    gw.set_routes([
        Route("chat_fast", 0, onprem.id, "Qwen3.8-27B-FP8", Tier.AIR_GAPPED),
        Route("chat_fast", 1, second.id, "Qwen3.8-27B-FP8", Tier.AIR_GAPPED),
    ])
    out = gw.complete(task_profile="chat_fast", messages=[{"role": "user", "content": "hi"}],
                      requested_tier=Tier.AIR_GAPPED, tenant_id=TENANT)
    assert out["provider_id"] == onprem.id   # الأولوية 0 أولاً


def test_failed_discovery_marks_provider_failed(gw):
    gw._transport = FakeTransport(fail=True)
    p = gw.register_provider(slug="broken", display_name="Broken", base_url="https://b.example/v1",
                             api_key="sk-broken-4444", tier=Tier.GLOBAL_CLOUD)
    assert p.status == "failed"
    assert p.last_check_error
