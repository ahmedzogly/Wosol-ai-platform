"""
backend/rag/ocr.py  ·  WP-6 (AC-P3-01, AC-P3-02, AC-P3-03)
==========================================================
منفذ OCR عربي قابل للتبديل:
  1) `LocalHttpOCRBackend`: خدمة GPU محلية (PaddleOCR / Falcon-OCR) تحت `--profile gpu-local`.
  2) `GatewayVisionOCRBackend`: بديل `vision_ocr` عبر `SovereignModelGateway` لوضع `enterprise-full`
     (مع احترام سياسة السيادة و`EGRESS_MODE` و`Fail-Closed` والميزانية الذرّية).
  3) `CompositeOCRBackend`: يجرّب المحلي أولاً إن كان مفعّلاً، ثم `vision_ocr` عبر البوابة،
     وإلا يرفع `OCRUnavailable` برسالة عربية واضحة ليُحجر المستند `quarantined`.
"""
from __future__ import annotations

import base64
import os
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

DEFAULT_MIN_CONFIDENCE = float(os.getenv("OCR_MIN_CONFIDENCE", "0.75"))


class OCRUnavailable(RuntimeError):
    """لا يوجد مزوّد OCR متاح أو مسموح سيادياً — يُحجر المستند (fail-closed)."""

    def __init__(self, message: str, *, code: str = "OCR_UNAVAILABLE") -> None:
        super().__init__(message)
        self.code = code


@dataclass
class OCRResult:
    text: str
    confidence: float
    engine: str
    warnings: list[str] = field(default_factory=list)


class OCRBackend(Protocol):
    name: str

    @property
    def available(self) -> bool: ...

    def image_to_text(
        self,
        image_bytes: bytes,
        *,
        tenant_id: str | None = None,
        filename: str = "",
        mime_type: str = "image/png",
    ) -> OCRResult: ...


def confidence_warning(confidence: float, threshold: float, *, engine: str, page: int | None = None) -> str | None:
    if confidence < threshold:
        prefix = f"صفحة {page}: " if page is not None else ""
        return (
            f"{prefix}تحذير جودة OCR ({engine}): درجة الثقة {confidence:.2f} "
            f"أقل من العتبة المعتمدة {threshold:.2f} — يُنصح بمراجعة النص المستخرج."
        )
    return None


class LocalHttpOCRBackend:
    """عميل HTTP لخدمة OCR عربية محلية (PaddleOCR / Falcon-OCR) داخل شبكة `gpu-local`."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        engine: str | None = None,
        lang: str = "ar",
        timeout: float = 30.0,
        min_confidence: float | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.base_url = (base_url if base_url is not None else os.getenv("OCR_LOCAL_URL", "")).strip().rstrip("/")
        self.engine = (engine or os.getenv("OCR_LOCAL_ENGINE", "paddle")).strip().lower()
        self.lang = lang
        self.timeout = timeout
        self.min_confidence = DEFAULT_MIN_CONFIDENCE if min_confidence is None else float(min_confidence)
        self.name = f"local-{self.engine}"
        self._client = client

    @property
    def available(self) -> bool:
        return bool(self.base_url)

    def _http(self) -> httpx.Client:
        if self._client is not None:
            return self._client
        return httpx.Client(timeout=httpx.Timeout(self.timeout, connect=3.0), follow_redirects=False)

    def image_to_text(
        self,
        image_bytes: bytes,
        *,
        tenant_id: str | None = None,
        filename: str = "",
        mime_type: str = "image/png",
    ) -> OCRResult:
        if not self.available:
            raise OCRUnavailable(
                "خدمة OCR المحلية غير مهيأة (OCR_LOCAL_URL فارغ)؛ فعّل --profile gpu-local أو مزوّد vision_ocr."
            )
        if not image_bytes:
            raise OCRUnavailable("الصفحة المصوّرة لا تحتوي بيانات صورة قابلة للمعالجة.", code="OCR_EMPTY_IMAGE")

        endpoint = self.base_url if self.base_url.endswith("/ocr") else f"{self.base_url}/ocr"
        payload = {
            "image_base64": base64.b64encode(image_bytes).decode("ascii"),
            "mime_type": mime_type,
            "lang": self.lang,
            "engine": self.engine,
            "filename": filename,
        }
        own_client = self._client is None
        client = self._http()
        try:
            resp = client.post(endpoint, json=payload)
            if resp.status_code in (301, 302, 307, 308):
                raise OCRUnavailable("خدمة OCR المحلية حاولت إعادة التوجيه — رُفض الطلب.", code="OCR_REDIRECT_REFUSED")
            resp.raise_for_status()
            body = resp.json() or {}
        except OCRUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            raise OCRUnavailable(
                f"تعذّر الاتصال بخدمة OCR المحلية ({type(exc).__name__}).", code="OCR_LOCAL_FAILED"
            ) from exc
        finally:
            if own_client:
                client.close()

        text = str(body.get("text") or "").strip()
        raw_conf = body.get("confidence", 0.0)
        try:
            conf = max(0.0, min(1.0, float(raw_conf)))
        except (TypeError, ValueError):
            conf = 0.0
        warnings: list[str] = []
        warn = confidence_warning(conf, self.min_confidence, engine=self.name)
        if warn:
            warnings.append(warn)
        return OCRResult(text=text, confidence=conf, engine=str(body.get("engine") or self.name), warnings=warnings)


class GatewayVisionOCRBackend:
    """بديل `vision_ocr` عبر `SovereignModelGateway` لوضع `enterprise-full`."""

    name = "gateway-vision_ocr"

    def __init__(
        self,
        gateway: Any,
        *,
        requested_tier: str | None = None,
        min_confidence: float | None = None,
    ) -> None:
        self.gateway = gateway
        self.requested_tier = requested_tier
        self.min_confidence = DEFAULT_MIN_CONFIDENCE if min_confidence is None else float(min_confidence)

    @property
    def available(self) -> bool:
        return self.gateway is not None and hasattr(self.gateway, "vision_ocr")

    def image_to_text(
        self,
        image_bytes: bytes,
        *,
        tenant_id: str | None = None,
        filename: str = "",
        mime_type: str = "image/png",
    ) -> OCRResult:
        if not self.available:
            raise OCRUnavailable("بوابة النماذج لا توفر مسار vision_ocr حالياً.")
        if not image_bytes:
            raise OCRUnavailable("الصفحة المصوّرة لا تحتوي بيانات صورة قابلة للمعالجة.", code="OCR_EMPTY_IMAGE")
        try:
            out = self.gateway.vision_ocr(
                image_bytes=image_bytes,
                mime_type=mime_type,
                requested_tier=self.requested_tier,
                tenant_id=tenant_id,
                filename=filename,
            )
        except Exception as exc:  # noqa: BLE001
            code = str(getattr(exc, "code", "VISION_OCR_FAILED"))
            raise OCRUnavailable(
                f"رُفض أو تعذّر مسار vision_ocr ({code}) — حُجر المستند وفق سياسة Fail-Closed.",
                code=code,
            ) from exc

        text = str(out.get("text") or "").strip()
        raw_conf = out.get("confidence", 0.0)
        try:
            conf = max(0.0, min(1.0, float(raw_conf)))
        except (TypeError, ValueError):
            conf = 0.0
        engine = f"vision_ocr:{out.get('model') or 'gateway'}"
        warnings: list[str] = []
        warn = confidence_warning(conf, self.min_confidence, engine=engine)
        if warn:
            warnings.append(warn)
        return OCRResult(text=text, confidence=conf, engine=engine, warnings=warnings)


class CompositeOCRBackend:
    """يختار OCR المحلي أولاً (`gpu-local`)، وإلا `vision_ocr` عبر البوابة (`enterprise-full`)."""

    name = "composite-ocr"

    def __init__(
        self,
        *,
        local: LocalHttpOCRBackend | None = None,
        gateway_ocr: GatewayVisionOCRBackend | None = None,
        min_confidence: float | None = None,
    ) -> None:
        self.local = local
        self.gateway_ocr = gateway_ocr
        self.min_confidence = DEFAULT_MIN_CONFIDENCE if min_confidence is None else float(min_confidence)

    @property
    def available(self) -> bool:
        return bool((self.local and self.local.available) or (self.gateway_ocr and self.gateway_ocr.available))

    def image_to_text(
        self,
        image_bytes: bytes,
        *,
        tenant_id: str | None = None,
        filename: str = "",
        mime_type: str = "image/png",
    ) -> OCRResult:
        errors: list[str] = []
        if self.local and self.local.available:
            try:
                return self.local.image_to_text(
                    image_bytes, tenant_id=tenant_id, filename=filename, mime_type=mime_type
                )
            except OCRUnavailable as exc:
                errors.append(str(exc))

        if self.gateway_ocr and self.gateway_ocr.available:
            return self.gateway_ocr.image_to_text(
                image_bytes, tenant_id=tenant_id, filename=filename, mime_type=mime_type
            )

        reason = "؛ ".join(errors) if errors else "لا يتوفر OCR محلي (gpu-local) ولا مزوّد vision_ocr مسموح سيادياً."
        raise OCRUnavailable(f"{reason} — حُجر المستند (quarantined).", code="OCR_UNAVAILABLE")

    @classmethod
    def from_env(cls, gateway: Any = None) -> "CompositeOCRBackend":
        local_url = os.getenv("OCR_LOCAL_URL", "").strip()
        local = LocalHttpOCRBackend(local_url) if local_url else None
        gateway_ocr = GatewayVisionOCRBackend(gateway) if gateway is not None else None
        return cls(local=local, gateway_ocr=gateway_ocr)
