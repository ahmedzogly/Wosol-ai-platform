"""
backend/gateway/crypto.py  ·  Agent 02
======================================
تشفير مفاتيح المزوّدين بـ AES-256-GCM.

مبادئ:
• المفتاح الرئيسي (KEK) يأتي من البيئة/KMS — لا يُخزَّن في الكود ولا في قاعدة البيانات.
• كل مفتاح مزوّد يُشفَّر بـ nonce عشوائي 12 بايت (لا يُعاد استخدامه أبداً).
• AAD = provider slug + tenant_id ⇒ يمنع نقل ciphertext بين المزوّدين/المستأجرين.
• key_fingerprint = SHA-256(key) ⇒ للتحقق من الهوية دون فك التشفير.
"""
from __future__ import annotations

import base64
import hashlib
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_BYTES = 32
NONCE_BYTES = 12


class CryptoConfigError(RuntimeError):
    pass


def load_kek(env: dict[str, str] | None = None) -> bytes:
    """يقرأ KEK من PROVIDER_KEY_ENC_KEY (base64 لـ 32 بايت).

    لا يوجد مفتاح افتراضي — الفشل المبكر أفضل من مفتاح مضمّن في الكود.
    """
    env = env if env is not None else os.environ
    raw = env.get("PROVIDER_KEY_ENC_KEY", "").strip()
    if not raw:
        raise CryptoConfigError("PROVIDER_KEY_ENC_KEY is not set (32-byte base64 required)")
    try:
        key = base64.b64decode(raw, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise CryptoConfigError("PROVIDER_KEY_ENC_KEY must be valid base64") from exc
    if len(key) != KEY_BYTES:
        raise CryptoConfigError(f"PROVIDER_KEY_ENC_KEY must decode to {KEY_BYTES} bytes, got {len(key)}")
    return key


def generate_kek() -> str:
    """للإعداد فقط: يُنتج KEK جديداً بصيغة base64 (لا يُستخدم في الإنتاج آلياً)."""
    return base64.b64encode(os.urandom(KEY_BYTES)).decode()


def fingerprint(api_key: str) -> str:
    """بصمة غير عكسية للتحقق: SHA-256(utf8(key)) — 64 hex."""
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SealedKey:
    """الشكل المطابق لأعمدة llm_providers: api_key_ct / api_key_nonce / api_key_tag."""

    ct: bytes
    nonce: bytes
    tag: bytes
    fingerprint: str

    def exposed_hint(self) -> str:
        return ""


def _aad(provider_slug: str, tenant_id: str | None) -> bytes:
    return f"{tenant_id or '-'}::{provider_slug}".encode("utf-8")


def seal(api_key: str, kek: bytes, *, provider_slug: str, tenant_id: str | None) -> SealedKey:
    """يشفّر مفتاح المزوّد. AESGCM في مكتبة cryptography يُلحق الـ tag بالنص المشفّر،
    فنفصله ليتوافق مع الأعمدة الثلاثة في العقد."""
    if not api_key or len(api_key) < 8:
        raise ValueError("api_key is too short")
    aes = AESGCM(kek)
    nonce = os.urandom(NONCE_BYTES)
    sealed = aes.encrypt(nonce, api_key.encode("utf-8"), _aad(provider_slug, tenant_id))
    ct, tag = sealed[:-16], sealed[-16:]
    return SealedKey(ct=ct, nonce=nonce, tag=tag, fingerprint=fingerprint(api_key))


def open_sealed(sealed: SealedKey, kek: bytes, *, provider_slug: str, tenant_id: str | None) -> str:
    """يفك التشفير. يفشل بصمت مُبهم (InvalidTag) عند أي عبث بالمفتاح أو الـ AAD."""
    aes = AESGCM(kek)
    try:
        return aes.decrypt(
            sealed.nonce, sealed.ct + sealed.tag, _aad(provider_slug, tenant_id)
        ).decode("utf-8")
    except InvalidTag as exc:
        raise PermissionError("sealed key integrity check failed (wrong KEK, AAD or tampered ciphertext)") from exc


def rotate_kek(re_seal: SealedKey, old_kek: bytes, new_kek: bytes, *, provider_slug: str, tenant_id: str | None) -> SealedKey:
    """تدوير المفتاح الرئيسي دون تغيير مفتاح المزوّد."""
    plain = open_sealed(re_seal, old_kek, provider_slug=provider_slug, tenant_id=tenant_id)
    return seal(plain, new_kek, provider_slug=provider_slug, tenant_id=tenant_id)
