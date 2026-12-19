"""AC-4: حارس الإقلاع الصارم + منع تسرّب الأسرار (سجلات، استجابات، سجل تدقيق)."""
import base64
import logging
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from security_boot import (  # noqa: E402
    REDACTED,
    RedactionFilter,
    Secrets,
    StartupGuardError,
    check_environment,
    redact_error_detail,
    run_startup_guard,
    scrub,
)

GOOD_KEK = base64.b64encode(os.urandom(32)).decode()
FAKE_KEY = "sk-test-secret-9999"


def _env(**over):
    base = {"APP_ENV": "development", "DEMO_AUTH_ENABLED": "true"}
    base.update(over)
    return base


# ------------------------------ حارس الإقلاع ------------------------------
def test_development_allows_demo_auth():
    report = check_environment(_env())
    assert report.ok and not report.production


def test_production_with_demo_auth_refuses_to_start():
    with pytest.raises(StartupGuardError) as exc:
        run_startup_guard(_env(APP_ENV="production", DEMO_AUTH_ENABLED="true",
                              PROVIDER_KEY_ENC_KEY=GOOD_KEK,
                              DATABASE_DSN="postgresql://u:Strong!Pass@db:5432/x"))
    assert "DEMO_AUTH_ENABLED" in str(exc.value)
    assert exc.value.exit_code == 78


def test_production_with_default_kek_refuses_to_start():
    with pytest.raises(StartupGuardError) as exc:
        run_startup_guard(_env(APP_ENV="production", DEMO_AUTH_ENABLED="false",
                              PROVIDER_KEY_ENC_KEY="REPLACE_WITH_32_BYTE_BASE64_KEY",
                              DATABASE_DSN="postgresql://u:Strong!Pass@db:5432/x"))
    assert "PROVIDER_KEY_ENC_KEY" in str(exc.value)


def test_production_with_missing_kek_refuses_to_start():
    with pytest.raises(StartupGuardError):
        run_startup_guard(_env(APP_ENV="production", DEMO_AUTH_ENABLED="false",
                              DATABASE_DSN="postgresql://u:Strong!Pass@db:5432/x"))


def test_production_with_weak_db_password_refuses_to_start():
    with pytest.raises(StartupGuardError) as exc:
        run_startup_guard(_env(APP_ENV="production", DEMO_AUTH_ENABLED="false",
                              PROVIDER_KEY_ENC_KEY=GOOD_KEK,
                              DATABASE_DSN="postgresql://app:postgres@db:5432/x"))
    assert "DATABASE_DSN" in str(exc.value)


@pytest.mark.parametrize("egress_mode", ["air_gapped", "restricted", "egypt_sovereign"])
def test_production_accepts_supported_egress_modes(egress_mode):
    report = run_startup_guard(_env(APP_ENV="production", DEMO_AUTH_ENABLED="false",
                                   PROVIDER_KEY_ENC_KEY=GOOD_KEK, EGRESS_MODE=egress_mode,
                                   OIDC_ISSUER="https://idp.example/realms/sovereign",
                                   DATABASE_DSN="postgresql://u:S7rong#Pass@db:5432/x"))
    assert report.ok


def _valid_production_env(**over):
    env = _env(
        APP_ENV="production", DEMO_AUTH_ENABLED="false",
        PROVIDER_KEY_ENC_KEY=GOOD_KEK, EGRESS_MODE="air_gapped",
        OIDC_ISSUER="https://idp.example/realms/sovereign",
        DATABASE_DSN="postgresql://app:S7rong!Pass@db:5432/x",
        KC_ADMIN_PASSWORD="Kc!Strong-OnlyForTest",
        POSTGRES_PASSWORD="Pg!Strong-OnlyForTest",
    )
    env.update(over)
    return env


def test_enterprise_full_requires_oidc_issuer_outside_production():
    env = _env(APP_ENV="development", DEMO_AUTH_ENABLED="false",
               DEPLOYMENT_PROFILE="enterprise-full")
    with pytest.raises(StartupGuardError) as exc:
        run_startup_guard(env)
    assert "OIDC_ISSUER" in str(exc.value)

    env["OIDC_ISSUER"] = "https://idp.example/realms/sovereign"
    assert run_startup_guard(env).ok


def test_production_without_demo_auth_requires_oidc_issuer():
    env = _valid_production_env()
    env.pop("OIDC_ISSUER")
    with pytest.raises(StartupGuardError) as exc:
        run_startup_guard(env)
    assert "OIDC_ISSUER" in str(exc.value)


@pytest.mark.parametrize("variable", [
    "KC_ADMIN_PASSWORD", "KC_BOOTSTRAP_ADMIN_PASSWORD",
    "KEYCLOAK_ADMIN_PASSWORD", "KC_DB_PASSWORD", "POSTGRES_PASSWORD",
])
@pytest.mark.parametrize("password", [
    "DevOnly!Change123", "admin", "change-me", "postgres", "password",
    "REPLACE_WITH_STRONG_PASSWORD", "YOUR_STRONG_PASSWORD",
])
def test_production_rejects_known_keycloak_and_postgres_passwords(variable, password):
    env = _valid_production_env()
    env[variable] = password
    with pytest.raises(StartupGuardError) as exc:
        run_startup_guard(env)
    assert variable in str(exc.value)


@pytest.mark.parametrize("password", [
    "DevOnly!Change123", "admin", "change-me", "postgres", "password",
    "REPLACE_WITH_STRONG_PASSWORD",
])
def test_production_rejects_known_passwords_embedded_in_database_dsn(password):
    env = _valid_production_env()
    env["DATABASE_DSN"] = f"postgresql://app:{password}@db:5432/x"
    with pytest.raises(StartupGuardError) as exc:
        run_startup_guard(env)
    assert "DATABASE_DSN" in str(exc.value)


@pytest.mark.parametrize("dsn", [
    "postgresql://db:5432/x?user=app&password=admin",
    "host=db user=app password='change-me' dbname=x",
])
def test_production_rejects_weak_password_in_supported_dsn_forms(dsn):
    env = _valid_production_env(DATABASE_DSN=dsn)
    with pytest.raises(StartupGuardError) as exc:
        run_startup_guard(env)
    assert "DATABASE_DSN" in str(exc.value)


def test_production_with_bad_kek_length_refuses():
    short = base64.b64encode(b"tooshort").decode()
    with pytest.raises(StartupGuardError):
        run_startup_guard(_env(APP_ENV="production", DEMO_AUTH_ENABLED="false",
                              PROVIDER_KEY_ENC_KEY=short,
                              DATABASE_DSN="postgresql://app:S7rong#Pass@db:5432/x"))


# ------------------------------ تنقيح الأسرار ------------------------------
@pytest.mark.parametrize("text", [
    "key=sk-test-secret-9999",
    "Authorization: Bearer abcdef1234567890",
    "api_key: sk-live-ABCDEFGH12345",
    "password=SuperSecret123",
    "PROVIDER_KEY_ENC_KEY=abcdefghijklmnop==",
])
def test_scrub_removes_secret_patterns(text):
    cleaned = scrub(text)
    assert REDACTED in cleaned
    for fragment in ("9999", "abcdef1234567890", "ABCDEFGH12345", "SuperSecret123", "abcdefghijklmnop"):
        assert fragment not in cleaned


def test_scrub_is_idempotent_and_safe_on_empty():
    assert scrub("") == ""
    once = scrub("token sk-abcdefgh1234")
    assert scrub(once) == once


def test_log_filter_redacts_before_emitting(caplog):
    logger = logging.getLogger("test.secrets")
    logger.addFilter(RedactionFilter())
    with caplog.at_level(logging.INFO, logger="test.secrets"):
        logger.info("provider call with key sk-test-secret-9999 failed")
    assert "sk-test-secret-9999" not in caplog.text
    assert REDACTED in caplog.text


def test_error_detail_never_leaks_key():
    err = ValueError(f"invalid provider api_key={FAKE_KEY}")
    detail = redact_error_detail(err)
    assert FAKE_KEY not in detail["message"]
    assert detail["type"] == "ValueError"


def test_secrets_container_never_prints_plaintext():
    s = Secrets([FAKE_KEY, "sk-second-9876"])
    assert FAKE_KEY not in repr(s) and FAKE_KEY not in str(s)
    assert s.values() == [FAKE_KEY, "sk-second-9876"]


# ------------------------------ API + التسجيل ------------------------------
def test_api_validation_error_and_401_do_not_echo_secret():
    from fastapi.testclient import TestClient
    from app import app

    client = TestClient(app)
    body = {"slug": "leaky", "display_name": "Leaky",
            "base_url": "https://api.example.com/v1", "api_key": FAKE_KEY,
            "sovereignty_tier": "global_cloud"}
    # 403: بلا دور admin (لا تُعاد الأسرار)
    r403 = client.post("/v1/admin/providers", json=body, headers={"x-demo-user": "hr-admin"})
    assert r403.status_code == 403 and FAKE_KEY not in r403.text
    # 401: هوية مجهولة
    r401 = client.get("/v1/admin/providers", headers={"x-demo-user": "nobody"})
    assert r401.status_code == 401 and FAKE_KEY not in r401.text
    # global_cloud يُرفض قبل الوصول إلى SSRF في وضع السيادة الأعلى.
    blocked = client.post("/v1/admin/providers", json=body,
                          headers={"x-demo-user": "auditor"})
    assert blocked.status_code == 403 and FAKE_KEY not in blocked.text
    # 422: URL غير صالح مع tier مسموح حتى يصل التنفيذ إلى حارس SSRF.
    bad = {**body, "base_url": "http://169.254.169.254/v1",
           "sovereignty_tier": "air_gapped"}
    r422 = client.post("/v1/admin/providers", json=bad, headers={"x-demo-user": "auditor"})
    assert r422.status_code == 422 and FAKE_KEY not in r422.text
    # سجل التدقيق لا يحتوي المفتاح
    entries = client.get("/v1/audit/entries", headers={"x-demo-user": "auditor"}).text
    assert FAKE_KEY not in entries


# ------------------------ حارس الإقلاع داخل التطبيق ------------------------
def test_app_startup_refuses_insecure_production(monkeypatch):
    """`import app` في بيئة إنتاج غير آمنة يفشل — قبل قبول أي طلب."""
    import importlib
    import sys as _sys

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DEMO_AUTH_ENABLED", "true")
    monkeypatch.delenv("PROVIDER_KEY_ENC_KEY", raising=False)
    monkeypatch.delenv("DATABASE_DSN", raising=False)
    _sys.modules.pop("app", None)
    with pytest.raises(StartupGuardError) as exc:
        importlib.import_module("app")
    assert "DEMO_AUTH_ENABLED" in str(exc.value)
    assert exc.value.exit_code == 78


def test_app_startup_ok_in_development(monkeypatch):
    import importlib
    import sys as _sys

    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DEMO_AUTH_ENABLED", "true")
    _sys.modules.pop("app", None)
    module = importlib.import_module("app")
    assert module.app is not None
