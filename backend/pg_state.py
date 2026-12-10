"""
backend/pg_state.py  ·  Agent 01 (WP-1) — ربط طبقة التطبيق بـ PostgreSQL
=========================================================================
يجعل مساري **التخزين** و**التدقيق** في التطبيق يعملان على PostgreSQL/pgvector
بدل الذاكرة، دون تغيير أي عقد أو مسار HTTP:

  • `PgRag`     : يُنفّذ نفس واجهة `ArabicRagPipeline` (ingest/search) فوق
                  `PgVectorStore` + `DocumentRepo`، مع تضمين 1024 بعداً.
  • `PgLedger`  : يُنفّذ نفس واجهة `HashChainedLedger` (append/verify/to_rows)
                  فوق `AuditRepo`، فتبقى `/v1/audit/entries` و`/v1/audit/verify`
                  كما هي لكن بقراءة من القاعدة.

قاعدة الفشل: إن تعذّر الاتصال بقاعدة البيانات ولم يكن `APP_ENV=production`،
يعود التطبيق إلى الذاكرة (تطوير فقط). في الإنتاج لا يوجد رجوع — الإقلاع يفشل
عبر `security_boot.check_environment`.
"""
from __future__ import annotations

import os
import uuid
from typing import Any, Iterable, Sequence

DEFAULT_DSN = "postgresql://postgres@127.0.0.1:55432/sovereign"
EMBED_MODEL = os.getenv("SOVEREIGNEG_EMBED_MODEL", "embeddinggemma-300m")
EMBED_DIM = 1024  # عقد `chunks.embedding vector(1024)` — RFC-002


def _fail_closed() -> bool:
    return (os.getenv("APP_ENV") or "development").lower() == "production"


# ---------------------------------------------------------------------------
# 1) الاسترجاع على PostgreSQL
# ---------------------------------------------------------------------------
class PgRag:
    """واجهة مطابقة لـ `ArabicRagPipeline` لكن التخزين في PostgreSQL + pgvector."""

    def __init__(self, factory, *, tenant_id: str, embedder=None) -> None:
        from db.repositories import DocumentRepo
        from rag.pg_store import PgVectorStore
        from rag.ports import HashingEmbedder

        self.f = factory
        self.tenant_id = tenant_id
        self.docs = DocumentRepo(factory)
        self.store = PgVectorStore(factory)
        self.embedder = embedder or HashingEmbedder(dim=EMBED_DIM, model_id=EMBED_MODEL)
        self._collections: dict[str, Any] = {}
        self._degraded: str | None = None
        self.aliases: dict[str, str] = {}          # معرّف خارجي → UUID داخلي
        self.reverse_aliases: dict[str, str] = {}   # UUID داخلي → معرّف خارجي

    # ------------------------------------------------------------------
    @property
    def degraded_reason(self) -> str | None:
        return self._degraded

    def load_aliases(self) -> None:
        """يقرأ معرّفات المستندات الخارجية المحفوظة سابقاً (عمود documents.external_id)."""
        try:
            with self.f.connection() as conn, conn.cursor() as cur:
                cur.execute("SELECT id, external_id FROM documents WHERE tenant_id = %s "
                            "AND external_id IS NOT NULL", (self.tenant_id,))
                for row in cur.fetchall():
                    self._bind_alias(row["external_id"], str(row["id"]))
        except Exception:  # noqa: BLE001 - العمود اختياري في قواعد قديمة
            self._degraded = (self._degraded or "") + " external_id column unavailable"

    def _spec(self, resource_tag: str, name_ar: str):
        from rag.pg_store import IndexSpec

        if resource_tag in self._collections:
            return self._collections[resource_tag]
        collection_id = self.docs.ensure_collection(
            tenant_id=self.tenant_id, name_ar=name_ar[:60], resource_tag=resource_tag,
            embedding_model_id=self.embedder.model_id, embedding_dim=self.embedder.dim,
            dept_id=None)
        spec = IndexSpec(collection_id=collection_id, embedding_model_id=self.embedder.model_id,
                         embedding_dim=self.embedder.dim)
        self._collections[resource_tag] = spec
        return spec

    # ------------------------- الكتابة (ingest) -------------------------
    def ingest(self, data: bytes, *, filename: str, tenant_id: str, document_id: str | None = None,
               mime_type: str = "", acl_tags: Iterable[str] = ()):
        """نفس توقيع ودلالات `ArabicRagPipeline.ingest` — بما فيها الحجر الصحي
        للمستندات بلا نص كافٍ (quarantined) بدل فهرسة مستند فارغ."""
        import hashlib

        from rag.chunker import chunk_document
        from rag.parsers import detect_mime, pick_parser
        from rag.pipeline import DocumentRecord, IngestionError
        from rag.arabic_normalize import index_text
        from rag.ports import Chunk

        tags = tuple(t for t in acl_tags if t)
        if not tags:
            raise IngestionError("acl_tags are required (fail-closed): document would be unreadable")
        if tenant_id != self.tenant_id:
            raise IngestionError("tenant mismatch in ingest")

        # العقد: documents.id UUID — المعرّفات الرمزية تُحوّل عبر تعيين ثابت
        doc_id = _as_uuid(document_id) or str(uuid.uuid4())   # UUID داخلي للعقد
        self._bind_alias(document_id, doc_id)
        if document_id:
            self._delete_document(doc_id)   # استبدال صريح: لا تصادم على المفتاح
        mime = detect_mime(filename, mime_type)
        sha = hashlib.sha256(data).hexdigest()
        spec = self._spec(tags[0], filename)
        try:
            parsed = _parse_any(data, filename, mime)
        except Exception as exc:  # noqa: BLE001
            return DocumentRecord(id=doc_id, filename=filename, mime_type=mime, sha256=sha,
                                  status="failed", error=str(exc))

        total_chars = sum(len(p.text) for p in parsed.pages)
        if total_chars == 0 or (parsed.pages and total_chars / len(parsed.pages) < 20):
            return DocumentRecord(id=doc_id, filename=filename, mime_type=mime, sha256=sha,
                                  status="quarantined",
                                  error="no extractable text (likely scanned document without OCR)")

        chunks = chunk_document(parsed, acl_tags=tags, embedding_model_id=self.embedder.model_id)
        if not chunks:
            return DocumentRecord(id=doc_id, filename=filename, mime_type=mime, sha256=sha,
                                  status="quarantined", error="chunking produced no chunks")

        doc_id = self.docs.create_document(
            doc_id=doc_id, tenant_id=self.tenant_id,
            collection_id=spec.collection_id, filename=filename,
            mime_type=mime, sha256=sha, pages=len(parsed.pages),
            pii_redacted=True)     # المعرّف الفعلي (قد يكون صفاً قائماً بنفس البصمة)
        self._bind_alias(document_id, doc_id)
        vectors = self.embedder.embed_documents([index_text(c.content) for c in chunks])
        rows = [Chunk(ordinal=c.ordinal, content=c.content, page=c.page,
                      section_path=c.section_path, acl_tags=tuple(tags),
                      embedding_model_id=self.embedder.model_id, embedding=v)
                for c, v in zip(chunks, vectors)]
        self.store.upsert(rows, tenant_id=self.tenant_id, document_id=doc_id,
                          filename=filename, collection=spec)
        self.docs.set_document_status(doc_id, "indexed")
        try:
            self.docs.set_external_id(doc_id, str(document_id)) if document_id else None
        except Exception:  # noqa: BLE001
            pass
        return DocumentRecord(id=doc_id, filename=filename, mime_type=mime, sha256=sha,
                              status="indexed", pages=len(parsed.pages), chunks=len(rows),
                              pii_redacted=True)

    # ---------------------- معرّفات خارجية ↔ UUID ----------------------
    def _bind_alias(self, external: str | None, internal: str) -> None:
        if external:
            self.aliases[str(external)] = internal
            self.reverse_aliases[internal] = str(external)

    def external_id(self, internal_or_external: str) -> str:
        """يُعيد المعرّف الخارجي (المفهوم للمستخدم/العقود) بدل UUID الداخلي."""
        return self.reverse_aliases.get(str(internal_or_external), str(internal_or_external))

    def map_hit(self, hit):
        hit.document_id = self.external_id(hit.document_id)
        return hit

    def _delete_document(self, doc_id: str) -> None:
        with self.f.transaction() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM chunks WHERE document_id = %s", (doc_id,))
            cur.execute("DELETE FROM documents WHERE id = %s", (doc_id,))

    # ------------------------- القراءة (search) -------------------------
    def search(self, query: str, *, ctx, policies, top_k: int = 8):
        from rag.acl import build_filter
        from rag.arabic_normalize import index_text
        from rag.pipeline import IngestionError

        acl = build_filter(ctx, policies)
        if not acl.allowed_tags:
            return []
        try:
            vector = self.embedder.embed_query(index_text(query))
        except Exception as exc:  # noqa: BLE001 - فشل المزوّد لا يكسر المحادثة
            self._degraded = f"embedding provider failed: {type(exc).__name__}"
            return []

        merged: list[Any] = []
        seen: set[str] = set()
        for tag in acl.allowed_tags:
            spec = self._collections.get(tag)
            if spec is None:
                continue
            if len(vector) != spec.embedding_dim:
                self._degraded = f"embedding dimension {len(vector)} != index {spec.embedding_dim}"
                continue
            for hit in self.store.search(query_vector=vector, query_text=index_text(query),
                                         acl=acl, top_k=top_k, index=spec,
                                         model_id=self.embedder.model_id):
                if hit.chunk_id not in seen:
                    seen.add(hit.chunk_id)
                    merged.append(self.map_hit(hit))
        merged.sort(key=lambda h: h.score, reverse=True)
        return merged[:top_k]


# ---------------------------------------------------------------------------
# 2) سجل التدقيق على PostgreSQL (سلسلة تجزئة + قفل استشاري داخل القاعدة)
# ---------------------------------------------------------------------------
class PgLedger:
    """واجهة مطابقة لـ `HashChainedLedger` لكن السلسلة محفوظة في `audit_log`."""

    def __init__(self, audit_repo) -> None:
        self.repo = audit_repo

    def append(self, **fields: Any) -> dict[str, Any]:
        outcome = self.repo.append_with_retry(
            action=fields.get("action", "event"),
            tenant_id=_as_uuid(fields.get("tenant_id")),
            user_id=_as_uuid(fields.get("user_id")),
            provider_id=_as_uuid(fields.get("provider_id")),
            model_name=fields.get("model_name"),
            sovereignty_tier=_tier_value(fields.get("sovereignty_tier")),
            doc_ids=list(fields.get("doc_ids") or ()),
            cost_egp=float(fields.get("cost_egp") or 0.0),
            payload_digest=fields.get("payload_digest") or "")
        return {"seq": outcome.seq, "prev_hash": outcome.prev_hash,
                "entry_hash": outcome.entry_hash, **fields}

    def verify(self, tenant_id: str | None = None) -> tuple[bool, int, int | None]:
        """نفس توقيع `HashChainedLedger.verify`: (valid, entries_checked, first_broken_seq)."""
        report = self.repo.verify(tenant_id=tenant_id)
        return report["valid"], report["entries_checked"], report["first_broken_seq"]

    def verify_all(self) -> dict[str, Any]:
        return self.repo.verify_all_tenants()

    def to_rows(self, limit: int = 500) -> list[dict[str, Any]]:
        rows = self.repo.entries(tenant_id=None, limit=limit)
        return [dict(r) for r in rows]


def _as_uuid(value: Any) -> str | None:
    """أعمدة المعرّفات في العقد UUID: نحوّل أي معرّف رمزي (prov-0001/u-hr) إلى uuid5 ثابت.

    التطابق محفوظ (نفس المدخل ⇒ نفس UUID)، ولا تُفقد قابلية التتبع في التدقيق.
    """
    if value in (None, ""):
        return None
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"sovereign:{value}"))


def _parse_any(data: bytes, filename: str, mime: str):
    """يستخدم معالج CPU الموحّد (WP-7) للصيغ المكتبية، ويعود للمحلل القديم للنص.

    لماذا؟ `pick_parser` القديم يتعامل مع PDF/صور فقط؛ فتح DOCX/XLSX/CSV كان
    يُنتج مستنداً فارغاً. المعالج الجديد يغلّف كل الصيغ ويرفض المشفّر بوضوح.
    """
    from rag.ports import ParsedDocument, ParsedPage

    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext in {"txt", "md"}:
        from rag.parsers import pick_parser
        return pick_parser(filename, mime).parse(data, filename, mime)
    from rag.ingest_api import IngestRejected, extract

    try:
        out = extract(data, filename, mime_type=mime)
    except IngestRejected:
        raise
    pages = max(out.pages or 1, 1)
    per = max(len(out.text) // pages, 1)
    page_objs = [ParsedPage(page=i + 1, text=out.text[i * per:(i + 1) * per])
                 for i in range(pages)]
    return ParsedDocument(pages=page_objs, mime_type=mime or "application/octet-stream",
                          ocr_used=False, warnings=list(out.warnings))


def _tier_value(tier: Any) -> str | None:
    if tier is None:
        return None
    return str(getattr(tier, "label", getattr(tier, "value", tier)))


# ---------------------------------------------------------------------------
# 3) التهيئة
# ---------------------------------------------------------------------------
class PgBoot:
    """يُهيّئ الاتصال والمستأجر والمسارات. يعيد `None` إن لم تتوفر قاعدة (تطوير)."""

    def __init__(self, dsn: str, *, tenant_slug: str, tenant_name_ar: str,
                 existing_tenant_id: str | None = None) -> None:
        from db.connection import PoolFactory, ensure_tenant
        from db.audit_repo import AuditRepo

        self.dsn = dsn
        self.factory = PoolFactory(dsn, min_size=1, max_size=5)
        # نشرك معرّفاً ثابتاً (مثل seed.sql) كي تتطابق المستندات والسجلات
        self.tenant_id = existing_tenant_id or str(uuid.uuid5(uuid.NAMESPACE_DNS, tenant_slug))
        ensure_tenant(self.factory, self.tenant_id, slug=tenant_slug, name_ar=tenant_name_ar,
                      max_tier="egypt_sovereign")
        self.rag = PgRag(self.factory, tenant_id=self.tenant_id)
        self.rag.load_aliases()
        self.ledger = PgLedger(AuditRepo(self.factory))


def boot_pg(*, tenant_slug: str, tenant_name_ar: str,
            existing_tenant_id: str | None = None) -> PgBoot | None:
    """محاولة واحدة للاتصال. في الإنتاج: أي فشل = استثناء (fail-closed)."""
    dsn = os.getenv("DATABASE_DSN", DEFAULT_DSN)
    try:
        return PgBoot(dsn, tenant_slug=tenant_slug, tenant_name_ar=tenant_name_ar,
                      existing_tenant_id=existing_tenant_id)
    except Exception as exc:  # noqa: BLE001
        if _fail_closed():
            raise RuntimeError(f"PostgreSQL is required in production: {exc}") from exc
        return None
