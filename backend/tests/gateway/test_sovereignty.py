"""اختبارات بوابة التوجيه السيادي — Agent 02. هذه الاختبارات هي "الحقيقة" التي تحمي البنود 1 و3 في Sign-Off."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from gateway.policy import (  # noqa: E402
    PolicyViolation,
    ProviderRef,
    Tier,
    estimate_cost_egp,
    is_budget_exceeded,
    is_provider_eligible,
    mask_api_key,
    require_stricter_or_equal,
    scrub_headers,
    select_provider,
)

ON_PREM = ProviderRef(id="p-vllm", slug="onprem-vllm", tier=Tier.AIR_GAPPED)
EGYPT = ProviderRef(id="p-seg", slug="sovereigneg", tier=Tier.EGYPT_SOVEREIGN)
CLOUD = ProviderRef(id="p-oa", slug="openai", tier=Tier.GLOBAL_CLOUD)


def test_air_gapped_request_never_routes_to_cloud():
    with pytest.raises(PolicyViolation) as exc:
        select_provider(Tier.AIR_GAPPED, [CLOUD, EGYPT])
    assert exc.value.code == "NO_ELIGIBLE_PROVIDER"
    assert "forbidden" in str(exc.value)


def test_air_gapped_request_is_not_silently_downgraded_even_with_empty_pool():
    with pytest.raises(PolicyViolation):
        select_provider(Tier.AIR_GAPPED, [])


def test_air_gapped_request_routes_to_onprem_first():
    decision = select_provider(Tier.AIR_GAPPED, [ON_PREM])
    assert decision.provider.slug == "onprem-vllm"
    assert decision.downgraded is False


def test_egypt_sovereign_accepts_local_and_rejects_global():
    d = select_provider(Tier.EGYPT_SOVEREIGN, [EGYPT])
    assert d.provider.tier is Tier.EGYPT_SOVEREIGN
    assert not is_provider_eligible(CLOUD, Tier.EGYPT_SOVEREIGN)


def test_egypt_sovereign_prefers_higher_priority_provider_that_is_eligible():
    # ON_PREM أولاً في القائمة = أولوية أعلى في model_routes
    d = select_provider(Tier.EGYPT_SOVEREIGN, [ON_PREM, EGYPT])
    assert d.provider.slug == "onprem-vllm"
    assert d.downgraded is True  # اخترنا أكثر سيادة من المطلوب — مسموح


def test_global_cloud_can_use_any_provider():
    for p in (ON_PREM, EGYPT, CLOUD):
        assert is_provider_eligible(p, Tier.GLOBAL_CLOUD)


def test_inactive_provider_is_skipped():
    disabled = ProviderRef(id="x", slug="disabled", tier=Tier.AIR_GAPPED, is_active=False)
    assert not is_provider_eligible(disabled, Tier.GLOBAL_CLOUD)
    with pytest.raises(PolicyViolation):
        select_provider(Tier.AIR_GAPPED, [disabled])


def test_tier_relaxation_requires_explicit_decision():
    require_stricter_or_equal(Tier.EGYPT_SOVEREIGN, Tier.AIR_GAPPED)   # تشديد: مسموح
    require_stricter_or_equal(Tier.EGYPT_SOVEREIGN, Tier.EGYPT_SOVEREIGN)  # بلا تغيير
    with pytest.raises(PolicyViolation) as exc:
        require_stricter_or_equal(Tier.AIR_GAPPED, Tier.EGYPT_SOVEREIGN)  # تخفيف
    assert exc.value.code == "TIER_RELAXATION_FORBIDDEN"


def test_unknown_tier_is_rejected_loudly():
    with pytest.raises(ValueError):
        Tier.parse("sovereign-ish")


def test_cost_estimate_egp_is_deterministic():
    # 1500 توكن إدخال بسعر 0.05 ج.م/1k، و500 خروج بسعر 0.15 ج.م/1k
    assert estimate_cost_egp(1500, 500, 0.05, 0.15) == 0.15
    assert estimate_cost_egp(-5, 1000, 1, 2) == 2.0


def test_budget_cap_blocks_at_threshold_and_zero_means_unlimited():
    assert is_budget_exceeded(100.0, 100.0) is True
    assert is_budget_exceeded(99.0, 100.0, projected_egp=2.0) is True
    assert is_budget_exceeded(10_000.0, 0) is False


def test_api_key_is_masked_and_headers_scrubbed():
    masked = mask_api_key("sk-proj-secret-value-9f3a2b")
    assert "secret" not in masked and masked.endswith("3a2b")
    scrubbed = scrub_headers({"Authorization": "Bearer abc", "Content-Type": "application/json"})
    assert scrubbed["Authorization"] == "***redacted***"
    assert scrubbed["Content-Type"] == "application/json"
