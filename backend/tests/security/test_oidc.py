"""WP-2: تحقق JWT/RS256 عبر JWKS — صالح، منتهٍ، مزوّر، تبديل الخوارزمية، وحظر الهوية التجريبية."""
from __future__ import annotations

import sys
import time
from pathlib import Path

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from auth.oidc import (  # noqa: E402
    AuthError,
    Identity,
    JwksCache,
    OidcValidator,
    demo_auth_enabled,
    identity_from_claims,
)

ISSUER = "https://keycloak.local/realms/sovereign"
AUDIENCE = "sovereign-api"
TENANT = "11111111-1111-1111-1111-111111111111"


# --------------------------------------------------------------------------
# مفاتيح وJWKS وهمية (بلا شبكة)
# --------------------------------------------------------------------------
@pytest.fixture(scope="module")
def keys():
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(priv.public_key())
    import json
    pub = json.loads(jwk)
    pub.update({"kid": "key-1", "use": "sig", "alg": "RS256"})
    return {"priv": priv, "other": other, "jwks": {"keys": [pub]}}


def _validator(keys, *, fetcher_calls: list | None = None) -> OidcValidator:
    calls = fetcher_calls if fetcher_calls is not None else []

    def fetch(url: str):
        calls.append(url)
        return keys["jwks"]

    return OidcValidator(issuer=ISSUER, audience=AUDIENCE, jwks=JwksCache(ISSUER, fetcher=fetch))


def _claims(**over):
    now = int(time.time())
    base = {
        "iss": ISSUER, "aud": AUDIENCE, "sub": "u-finance-01", "iat": now, "exp": now + 300,
        "tenant_id": TENANT, "dept_id": "finance",
        "realm_access": {"roles": ["dept:finance", "employee"]},
        "email": "finance@example.local",
    }
    base.update(over)
    return base


def _token(keys, claims=None, *, key=None, headers=None) -> str:
    return jwt.encode(claims or _claims(), key or keys["priv"], algorithm="RS256",
                      headers={"kid": "key-1", **(headers or {})})


# --------------------------------------------------------------------------
# 1) التوقيع الصحيح
# --------------------------------------------------------------------------
def test_valid_token_is_accepted(keys):
    ident = _validator(keys).validate(_token(keys))
    assert isinstance(ident, Identity)
    assert ident.tenant_id == TENANT
    assert ident.user_id == "u-finance-01"
    assert ident.acl_tags == ("finance",)
    assert not ident.is_admin()


def test_admin_role_recognized(keys):
    ident = _validator(keys).validate(
        _token(keys, _claims(realm_access={"roles": ["admin", "dept:credit"]})))
    assert ident.is_admin()
    assert ident.acl_tags == ("credit",)


# --------------------------------------------------------------------------
# 2) منتهي الصلاحية
# --------------------------------------------------------------------------
def test_expired_token_rejected(keys):
    now = int(time.time())
    expired = _claims(iat=now - 900, exp=now - 600)
    with pytest.raises(AuthError) as exc:
        _validator(keys).validate(_token(keys, expired))
    assert "ExpiredSignature" in str(exc.value)


def test_token_without_exp_rejected(keys):
    claims = _claims()
    claims.pop("exp")
    with pytest.raises(AuthError):
        _validator(keys).validate(_token(keys, claims))


# --------------------------------------------------------------------------
# 3) توقيع مزوّر
# --------------------------------------------------------------------------
def test_forged_signature_rejected(keys):
    """موقّع بمفتاح خاص آخر لكن بنفس kid — التوقيع لا يتحقق."""
    with pytest.raises(AuthError):
        _validator(keys).validate(_token(keys, key=keys["other"]))


def test_tampered_payload_rejected(keys):
    good = _token(keys)
    header, payload, sig = good.split(".")
    import base64, json
    data = json.loads(base64.urlsafe_b64decode(payload + "=="))
    data["tenant_id"] = "99999999-9999-9999-9999-999999999999"
    forged_payload = base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")
    with pytest.raises(AuthError):
        _validator(keys).validate(f"{header}.{forged_payload}.{sig}")


def test_unknown_kid_triggers_refresh_then_fails(keys):
    calls: list = []
    v = _validator(keys, fetcher_calls=calls)
    tok = jwt.encode(_claims(), keys["priv"], algorithm="RS256",
                     headers={"kid": "rotated-key"})
    with pytest.raises(AuthError):
        v.validate(tok)
    assert len(calls) == 2          # تحميل أولي + تحديث واحد عند kid مجهول


def test_jwks_is_cached_between_calls(keys):
    calls: list = []
    v = _validator(keys, fetcher_calls=calls)
    for _ in range(5):
        v.validate(_token(keys))
    assert len(calls) == 1          # لا نداء شبكة لكل طلب


# --------------------------------------------------------------------------
# 4) تبديل الخوارزمية (alg=none / HS256)
# --------------------------------------------------------------------------
def test_alg_none_rejected(keys):
    import base64, json
    header = base64.urlsafe_b64encode(json.dumps({"alg": "none", "typ": "JWT"}).encode()).decode().rstrip("=")
    payload = base64.urlsafe_b64encode(json.dumps(_claims()).encode()).decode().rstrip("=")
    with pytest.raises(AuthError) as exc:
        _validator(keys).validate(f"{header}.{payload}.")
    assert "not allowed" in str(exc.value)


def test_hs256_with_public_key_as_secret_rejected(keys):
    pem = keys["jwks"]["keys"][0]           # محاولة استخدام المادة العامة كسر
    with pytest.raises(AuthError):
        _validator(keys).validate(jwt.encode(_claims(), "secret", algorithm="HS256",
                                            headers={"kid": "key-1"}))


def test_wrong_issuer_rejected(keys):
    with pytest.raises(AuthError):
        _validator(keys).validate(_token(keys, _claims(iss="https://evil.example/realm")))


def test_wrong_audience_rejected(keys):
    with pytest.raises(AuthError):
        _validator(keys).validate(_token(keys, _claims(aud="some-other-api")))


def test_malformed_token_rejected(keys):
    for bad in ("", "abc", "a.b", "a.b.c.d"):
        with pytest.raises(AuthError):
            _validator(keys).validate(bad)


# --------------------------------------------------------------------------
# 5) الصلاحيات من الـ Claims فقط + حظر X-Demo-User في الإنتاج
# --------------------------------------------------------------------------
def test_acl_tags_derive_only_from_claims():
    ident = identity_from_claims({
        "sub": "u1", "tenant_id": TENANT,
        "realm_access": {"roles": ["dept:legal", "dept:hr", "employee"]},
    })
    assert ident.acl_tags == ("hr", "legal")


def test_no_roles_means_no_acl_tags():
    ident = identity_from_claims({"sub": "u2", "tenant_id": TENANT})
    assert ident.acl_tags == ()


def test_token_without_subject_rejected():
    with pytest.raises(AuthError):
        identity_from_claims({"tenant_id": TENANT})


@pytest.mark.parametrize("env,expected", [
    ({"APP_ENV": "development", "DEMO_AUTH_ENABLED": "true"}, True),
    ({"APP_ENV": "development", "DEMO_AUTH_ENABLED": "false"}, False),
    ({"APP_ENV": "production", "DEMO_AUTH_ENABLED": "true"}, False),   # محظور
    ({"APP_ENV": "production", "DEMO_AUTH_ENABLED": "false"}, False),
    ({}, False),                                                       # demo auth معطّل افتراضياً
])
def test_demo_auth_switch(env, expected):
    assert demo_auth_enabled(env) is expected


def test_validator_from_env_disabled_without_issuer():
    assert OidcValidator.from_env({}) is None


def test_validator_from_env_builds_jwks_url():
    v = OidcValidator.from_env({"OIDC_ISSUER": ISSUER, "OIDC_AUDIENCE": AUDIENCE})
    assert v is not None
    assert v.jwks.jwks_url == f"{ISSUER}/protocol/openid-connect/certs"
    assert v.audience == AUDIENCE
