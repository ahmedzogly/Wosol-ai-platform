"""
backend/observability/tracing.py  ·  Agent-01 + Agent-06 (WP-5)
===============================================================
خطافات تتبّع لـ Langfuse Self-Hosted.

مبادئ:
  1. **معطّل بأمان افتراضياً:** بلا `LANGFUSE_PUBLIC_KEY`/`LANGFUSE_SECRET_KEY`
     لا يُرسَل شيء ولا يُستورد SDK — صفر أثر على التشغيل المحلي.
  2. **لا PII ولا مفاتيح:** كل ما يُرسل يمرّ عبر `redact_for_llm` + `scrub`
     قبل التسجيل (نص السؤال يُقنّع، المفاتيح تُحذف).
  3. **فشل التتبّع لا يُسقط الطلب:** أي استثناء داخل التتبّع يُسجّل محلياً
     ويُبتلع — المراقبة ليست مساراً حرجاً.
  4. **بلا شبكة في الاختبارات:** `sink` قابل للحقن لتسجيل الأحداث محلياً.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any

from agents.pii import redact_for_llm
from security_boot import scrub


@dataclass
class TraceEvent:
    name: str
    started_at: float
    ended_at: float
    metadata: dict[str, Any] = field(default_factory=dict)
    level: str = "DEFAULT"

    @property
    def latency_ms(self) -> int:
        return int((self.ended_at - self.started_at) * 1000)


class Tracer:
    """واجهة تتبّع صغيرة: `span()` سياق + `event()` حدث مفرد."""

    def __init__(self, *, sink=None, enabled: bool = False, redact: bool = True) -> None:
        self.sink = sink
        self.enabled = enabled
        self.redact = redact
        self.buffer: list[TraceEvent] = []

    # ------------------------------------------------------------------
    def _clean(self, value: Any) -> Any:
        if isinstance(value, str):
            text = redact_for_llm(value) if self.redact else value
            return scrub(text)
        if isinstance(value, dict):
            return {k: self._clean(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._clean(v) for v in value]
        return value

    def _emit(self, event: TraceEvent) -> None:
        self.buffer.append(event)
        if not self.enabled:
            return
        try:
            if self.sink is not None:
                self.sink(event)
            else:  # pragma: no cover - يتطلب Langfuse حقيقياً
                self._send_langfuse(event)
        except Exception:  # noqa: BLE001 - التتبّع لا يُسقط الطلب أبداً
            pass

    def _send_langfuse(self, event: TraceEvent) -> None:  # pragma: no cover
        from langfuse import Langfuse          # نوعي: الحزمة اختيارية

        client = Langfuse(
            public_key=os.environ["LANGFUSE_PUBLIC_KEY"],
            secret_key=os.environ["LANGFUSE_SECRET_KEY"],
            host=os.environ.get("LANGFUSE_HOST", "http://langfuse:3000"),
        )
        client.trace(name=event.name, metadata=event.metadata,
                     start_time=event.started_at, end_time=event.ended_at)

    # ------------------------------------------------------------------
    def event(self, name: str, **metadata: Any) -> TraceEvent:
        now = time.time()
        ev = TraceEvent(name=name, started_at=now, ended_at=now,
                        metadata=self._clean(metadata))
        self._emit(ev)
        return ev

    def span(self, name: str, **metadata: Any) -> "_Span":
        return _Span(self, name, metadata)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Tracer":
        env = env if env is not None else dict(os.environ)
        enabled = bool(env.get("LANGFUSE_PUBLIC_KEY") and env.get("LANGFUSE_SECRET_KEY"))
        return cls(enabled=enabled, redact=True)


class _Span:
    def __init__(self, tracer: Tracer, name: str, metadata: dict[str, Any]) -> None:
        self.tracer, self.name, self.metadata = tracer, name, dict(metadata)
        self._start = 0.0

    def __enter__(self) -> "_Span":
        self._start = time.time()
        return self

    def __exit__(self, *exc_info) -> bool:
        self.metadata["ok"] = exc_info[0] is None
        if exc_info[0] is not None:
            self.metadata["error"] = exc_info[0].__name__
        self.tracer._emit(TraceEvent(name=self.name, started_at=self._start,
                                     ended_at=time.time(),
                                     metadata=self.tracer._clean(self.metadata)))
        return False           # لا نكتم الاستثناء
