#!/usr/bin/env python3
"""Check air-gapped isolation or restricted HTTPS reachability.

This is a reachability/policy check, not a host firewall. In restricted modes,
only the explicitly configured FQDN allowlist is probed, and only on TCP/443.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import socket
import sys
import time
from collections.abc import Callable, Iterable

AIR_GAPPED_TCP_TARGETS: tuple[tuple[str, int], ...] = (
    ("1.1.1.1", 443),
    ("8.8.8.8", 53),
    ("93.184.216.34", 80),
)
AIR_GAPPED_DNS_TARGETS: tuple[str, ...] = (
    "example.com",
    "pypi.org",
    "huggingface.co",
)
DEFAULT_EGRESS_ALLOWLIST: tuple[str, ...] = (
    "api.openai.com",
    "api.anthropic.com",
    "api.mistral.ai",
    "generativelanguage.googleapis.com",
)
INTERNAL_ALLOWLIST: tuple[str, ...] = (
    "postgres", "redis", "api", "keycloak", "langfuse", "frontend", "nginx", "vllm"
)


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


def parse_allowlist(value: str | None = None) -> tuple[str, ...]:
    raw = value if value is not None else os.getenv("EGRESS_ALLOWLIST")
    entries = DEFAULT_EGRESS_ALLOWLIST if raw is None else tuple(raw.split(","))
    hosts: list[str] = []
    for entry in entries:
        host = entry.strip().lower().rstrip(".")
        if not host:
            continue
        if "*" in host or "/" in host or ":" in host or "@" in host:
            raise ValueError(f"invalid egress allowlist hostname: {entry!r}")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise ValueError("egress allowlist entries must be DNS hostnames, not IP literals")
        if len(host) > 253 or not re.fullmatch(
            r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*",
            host,
        ):
            raise ValueError(f"invalid egress allowlist hostname: {entry!r}")
        if host not in hosts:
            hosts.append(host)
    return tuple(hosts)


def run(
    mode: str,
    timeout: float = 3.0,
    *,
    allowlist: Iterable[str] | None = None,
    tcp_check: Callable[[str, int, float], bool] | None = None,
    dns_check: Callable[[str, float], bool] | None = None,
) -> dict:
    if mode not in {"air_gapped", "restricted", "egypt_sovereign"}:
        raise ValueError(f"unsupported egress mode: {mode}")
    tcp_check = tcp_check or tcp_probe
    dns_check = dns_check or dns_probe
    started = time.time()

    if mode == "air_gapped":
        tcp_hits = [f"{host}:{port}" for host, port in AIR_GAPPED_TCP_TARGETS
                    if tcp_check(host, port, timeout)]
        dns_hits = [host for host in AIR_GAPPED_DNS_TARGETS if dns_check(host, timeout)]
        isolated = not tcp_hits and not dns_hits
        return {
            "mode": mode,
            "ok": isolated,
            "elapsed_s": round(time.time() - started, 2),
            "public_tcp_reachable": tcp_hits,
            "public_dns_resolvable": dns_hits,
            "egress_targets_probed": [],
            "egress_port": None,
            "verdict": "ISOLATED" if isolated else "EGRESS_DETECTED",
        }

    hosts = (parse_allowlist(",".join(allowlist)) if allowlist is not None
             else parse_allowlist())
    # No arbitrary IPs, non-443 ports, or non-allowlisted hostnames are probed.
    dns_hits = [host for host in hosts if dns_check(host, timeout)]
    tcp_hits = [f"{host}:443" for host in hosts if tcp_check(host, 443, timeout)]
    reachable = all(f"{host}:443" in tcp_hits for host in hosts)
    return {
        "mode": mode,
        "ok": reachable,
        "elapsed_s": round(time.time() - started, 2),
        "public_tcp_reachable": tcp_hits,
        "public_dns_resolvable": dns_hits,
        "egress_targets_probed": list(hosts),
        "egress_port": 443,
        "verdict": "ALLOWLIST_REACHABLE" if reachable else "ALLOWLIST_UNAVAILABLE",
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["air_gapped", "restricted", "egypt_sovereign"],
                        default="air_gapped")
    parser.add_argument("--timeout", type=float, default=3.0)
    args = parser.parse_args()
    try:
        report = run(args.mode, args.timeout)
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
