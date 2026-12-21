"""v1.2.4 Red->Green tests: embedding HTTP timeout >= 30s and batched SovereignEmbedder.embed_documents."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from gateway.engine import HttpDiscovery  # noqa: E402
from rag.pg_store import EmbeddingModelMismatch  # noqa: E402
from rag.sovereign_embedder import SovereignEmbedder  # noqa: E402


def test_http_discovery_embed_uses_dedicated_30s_timeout_and_sorts_by_index(monkeypatch):
    seen: dict[str, object] = {}

    class _FakeResp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            # Intentionally return out-of-order indices to verify index sorting.
            return {
                "model": "SovereignEG/embeddinggemma-300m",
                "data": [
                    {"index": 1, "embedding": [0.2] * 768},
                    {"index": 0, "embedding": [0.1] * 768},
                ],
                "usage": {"prompt_tokens": 12},
            }

    disc = HttpDiscovery(timeout=5.0)

    def _fake_post(url, *, headers=None, json=None, timeout=None):
        seen["url"] = url
        seen["json"] = json
        seen["timeout"] = timeout
        return _FakeResp()

    monkeypatch.setattr(disc._client, "post", _fake_post)
    out = disc.embed("https://example.local/v1/embeddings", "k", "SovereignEG/embeddinggemma-300m", ["a", "b"])
    assert seen["timeout"] is not None, "embed() must pass a dedicated timeout instead of inheriting 5.0s"
    assert float(seen["timeout"].read) >= 30.0  # type: ignore[union-attr]
    assert out["vectors"][0][0] == 0.1
    assert out["vectors"][1][0] == 0.2


def test_sovereign_embedder_batches_uncached_documents_and_preserves_cache():
    class _SpyGateway:
        def __init__(self):
            self.batches: list[list[str]] = []

        def embed(self, *, model, inputs, tenant_id=None):
            self.batches.append(list(inputs))
            return [[float(len(t))] + [0.0] * 767 for t in inputs]

    gw = _SpyGateway()
    embedder = SovereignEmbedder(gw, model_id="embeddinggemma-300m", expected_dim=768, tenant_id="t-1", batch_size=4)
    texts = [f"فقرة اختبار رقم {i}" for i in range(10)]
    vecs = embedder.embed_documents(texts, tenant_id="t-1")
    assert len(vecs) == 10
    assert [len(b) for b in gw.batches] == [4, 4, 2]
    assert all(len(v) == 768 for v in vecs)

    # Second call for subset must hit cache (0 new gateway calls).
    prev_batches = len(gw.batches)
    vecs2 = embedder.embed_documents(texts[:3], tenant_id="t-1")
    assert len(gw.batches) == prev_batches
    assert vecs2 == vecs[:3]

    # Duplicate texts within a single batch should only be embedded once.
    dup_vecs = embedder.embed_documents(["نص مكرر جديد", "نص مكرر جديد", "نص مختلف جديد"], tenant_id="t-1")
    assert len(gw.batches) == prev_batches + 1
    assert len(gw.batches[-1]) == 2
    assert dup_vecs[0] == dup_vecs[1]


def test_sovereign_embedder_batch_still_enforces_dimension_lock():
    class _BadDimGateway:
        def embed(self, *, model, inputs, tenant_id=None):
            return [[0.0] * 1024 for _ in inputs]

    embedder = SovereignEmbedder(_BadDimGateway(), model_id="embeddinggemma-300m", expected_dim=768, tenant_id="t-1")
    with pytest.raises(EmbeddingModelMismatch) as exc:
        embedder.embed_documents(["a", "b"], tenant_id="t-1")
    assert exc.value.expected == ("embeddinggemma-300m", 768)
    assert exc.value.got == ("embeddinggemma-300m", 1024)
