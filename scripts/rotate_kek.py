#!/usr/bin/env python3
"""Atomically re-encrypt provider API keys using old and new KEKs from env."""
from __future__ import annotations

import argparse
import base64
import binascii
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import psycopg  # noqa: E402
from gateway.crypto import SealedKey, fingerprint, open_sealed, rotate_kek  # noqa: E402


SELECT_LOCKED_KEYS = """
SELECT id, slug, tenant_id, api_key_ct, api_key_nonce, api_key_tag, key_fingerprint
FROM llm_providers
WHERE api_key_ct IS NOT NULL
   OR api_key_nonce IS NOT NULL
   OR api_key_tag IS NOT NULL
   OR key_fingerprint IS NOT NULL
ORDER BY id
FOR UPDATE
"""
UPDATE_KEY = """
UPDATE llm_providers
SET api_key_ct = %s,
    api_key_nonce = %s,
    api_key_tag = %s,
    key_fingerprint = %s
WHERE id = %s
"""


class RotationError(RuntimeError):
    """A provider row is inconsistent or could not be safely re-encrypted."""


class ConfigurationError(RuntimeError):
    """A required rotation environment variable is missing or invalid."""


def _read_kek(name: str, env: dict[str, str]) -> bytes:
    raw = (env.get(name) or "").strip()
    if not raw:
        raise ConfigurationError(f"{name} is required")
    try:
        kek = base64.b64decode(raw, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ConfigurationError(f"{name} must be valid base64") from exc
    if len(kek) != 32:
        raise ConfigurationError(f"{name} must decode to exactly 32 bytes")
    return kek


def rotate_provider_keys(
    connection: Any,
    old_kek: bytes,
    new_kek: bytes,
    *,
    dry_run: bool = False,
) -> int:
    """Re-seal every populated provider key in one transaction.

    All matching rows are locked before processing. Any malformed or
    undecryptable row raises and the transaction context rolls back every
    update. A dry run performs the same locks, decryption and verification,
    but issues no UPDATE statements.
    """
    if len(old_kek) != 32 or len(new_kek) != 32:
        raise ConfigurationError("KEKs must each contain exactly 32 bytes")
    if old_kek == new_kek:
        raise ConfigurationError("KEK_OLD and KEK_NEW must be different")

    processed = 0
    with connection.transaction():
        with connection.cursor() as cursor:
            cursor.execute(SELECT_LOCKED_KEYS)
            rows = cursor.fetchall()
            for row in rows:
                provider_id, slug, tenant_id, ct, nonce, tag, stored_fingerprint = row
                if ct is None or nonce is None or tag is None:
                    raise RotationError("provider key record has incomplete ciphertext fields")

                current = SealedKey(
                    ct=bytes(ct), nonce=bytes(nonce), tag=bytes(tag),
                    fingerprint=stored_fingerprint or "",
                )
                try:
                    original = open_sealed(
                        current, old_kek, provider_slug=slug, tenant_id=tenant_id
                    )
                    if stored_fingerprint and current.fingerprint != fingerprint(original):
                        raise RotationError("provider key fingerprint does not match ciphertext")
                    resealed = rotate_kek(
                        current, old_kek, new_kek,
                        provider_slug=slug, tenant_id=tenant_id,
                    )
                    verified = open_sealed(
                        resealed, new_kek, provider_slug=slug, tenant_id=tenant_id
                    )
                    if verified != original:
                        raise RotationError("new KEK verification returned different plaintext")
                except RotationError:
                    raise
                except Exception as exc:  # do not expose ciphertext or crypto details
                    raise RotationError("provider key could not be authenticated and rotated") from exc

                if not dry_run:
                    cursor.execute(
                        UPDATE_KEY,
                        (resealed.ct, resealed.nonce, resealed.tag,
                         resealed.fingerprint, provider_id),
                    )
                    if cursor.rowcount != 1:
                        raise RotationError("locked provider row was not updated exactly once")
                processed += 1

    return processed


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Atomically rotate provider encryption keys; KEKs are read only from environment."
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="lock and validate all provider keys without writing changes",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    env = dict(os.environ)
    try:
        old_kek = _read_kek("KEK_OLD", env)
        new_kek = _read_kek("KEK_NEW", env)
        dsn = (env.get("DATABASE_DSN") or "").strip()
        if not dsn:
            raise ConfigurationError("DATABASE_DSN is required")

        connection = psycopg.connect(dsn)
        try:
            count = rotate_provider_keys(
                connection, old_kek, new_kek, dry_run=args.dry_run
            )
        finally:
            connection.close()
    except ConfigurationError as exc:
        print(f"Invalid rotation configuration: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # database exceptions may include the DSN
        print(
            f"KEK rotation failed ({type(exc).__name__}); no secret or DSN was printed.",
            file=sys.stderr,
        )
        return 1

    action = "validated; no rows changed" if args.dry_run else "committed"
    print(f"KEK rotation {action}; provider rows processed: {count}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
