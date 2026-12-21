"""v1.2.1 Red->Green tests: fix seed.sql 1024->768 mismatch for embeddinggemma-300m without weakening guard."""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from rag.pg_store import EmbeddingModelMismatch, IndexSpec  # noqa: E402


def test_seed_sql_collections_match_embeddinggemma_768_dim():
    seed = (ROOT / "infra" / "seed.sql").read_text(encoding="utf-8")
    matches = re.findall(r"'embeddinggemma-300m'\s*,\s*(\d+)", seed)
    assert matches, "expected embeddinggemma-300m collection seed rows in infra/seed.sql"
    assert all(int(dim) == 768 for dim in matches), (
        f"infra/seed.sql seeds embeddinggemma-300m with wrong dim(s): {matches} (expected 768)"
    )


def test_migration_010_fixes_only_empty_legacy_1024d_embeddinggemma_collections():
    mig = ROOT / "infra" / "migrations" / "010_fix_empty_seed_collection_dims.sql"
    assert mig.is_file(), "missing infra/migrations/010_fix_empty_seed_collection_dims.sql"
    sql = mig.read_text(encoding="utf-8")
    # Strip SQL line comments so assertions inspect executable statements only.
    body = "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))
    low = body.lower()
    assert "update collections" in low
    assert "set embedding_dim = 768" in low
    assert "'embeddinggemma-300m'" in low
    assert "embedding_dim = 1024" in low
    assert "not exists" in low and "from documents" in low
    assert "audit_log" not in low
    assert "delete " not in low
    assert "drop " not in low


def test_mismatch_formatter_and_app_expose_non_secret_expected_and_got():
    from rag.pg_store import format_embedding_mismatch

    exc = EmbeddingModelMismatch(
        "index mismatch",
        expected=("embeddinggemma-300m", 1024),
        got=("embeddinggemma-300m", 768),
    )
    user_msg, reason = format_embedding_mismatch(exc)
    assert "embeddinggemma-300m/1024d" in user_msg
    assert "embeddinggemma-300m/768d" in user_msg
    assert "expected=embeddinggemma-300m/1024d" in reason
    assert "got=embeddinggemma-300m/768d" in reason

    app_py = (BACKEND / "app.py").read_text(encoding="utf-8")
    assert app_py.count("format_embedding_mismatch(") >= 2
    ver_match = re.search(r'version="(\d+)\.(\d+)\.(\d+)"', app_py)
    assert ver_match is not None and tuple(int(g) for g in ver_match.groups()) >= (1, 2, 1)


def test_mismatch_guard_remains_strict_for_real_model_or_dim_differences():
    spec_1024 = IndexSpec(
        collection_id="d0000000-0000-0000-0000-0000000000aa",
        embedding_model_id="embeddinggemma-300m",
        embedding_dim=1024,
    )
    with pytest.raises(EmbeddingModelMismatch) as exc_dim:
        spec_1024.assert_matches("embeddinggemma-300m", 768)
    assert exc_dim.value.code == "EMBEDDING_MODEL_MISMATCH"
    assert exc_dim.value.expected == ("embeddinggemma-300m", 1024)
    assert exc_dim.value.got == ("embeddinggemma-300m", 768)

    spec_768 = IndexSpec(
        collection_id="4598bc6d-a0ca-4eb0-adff-257b768da86d",
        embedding_model_id="embeddinggemma-300m",
        embedding_dim=768,
    )
    with pytest.raises(EmbeddingModelMismatch) as exc_model:
        spec_768.assert_matches("SovereignEG/other-embed", 768)
    assert exc_model.value.code == "EMBEDDING_MODEL_MISMATCH"
    assert exc_model.value.expected == ("embeddinggemma-300m", 768)
    assert exc_model.value.got == ("SovereignEG/other-embed", 768)

    # Matching model + dim succeeds without error.
    spec_768.assert_matches("embeddinggemma-300m", 768)


def test_pg_rag_spec_still_rejects_mismatched_collection_dim():
    from pg_state import PgRag
    from rag.pg_store import IndexSpec

    class _FakeEmbedder:
        model_id = "embeddinggemma-300m"
        dim = 768

    tenant = "11111111-1111-1111-1111-111111111111"
    rag = PgRag(factory=None, tenant_id=tenant, embedder=_FakeEmbedder())
    rag._collections[f"{tenant}:hr"] = IndexSpec(
        collection_id="d0000000-0000-0000-0000-0000000000aa",
        embedding_model_id="embeddinggemma-300m",
        embedding_dim=1024,
    )
    with pytest.raises(EmbeddingModelMismatch) as exc:
        rag._spec("hr", "سياسة.pdf", tenant)
    assert exc.value.expected == ("embeddinggemma-300m", 1024)
    assert exc.value.got == ("embeddinggemma-300m", 768)
