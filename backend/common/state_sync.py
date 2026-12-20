"""Cross-worker state cache invalidation over Redis Pub/Sub (AC-P2-09)."""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from typing import Any, Callable

from .redis_client import RedisClient

logger = logging.getLogger(__name__)

DEFAULT_CHANNEL = "wosol:state:invalidate"


class RedisStateSync:
    """Publishes invalidation events and triggers local reload on peer workers."""

    def __init__(
        self,
        redis_url: str,
        *,
        channel: str = DEFAULT_CHANNEL,
        worker_id: str | None = None,
        timeout: float = 2.0,
    ) -> None:
        self.redis_url = redis_url
        self.channel = channel
        self.worker_id = worker_id or str(uuid.uuid4())
        self._publisher = RedisClient(redis_url, timeout=timeout)
        self._subscriber = RedisClient(redis_url, timeout=timeout)
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self, on_invalidate: Callable[[dict[str, Any]], None], *, wait_timeout: float = 2.0) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return self._ready.is_set()

        def handle(raw: str) -> None:
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                logger.warning("Ignoring malformed Pub/Sub invalidation payload")
                return
            if payload.get("worker_id") == self.worker_id:
                return
            try:
                on_invalidate(payload)
            except Exception as exc:  # noqa: BLE001
                logger.warning("State invalidation handler failed: %s", type(exc).__name__)

        self._stop.clear()
        self._ready.clear()
        self._thread = threading.Thread(
            target=self._subscriber.subscribe_loop,
            args=(self.channel, handle, self._stop),
            kwargs={"ready_event": self._ready},
            name=f"redis-state-sync-{self.worker_id[:8]}",
            daemon=True,
        )
        self._thread.start()
        return self._ready.wait(timeout=wait_timeout)

    def publish(self, event: str, *, tenant_id: str | None = None, entity_id: str | None = None) -> int:
        payload = json.dumps({
            "event": event,
            "tenant_id": tenant_id,
            "entity_id": entity_id,
            "worker_id": self.worker_id,
            "ts": time.time(),
        }, ensure_ascii=False)
        return self._publisher.publish(self.channel, payload)

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.5)
            self._thread = None
        self._publisher.close()
        self._subscriber.close()
