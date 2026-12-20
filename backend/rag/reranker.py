"""
backend/rag/reranker.py  ·  WP-6 (AC-P3-04)
===========================================
طبقة Reranker الإنتاجية للاسترجاع العربي:
  1) `LocalHttpReranker`: خدمة محلية (`BAAI/bge-reranker-v2-m3` تحت `--profile gpu-local`).
  2) `GatewayReranker`: نقطة `rerank` عبر `SovereignModelGateway` لوضع `enterprise-full`.
  3) `CompositeReranker`: المحلي أولاً، ثم البوابة؛ وعند غياب أي مزوّد في التطوير
     يتراجع بأمان إلى ترتيب الاسترجاع الهجين الأصلي مع تسجيل تحذير صريح.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Sequence

import httpx

logger = logging.getLogger(__name__)


class RerankerUnavailable(RuntimeError):
    """تعذّر تشغيل Reranker."""


class LocalHttpReranker:
    """عميل HTTP لخدمة rerank محلية (مثل TEI `bge-reranker-v2-m3` على `gpu-local`)."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        model_id: str = "BAAI/bge-reranker-v2-m3",
        timeout: float = 15.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.base_url = (base_url if base_url is not None else os.getenv("RERANK_LOCAL_URL", "")).strip().rstrip("/")
        self.model_id = model_id
        self.timeout = timeout
        self._client = client

    @property
    def available(self) -> bool:
        return bool(self.base_url)

    def rerank(
        self,
        query: str,
        candidates: Sequence[str],
        *,
        tenant_id: str | None = None,
    ) -> list[float]:
        if not candidates:
            return []
        if not self.available:
            raise RerankerUnavailable("خدمة reranker المحلية غير مهيأة (RERANK_LOCAL_URL فارغ).")
        endpoint = self.base_url if self.base_url.endswith("/rerank") else f"{self.base_url}/rerank"
        own_client = self._client is None
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(self.timeout, connect=3.0), follow_redirects=False
        )
        try:
            resp = client.post(
                endpoint,
                json={"model": self.model_id, "query": query, "texts": list(candidates), "documents": list(candidates)},
            )
            if resp.status_code in (301, 302, 307, 308):
                raise RerankerUnavailable("خدمة reranker حاولت إعادة التوجيه — رُفض الطلب.")
            resp.raise_for_status()
            body = resp.json()
        except RerankerUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            raise RerankerUnavailable(f"فشل نداء reranker المحلي ({type(exc).__name__}).") from exc
        finally:
            if own_client:
                client.close()
        return _parse_rerank_scores(body, len(candidates))


class GatewayReranker:
    """بديل `rerank` عبر `SovereignModelGateway` لوضع `enterprise-full`."""

    model_id = "gateway-rerank"

    def __init__(self, gateway: Any, *, requested_tier: str | None = None) -> None:
        self.gateway = gateway
        self.requested_tier = requested_tier

    @property
    def available(self) -> bool:
        return self.gateway is not None and hasattr(self.gateway, "rerank")

    def available_for(self, tenant_id: str | None = None) -> bool:
        if not self.available:
            return False
        checker = getattr(self.gateway, "has_enabled_route", None)
        if callable(checker):
            return bool(checker("rerank", tenant_id))
        return True

    def rerank(
        self,
        query: str,
        candidates: Sequence[str],
        *,
        tenant_id: str | None = None,
    ) -> list[float]:
        if not candidates:
            return []
        if not self.available:
            raise RerankerUnavailable("البوابة لا توفر مسار rerank حالياً.")
        out = self.gateway.rerank(
            query=query,
            documents=list(candidates),
            requested_tier=self.requested_tier,
            tenant_id=tenant_id,
        )
        scores = list(out.get("scores") or [])
        if len(scores) != len(candidates):
            raise RerankerUnavailable(
                f"عدد درجات rerank ({len(scores)}) لا يطابق عدد المرشحين ({len(candidates)})."
            )
        return [float(s) for s in scores]


class CompositeReranker:
    """يستخدم reranker المحلي أولاً، ثم البوابة؛ ويعود None في التطوير عند الغياب."""

    model_id = "composite-rerank"

    def __init__(
        self,
        *,
        local: LocalHttpReranker | None = None,
        gateway_reranker: GatewayReranker | None = None,
        fail_open_in_dev: bool = True,
    ) -> None:
        self.local = local
        self.gateway_reranker = gateway_reranker
        self.fail_open_in_dev = fail_open_in_dev

    def rerank(
        self,
        query: str,
        candidates: Sequence[str],
        *,
        tenant_id: str | None = None,
    ) -> list[float] | None:
        if not candidates:
            return []
        if self.local and self.local.available:
            try:
                return self.local.rerank(query, candidates, tenant_id=tenant_id)
            except RerankerUnavailable as exc:
                logger.warning("local reranker unavailable, falling back: %s", exc)
        if self.gateway_reranker and self.gateway_reranker.available_for(tenant_id):
            try:
                return self.gateway_reranker.rerank(query, candidates, tenant_id=tenant_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("gateway reranker unavailable: %s", exc)
                if not self.fail_open_in_dev:
                    raise
                return None
        if not self.fail_open_in_dev:
            raise RerankerUnavailable("لا يتوفر مزوّد rerank مفعّل.")
        logger.debug("reranker not configured; keeping hybrid retrieval order")
        return None

    @classmethod
    def from_env(cls, gateway: Any = None) -> "CompositeReranker":
        local_url = os.getenv("RERANK_LOCAL_URL", "").strip()
        model_id = os.getenv("RERANK_LOCAL_MODEL", "BAAI/bge-reranker-v2-m3").strip()
        local = LocalHttpReranker(local_url, model_id=model_id) if local_url else None
        gateway_reranker = GatewayReranker(gateway) if gateway is not None else None
        is_prod = (os.getenv("APP_ENV") or "development").lower() == "production"
        return cls(local=local, gateway_reranker=gateway_reranker, fail_open_in_dev=not is_prod)


def _parse_rerank_scores(body: Any, expected_len: int) -> list[float]:
    if isinstance(body, list):
        # TEI returns [{"index": 0, "score": 0.9}, ...]
        scores = [0.0] * expected_len
        for row in body:
            idx = int(row["index"])
            if 0 <= idx < expected_len:
                scores[idx] = float(row.get("relevance_score", row.get("score", 0.0)))
        return scores
    if isinstance(body, dict):
        if isinstance(body.get("scores"), list):
            if len(body["scores"]) != expected_len:
                raise RerankerUnavailable("mismatched rerank scores length")
            return [float(x) for x in body["scores"]]
        if isinstance(body.get("results"), list):
            scores = [0.0] * expected_len
            for row in body["results"]:
                idx = int(row["index"])
                if 0 <= idx < expected_len:
                    scores[idx] = float(row.get("relevance_score", row.get("score", 0.0)))
            return scores
    raise RerankerUnavailable("malformed rerank response payload")
