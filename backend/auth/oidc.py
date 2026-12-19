"""
backend/auth/oidc.py  ·  Agent-01 + Agent-05 (WP-2)
====================================================
مصادقة مؤسسية حقيقية: تحقق JWT موقّع **RS256** عبر JWKS الخاص بـ Keycloak.

مبادئ غير قابلة للتفاوض:
  1. **fail-closed:** أي خطأ في التحقق (توقيع/انتهاء/إصدار/جمهور/مفتاح مفقود)
     يعني 401 — لا يوجد "تجاوز عند فشل الشبكة".
  2. **لا خوارزميات متماثلة:** `alg=none` و`HS256` مرفوضة صراحةً (مقاومة
     لهجوم تبديل الخوارزمية). يُقبل `RS256` (و`RS384/RS512` إن لزم).
  3. **الصلاحيات من الـ Claims فقط** — لا من ترويسة يرسلها العميل:
     `tenant_id`, `user_id`, والأدوار/الأقسام من `realm_access.roles`
     و`groups` (بصيغة `dept:finance`).
  4. **تخزين JWKS مؤقت:** تلافي نداء الشبكة لكل طلب، مع تحديث عند `kid` مجهول.
  5. **الوضع التطويري محصور:** `X-Demo-User` يعمل فقط إذا
     `DEMO_AUTH_ENABLED=true` و`APP_ENV!=production` (يمنعه حارس الإقلاع أصلاً).
"""
from __future__ import annotations

import os
import threading
import uuid
import time
from dataclasses import dataclass, field
from typing import Any

import jwt
from jwt import InvalidTokenError

ALLOWED_ALGS = ("RS256", "RS384", "RS512")
DEMO_HEADER = "x-demo-user"


class AuthError(PermissionError):
    """فشل مصادقة — يُترجم إلى 401 بلا أي تفاصيل حسّاسة."""

    code = "UNAUTHENTICATED"


class JwksUnavailable(AuthError):
    code = "JWKS_UNAVAILABLE"


# ---------------------------------------------------------------------------
# 1) مخزن مفاتيح JWKS
# ---------------------------------------------------------------------------
class JwksCache:
    """جلب/تخزين مفاتيح Keycloak العامة.

    `fetcher` قابل للحقن ⇒ الاختبارات تعمل بلا شبكة، والإنتاج يستخدم HTTP.
    """

    def __init__(self, jwks_url: str, *, ttl_s: int = 300,
                 fetcher: Any | None = None) -> None:
        self.jwks_url = jwks_url
        self.ttl_s = ttl_s
        self._fetcher = fetcher
        self._keys: dict[str, Any] = {}
        self._fetched_at: float = 0.0
        self._lock = threading.Lock()
        self.fetch_count = 0

    def _load(self) -> dict[str, Any]:
        if self._fetcher is not None:
            payload = self._fetcher(self.jwks_url)
        else:  # pragma: no cover - يتطلب شبكة
            import httpx
            resp = httpx.get(self.jwks_url, timeout=5.0)
            resp.raise_for_status()
            payload = resp.json()
        self.fetch_count += 1
        return _public_keys_from_jwks(payload)

    def key_for(self, kid: str | None) -> Any:
        now = time.monotonic()
        with self._lock:
            stale = (now - self._fetched_at) > self.ttl_s
            if stale or not self._keys:
                self._keys = self._load()
                self._fetched_at = now
            if kid is None:
                if len(self._keys) == 1:
                    return next(iter(self._keys.values()))
                raise AuthError("token has no kid and JWKS holds multiple keys")
            if kid not in self._keys:
                # مفتاح مجهول: احتمال تدوير مفاتيح ⇒ تحديث واحد ثم فشل
                self._keys = self._load()
                self._fetched_at = now
                if kid not in self._keys:
                    raise AuthError("signing key not found in JWKS")
            return self._keys[kid]


def _public_keys_from_jwks(payload: dict[str, Any]) -> dict[str, Any]:
    from cryptography.hazmat.primitives.asymmetric import rsa
    from jwt.algorithms import RSAAlgorithm

    keys: dict[str, Any] = {}
    for jwk in payload.get("keys", []):
        if jwk.get("kty") != "RSA":
            continue
        if jwk.get("use") not in (None, "sig"):
            continue
        alg = jwk.get("alg")
        if alg not in (None, *ALLOWED_ALGS):
            continue
        keys[jwk["kid"]] = RSAAlgorithm.from_jwk(jwk)
    if not keys:
        raise JwksUnavailable("JWKS contains no usable RSA signing keys")
    return keys


# ---------------------------------------------------------------------------
# 2) هوية المستخدم المستخرجة من الـ Claims
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Identity:
    tenant_id: str
    user_id: str
    roles: tuple[str, ...] = ()
    dept_id: str | None = None
    email: str | None = None
    raw_claims: dict[str, Any] = field(default_factory=dict, compare=False)

    @property
    def acl_tags(self) -> tuple[str, ...]:
        """الأقسام تُشتق من الأدوار بصيغة dept:<name> — مصدرها Keycloak وحده."""
        return tuple(sorted({r[5:] for r in self.roles if r.startswith("dept:")}))

    def is_admin(self) -> bool:
        return "admin" in self.roles or "tenant_admin" in self.roles


def identity_from_claims(claims: dict[str, Any]) -> Identity:
    tenant = claims.get("tenant_id") or claims.get("tenant")
    user = claims.get("sub") or claims.get("user_id")
    if not user:
        raise AuthError("token has no subject")
    try:
        tenant = str(uuid.UUID(str(tenant)))
    except (ValueError, AttributeError, TypeError):
        raise AuthError("token has no valid tenant UUID") from None
    roles: list[str] = []
    realm = (claims.get("realm_access") or {}).get("roles") or []
    roles.extend(r for r in realm if isinstance(r, str))
    roles.extend(g for g in (claims.get("groups") or []) if isinstance(g, str))
    resource = claims.get("resource_access") or {}
    for entry in resource.values():
        roles.extend(r for r in (entry.get("roles") or []) if isinstance(r, str))
    dept = claims.get("dept_id")
    if dept is None:
        dept = next((r[5:] for r in roles if r.startswith("dept:")), None)
    return Identity(tenant_id=str(tenant), user_id=str(user),
                    roles=tuple(dict.fromkeys(roles)), dept_id=dept,
                    email=claims.get("email"), raw_claims=claims)


# ---------------------------------------------------------------------------
# 3) المدقق
# ---------------------------------------------------------------------------
@dataclass
class OidcValidator:
    issuer: str
    audience: str
    jwks: JwksCache
    leeway_s: int = 30
    require_audience: bool = True
    algorithms: tuple[str, ...] = ALLOWED_ALGS

    def validate(self, token: str) -> Identity:
        if not token or token.count(".") != 2:
            raise AuthError("malformed token")
        try:
            header = jwt.get_unverified_header(token)
        except InvalidTokenError as exc:
            raise AuthError("unreadable token header") from exc

        alg = header.get("alg", "")
        if alg not in self.algorithms:
            # يغطي alg=none و HS256 (تبديل الخوارزمية)
            raise AuthError(f"algorithm {alg!r} is not allowed")
        if header.get("typ") not in (None, "JWT", "at+jwt"):
            raise AuthError("unexpected token type")

        key = self.jwks.key_for(header.get("kid"))
        options = {"require": ["exp", "iat", "iss", "sub"],
                   "verify_aud": self.require_audience,
                   "verify_exp": True, "verify_nbf": True, "verify_iat": True}
        try:
            claims = jwt.decode(
                token, key=key, algorithms=list(self.algorithms),
                audience=self.audience if self.require_audience else None,
                issuer=self.issuer, leeway=self.leeway_s, options=options)
        except InvalidTokenError as exc:
            raise AuthError(f"token rejected: {type(exc).__name__}") from exc
        return identity_from_claims(claims)

    # -------------------------- بناء من البيئة --------------------------
    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "OidcValidator | None":
        env = env if env is not None else dict(os.environ)
        issuer = env.get("OIDC_ISSUER")
        if not issuer:
            return None            # التدهور الرشيق: بلا إعداد ⇒ لا مصادقة OIDC
        jwks_url = env.get("OIDC_JWKS_URL") or f"{issuer.rstrip('/')}/protocol/openid-connect/certs"
        audience = env.get("OIDC_AUDIENCE") or "sovereign-api"
        return cls(issuer=issuer, audience=audience,
                   jwks=JwksCache(jwks_url, ttl_s=int(env.get("OIDC_JWKS_TTL_S", "300"))))


def demo_auth_enabled(env: dict[str, str] | None = None) -> bool:
    """`X-Demo-User` مسموح في التطوير فقط — وفي الإنتاج يمنعه حارس الإقلاع."""
    env = env if env is not None else dict(os.environ)
    app_env = (env.get("APP_ENV") or "development").lower()
    flag = (env.get("DEMO_AUTH_ENABLED") or "false").lower() in ("1", "true", "yes")
    return flag and app_env != "production"
