from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from security import zero_egress  # noqa: E402


def test_air_gapped_passes_only_when_all_public_tcp_and_dns_probes_fail(monkeypatch):
    tcp_calls = []
    dns_calls = []
    monkeypatch.setattr(zero_egress, "tcp_probe",
                        lambda host, port, timeout: tcp_calls.append((host, port)) or False)
    monkeypatch.setattr(zero_egress, "dns_probe",
                        lambda host, timeout: dns_calls.append(host) or False)

    report = zero_egress.run("air_gapped")

    assert report["ok"] is True
    assert report["verdict"] == "ISOLATED"
    assert tcp_calls == list(zero_egress.AIR_GAPPED_TCP_TARGETS)
    assert dns_calls == list(zero_egress.AIR_GAPPED_DNS_TARGETS)
    assert report["egress_targets_probed"] == []

    monkeypatch.setattr(zero_egress, "tcp_probe",
                        lambda host, port, timeout: host == "1.1.1.1")
    assert zero_egress.run("air_gapped")["ok"] is False


@pytest.mark.parametrize("mode", ["restricted", "egypt_sovereign"])
def test_restricted_modes_probe_only_allowlisted_hosts_on_443(mode):
    allowlist = ("api.example.org", "llm.example.net")
    tcp_calls = []
    dns_calls = []

    def tcp(host, port, timeout):
        tcp_calls.append((host, port))
        return True

    def dns(host, timeout):
        dns_calls.append(host)
        return True

    report = zero_egress.run(mode, allowlist=allowlist, tcp_check=tcp, dns_check=dns)

    assert report["ok"] is True
    assert report["egress_targets_probed"] == list(allowlist)
    assert report["egress_port"] == 443
    assert tcp_calls == [(host, 443) for host in allowlist]
    assert dns_calls == list(allowlist)
    assert all(port == 443 for _, port in tcp_calls)


def test_restricted_mode_fails_when_approved_https_endpoint_is_unreachable():
    report = zero_egress.run(
        "restricted",
        allowlist=("api.example.org",),
        tcp_check=lambda host, port, timeout: False,
        dns_check=lambda host, timeout: True,
    )
    assert report["ok"] is False
    assert report["verdict"] == "ALLOWLIST_UNAVAILABLE"


@pytest.mark.parametrize("value", [
    "*.example.org", "https://api.example.org", "api.example.org:8443", "192.0.2.1",
])
def test_allowlist_rejects_wildcards_urls_ports_and_ip_literals(value):
    with pytest.raises(ValueError):
        zero_egress.parse_allowlist(value)
