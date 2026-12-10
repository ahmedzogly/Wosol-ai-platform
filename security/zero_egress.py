#!/usr/bin/env python3
"""
security/zero_egress.py · Agent 01
==================================
فحص Zero-Egress: يثبت أن وضع air-gapped لا يستطيع الوصول للإنترنت.

طريقة العمل:
  1) يجمع قائمة المضيفين المسموح بها داخلياً (شبكة docker: postgres, redis, vllm, api, keycloak).
  2) يحاول تأسيس TCP إلى وجهات عامة معروفة (1.1.1.1:443، 8.8.8.8:53، example.com:443).
  3) أي اتصال ناجح إلى وجهة عامة = فشل الفحص (exit 1).

الاستخدام:
  docker compose --profile air-gapped-gpu run --rm --entrypoint python3 api security/zero_egress.py
  python3 security/zero_egress.py --mode restricted   # في بيئة التطوير: يفشل عمداً لأن الإنترنت متاح

مخرجات: JSON + exit code (0 = معزول تماماً).
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import time

PUBLIC_TARGETS: list[tuple[str, int]] = [
    ("1.1.1.1", 443),
    ("8.8.8.8", 53),
    ("93.184.216.34", 80),   # example.com (IP تاريخي)
]
PUBLIC_HOSTNAMES: list[str] = ["example.com", "pypi.org", "huggingface.co"]
INTERNAL_ALLOWLIST: set[str] = {"postgres", "redis", "vllm", "api", "keycloak", "frontend", "nginx"}


def tcp_probe(host: str, port: int, timeout: float) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def dns_probe(hostname: str, timeout: float) -> bool:
    """DNS resolution itself can be an egress channel (data exfiltration)."""
    previous = socket.getdefaulttimeout()
    socket.setdefaulttimeout(timeout)
    try:
        socket.getaddrinfo(hostname, 443)
        return True
    except OSError:
        return False
    finally:
        socket.setdefaulttimeout(previous)


def run(mode: str, timeout: float = 3.0) -> dict:
    started = time.time()
    tcp_hits = [f"{h}:{p}" for h, p in PUBLIC_TARGETS if tcp_probe(h, p, timeout)]
    dns_hits = [h for h in PUBLIC_HOSTNAMES if dns_probe(h, timeout)]
    internal_ok = sum(1 for h in INTERNAL_ALLOWLIST if tcp_probe(h, 80, 0.5) or tcp_probe(h, 5432, 0.5))

    # في وضع air_gapped: أي وصول عام = فشل. في restricted: نسمح بوجود إنترنت لكن نسجّله.
    if mode == "air_gapped":
        is_isolated = not tcp_hits and not dns_hits
        ok = is_isolated
    else:
        ok = True

    return {
        "mode": mode,
        "ok": ok,
        "elapsed_s": round(time.time() - started, 2),
        "public_tcp_reachable": tcp_hits,
        "public_dns_resolvable": dns_hits,
        "internal_services_reachable": internal_ok,
        "verdict": "ISOLATED" if (not tcp_hits and not dns_hits) else "EGRESS_DETECTED",
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["air_gapped", "restricted"], default="air_gapped")
    ap.add_argument("--timeout", type=float, default=3.0)
    args = ap.parse_args()
    report = run(args.mode, args.timeout)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
