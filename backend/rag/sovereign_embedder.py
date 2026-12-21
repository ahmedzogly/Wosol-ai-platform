"""
backend/rag/sovereign_embedder.py  ·  Agent 03 (WP-2 / v1.2.4)
==============================================================
تضمين دلالي حقيقي عبر مزوّد متوافق مع OpenAI (`SovereignEG/embeddinggemma-300m`).

- يمرّ حصراً عبر بوابة Agent 02: لا عنوان ولا مفتاح هنا، فقط `GatewayPort`.
- **قفل الأبعاد:** يتحقق من بُعد أول استجابة ويثبته؛ أي تغيّر لاحق ⇒
  `EmbeddingModelMismatch` بدل خلط متجهات غير متوافقة.
- **إخفاء PII قبل الإرسال** لأي نص يُرسل للمزوّد.
- يدعم التضمين الدُفعي (`EMBEDDING_BATCH_SIZE`، افتراضي 16) لتقليل زمن رفع
  المستندات الكبيرة ومخاطر انتهاء المهلة، مع كاش LRU لكل مقطع على حدة.
"""
from __future__ import annotations

import hashlib
import os
from collections import OrderedDict
from typing import Sequence

from agents.pii import redact_for_llm
from rag.pg_store import EmbeddingModelMismatch


def _default_batch_size() -> int:
    try:
        val = int(os.getenv("EMBEDDING_BATCH_SIZE", "16"))
    except ValueError:
        val = 16
    return max(1, min(val, 64))


class SovereignEmbedder:
    def __init__(self, gateway, *, model_id: str, expected_dim: int | None = None,
                 tenant_id: str | None = None, cache_size: int = 512,
                 batch_size: int | None = None) -> None:
        self.gateway = gateway
        self.model_id = model_id
        self._dim = expected_dim
        self.tenant_id = tenant_id
        self._cache: "OrderedDict[str, list[float]]" = OrderedDict()
        self._cache_size = cache_size
        self.batch_size = _default_batch_size() if batch_size is None else max(1, min(int(batch_size), 64))
        self.calls = 0

    # ------------------------------------------------------------------
    @property
    def dim(self) -> int:
        if self._dim is None:
            self._ensure_dim("dimension probe")
        return int(self._dim)  # type: ignore[arg-type]

    def _ensure_dim(self, text: str, tenant_id: str | None = None) -> None:
        vec = self._embed_raw(text, tenant_id=tenant_id)
        self._dim = len(vec)

    def _cache_key(self, request_tenant: str | None, payload_text: str) -> str:
        return hashlib.sha256(
            f"{request_tenant or ''}:{self.model_id}:{payload_text}".encode()).hexdigest()

    def _store_vec(self, key: str, vec: list[float]) -> None:
        if self._dim is not None and len(vec) != self._dim:
            raise EmbeddingModelMismatch(
                f"provider returned {len(vec)}d vector but index expects {self._dim}d",
                expected=(self.model_id, self._dim), got=(self.model_id, len(vec)))
        self._dim = len(vec)
        self._cache[key] = vec
        self._cache.move_to_end(key)
        if len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)

    def _embed_raw(self, text: str, *, tenant_id: str | None = None) -> list[float]:
        return self._embed_batch([text], tenant_id=tenant_id)[0]

    def _embed_batch(self, texts: Sequence[str], *, tenant_id: str | None = None) -> list[list[float]]:
        if not texts:
            return []
        request_tenant = tenant_id or self.tenant_id
        results: list[list[float] | None] = [None] * len(texts)
        missing_order: list[str] = []
        missing_payloads: dict[str, str] = {}
        key_positions: dict[str, list[int]] = {}

        for idx, text in enumerate(texts):
            payload_text = redact_for_llm(text)
            key = self._cache_key(request_tenant, payload_text)
            if key in self._cache:
                self._cache.move_to_end(key)
                results[idx] = self._cache[key]
                continue
            if key not in key_positions:
                key_positions[key] = []
                missing_order.append(key)
                missing_payloads[key] = payload_text
            key_positions[key].append(idx)

        for start in range(0, len(missing_order), self.batch_size):
            batch_keys = missing_order[start:start + self.batch_size]
            batch_inputs = [missing_payloads[k] for k in batch_keys]
            self.calls += 1
            if hasattr(self.gateway, "embed"):
                vecs = self.gateway.embed(
                    model=self.model_id, inputs=batch_inputs, tenant_id=request_tenant
                )
            else:
                vecs = [self._embed_via_complete(item)[0] for item in batch_inputs]
            if len(vecs) != len(batch_keys):
                raise ValueError(
                    f"embedding provider returned {len(vecs)} vectors for {len(batch_keys)} inputs"
                )
            for k, vec in zip(batch_keys, vecs, strict=True):
                self._store_vec(k, vec)
                for pos in key_positions[k]:
                    results[pos] = vec

        return [v for v in results if v is not None]

    def _embed_via_complete(self, text: str) -> list[list[float]]:
        """مسار احتياطي: بوابة لا تُوفّر embed() ⇒ نطلب تضميناً صريحاً.

        التنفيذ الحقيقي يضيف `SovereignModelGateway.embed()`؛ هذا المسار
        يرفع خطأً واضحاً بدل تخمين متجهات.
        """
        raise NotImplementedError(
            "Gateway has no embed() port yet — call ctx.gateway.embed(model=..., inputs=[...])"
        )

    # -------------------------- واجهة Embedder --------------------------
    def embed_documents(self, texts: Sequence[str], *, tenant_id: str | None = None) -> list[list[float]]:
        return self._embed_batch(texts, tenant_id=tenant_id)

    def embed_query(self, text: str, *, tenant_id: str | None = None) -> list[float]:
        return self._embed_raw(text, tenant_id=tenant_id)
