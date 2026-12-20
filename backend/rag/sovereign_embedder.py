"""
backend/rag/sovereign_embedder.py  ·  Agent 03 (WP-2)
=====================================================
تضمين دلالي حقيقي عبر مزوّد متوافق مع OpenAI (`SovereignEG/embeddinggemma-300m`).

- يمرّ حصراً عبر بوابة Agent 02: لا عنوان ولا مفتاح هنا، فقط `GatewayPort`.
- **قفل الأبعاد:** يتحقق من بُعد أول استجابة ويثبته؛ أي تغيّر لاحق ⇒
  `EmbeddingModelMismatch` بدل خلط متجهات غير متوافقة.
- **إخفاء PII قبل الإرسال** لأي نص يُرسل للمزوّد.
- يخزّن نصوص التضمين في كاش LRU صغير لتقليل الاستدعاءات أثناء التقاييم.
"""
from __future__ import annotations

import hashlib
from collections import OrderedDict
from typing import Any, Sequence

from agents.pii import redact_for_llm
from rag.pg_store import EmbeddingModelMismatch


class SovereignEmbedder:
    def __init__(self, gateway, *, model_id: str, expected_dim: int | None = None,
                 tenant_id: str | None = None, cache_size: int = 512) -> None:
        self.gateway = gateway
        self.model_id = model_id
        self._dim = expected_dim
        self.tenant_id = tenant_id
        self._cache: "OrderedDict[str, list[float]]" = OrderedDict()
        self._cache_size = cache_size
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

    def _embed_raw(self, text: str, *, tenant_id: str | None = None) -> list[float]:
        payload_text = redact_for_llm(text)
        request_tenant = tenant_id or self.tenant_id
        key = hashlib.sha256(
            f"{request_tenant or ''}:{self.model_id}:{payload_text}".encode()).hexdigest()
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]

        self.calls += 1
        out = self.gateway.embed(model=self.model_id, inputs=[payload_text],
                                 tenant_id=request_tenant) if hasattr(self.gateway, "embed") \
            else self._embed_via_complete(payload_text)
        vec = out[0]
        if self._dim is not None and len(vec) != self._dim:
            raise EmbeddingModelMismatch(
                f"provider returned {len(vec)}d vector but index expects {self._dim}d",
                expected=(self.model_id, self._dim), got=(self.model_id, len(vec)))
        self._dim = len(vec)
        self._cache[key] = vec
        if len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)
        return vec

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
        return [self._embed_raw(text, tenant_id=tenant_id) for text in texts]

    def embed_query(self, text: str, *, tenant_id: str | None = None) -> list[float]:
        return self._embed_raw(text, tenant_id=tenant_id)
