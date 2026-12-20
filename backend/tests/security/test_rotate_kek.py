"""Offline transaction tests for scripts/rotate_kek.py."""
from __future__ import annotations

import base64
import copy
import os
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from gateway.crypto import SealedKey, open_sealed, seal  # noqa: E402
from rotate_kek import RotationError, main, rotate_provider_keys  # noqa: E402


class MemoryTransaction:
    def __init__(self, connection: "MemoryConnection") -> None:
        self.connection = connection
        self.before: list[dict[str, Any]] | None = None

    def __enter__(self) -> "MemoryTransaction":
        self.before = copy.deepcopy(self.connection.rows)
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        if exc_type is not None:
            self.connection.rows = self.before or []
            self.connection.rollbacks += 1
        else:
            self.connection.commits += 1
        return False


class MemoryCursor:
    def __init__(self, connection: "MemoryConnection") -> None:
        self.connection = connection
        self.results: list[tuple[Any, ...]] = []
        self.rowcount = -1

    def __enter__(self) -> "MemoryCursor":
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        return False

    def execute(self, query: str, params: tuple[Any, ...] | None = None) -> None:
        if query.lstrip().startswith("SELECT"):
            selected = [
                row for row in self.connection.rows
                if any(row[column] is not None for column in (
                    "ct", "nonce", "tag", "fingerprint"
                ))
            ]
            selected.sort(key=lambda row: str(row["id"]))
            self.results = [
                (row["id"], row["slug"], row["tenant_id"], row["ct"],
                 row["nonce"], row["tag"], row["fingerprint"])
                for row in selected
            ]
            return

        if query.lstrip().startswith("UPDATE"):
            assert params is not None
            ct, nonce, tag, stored_fingerprint, provider_id = params
            matching = [row for row in self.connection.rows if row["id"] == provider_id]
            for row in matching:
                row.update(ct=ct, nonce=nonce, tag=tag, fingerprint=stored_fingerprint)
            self.connection.updates += len(matching)
            self.rowcount = len(matching)
            return

        raise AssertionError(f"unexpected SQL statement: {query}")

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.results


class MemoryConnection:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = copy.deepcopy(rows)
        self.commits = 0
        self.rollbacks = 0
        self.updates = 0

    def transaction(self) -> MemoryTransaction:
        return MemoryTransaction(self)

    def cursor(self) -> MemoryCursor:
        return MemoryCursor(self)

    def close(self) -> None:
        pass


def _row(provider_id: str, slug: str, tenant_id: str | None, plain: str, kek: bytes):
    encrypted = seal(plain, kek, provider_slug=slug, tenant_id=tenant_id)
    return {
        "id": provider_id,
        "slug": slug,
        "tenant_id": tenant_id,
        "ct": encrypted.ct,
        "nonce": encrypted.nonce,
        "tag": encrypted.tag,
        "fingerprint": encrypted.fingerprint,
    }


def _sealed(row: dict[str, Any]) -> SealedKey:
    return SealedKey(
        ct=bytes(row["ct"]), nonce=bytes(row["nonce"]),
        tag=bytes(row["tag"]), fingerprint=row["fingerprint"] or "",
    )


def test_rotation_reencrypts_key_and_new_kek_restores_original_value():
    old_kek = os.urandom(32)
    new_kek = os.urandom(32)
    row = _row("provider-1", "provider-one", "tenant-1", "isolated-provider-key", old_kek)
    connection = MemoryConnection([row])

    assert rotate_provider_keys(connection, old_kek, new_kek) == 1
    stored = connection.rows[0]
    assert open_sealed(
        _sealed(stored), new_kek, provider_slug="provider-one", tenant_id="tenant-1"
    ) == "isolated-provider-key"
    with pytest.raises(PermissionError):
        open_sealed(
            _sealed(stored), old_kek, provider_slug="provider-one", tenant_id="tenant-1"
        )
    assert connection.updates == 1
    assert connection.commits == 1
    assert connection.rollbacks == 0


def test_wrong_old_kek_rolls_back_prior_row_updates():
    old_kek = os.urandom(32)
    wrong_kek = os.urandom(32)
    new_kek = os.urandom(32)
    rows = [
        _row("provider-1", "provider-one", None, "first-provider-key", old_kek),
        _row("provider-2", "provider-two", None, "second-provider-key", wrong_kek),
    ]
    connection = MemoryConnection(rows)
    before = copy.deepcopy(connection.rows)

    with pytest.raises(RotationError):
        rotate_provider_keys(connection, old_kek, new_kek)

    assert connection.rows == before
    assert connection.updates == 1
    assert connection.rollbacks == 1
    assert connection.commits == 0


def test_tampered_row_rolls_back_entire_rotation():
    old_kek = os.urandom(32)
    new_kek = os.urandom(32)
    first = _row("provider-1", "provider-one", None, "first-provider-key", old_kek)
    corrupt = _row("provider-2", "provider-two", None, "second-provider-key", old_kek)
    corrupt["tag"] = bytes([corrupt["tag"][0] ^ 1]) + corrupt["tag"][1:]
    connection = MemoryConnection([first, corrupt])
    before = copy.deepcopy(connection.rows)

    with pytest.raises(RotationError):
        rotate_provider_keys(connection, old_kek, new_kek)

    assert connection.rows == before
    assert connection.updates == 1
    assert connection.rollbacks == 1
    assert connection.commits == 0


def test_dry_run_validates_rows_without_writing():
    old_kek = os.urandom(32)
    new_kek = os.urandom(32)
    connection = MemoryConnection([
        _row("provider-1", "provider-one", "tenant-1", "isolated-provider-key", old_kek)
    ])
    before = copy.deepcopy(connection.rows)

    assert rotate_provider_keys(connection, old_kek, new_kek, dry_run=True) == 1

    assert connection.rows == before
    assert connection.updates == 0
    assert connection.commits == 1
    assert connection.rollbacks == 0


def test_cli_dry_run_reads_environment_and_uses_isolated_connection(monkeypatch, capsys):
    old_kek = os.urandom(32)
    new_kek = os.urandom(32)
    connection = MemoryConnection([
        _row("provider-1", "provider-one", None, "isolated-provider-key", old_kek)
    ])
    monkeypatch.setenv("KEK_OLD", base64.b64encode(old_kek).decode("ascii"))
    monkeypatch.setenv("KEK_NEW", base64.b64encode(new_kek).decode("ascii"))
    monkeypatch.setenv("DATABASE_DSN", "postgresql://isolated.invalid/test")
    monkeypatch.setattr("rotate_kek.psycopg.connect", lambda dsn: connection)

    assert main(["--dry-run"]) == 0
    assert connection.updates == 0
    assert "validated; no rows changed" in capsys.readouterr().out
