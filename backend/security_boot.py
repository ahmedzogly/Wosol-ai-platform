"""
backend/security_boot.py  ·  Agent 01 + Agent 02 (WP-4)
=======================================================
حارس الإقلاع (Fail-Fast) ومرشّح تنقيح الأسرار.

1) `run_startup_guard()` يُنفَّذ عند بدء التطبيق:
   - APP_ENV=production  +  DEMO_AUTH_ENABLED=true          ⇒ رفض الإقلاع
   - APP_ENV=production  +  مفتاح تشفير افتراضي/ضعيف/غائب  ⇒ رفض الإقلاع
   - APP_ENV=production  +  كلمة مرور Keycloak/PostgreSQL افتراضية ⇒ رفض
   - enterprise-full أو production بلا demo + OIDC_ISSUER غائب ⇒ رفض
   القاعدة: بيئة الإنتاج لا تُقلع أبداً بوضع عرض.
2) `SecretStr` لكل المفاتيح، و`RedactionFilter` يمنع ظهور `sk-...`/`Bearer ...`
   في السجلات أو في رسائل أخطاء التحقق.
"""
from __future__ import annotations

import logging
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Iterable

from pydantic import SecretStr

# --------------------------------------------------------------------------
# كشف الأسرار وتنقيحها
# --------------------------------------------------------------------------
SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{8,}"),
    re.compile(r"(?i)\bapi[_-]?key\s*[:=]\s*[^\s,;\"']{6,}"),
    re.compile(r"(?i)\bpassword\s*[:=]\s*[^\s,;\"']+"),
    re.compile(r"PROVIDER_KEY_ENC_KEY\s*=\s*\S+"),
]
REDACTED = "***REDACTED***"


def scrub(text: str) -> str:
    """يمسح أي سرّ من نص قبل تسجيله أو إرجاعه في خطأ."""
    if not text:
        return text
    out = text
    for pat in SECRET_PATTERNS:
        out = pat.sub(REDACTED, out)
    return out


class RedactionFilter(logging.Filter):
    """يمنع تسرّب الأسرار إلى أي سجل (uvicorn/psycopg/httpx/…)."""

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        try:
            msg = record.getMessage()
            cleaned = scrub(msg)
            if cleaned != msg:
                record.msg = cleaned
                record.args = ()
                record.__dict__["secrets_redacted"] = True
        except Exception:  # noqa: BLE001 - لا نُفشل التسجيل أبداً
            pass
        return True


def install_log_redaction(level: int = logging.INFO) -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    handler.addFilter(RedactionFilter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "httpx", "psycopg"):
        logging.getLogger(name).addFilter(RedactionFilter())


def redact_error_detail(exc: BaseException) -> dict[str, str]:
    """تفاصيل خطأ آمنة للـ API — بلا مسارات ملفات ولا أسرار."""
    return {"type": type(exc).__name__, "message": scrub(str(exc))[:500]}


# --------------------------------------------------------------------------
# حارس الإقلاع
# --------------------------------------------------------------------------
WEAK_KEYS = {
    "",
    "REPLACE_WITH_32_BYTE_BASE64_KEY",
    "CHANGE_ME",
    "REPLACE_ME",
    "dev-key",
    "test",
}

WEAK_PASSWORDS = {
    "",
    "admin",
    "admin123",
    "dev",
    "demo",
    "change-me",
    "change_me",
    "changeme",
    "devonly!change123",
    "development",
    "example",
    "password",
    "postgres",
    "replace_me",
    "replace-with-password",
    "root",
    "test",
    "your-password",
}
WEAK_PASSWORD_PREFIXES = (
    "replacewith",
    "changeme",
    "changethis",
    "enterpassword",
    "setastrong",
    "setyourpassword",
    "yourpassword",
    "yoursecret",
    "yourstrongpassword",
)


def _normalized_password(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def _is_weak_password(value: str | None) -> bool:
    if value is None:
        return False
    normalized = _normalized_password(value.strip())
    weak = {_normalized_password(candidate) for candidate in WEAK_PASSWORDS}
    return (
        normalized in weak
        or any(normalized.startswith(prefix) for prefix in WEAK_PASSWORD_PREFIXES)
    )


def _dsn_password(dsn: str) -> str | None:
    if not dsn:
        return None
    if "://" in dsn:
        try:
            from urllib.parse import parse_qs, unquote, urlsplit

            parsed = urlsplit(dsn)
            password = parsed.password
            if password is None:
                values = parse_qs(parsed.query).get("password")
                password = values[0] if values else None
            return unquote(password) if password is not None else None
        except ValueError:
            return None
    match = re.search(
        r"(?i)(?:^|\s)password\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s]+))",
        dsn,
    )
    if not match:
        return None
    return next((part for part in match.groups() if part is not None), "")


class StartupGuardError(RuntimeError):
    """فشل إقلاع صريح: بيئة إنتاج بإعداد تطوير."""

    exit_code = 78  # EX_CONFIG


@dataclass
class BootReport:
    env: str
    demo_auth: bool
    production: bool
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def check_environment(env: dict[str, str] | None = None) -> BootReport:
    env = env if env is not None else dict(os.environ)
    app_env = (env.get("APP_ENV") or "development").lower()
    production = app_env == "production"
    demo_auth = (env.get("DEMO_AUTH_ENABLED") or "false").lower() in ("1", "true", "yes")
    problems: list[str] = []

    if production and demo_auth:
        problems.append(
            "DEMO_AUTH_ENABLED=true is forbidden when APP_ENV=production "
            "(demo identity switcher must be disabled; wire Keycloak OIDC instead)"
        )

    deployment_profiles = {
        item.strip().lower()
        for item in re.split(r"[,;\s]+", env.get("DEPLOYMENT_PROFILE") or env.get("APP_PROFILE") or env.get("COMPOSE_PROFILES") or "")
        if item.strip()
    }
    enterprise_full = "enterprise-full" in deployment_profiles
    oidc_issuer = (env.get("OIDC_ISSUER") or "").strip()
    if (enterprise_full or (production and not demo_auth)) and not oidc_issuer:
        problems.append("OIDC_ISSUER is required for enterprise-full or production without demo authentication")

    kek = (env.get("PROVIDER_KEY_ENC_KEY") or "").strip()
    if production:
        if kek in WEAK_KEYS:
            problems.append("PROVIDER_KEY_ENC_KEY is missing or a default placeholder in production")
        else:
            try:
                import base64
                if len(base64.b64decode(kek, validate=True)) != 32:
                    problems.append("PROVIDER_KEY_ENC_KEY must decode to exactly 32 bytes")
            except Exception:  # noqa: BLE001
                problems.append("PROVIDER_KEY_ENC_KEY is not valid base64")

        dsn = env.get("DATABASE_DSN") or env.get("DB_DSN") or ""
        if not dsn:
            problems.append("DATABASE_DSN or DB_DSN is required in production")
        else:
            dsn_password = _dsn_password(dsn)
            if dsn_password is not None and _is_weak_password(dsn_password):
                problems.append("DATABASE_DSN or DB_DSN contains a default/weak password")

        password_variables = (
            "KC_ADMIN_PASSWORD",
            "KC_BOOTSTRAP_ADMIN_PASSWORD",
            "KEYCLOAK_ADMIN_PASSWORD",
            "KC_DB_PASSWORD",
            "POSTGRES_PASSWORD",
        )
        weak_variables = [
            name for name in password_variables
            if name in env and _is_weak_password(env.get(name))
        ]
        if weak_variables:
            problems.append(
                "Default/weak credentials are forbidden for these Keycloak/PostgreSQL variables: "
                + ", ".join(weak_variables)
            )

        if (env.get("EGRESS_MODE") or "air_gapped") not in (
            "air_gapped", "restricted", "egypt_sovereign"
        ):
            problems.append(
                "EGRESS_MODE must be air_gapped, restricted, or egypt_sovereign in production"
            )

    return BootReport(env=app_env, demo_auth=demo_auth, production=production, problems=problems)


def run_startup_guard(env: dict[str, str] | None = None, *, raise_on_error: bool = True) -> BootReport:
    report = check_environment(env)
    if not report.ok:
        message = "REFUSING TO START:\n - " + "\n - ".join(scrub(p) for p in report.problems)
        if raise_on_error:
            raise StartupGuardError(message)
        logging.getLogger("boot").error(scrub(message))
    return report


class Secrets:
    """وعاء مفاتيح لا يُطبع محتواه أبداً (SecretStr)."""

    def __init__(self, provider_keys: Iterable[str] = ()) -> None:
        self._keys = [SecretStr(k) for k in provider_keys if k]

    def values(self) -> list[str]:
        return [k.get_secret_value() for k in self._keys]

    def __repr__(self) -> str:  # لا تسرّب
        return f"Secrets(count={len(self._keys)})"

    def __str__(self) -> str:
        return self.__repr__()
