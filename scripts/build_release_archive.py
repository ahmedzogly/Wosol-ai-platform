#!/usr/bin/env python3
"""Build and verify a single clean release source archive for Wosol AI (AC-P4-06).

Only tracked repository files (`git ls-files`) are included, minus any forbidden
artifacts (__pycache__, .pytest_cache, node_modules, .venv, dist, *.log, *.bak,
*.env except .env.example, *.key/*.crt/*.pem, and tmp_*). Outputs a `.tar.gz`
archive plus a companion `.sha256` file.

Usage:
    python scripts/build_release_archive.py --out dist/wosol-ai-platform-v1.1.0-prep.tar.gz
    python scripts/build_release_archive.py --verify dist/wosol-ai-platform-v1.1.0-prep.tar.gz
"""
from __future__ import annotations

import argparse
import hashlib
import pathlib
import subprocess
import sys
import tarfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
ARCHIVE_PREFIX = "wosol-ai-platform"

FORBIDDEN_DIRS = {
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    ".venv",
    "venv",
    ".quickstart",
    ".git",
    "dist",
}
FORBIDDEN_SUFFIXES = (".pyc", ".pyo", ".log", ".bak", ".key", ".crt", ".pem", ".p12", ".pfx")
ALLOWED_EXACT = {"infra/.env.example", "infra/certs/.gitkeep"}


def _is_forbidden(rel_posix: str) -> str | None:
    if rel_posix in ALLOWED_EXACT:
        return None
    parts = pathlib.PurePosixPath(rel_posix).parts
    for part in parts[:-1]:
        if part in FORBIDDEN_DIRS:
            return f"forbidden directory segment: {part}"
    name = parts[-1]
    if name in FORBIDDEN_DIRS:
        return f"forbidden path segment: {name}"
    if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
        return "env file"
    if name.lower().endswith(FORBIDDEN_SUFFIXES):
        return f"forbidden suffix: {name}"
    if name.startswith("tmp_") or name.startswith(".env_tmp") or name.startswith(".pg_pass"):
        return "temporary file"
    if name == "Dockerfile.audit-test" or name == "docker-compose.audit-test.yml":
        return "audit-test leftover"
    return None


def _git_tracked_files() -> list[str]:
    raw = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
    return sorted(p.decode("utf-8") for p in raw.split(b"\x00") if p)


def _sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def build_archive(out_path: pathlib.Path) -> int:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tracked = _git_tracked_files()
    included = 0
    skipped: list[str] = []
    with tarfile.open(out_path, "w:gz") as tf:
        for rel in tracked:
            norm = rel.replace("\\", "/")
            reason = _is_forbidden(norm)
            if reason is not None:
                skipped.append(f"{norm} ({reason})")
                continue
            src = ROOT / norm
            if not src.is_file():
                continue
            arcname = f"{ARCHIVE_PREFIX}/{norm}"
            tf.add(src, arcname=arcname, recursive=False)
            included += 1

    digest = _sha256_file(out_path)
    checksum_path = out_path.with_suffix(out_path.suffix + ".sha256")
    checksum_path.write_text(f"{digest}  {out_path.name}\n", encoding="utf-8")
    size_bytes = out_path.stat().st_size
    print(
        f"ARCHIVE_BUILT=path={out_path},files={included},skipped={len(skipped)},"
        f"bytes={size_bytes},sha256={digest}"
    )
    for item in skipped:
        print(f"SKIPPED={item}")
    return verify_archive(out_path)


def verify_archive(archive_path: pathlib.Path) -> int:
    if not archive_path.is_file():
        print(f"FAIL: archive not found: {archive_path}")
        return 1
    bad: list[str] = []
    total = 0
    with tarfile.open(archive_path, "r:gz") as tf:
        for member in tf.getmembers():
            total += 1
            rel = member.name
            if rel.startswith(ARCHIVE_PREFIX + "/"):
                rel = rel[len(ARCHIVE_PREFIX) + 1 :]
            if member.name.startswith("/") or ".." in pathlib.PurePosixPath(rel).parts:
                bad.append(f"{member.name} (unsafe tar path)")
                continue
            reason = _is_forbidden(rel)
            if reason is not None:
                bad.append(f"{rel} ({reason})")
    if bad:
        print(f"FAIL: archive contains {len(bad)} forbidden entries:")
        for item in bad:
            print(f"  - {item}")
        return 1
    print(f"ARCHIVE_VERIFIED=files={total},forbidden=0,status=OK")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Build/verify clean Wosol AI release archive.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--out", type=pathlib.Path, help="Output .tar.gz path")
    group.add_argument("--verify", type=pathlib.Path, help="Verify an existing .tar.gz archive")
    args = parser.parse_args()
    if args.verify is not None:
        return verify_archive(args.verify)
    return build_archive(args.out.resolve())


if __name__ == "__main__":
    sys.exit(main())
