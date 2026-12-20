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
    "gpu-local": {"postgres", "redis", "api", "frontend", "vllm", "ocr-local", "reranker-local"},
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
    assert set(data["networks"]) == {"internal", "edge"}
    assert data["networks"]["edge"]["driver"] == "bridge"
    assert data["networks"]["edge"].get("internal") is not True
    for name, svc in data["services"].items():
        assert "internal" in (svc.get("networks") or []), name
    edge_members = sorted(n for n, s in data["services"].items() if "edge" in (s.get("networks") or []))
    assert edge_members == ["nginx"], edge_members


def test_vllm_never_publishes_host_ports():
    vllm = _compose()["services"]["vllm"]
    assert not vllm.get("ports")
    assert vllm["environment"]["HF_HUB_OFFLINE"] == "1"
    assert "v0.16.0@sha256:" in vllm["image"]
    assert vllm["platform"] == "linux/amd64"


def test_enterprise_is_cpu_only_and_langfuse_is_pinned_to_amd64():
    services = _compose()["services"]
    for gpu_svc in ("vllm", "ocr-local", "reranker-local"):
        assert gpu_svc not in REQUIRED["enterprise-full"]
        assert not services[gpu_svc].get("ports")
        assert services[gpu_svc]["environment"]["HF_HUB_OFFLINE"] == "1"
    assert services["langfuse"]["image"].startswith("langfuse/langfuse:2@sha256:")
    assert services["langfuse"]["platform"] == "linux/amd64"
    assert services["keycloak"]["environment"]["KC_DB_URL"].endswith("/keycloak")
    assert services["langfuse"]["environment"]["DATABASE_URL"].endswith("/langfuse")


def test_keycloak_uses_production_command_and_distinct_database_init():
    entrypoint = (ROOT / "scripts" / "keycloak_entrypoint.sh").read_text(encoding="utf-8")
    databases = (ROOT / "infra" / "postgres" / "00_enterprise_databases.sql").read_text(encoding="utf-8")
    assert "kc.sh start --import-realm" in entrypoint
    assert "start-dev" not in entrypoint
    assert "'keycloak'" in databases and "'langfuse'" in databases and "\\gexec" in databases


def test_egress_is_an_explicit_api_only_override():
    override = yaml.safe_load((ROOT / "docker-compose.egress.yml").read_text(encoding="utf-8"))
    assert set(override["services"]) == {"api"}
    assert override["networks"]["egress"]["external"] is True
    assert set(override["services"]["api"]["networks"]) == {"internal", "egress"}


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
