"""اختبارات تشفير المفاتيح وحارس SSRF — Agent 02."""
import base64
import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from gateway.crypto import (  # noqa: E402
    CryptoConfigError,
    open_sealed,
    rotate_kek,
    seal,
    generate_kek,
    load_kek,
)
from gateway.ssrf import (  # noqa: E402
    SSRFError,
    normalize_openai_base_url,
    validate_base_url,
)

KEY = "sk-live-abcdef0123456789"
TENANT = "11111111-1111-1111-1111-111111111111"


def _fake_resolver(mapping):
    def resolver(host, *_args, **_kwargs):
        if host not in mapping:
            raise OSError("NXDOMAIN")
        # (family, type, proto, canonname, sockaddr)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in mapping[host]]
    return resolver


# ------------------------------ crypto ---------------------------------
def test_seal_open_roundtrip():
    kek = base64.b64decode(generate_kek())
    sealed = seal(KEY, kek, provider_slug="sovereigneg", tenant_id=TENANT)
    assert len(sealed.nonce) == 12 and len(sealed.tag) == 16
    assert KEY.encode() not in sealed.ct  # لا نص صريح داخل ciphertext
    assert open_sealed(sealed, kek, provider_slug="sovereigneg", tenant_id=TENANT) == KEY


def test_nonce_is_unique_per_seal():
    kek = base64.b64decode(generate_kek())
    a = seal(KEY, kek, provider_slug="p", tenant_id=TENANT)
    b = seal(KEY, kek, provider_slug="p", tenant_id=TENANT)
    assert a.nonce != b.nonce and a.ct != b.ct


def test_aad_binds_key_to_provider_and_tenant():
    kek = base64.b64decode(generate_kek())
    sealed = seal(KEY, kek, provider_slug="sovereigneg", tenant_id=TENANT)
    with pytest.raises(PermissionError):
        open_sealed(sealed, kek, provider_slug="other-slug", tenant_id=TENANT)
    with pytest.raises(PermissionError):
        open_sealed(sealed, kek, provider_slug="sovereigneg", tenant_id="another-tenant")


def test_tampered_ciphertext_is_rejected():
    kek = base64.b64decode(generate_kek())
    s = seal(KEY, kek, provider_slug="p", tenant_id=TENANT)
    tampered = type(s)(ct=bytes([s.ct[0] ^ 0xFF]) + s.ct[1:], nonce=s.nonce, tag=s.tag, fingerprint=s.fingerprint)
    with pytest.raises(PermissionError):
        open_sealed(tampered, kek, provider_slug="p", tenant_id=TENANT)


def test_kek_rotation_keeps_provider_key():
    old, new = base64.b64decode(generate_kek()), base64.b64decode(generate_kek())
    s = seal(KEY, old, provider_slug="p", tenant_id=TENANT)
    s2 = rotate_kek(s, old, new, provider_slug="p", tenant_id=TENANT)
    assert open_sealed(s2, new, provider_slug="p", tenant_id=TENANT) == KEY
    with pytest.raises(PermissionError):
        open_sealed(s2, old, provider_slug="p", tenant_id=TENANT)


def test_missing_or_bad_kek_fails_early():
    with pytest.raises(CryptoConfigError):
        load_kek({})
    with pytest.raises(CryptoConfigError):
        load_kek({"PROVIDER_KEY_ENC_KEY": "not-base64!!"})
    with pytest.raises(CryptoConfigError):
        load_kek({"PROVIDER_KEY_ENC_KEY": base64.b64encode(b"short").decode()})


# ------------------------------- ssrf ----------------------------------
@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest/meta-data/",   # cloud metadata
        "https://127.0.0.1:8000/v1",
        "https://10.0.0.5/v1",
        "https://192.168.1.10/v1",
        "https://[::1]/v1",
        "https://0.0.0.0/v1",
    ],
)
def test_private_and_metadata_targets_are_blocked(url):
    with pytest.raises(SSRFError):
        validate_base_url(url)


def test_http_scheme_rejected_for_cloud_provider():
    with pytest.raises(SSRFError):
        validate_base_url("http://api.sovereigneg.example/v1")


def test_http_allowed_only_for_onprem_mode():
    v = validate_base_url(
        "http://vllm:8000/v1",
        allow_private=True,
        resolver=_fake_resolver({"vllm": ["10.0.3.7"]}),
    )
    assert v.is_private is True


def test_dns_rebinding_second_address_is_checked():
    # المضيف يُحل إلى IP عام ثم إلى metadata — يجب الرفض
    with pytest.raises(SSRFError):
        validate_base_url(
            "https://evil.example/v1",
            resolver=_fake_resolver({"evil.example": ["93.184.216.34", "169.254.169.254"]}),
        )


def test_public_host_passes_and_records_all_ips():
    v = validate_base_url(
        "https://api.sovereigneg.example/v1",
        resolver=_fake_resolver({"api.sovereigneg.example": ["93.184.216.34", "93.184.216.35"]}),
    )
    assert v.resolved == ("93.184.216.34", "93.184.216.35")
    assert v.is_private is False


def test_allowed_hosts_allowlist_is_enforced():
    with pytest.raises(SSRFError):
        validate_base_url(
            "https://not-in-list.example/v1",
            allowed_hosts=("api.sovereigneg.example",),
            resolver=_fake_resolver({"not-in-list.example": ["93.184.216.34"]}),
        )


def test_blocked_hostnames():
    for host in ("localhost", "metadata.google.internal", "kubernetes.default"):
        with pytest.raises(SSRFError):
            validate_base_url(f"https://{host}/v1")


def test_base_url_normalization_adds_v1():
    assert normalize_openai_base_url("https://api.example.com") == "https://api.example.com/v1"
    assert normalize_openai_base_url("api.example.com/") == "https://api.example.com/v1"
    assert normalize_openai_base_url("https://api.example.com/v1/") == "https://api.example.com/v1"
