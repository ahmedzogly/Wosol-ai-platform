"""Offline guard test: align edge Nginx SSE/chat timeouts with CHAT_TIMEOUT_S ceiling."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ENGINE_PY = ROOT / "backend" / "gateway" / "engine.py"
EDGE_NGINX_CONF = ROOT / "infra" / "nginx" / "nginx.conf"

SECURITY_HEADERS = (
    "Strict-Transport-Security",
    "X-Content-Type-Options",
    "X-Frame-Options",
    "Referrer-Policy",
    "Content-Security-Policy",
    "Permissions-Policy",
)


def _strip_comments(text: str) -> str:
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())


def _extract_block(conf_text: str, header_pattern: str) -> str:
    match = re.search(header_pattern + r"\s*\{", conf_text)
    assert match is not None, f"Block matching {header_pattern!r} not found in nginx.conf"
    depth = 1
    idx = match.end()
    while idx < len(conf_text) and depth > 0:
        ch = conf_text[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        idx += 1
    assert depth == 0, f"Unclosed block matching {header_pattern!r} in nginx.conf"
    return conf_text[match.end() : idx - 1]


def _parse_timeout_seconds(block: str, directive: str) -> float | None:
    match = re.search(rf"^\s*{re.escape(directive)}\s+(\d+(?:\.\d+)?)([smh]?)\s*;", block, flags=re.MULTILINE)
    if not match:
        return None
    val = float(match.group(1))
    unit = match.group(2).lower()
    if unit == "m":
        return val * 60.0
    if unit == "h":
        return val * 3600.0
    return val


def _read_max_chat_timeout_s() -> float:
    src = ENGINE_PY.read_text(encoding="utf-8")
    match = re.search(
        r"self\._chat_timeout_s\s*=\s*max\(\s*\d+(?:\.\d+)?\s*,\s*min\(\s*(\d+(?:\.\d+)?)\s*,\s*raw_ct\s*\)\s*\)",
        src,
    )
    assert match is not None, "Could not locate CHAT_TIMEOUT_S upper bound in backend/gateway/engine.py"
    return float(match.group(1))


def test_edge_nginx_chat_timeouts_exceed_max_chat_timeout_s():
    max_chat_timeout_s = _read_max_chat_timeout_s()
    conf = _strip_comments(EDGE_NGINX_CONF.read_text(encoding="utf-8"))

    http_block = _extract_block(conf, r"\bhttp")
    # Default http-level read timeout (stripped of nested location blocks) stays tight.
    http_no_locations = re.sub(r"server\s*\{.*$", "", http_block, flags=re.DOTALL)
    default_read_timeout = _parse_timeout_seconds(http_no_locations, "proxy_read_timeout")
    assert default_read_timeout is not None and default_read_timeout <= 60.0, (
        f"Expected tight default proxy_read_timeout (<=60s) on non-chat routes, got {default_read_timeout}"
    )

    for header in (r"location\s+=\s+/api/v1/chat", r"location\s+/api/v1/chat/stream"):
        block = _extract_block(conf, header)
        read_s = _parse_timeout_seconds(block, "proxy_read_timeout")
        send_s = _parse_timeout_seconds(block, "proxy_send_timeout")
        assert read_s is not None and read_s > max_chat_timeout_s, (
            f"{header}: proxy_read_timeout ({read_s}s) must exceed max CHAT_TIMEOUT_S ({max_chat_timeout_s}s)"
        )
        assert send_s is not None and send_s > max_chat_timeout_s, (
            f"{header}: proxy_send_timeout ({send_s}s) must exceed max CHAT_TIMEOUT_S ({max_chat_timeout_s}s)"
        )


def test_edge_nginx_sse_stream_disables_buffering_and_keeps_security_headers():
    conf = _strip_comments(EDGE_NGINX_CONF.read_text(encoding="utf-8"))
    stream_block = _extract_block(conf, r"location\s+/api/v1/chat/stream")

    assert re.search(r"^\s*proxy_buffering\s+off\s*;", stream_block, flags=re.MULTILINE)
    assert re.search(r"^\s*proxy_cache\s+off\s*;", stream_block, flags=re.MULTILINE)
    assert re.search(r"^\s*proxy_http_version\s+1\.1\s*;", stream_block, flags=re.MULTILINE)
    assert re.search(r'^\s*proxy_set_header\s+Connection\s+""\s*;', stream_block, flags=re.MULTILINE)
    assert re.search(r"^\s*add_header\s+X-Accel-Buffering\s+no\s*;", stream_block, flags=re.MULTILINE)

    # Defining add_header inside a location cancels inheritance from http{}, so all core headers must stay present.
    for hdr in SECURITY_HEADERS:
        assert re.search(rf"^\s*add_header\s+{re.escape(hdr)}\b", stream_block, flags=re.MULTILINE), (
            f"Missing inherited security header {hdr!r} inside /api/v1/chat/stream location block"
        )
