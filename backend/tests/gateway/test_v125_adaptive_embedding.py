"""v1.2.5 Red->Green tests: adaptive batch split on timeout/5xx, bounded retry, fail-fast on policy, diagnostic logs."""
from __future__ import annotations

import logging
import sys
from pathlib import Path

import httpx
import pytest

BACKEND = Path(__file__).resolve().parents[2]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from gateway.crypto import generate_kek  # noqa: E402
from gateway.engine import CostModel, ProviderModel, Route, SovereignModelGateway  # noqa: E402
from gateway.policy import PolicyViolation, Tier  # noqa: E402
from rag.pg_store import EmbeddingModelMismatch  # noqa: E402
from rag.sovereign_embedder import SovereignEmbedder  # noqa: E402


def test_default_batch_size_is_conservative_four(monkeypatch):
    monkeypatch.delenv("EMBEDDING_BATCH_SIZE", raising=False)
    embedder = SovereignEmbedder(gateway=None, model_id="embeddinggemma-300m", expected_dim=768)
    assert embedder.batch_size == 4


def test_adaptive_batch_split_recovers_when_large_batch_times_out():
    class _SplitOnBigGateway:
        def __init__(self):
            self.call_sizes: list[int] = []

        def embed(self, *, model, inputs, tenant_id=None):
            self.call_sizes.append(len(inputs))
            if len(inputs) > 1:
                raise httpx.ReadTimeout("simulated upstream slow batch")
            return [[float(len(inputs[0]))] + [0.0] * 767]

    gw = _SplitOnBigGateway()
    embedder = SovereignEmbedder(
        gw, model_id="embeddinggemma-300m", expected_dim=768,
        tenant_id="t-1", batch_size=4, retry_backoff_s=0.0,
    )
    texts = [f"مقطع رقم {i}" for i in range(4)]
    vecs = embedder.embed_documents(texts, tenant_id="t-1")
    assert len(vecs) == 4
    assert all(len(v) == 768 for v in vecs)
    # Must try 4 -> split 2 -> split 1 for each item.
    assert gw.call_sizes[0] == 4
    assert 2 in gw.call_sizes
    assert gw.call_sizes.count(1) == 4


def test_single_item_transient_503_retries_once_and_recovers():
    class _FlakyOnceGateway:
        def __init__(self):
            self.calls = 0

        def embed(self, *, model, inputs, tenant_id=None):
            self.calls += 1
            if self.calls == 1:
                req = httpx.Request("POST", "https://example.local/v1/embeddings")
                resp = httpx.Response(503, request=req)
                raise httpx.HTTPStatusError("unavailable", request=req, response=resp)
            return [[0.5] * 768 for _ in inputs]

    gw = _FlakyOnceGateway()
    embedder = SovereignEmbedder(
        gw, model_id="embeddinggemma-300m", expected_dim=768,
        tenant_id="t-1", batch_size=4, retry_backoff_s=0.0,
    )
    vecs = embedder.embed_documents(["نص واحد للاختبار"], tenant_id="t-1")
    assert gw.calls == 2
    assert len(vecs) == 1 and len(vecs[0]) == 768


def test_policy_violation_and_dim_mismatch_never_split_or_retry():
    class _PolicyGateway:
        def __init__(self):
            self.calls = 0

        def embed(self, *, model, inputs, tenant_id=None):
            self.calls += 1
            raise PolicyViolation("blocked", requested_tier=Tier.EGYPT_SOVEREIGN, code="EGRESS_MODE_BLOCKED")

    pgw = _PolicyGateway()
    emb1 = SovereignEmbedder(pgw, model_id="embeddinggemma-300m", expected_dim=768, batch_size=4, retry_backoff_s=0.0)
    with pytest.raises(PolicyViolation):
        emb1.embed_documents(["أ", "ب", "ج", "د"])
    assert pgw.calls == 1

    class _DimGateway:
        def __init__(self):
            self.calls = 0

        def embed(self, *, model, inputs, tenant_id=None):
            self.calls += 1
            return [[0.0] * 1024 for _ in inputs]

    dgw = _DimGateway()
    emb2 = SovereignEmbedder(dgw, model_id="embeddinggemma-300m", expected_dim=768, batch_size=4, retry_backoff_s=0.0)
    with pytest.raises(EmbeddingModelMismatch):
        emb2.embed_documents(["أ", "ب", "ج", "د"])
    assert dgw.calls == 1


def test_dead_upstream_503_fails_fast_instead_of_retrying_forever():
    class _Always503Gateway:
        def __init__(self):
            self.calls = 0

        def embed(self, *, model, inputs, tenant_id=None):
            self.calls += 1
            req = httpx.Request("POST", "https://example.local/v1/embeddings")
            resp = httpx.Response(503, request=req)
            raise httpx.HTTPStatusError("down", request=req, response=resp)

    gw = _Always503Gateway()
    embedder = SovereignEmbedder(
        gw, model_id="embeddinggemma-300m", expected_dim=768,
        batch_size=4, retry_backoff_s=0.0, max_failures=4,
    )
    with pytest.raises(httpx.HTTPStatusError):
        embedder.embed_documents([f"نص {i}" for i in range(12)])
    assert gw.calls <= 4


def test_gateway_embed_logs_non_secret_diagnostics_on_failure(caplog):
    class _TimeoutTransport:
        def list_models(self, *_a):
            return ([], 1.0)

        def embed(self, *_a):
            raise httpx.ReadTimeout("timed out")

    import base64
    kek = base64.b64decode(generate_kek())
    gw = SovereignModelGateway(
        kek, transport=_TimeoutTransport(), audit_sink=lambda _r: None,
        cost_model=CostModel(), egress_mode="egypt_sovereign",
    )
    prov = gw.register_provider(
        slug="sovereigneg", display_name="SovereignEG",
        base_url="https://93.184.216.34/v1", api_key="sk-secret-must-not-log-123456",
        tier=Tier.EGYPT_SOVEREIGN, tenant_id="t-1", auto_discover=False,
    )
    prov.models = [ProviderModel("SovereignEG/embeddinggemma-300m", dim=768)]
    prov.status = "active"
    gw.set_routes([Route("embedding", 0, prov.id, "SovereignEG/embeddinggemma-300m", Tier.EGYPT_SOVEREIGN)])

    with caplog.at_level(logging.WARNING):
        with pytest.raises(httpx.ReadTimeout):
            gw.embed(model="embeddinggemma-300m", inputs=["مقطع سري لا يُطبع", "ثان"], tenant_id="t-1")

    joined = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "EMBEDDING_FAILED" in joined
    assert "ReadTimeout" in joined
    assert "batch_size=2" in joined
    assert "chars=" in joined
    assert "elapsed_s=" in joined
    assert "sk-secret-must-not-log-123456" not in joined
    assert "مقطع سري" not in joined
