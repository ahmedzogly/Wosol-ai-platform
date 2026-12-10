"""
backend/gateway/ssrf.py  ·  Agent 02
====================================
حارس SSRF لعملية Onboarding Validation لأي مزوّد OpenAI-Compatible.

الترتيب الإلزامي:
  1) صحة الـ URL (scheme/https أو http داخلي صريح)
  2) allowlist المضيفين (إن وُجدت)
  3) حل DNS ثم فحص **كل** عنوان مُعاد (لا يكفي الأول — DNS rebinding)
  4) رفض النطاقات الخاصة/المحجوزة إلا في وضع air_gapped مع allow_private
  5) إعادة التوجيه ممنوعة (يتولاها العميل: follow_redirects=False + فحص Location)

كل الدوال نقية وحتمية ⇒ قابلة للاختبار بلا شبكة (انظر tests/gateway/test_ssrf.py).
"""
from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlparse

BLOCKED_NETWORKS = [
    ipaddress.ip_network(n)
    for n in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",   # AWS/GCP metadata (169.254.169.254)
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "224.0.0.0/4",
        "240.0.0.0/4",
        "::/128",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
        "ff00::/8",
    )
]

BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata",
    "metadata.google.internal",
    "instance-data",
    "kubernetes.default",
}

ALLOWED_SCHEMES_PUBLIC = {"https"}
ALLOWED_SCHEMES_PRIVATE = {"http", "https"}


class SSRFError(ValueError):
    """مرفوض لأسباب أمنية — يُترجم إلى 422 SSRF_BLOCKED في الـ API."""

    code = "SSRF_BLOCKED"


@dataclass(frozen=True)
class URLVerdict:
    url: str
    hostname: str
    resolved: tuple[str, ...]
    scheme: str
    is_private: bool


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in net for net in BLOCKED_NETWORKS)


def normalize_openai_base_url(url: str) -> str:
    """يقبل https://host/v1 أو https://host ويُعيد صيغة /v1 موحّدة."""
    u = url.strip()
    if not u:
        raise SSRFError("base_url is empty")
    if "://" not in u:
        u = "https://" + u
    parsed = urlparse(u)
    if not parsed.hostname:
        raise SSRFError(f"invalid base_url: {url!r}")
    path = parsed.path.rstrip("/")
    if not path.endswith("/v1"):
        path = (path + "/v1") if path else "/v1"
    port = f":{parsed.port}" if parsed.port else ""
    return f"{parsed.scheme}://{parsed.hostname}{port}{path}"


def validate_base_url(
    url: str,
    *,
    allow_private: bool = False,
    allowed_hosts: tuple[str, ...] = (),
    resolver=None,
) -> URLVerdict:
    """الفحص الشامل. `resolver` قابل للاستبدال في الاختبارات (بلا شبكة).

    ملاحظة تصميمية: لا نستخدم `resolver=socket.getaddrinfo` كقيمة افتراضية
    لأن القيمة الافتراضية تُقيَّم وقت تعريف الدالة، فلا يمكن رصدها/استبدالها لاحقاً.
    """
    resolver = resolver or socket.getaddrinfo
    raw = url.strip()
    parsed = urlparse(raw if "://" in raw else "https://" + raw)
    scheme = parsed.scheme.lower()
    hostname = (parsed.hostname or "").lower().strip(".")

    schemes = ALLOWED_SCHEMES_PRIVATE if allow_private else ALLOWED_SCHEMES_PUBLIC
    if scheme not in schemes:
        raise SSRFError(f"scheme {scheme!r} is not allowed (allowed: {sorted(schemes)})")

    if not hostname:
        raise SSRFError("base_url has no hostname")

    if hostname in BLOCKED_HOSTNAMES:
        raise SSRFError(f"hostname {hostname!r} is blocked")

    if allowed_hosts and hostname not in {h.lower() for h in allowed_hosts}:
        raise SSRFError(f"hostname {hostname!r} is not in allowed_hosts")

    # محاولة تفسير المضيف كـ IP مباشر
    literal: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        literal = ipaddress.ip_address(hostname)
    except ValueError:
        literal = None

    if literal is not None:
        if _is_blocked_ip(literal) and not allow_private:
            raise SSRFError(f"ip {literal} is in a private/reserved range")
        return URLVerdict(raw, hostname, (str(literal),), scheme, _is_blocked_ip(literal))

    # حل DNS وفحص كل العناوين (يمنع DNS rebinding عبر عنوان ثانٍ)
    try:
        infos = resolver(hostname, None)
    except OSError as exc:
        raise SSRFError(f"DNS resolution failed for {hostname!r}: {exc}") from exc

    ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        ips.append(sockaddr[0])
    if not ips:
        raise SSRFError(f"DNS returned no addresses for {hostname!r}")

    private_flags = []
    for ip_str in ips:
        ip = ipaddress.ip_address(ip_str)
        blocked = _is_blocked_ip(ip)
        private_flags.append(blocked)
        if blocked and not allow_private:
            raise SSRFError(f"hostname {hostname!r} resolves to blocked address {ip_str}")

    return URLVerdict(raw, hostname, tuple(ips), scheme, all(private_flags))


def assert_provider_endpoint(verdict: URLVerdict, *, path: str = "/models") -> str:
    """يبني مسار الاكتشاف. المسار نسبي ثابت (لا يقبله المستخدم) لمنع ssrf ثانوي.

    path="" يعيد قاعدة /v1 وحدها (تُخزَّن في llm_providers.base_url).
    """
    if path and not path.startswith("/"):
        raise SSRFError("internal path must be relative to the API root (e.g. '/models')")
    base = verdict.url.split("?")[0].rstrip("/")
    if not base.endswith("/v1"):
        base += "/v1"
    return base + path
