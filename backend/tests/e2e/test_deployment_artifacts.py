"""WP-5: تدقيق ملفات النشر — compose بثلاثة نماذج، سكربت البدء، الدليل العربي."""
from __future__ import annotations

import pathlib
import re

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[3]
COMPOSE = ROOT / "docker-compose.yml"
REQUIRED = {
    "sovereign-lite": {"postgres", "redis", "api", "frontend"},
    "enterprise-full": {"postgres", "redis", "api", "frontend", "keycloak", "langfuse", "nginx"},
    "air-gapped-gpu": {"postgres", "redis", "api", "frontend", "keycloak", "langfuse", "vllm"},
}


def _compose() -> dict:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))


def test_profiles_have_expected_services():
    services = _compose()["services"]
    for profile, expected in REQUIRED.items():
        active = {n for n, s in services.items() if profile in (s.get("profiles") or [])}
        assert active == expected, f"{profile}: {sorted(active)}"


def test_network_is_zero_egress_and_every_service_is_on_it():
    data = _compose()
    assert data["networks"]["internal"]["internal"] is True
    for name, svc in data["services"].items():
        assert "internal" in (svc.get("networks") or []), name


def test_vllm_never_publishes_host_ports():
    vllm = _compose()["services"]["vllm"]
    assert not vllm.get("ports")
    assert vllm["environment"]["HF_HUB_OFFLINE"] == "1"


def test_compose_has_no_explicit_secrets_or_wildcard_cors():
    raw = COMPOSE.read_text(encoding="utf-8")
    for pattern in (r"sk-[A-Za-z0-9]{16,}", r"AKIA[0-9A-Z]{16}", r"BEGIN [A-Z ]*PRIVATE KEY"):
        assert not re.search(pattern, raw), pattern
    env = _compose()["services"]["api"]["environment"]
    assert "*" not in str(env["CORS_ORIGINS"])
    # كل الأسرار الحسّاسة تُمرَّر كمتغيّرات لا كقيم
    assert str(env["PROVIDER_KEY_ENC_KEY"]).startswith("${")


def test_quickstart_script_is_valid_and_checks_cors():
    script = (ROOT / "scripts" / "local_quickstart.sh").read_text(encoding="utf-8")
    assert "CORS preflight" in script
    assert "/v1/admin/providers" in script
    assert "/healthz" in script
    assert "golden_set/runner_rc2a.py --gate golden-live" in script
    assert "chmod 600" in script          # لا ملف بيئة مكشوف
    assert "sovereign_test" in script     # الاختبارات لا تمسّ قاعدة العرض


def test_runbook_is_arabic_and_covers_both_paths():
    runbook = (ROOT / "docs" / "LOCAL_RUNBOOK.md").read_text(encoding="utf-8")
    assert "التشغيل بلا Docker" in runbook and "التشغيل بـ Docker" in runbook
    assert all(p in runbook for p in REQUIRED)
    assert "CORS_ORIGINS" in runbook and "EMBEDDING_MODEL_MISMATCH" in runbook
