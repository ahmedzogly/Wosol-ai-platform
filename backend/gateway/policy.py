"""
backend/gateway/policy.py  ·  Agent 02 (Sovereign Model Gateway)
=================================================================
محرك السياسة السيادية — كود حتمي بلا أي ذكاء لغوي.
يفصل تماماً عن الـ LLM: يُستدعى قبل أي استدعاء خارجي.

قابل للاختبار مباشرة: pytest backend/tests/gateway/test_sovereignty.py
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Iterable, Sequence


class Tier(IntEnum):
    AIR_GAPPED = 0
    EGYPT_SOVEREIGN = 1
    GLOBAL_CLOUD = 2

    @classmethod
    def parse(cls, value: str | "Tier") -> "Tier":
        if isinstance(value, Tier):
            return value
        try:
            return cls[str(value).strip().upper()]
        except KeyError as exc:  # pragma: no cover - defensive
            raise ValueError(f"unknown sovereignty tier: {value!r}") from exc

    @property
    def label(self) -> str:
        return self.name.lower()


@dataclass(frozen=True)
class ProviderRef:
    """مرجع خفيف لمزوّد كما يُقرأ من llm_providers (بدون أي مفتاح)."""
    id: str
    slug: str
    tier: Tier
    is_active: bool = True


@dataclass(frozen=True)
class RouteDecision:
    provider: ProviderRef
    downgraded: bool          # هل تم اختيار بديل أقل/مساوٍ في المستوى؟
    reason: str


class PolicyViolation(PermissionError):
    """يُرفع عند محاولة توجيه يخالف سياسة السيادة. يُسجّل كـ route.denied."""

    def __init__(self, message: str, *, requested_tier: Tier, code: str = "SOVEREIGNTY_VIOLATION"):
        super().__init__(message)
        self.requested_tier = requested_tier
        self.code = code


# ---------------------------------------------------------------------------
# 1) بوابة التوجيه
# ---------------------------------------------------------------------------
def is_provider_eligible(provider: ProviderRef, requested: Tier) -> bool:
    """المزوّد مؤهل فقط إذا كان مستواه مساوياً أو أكثر سيادة من الطلب.

    air_gapped  -> يقبل air_gapped فقط
    egypt       -> يقبل air_gapped أو egypt
    global      -> يقبل الكل
    """
    return (
        provider.is_active
        and int(provider.tier) <= int(requested)
    )


def select_provider(
    requested: Tier,
    candidates: Sequence[ProviderRef],
) -> RouteDecision:
    """يختار أفضل مزوّد مؤهل حسب أولوية المسار.

    **قاعدة عدم التسريب:** إذا كان الطلب air_gapped ولم يوجد مزوّد محلي،
    لا يُسقط الطلب إلى السحابة — يُرفض صراحةً.
    """
    for cand in candidates:
        if is_provider_eligible(cand, requested):
            return RouteDecision(
                provider=cand,
                downgraded=cand.tier != requested,
                reason="eligible",
            )
    raise PolicyViolation(
        f"no eligible provider for tier={requested.label}; "
        "fallback to a less sovereign provider is forbidden",
        requested_tier=requested,
        code="NO_ELIGIBLE_PROVIDER",
    )


def require_stricter_or_equal(old: Tier, new: Tier) -> None:
    """يمنع "تخفيف" مستوى السيادة على مسار قائم بصمت.

    air_gapped(0) هو الأكثر سيادة؛ أي انتقال إلى رقم أكبر = تخفيف مرفوض.
    (كان الاسم القديم require_upgrade_approval مضلّلاً — وُثّق التغيير في CHANGELOG العقد.)
    """
    if int(new) > int(old):
        raise PolicyViolation(
            f"route tier cannot be relaxed from {old.label} to {new.label} "
            "without an explicit tenant_admin decision",
            requested_tier=new,
            code="TIER_RELAXATION_FORBIDDEN",
        )


# ---------------------------------------------------------------------------
# 2) ميزانية الاستهلاك (بالجنيه المصري)
# ---------------------------------------------------------------------------
def estimate_cost_egp(
    tokens_in: int,
    tokens_out: int,
    cost_in_per_1k: float,
    cost_out_per_1k: float,
) -> float:
    """تكلفة تقديرية. تُقارب لـ 6 منازل لتجنب أخطاء الفاصلة العائمة
    (تُخزّن في الواقع كـ NUMERIC(12,6) في PostgreSQL)."""
    return round(
        (max(tokens_in, 0) / 1000.0) * cost_in_per_1k
        + (max(tokens_out, 0) / 1000.0) * cost_out_per_1k,
        6,
    )


def is_budget_exceeded(spent_egp: float, cap_egp: float, projected_egp: float = 0.0) -> bool:
    """السقف حدّ أعلى صارم (hard ceiling): الوصول إليه يمنع الاستدعاء التالي.

    cap <= 0 يعني بلا سقف. القرار: >= وليس > — لا نسمح بتجاوز السقف ولو بكسور قرش.
    """
    if cap_egp <= 0:
        return False
    return (spent_egp + projected_egp) >= cap_egp


# ---------------------------------------------------------------------------
# 3) تجريد المفاتيح قبل أي عرض/تسجيل
# ---------------------------------------------------------------------------
def mask_api_key(key: str | None, visible: int = 4) -> str:
    if not key:
        return ""
    if len(key) <= visible:
        return "*" * len(key)
    return f"{key[:3]}-****{key[-visible:]}"


SENSITIVE_HEADERS: frozenset[str] = frozenset(
    {"authorization", "x-api-key", "api-key", "proxy-authorization", "cookie", "set-cookie"}
)


def scrub_headers(headers: dict[str, str]) -> dict[str, str]:
    """تُستخدم في الـ logging: لا يخرج أي سر إلى أي سجل أو trace."""
    return {
        k: ("***redacted***" if k.lower() in SENSITIVE_HEADERS else v)
        for k, v in headers.items()
    }


def assert_no_secret_leak(text: str, secrets: Iterable[str]) -> None:
    """حرس نهائي في الاختبارات: يضمن أن المفتاح لا يظهر في أي log/message."""
    for s in secrets:
        if s and s in text:
            raise AssertionError("secret leaked into log/output")
