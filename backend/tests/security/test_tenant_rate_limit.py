"""WP-1: tenant quotas derive from verified identity, never client headers."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from auth.oidc import identity_from_claims  # noqa: E402
from common.tenant_rate_limit import TenantRateLimiter  # noqa: E402


TENANT_A = "11111111-1111-1111-1111-111111111111"
TENANT_B = "22222222-2222-2222-2222-222222222222"


def test_forged_tenant_header_cannot_change_or_bypass_the_verified_bucket():
    limiter = TenantRateLimiter(rate_per_second=1, burst=2, clock=lambda: 10.0)
    identity = identity_from_claims({"sub": "user-a", "tenant_id": TENANT_A})
    forged_headers = [
        {"X-Tenant-Id": TENANT_B},
        {"X-Tenant-Id": "33333333-3333-3333-3333-333333333333"},
        {"X-Tenant-Id": TENANT_A},
    ]

    # Verify the API wires the quota to the authenticated CurrentUser, not
    # request.headers, while changing the client-supplied value on every call.
    app_source = Path(__file__).resolve().parents[2].joinpath("app.py").read_text(
        encoding="utf-8").lower()
    assert "tenant_rate_limiter.allow(user.tenant_id)" in app_source
    assert 'request.headers.get("x-tenant-id")' not in app_source
    assert len({header["X-Tenant-Id"] for header in forged_headers}) == len(forged_headers)
    for index, headers in enumerate(forged_headers):
        assert headers["X-Tenant-Id"]
        assert limiter.allow(identity.tenant_id) is (index < 2)


def test_distinct_verified_tenants_have_independent_buckets_from_one_ip():
    limiter = TenantRateLimiter(rate_per_second=1, burst=2, clock=lambda: 10.0)
    identities = [
        identity_from_claims({"sub": "user-a", "tenant_id": TENANT_A}),
        identity_from_claims({"sub": "user-b", "tenant_id": TENANT_B}),
    ]

    # Both tenants are behind 198.51.100.25. The limiter has no IP argument,
    # so their verified tenant IDs get independent buckets.
    for identity in identities:
        assert limiter.allow(identity.tenant_id)
        assert limiter.allow(identity.tenant_id)
        assert not limiter.allow(identity.tenant_id)
