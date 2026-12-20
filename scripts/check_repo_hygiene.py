#!/usr/bin/env python3
"""WP-8 repository hygiene guard (AC-P4-01, AC-P4-05).

Checks:
  1) All filenames and contents under golden_set/golden_docs/ are valid NFC UTF-8
     with zero replacement characters or common Latin-1/Windows-1252 mojibake.
  2) Zero tracked .env / private key / certificate files.
  3) Zero hardcoded secrets or demo passwords in tracked production files.
  4) Zero leftover temporary/verification scripts outside tests/.
"""
from __future__ import annotations

import pathlib
import re
import subprocess
import sys
import unicodedata

ROOT = pathlib.Path(__file__).resolve().parents[1]
GOLDEN_DOCS = ROOT / "golden_set" / "golden_docs"

FORBIDDEN_TRACKED_SUFFIXES = (".pem", ".key", ".crt", ".p12", ".pfx")
FORBIDDEN_TRACKED_NAMES = {".env", "infra/.env"}
ALLOWED_EXACT = {"infra/.env.example", "infra/certs/.gitkeep"}

# Files that legitimately contain denylist strings or test fixtures.
SKIP_SECRET_SCAN_PREFIXES = (
    "backend/tests/",
    "docs/",
    "handoffs/",
    "golden_set/",
)
SKIP_SECRET_SCAN_FILES = {
    "infra/.env.example",
    "infra/keycloak/realm-dev.json",
    "scripts/check_repo_hygiene.py",
    "scripts/build_release_archive.py",
    "scripts/validate_compose.py",
}

SECRET_PATTERNS = (
    ("openai_like_key", re.compile(r"sk-[A-Za-z0-9]{16,}")),
    ("aws_access_key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("github_token", re.compile(r"ghp_[A-Za-z0-9]{30,}")),
    ("slack_token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("private_key_block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
)

# Demo passwords banned from production config/runtime files.
DEMO_PASSWORD_PATTERNS = (
    re.compile(r"DevOnly!Change123"),
    re.compile(r"sovereign_dev_pass"),
)
DEMO_PASSWORD_SCAN_FILES = (
    "docker-compose.yml",
    "docker-compose.egress.yml",
    "infra/keycloak/realm-prod.json",
    "infra/nginx/nginx.conf",
)

LEFTOVER_SCRIPT_RE = re.compile(
    r"(^|/)(verify_[^/]+\.py|tmp_[^/]+|Dockerfile\.audit-test|docker-compose\.audit-test\.yml)$"
)
MOJIBAKE_RE = re.compile(r"[\ufffd]|(?:Ø[\x80-\xbf]|Ù[\x80-\xbf])")


def _git_ls_files() -> list[str]:
    out = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
    return [p.decode("utf-8") for p in out.split(b"\x00") if p]


def check_golden_docs(problems: list[str]) -> int:
    if not GOLDEN_DOCS.is_dir():
        problems.append("golden_set/golden_docs directory is missing")
        return 0
    files = sorted(GOLDEN_DOCS.iterdir())
    if not files:
        problems.append("golden_set/golden_docs is empty")
        return 0
    for path in files:
        name = path.name
        try:
            raw_name = name.encode("utf-8", errors="strict")
            decoded_name = raw_name.decode("utf-8", errors="strict")
        except UnicodeError as exc:
            problems.append(f"golden_docs invalid UTF-8 filename: {name!r} ({exc})")
            continue
        if decoded_name != unicodedata.normalize("NFC", decoded_name):
            problems.append(f"golden_docs filename is not NFC-normalized: {name!r}")
        if MOJIBAKE_RE.search(name):
            problems.append(f"golden_docs filename appears mojibake-corrupted: {name!r}")
        if path.is_file():
            try:
                text = path.read_bytes().decode("utf-8", errors="strict")
            except UnicodeDecodeError as exc:
                problems.append(f"golden_docs invalid UTF-8 content: {name} ({exc})")
                continue
            if "\ufffd" in text:
                problems.append(f"golden_docs replacement char found in content: {name}")
    return len(files)


def check_tracked_files(tracked: list[str], problems: list[str]) -> None:
    for rel in tracked:
        norm = rel.replace("\\", "/")
        if norm in ALLOWED_EXACT:
            continue
        basename = pathlib.PurePosixPath(norm).name
        if norm in FORBIDDEN_TRACKED_NAMES or basename == ".env" or (
            basename.startswith(".env.") and basename != ".env.example"
        ):
            problems.append(f"forbidden tracked env file: {norm}")
        if norm.lower().endswith(FORBIDDEN_TRACKED_SUFFIXES):
            problems.append(f"forbidden tracked key/cert file: {norm}")
        if "tests/" not in norm and LEFTOVER_SCRIPT_RE.search(norm):
            problems.append(f"leftover temporary/verification artifact tracked: {norm}")

        if norm.startswith(SKIP_SECRET_SCAN_PREFIXES) or norm in SKIP_SECRET_SCAN_FILES:
            continue
        if norm.endswith((".png", ".jpg", ".jpeg", ".gif", ".pdf", ".woff2", ".ico", ".tar.gz")):
            continue
        path = ROOT / norm
        if not path.is_file():
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for label, pattern in SECRET_PATTERNS:
            if pattern.search(content):
                problems.append(f"potential secret ({label}) in tracked file: {norm}")
        if norm in DEMO_PASSWORD_SCAN_FILES or norm.startswith(("backend/", "frontend/src/")):
            # security_boot.py holds the intentional denylist of forbidden passwords.
            if norm != "backend/security_boot.py":
                for dpat in DEMO_PASSWORD_PATTERNS:
                    if dpat.search(content):
                        problems.append(f"demo password ({dpat.pattern}) found in production file: {norm}")


def main() -> int:
    problems: list[str] = []
    golden_count = check_golden_docs(problems)
    tracked = _git_ls_files()
    check_tracked_files(tracked, problems)

    # Also catch untracked leftover verify_*.py scripts outside tests/.
    for path in ROOT.rglob("verify_*.py"):
        rel = path.relative_to(ROOT).as_posix()
        if "node_modules/" in rel or ".git/" in rel or "tests/" in rel:
            continue
        problems.append(f"leftover verification script on disk outside tests/: {rel}")

    if problems:
        for item in problems:
            print(f"FAIL: {item}")
        return 1
    print(
        f"OK: golden_docs_utf8={golden_count}/{golden_count}, "
        f"tracked_files_checked={len(tracked)}, secrets=0, leftover_scripts=0"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
