"""v1.2.2 Red->Green tests: Nginx 25MB+ upload limit, UI pre-check & 413 Arabic message, PDF snippet dir=auto."""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from agents.exporters import ExportBundle, _html, to_pdf  # noqa: E402
from rag.ingest_api import MAX_UPLOAD_MB  # noqa: E402


def _parse_nginx_max_body_mb(conf_text: str) -> float | None:
    match = re.search(r"^\s*client_max_body_size\s+(\d+(?:\.\d+)?)([kKmMgG]?)\s*;", conf_text, flags=re.MULTILINE)
    if not match:
        return None
    val = float(match.group(1))
    unit = match.group(2).lower()
    if unit == "k":
        return val / 1024.0
    if unit == "g":
        return val * 1024.0
    if unit == "m":
        return val
    return val / (1024.0 * 1024.0)


def test_nginx_configs_allow_max_upload_mb_with_multipart_headroom():
    fe_conf = (ROOT / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    edge_conf = (ROOT / "infra" / "nginx" / "nginx.conf").read_text(encoding="utf-8")
    fe_mb = _parse_nginx_max_body_mb(fe_conf)
    edge_mb = _parse_nginx_max_body_mb(edge_conf)

    assert fe_mb is not None, "frontend/nginx.conf is missing client_max_body_size (defaults to 1m!)"
    assert MAX_UPLOAD_MB + 1 <= fe_mb <= 100, f"frontend client_max_body_size={fe_mb}MB out of expected range"
    assert edge_mb is not None and MAX_UPLOAD_MB + 1 <= edge_mb <= 100


def test_frontend_prechecks_size_and_maps_413_to_clear_arabic_message():
    main_ts = (ROOT / "frontend" / "src" / "main.ts").read_text(encoding="utf-8")
    assert f"MAX_UPLOAD_MB = {MAX_UPLOAD_MB}" in main_ts
    assert "file.size" in main_ts and "ميجابايت" in main_ts
    assert "413" in main_ts and "يتجاوز الحد" in main_ts


def test_pdf_sources_snippets_use_dir_auto_for_mixed_english_and_arabic():
    bundle_table = ExportBundle(
        title="مصادر مختلطة",
        tenant_id="11111111-1111-1111-1111-111111111111",
        generated_by="tenant-admin",
        answer="ملخص تنفيذي قصير.",
        columns=["#", "المستند", "الصفحة", "المقطع"],
        rows=[
            [1, "en.pdf", 1, "Annual revenue reached 2,400,000.50 EGP in fiscal year 2026."],
            [2, "ar.pdf", 2, "بلغت الإيرادات السنوية 2,400,000.50 ج.م لعام 2026."],
        ],
        sources=[
            {"filename": "en.pdf", "page": 1, "snippet": "Annual revenue reached 2,400,000.50 EGP in fiscal year 2026.", "score": 0.9},
            {"filename": "ar.pdf", "page": 2, "snippet": "بلغت الإيرادات السنوية 2,400,000.50 ج.م لعام 2026.", "score": 0.85},
        ],
    )
    html_table = _html(bundle_table)
    assert '<td dir="auto"' in html_table

    bundle_list = ExportBundle(
        title="مصادر قائمة",
        tenant_id="11111111-1111-1111-1111-111111111111",
        generated_by="tenant-admin",
        answer="ملخص تنفيذي قصير.",
        columns=["البند", "القيمة"],
        rows=[["الإيرادات", "2,400,000.50 ج.م"]],
        sources=[
            {"filename": "en.pdf", "page": 1, "snippet": "Annual revenue reached 2,400,000.50 EGP in fiscal year 2026.", "score": 0.9},
        ],
    )
    html_list = _html(bundle_list)
    assert 'dir="auto"' in html_list.split("<h3>المصادر</h3>", 1)[1]

    pdf_bytes, engine = to_pdf(bundle_table)
    assert pdf_bytes.startswith(b"%PDF-") and engine == "weasyprint"


def test_app_version_bumped_to_122():
    app_py = (BACKEND / "app.py").read_text(encoding="utf-8")
    ver_match = re.search(r'version="(\d+)\.(\d+)\.(\d+)"', app_py)
    assert ver_match is not None and tuple(int(g) for g in ver_match.groups()) >= (1, 2, 2)
