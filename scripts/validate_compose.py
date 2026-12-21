#!/usr/bin/env python3
"""WP-5.2: تدقيق بنية docker-compose.yml (بديل محلي عن `docker compose config`).

يتحقق من: صحة YAML، وجود الملفات المرتبطة (volumes/contexts/configs)، وجود كل
الخدمات في كل نموذج تشغيل المطلوب، وشبكة zero-egress، وخُلوّ الملف من الأسرار.
"""
from __future__ import annotations

import pathlib
import re
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "docker-compose.yml"

PROFILES = {
    "sovereign-lite": {"postgres", "redis", "api", "frontend"},
    "enterprise-full": {"postgres", "redis", "api", "frontend", "keycloak", "langfuse", "nginx"},
    "gpu-local": {"postgres", "redis", "api", "frontend", "vllm", "ocr-local", "reranker-local"},
}
EGRESS_COMPOSE = ROOT / "docker-compose.egress.yml"
# أنماط أسرار حقيقية لا يجوز ظهورها في ملف يُرفع إلى git
SECRET_PATTERNS = [
    r"sk-[A-Za-z0-9]{16,}", r"AKIA[0-9A-Z]{16}", r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"password\s*:\s*(?!\$\{)[\"']?[A-Za-z0-9!@#$%^&*]{6,}", r"api_key\s*:\s*(?!\$\{)[\"']?[A-Za-z0-9]{12,}",
]


def _volume_source(volume: str) -> str:
    return volume.rsplit(":", 2)[0]


def _resolve_compose_defaults(value: str) -> str:
    return re.sub(r"\$\{[^}:]+:-([^}]+)\}", r"\1", value)


def main() -> int:
    raw = COMPOSE.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    problems: list[str] = []

    services: dict = data.get("services", {})
    for profile, expected in PROFILES.items():
        active = {name for name, svc in services.items() if profile in (svc.get("profiles") or [])}
        missing = expected - active
        extra = active - expected
        if missing:
            problems.append(f"{profile}: خدمات ناقصة {sorted(missing)}")
        if extra:
            problems.append(f"{profile}: خدمات زائدة {sorted(extra)}")

    # خدمات GPU المحلية يجب ألا تنكشف على المضيف أو تدخل في enterprise-full CPU
    for gpu_svc in ("vllm", "ocr-local", "reranker-local"):
        if services.get(gpu_svc, {}).get("ports"):
            problems.append(f"{gpu_svc}: يجب ألا يملك منافذ على المضيف (zero-egress)")
        if "enterprise-full" in (services.get(gpu_svc, {}).get("profiles") or []):
            problems.append(f"{gpu_svc}: يجب عزله في gpu-local لا enterprise-full")

    # الافتراضي air-gapped؛ internal تبقى internal: true وedge تُرفق بـnginx وحدها لنشر 443.
    networks = data.get("networks", {})
    internal = networks.get("internal", {})
    if internal.get("internal") is not True:
        problems.append("الشبكة internal غير موسومة internal: true")
    if set(networks) != {"internal", "edge"}:
        problems.append(f"شبكات غير مسموح بها في الوضع الافتراضي: {sorted(set(networks) ^ {'internal', 'edge'})}")
    edge = networks.get("edge", {})
    if edge.get("driver") != "bridge" or edge.get("internal") is True or edge.get("external") is True:
        problems.append("الشبكة edge يجب أن تكون bridge غير internal وغير external لخدمة nginx وحدها")

    for name, svc in services.items():
        if "internal" not in (svc.get("networks") or []):
            problems.append(f"{name}: خارج الشبكة الداخلية")
    edge_members = sorted(name for name, svc in services.items() if "edge" in (svc.get("networks") or []))
    if edge_members != ["nginx"]:
        problems.append(f"الشبكة edge مخصصة لـ nginx وحدها؛ الأعضاء الفعليون: {edge_members}")

    if not EGRESS_COMPOSE.is_file():
        problems.append("ملف docker-compose.egress.yml غير موجود")
    else:
        egress_data = yaml.safe_load(EGRESS_COMPOSE.read_text(encoding="utf-8"))
        egress_network = (egress_data.get("networks") or {}).get("egress", {})
        egress_api = (egress_data.get("services") or {}).get("api", {})
        if egress_network.get("external") is not True:
            problems.append("شبكة egress يجب أن تكون خارجية ومدارة بسياسة جدار ناري")
        if set(egress_api.get("networks") or []) != {"internal", "egress"}:
            problems.append("override يجب أن يربط api وحدها بشبكتي internal وegress")
        if set(egress_data.get("services", {})) != {"api"}:
            problems.append("override egress يجب ألا يغيّر خدمات غير api")

    # لا تُنشر قواعد البيانات أو Redis على المضيف، وأي منفذ منشور يجب أن يقتصر على loopback.
    for name, svc in services.items():
        ports = svc.get("ports") or []
        if name in {"postgres", "redis"} and ports:
            problems.append(f"{name}: نشر المنافذ على المضيف ممنوع")
        for port in ports:
            host_ip = port.get("host_ip", "") if isinstance(port, dict) else ""
            if isinstance(port, str):
                parts = port.split(":")
                host_ip = parts[0] if len(parts) >= 3 else ""
            if host_ip not in {"127.0.0.1", "::1"}:
                problems.append(f"{name}: المنفذ المنشور غير محصور على loopback")

    # ملفات مرجعية موجودة
    for svc in services.values():
        for vol in svc.get("volumes") or []:
            if isinstance(vol, str) and vol.startswith("./"):
                source = _resolve_compose_defaults(_volume_source(vol))
                host = ROOT / source
                if not host.exists():
                    problems.append(f"مسار غير موجود: {source}")
        build = svc.get("build")
        if isinstance(build, dict) and not (ROOT / build["context"]).is_dir():
            problems.append(f"سياق بناء غير موجود: {build['context']}")

    # migrations يجب أن تكون ملفات مباشرة في مجلد init؛ seed التجريبي لا يعمل تلقائياً.
    postgres_volumes = services.get("postgres", {}).get("volumes") or []
    mounted_sources = {_volume_source(v) for v in postgres_volumes if isinstance(v, str)}
    database_init = "./infra/postgres/00_enterprise_databases.sql"
    if not any(isinstance(v, str) and v.startswith(database_init + ":")
               and "/docker-entrypoint-initdb.d/00_enterprise_databases.sql" in v
               for v in postgres_volumes):
        problems.append("postgres: تهيئة قاعدتي keycloak/langfuse غير مثبتة في initdb")
    migration_files = (
        "001_documents_external_id.sql",
        "002_chunks_768.sql",
        "003_documents_governance.sql",
        "004_reporting_views.sql",
        "005_budget_reservations.sql",
        "006_model_routes_and_hitl.sql",
        "007_ocr_and_retrieval_meta.sql",
        "008_conversations_messages_meta.sql",
        "009_sovereigneg_reasoning_route.sql",
        "010_fix_empty_seed_collection_dims.sql",
    )
    for index, filename in enumerate(migration_files, start=2):
        source = f"./infra/migrations/{filename}"
        target = f"/docker-entrypoint-initdb.d/{index:02d}_migration_{filename[:3]}"
        if not any(isinstance(v, str) and v.startswith(source + ":")
                   and target in v for v in postgres_volumes):
            problems.append(f"postgres: migration غير مثبتة كملف init مباشر: {filename}")
    if "./infra/seed.sql" in mounted_sources:
        problems.append("postgres: بيانات seed التجريبية لا يجوز تنفيذها عند تشغيل المنصة")

    # لا أسرار صريحة
    for pattern in SECRET_PATTERNS:
        for match in re.finditer(pattern, raw):
            # يسمح بـ ${VAR} و CHANGE_ME فقط
            if "${" not in match.group(0):
                problems.append(f"سر محتمل في الملف: {match.group(0)[:24]}…")

    # CORS ليس "*"
    cors = services.get("api", {}).get("environment", {}).get("CORS_ORIGINS", "")
    if "*" in str(cors):
        problems.append("CORS_ORIGINS يحتوي '*' (مرفوض)")

    label = lambda ok: "✅" if ok else "❌"  # noqa: E731
    for profile, expected in PROFILES.items():
        active = {name for name, svc in services.items() if profile in (svc.get("profiles") or [])}
        print(f"{label(active == expected)} {profile}: {len(active)}/{len(expected)} خدمة")
    if problems:
        for p in problems:
            print(f"❌ {p}")
        return 1
    print("✅ compose سليم: 3 نماذج، شبكة internal معزولة + edge لـnginx وحدها، بلا أسرار صريحة، بلا '*' في CORS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
