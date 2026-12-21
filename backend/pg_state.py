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

قاعدة الفشل: PostgreSQL مطلوب في جميع البيئات؛ فشل الاتصال أو غياب DSN يمنع
الإقلاع. لا يوجد تخزين بديل في الذاكرة لمسارات التشغيل.
"""
from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any, Iterable, Sequence

EMBED_MODEL = os.getenv("EMBEDDING_MODEL", os.getenv("SOVEREIGNEG_EMBED_MODEL", "embeddinggemma-300m"))
EMBED_DIM = int(os.getenv("EMBEDDING_DIM", "768"))


def _fail_closed() -> bool:
    return (os.getenv("APP_ENV") or "development").lower() == "production"


# ---------------------------------------------------------------------------
# 1) الاسترجاع على PostgreSQL
# ---------------------------------------------------------------------------
class PgRag:
    """واجهة مطابقة لـ `ArabicRagPipeline` لكن التخزين في PostgreSQL + pgvector."""

    def __init__(self, factory, *, tenant_id: str, embedder=None, ocr=None, reranker=None) -> None:
        from db.repositories import DocumentRepo
        from rag.pg_store import PgVectorStore

        self.f = factory
        self.tenant_id = tenant_id
        self.docs = DocumentRepo(factory)
        self.store = PgVectorStore(factory)
        self.embedder = embedder
        self.ocr = ocr
        self.reranker = reranker
        self._collections: dict[str, Any] = {}
        self._degraded: str | None = None
        self.aliases: dict[tuple[str, str], str] = {}
        self.reverse_aliases: dict[tuple[str, str], str] = {}

    # ------------------------------------------------------------------
    @property
    def degraded_reason(self) -> str | None:
        return self._degraded

    def load_aliases(self, tenant_id: str | None = None) -> None:
        """يحمّل المعرّفات الخارجية مع نطاق المستأجر؛ لا تُشارك الخرائط بين المستأجرين."""
        try:
            with self.f.connection() as conn, conn.cursor() as cur:
                if tenant_id is None:
                    cur.execute("SELECT id, external_id, tenant_id FROM documents "
                                "WHERE external_id IS NOT NULL")
                else:
                    cur.execute("SELECT id, external_id, tenant_id FROM documents "
                                "WHERE tenant_id = %s AND external_id IS NOT NULL", (tenant_id,))
                for row in cur.fetchall():
                    self._bind_alias(row["external_id"], str(row["id"]), str(row["tenant_id"]))
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError("required documents.external_id migration is missing") from exc

    def load_collections(self, tenant_id: str | None = None) -> None:
        """يحمّل المجموعات لكل مستأجر مع رفض أي بُعد غير مدعوم أو فهرس ملتبس."""
        from rag.pg_store import EmbeddingModelMismatch, IndexSpec

        try:
            with self.f.connection() as conn, conn.cursor() as cur:
                if tenant_id is None:
                    cur.execute("SELECT id, tenant_id, resource_tag, embedding_model_id, embedding_dim "
                                "FROM collections ORDER BY created_at ASC")
                else:
                    cur.execute("SELECT id, tenant_id, resource_tag, embedding_model_id, embedding_dim "
                                "FROM collections WHERE tenant_id = %s ORDER BY created_at ASC",
                                (tenant_id,))
                for row in cur.fetchall():
                    dim = int(row["embedding_dim"])
                    if dim not in IndexSpec.SUPPORTED_DIMS:
                        raise EmbeddingModelMismatch(
                            f"unsupported collection dimension {dim}",
                            expected=(row["embedding_model_id"], EMBED_DIM),
                            got=(row["embedding_model_id"], dim))
                    key = self._collection_key(str(row["tenant_id"]), row["resource_tag"])
                    spec = IndexSpec(collection_id=str(row["id"]),
                                     embedding_model_id=row["embedding_model_id"],
                                     embedding_dim=dim)
                    prior = self._collections.get(key)
                    if prior is not None and (prior.embedding_model_id, prior.embedding_dim) != (
                            spec.embedding_model_id, spec.embedding_dim):
                        raise EmbeddingModelMismatch(
                            f"multiple embedding indexes found for {row['resource_tag']!r}",
                            expected=(prior.embedding_model_id, prior.embedding_dim),
                            got=(spec.embedding_model_id, spec.embedding_dim))
                    self._collections[key] = spec
                    if str(row["tenant_id"]) == self.tenant_id:
                        self._collections[row["resource_tag"]] = spec
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError("failed to load PostgreSQL collection metadata") from exc

    @staticmethod
    def _collection_key(tenant_id: str, resource_tag: str) -> str:
        return f"{tenant_id}:{resource_tag}"

    def _require_embedder(self):
        if self.embedder is None:
            raise RuntimeError("a real Gateway-backed embedding provider is required")
        return self.embedder

    def _spec(self, resource_tag: str, name_ar: str, tenant_id: str):
        from rag.pg_store import IndexSpec

        embedder = self._require_embedder()
        key = self._collection_key(tenant_id, resource_tag)
        existing = self._collections.get(key)
        if existing is None and tenant_id == self.tenant_id:
            existing = self._collections.get(resource_tag)
        if existing is not None:
            existing.assert_matches(embedder.model_id, embedder.dim)
            return existing
        collection_id = self.docs.ensure_collection(
            tenant_id=tenant_id, name_ar=name_ar[:60], resource_tag=resource_tag,
            embedding_model_id=embedder.model_id, embedding_dim=embedder.dim,
            dept_id=None)
        spec = IndexSpec(collection_id=collection_id, embedding_model_id=embedder.model_id,
                         embedding_dim=embedder.dim)
        self._collections[key] = spec
        if tenant_id == self.tenant_id:
            self._collections[resource_tag] = spec
        return spec

    # ------------------------- الكتابة (ingest) -------------------------
    def ingest(self, data: bytes, *, filename: str, tenant_id: str, document_id: str | None = None,
               mime_type: str = "", acl_tags: Iterable[str] = (), parsed_doc=None):
        """نفس توقيع ودلالات `ArabicRagPipeline.ingest` — يعيد استخدام `parsed_doc` دون إعادة تحليل."""
        import hashlib

        from rag.chunker import chunk_document
        from rag.parsers import detect_mime
        from rag.pipeline import DocumentRecord, IngestionError
        from rag.arabic_normalize import embedding_text, strip_control_chars
        from rag.ports import Chunk

        tags = tuple(t for t in acl_tags if t)
        embedder = self._require_embedder()
        if not tags:
            raise IngestionError("acl_tags are required (fail-closed): document would be unreadable")
        # العقد: UUID داخلي مشتق من المستأجر والمعرّف الخارجي، لتجنّب التصادم بين المستأجرين.
        doc_id = _as_uuid(document_id, tenant_id) or str(uuid.uuid4())
        self._bind_alias(document_id, doc_id, tenant_id)
        if document_id:
            self._delete_document(doc_id, tenant_id)
        mime = detect_mime(filename, mime_type)
        sha = hashlib.sha256(data).hexdigest()
        spec = self._spec(tags[0], filename, tenant_id)
        if parsed_doc is not None:
            parsed = parsed_doc
        else:
            try:
                parsed = _parse_any(data, filename, mime, ocr=self.ocr, tenant_id=tenant_id)
            except Exception as exc:  # noqa: BLE001
                return DocumentRecord(id=doc_id, filename=filename, mime_type=mime, sha256=sha,
                                      status="failed", error=str(exc))

        warnings = list(parsed.warnings or [])
        ocr_used = bool(getattr(parsed, "ocr_used", False))
        ocr_confidence = getattr(parsed, "ocr_confidence", None)
        ocr_engine = getattr(parsed, "ocr_engine", None)

        total_chars = sum(len(p.text) for p in parsed.pages)
        if total_chars == 0 or (parsed.pages and total_chars / len(parsed.pages) < 20):
            return DocumentRecord(
                id=doc_id, filename=filename, mime_type=mime, sha256=sha,
                status="quarantined", pages=len(parsed.pages),
                ocr_used=ocr_used, ocr_confidence=ocr_confidence, ocr_engine=ocr_engine,
                warnings=warnings,
                error="؛ ".join(warnings) if warnings else "no extractable text (likely scanned document without OCR)",
            )

        from agents.pii import redact_for_llm
        for page in parsed.pages:
            page.text = redact_for_llm(strip_control_chars(page.text or ""))
            if page.section_path:
                page.section_path = strip_control_chars(page.section_path)

        chunks = chunk_document(parsed, acl_tags=tags, embedding_model_id=embedder.model_id)
        if not chunks:
            return DocumentRecord(
                id=doc_id, filename=filename, mime_type=mime, sha256=sha,
                status="quarantined", pages=len(parsed.pages),
                ocr_used=ocr_used, ocr_confidence=ocr_confidence, ocr_engine=ocr_engine,
                warnings=warnings, error="chunking produced no chunks",
            )

        vectors = embedder.embed_documents(
            [embedding_text(c.content) for c in chunks], tenant_id=tenant_id)
        if len(vectors) != len(chunks):
            raise RuntimeError(
                f"embedding provider returned {len(vectors)} vectors for {len(chunks)} chunks")
        doc_id = str(self.docs.create_document(
            doc_id=doc_id, tenant_id=tenant_id,
            collection_id=spec.collection_id, filename=filename,
            mime_type=mime, sha256=sha, pages=len(parsed.pages),
            pii_redacted=True))     # المعرّف الفعلي (قد يكون صفاً قائماً بنفس البصمة)
        self._bind_alias(document_id, doc_id, tenant_id)
        rows = [Chunk(ordinal=c.ordinal, content=c.content, page=c.page,
                      section_path=c.section_path, acl_tags=tuple(tags),
                      embedding_model_id=embedder.model_id, embedding=v)
                for c, v in zip(chunks, vectors, strict=True)]
        try:
            self.store.upsert(rows, tenant_id=tenant_id, document_id=doc_id,
                              filename=filename, collection=spec)
            if document_id:
                self.docs.set_external_id(doc_id, str(document_id), tenant_id=tenant_id)
            if hasattr(self.docs, "update_ocr_meta"):
                self.docs.update_ocr_meta(
                    doc_id, tenant_id=tenant_id,
                    ocr_used=ocr_used, ocr_confidence=ocr_confidence,
                    ocr_engine=ocr_engine, quality_warnings=warnings,
                )
            self.docs.set_document_status(doc_id, "indexed")
        except Exception as exc:
            self.docs.set_document_status(doc_id, "failed", f"{type(exc).__name__}: {exc}")
            raise
        return DocumentRecord(
            id=doc_id, filename=filename, mime_type=mime, sha256=sha,
            status="indexed", pages=len(parsed.pages), chunks=len(rows),
            ocr_used=ocr_used, ocr_confidence=ocr_confidence, ocr_engine=ocr_engine,
            pii_redacted=True, warnings=warnings,
        )

    # ---------------------- معرّفات خارجية ↔ UUID ----------------------
    def _bind_alias(self, external: str | None, internal: str, tenant_id: str) -> None:
        if external:
            key = (tenant_id, str(external))
            self.aliases[key] = internal
            self.reverse_aliases[(tenant_id, internal)] = str(external)

    def internal_id(self, external_or_internal: str, tenant_id: str) -> str:
        return self.aliases.get((tenant_id, str(external_or_internal)), str(external_or_internal))

    def external_id(self, internal_or_external: str, tenant_id: str | None = None) -> str:
        tenant = tenant_id or self.tenant_id
        return self.reverse_aliases.get((tenant, str(internal_or_external)), str(internal_or_external))

    def map_hit(self, hit, tenant_id: str):
        hit.document_id = self.external_id(hit.document_id, tenant_id)
        return hit

    def _delete_document(self, doc_id: str, tenant_id: str) -> None:
        with self.f.transaction() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM documents WHERE id = %s AND tenant_id = %s", (doc_id, tenant_id))

    def list_authorized_documents(self, *, ctx, policies) -> list[dict[str, Any]]:
        """Metadata-only active document inventory filtered by tenant + Pre-Retrieval ACL."""
        from rag.acl import build_filter
        from rag.arabic_normalize import strip_control_chars

        acl = build_filter(ctx, policies)
        if not acl.allowed_tags:
            return []
        rows = self.docs.list_accessible_documents(
            tenant_id=acl.tenant_id, allowed_tags=acl.allowed_tags,
        )
        out: list[dict[str, Any]] = []
        for row in rows:
            raw_id = row.get("id")
            out.append({
                "id": self.external_id(str(raw_id), acl.tenant_id) if raw_id is not None else "",
                "filename": strip_control_chars(str(row.get("filename") or "")),
                "mime_type": row.get("mime_type"),
                "pages": row.get("pages"),
                "status": row.get("status"),
                "lifecycle": row.get("lifecycle"),
                "effective_date": str(row["effective_date"]) if row.get("effective_date") else None,
                "chunks": int(row.get("chunks") or 0),
                "acl_tags": list(row.get("acl_tags") or ()),
            })
        return out

    # ------------------------- القراءة (search) -------------------------
    def search(self, query: str, *, ctx, policies, top_k: int = 8, use_rerank: bool | None = None):
        from rag.acl import build_filter
        from rag.arabic_normalize import embedding_text

        acl = build_filter(ctx, policies)
        if not acl.allowed_tags:
            return []
        embedder = self._require_embedder()
        self.load_collections(acl.tenant_id)
        prefix = f"{acl.tenant_id}:"
        all_specs = {spec.collection_id: spec for key, spec in self._collections.items()
                     if key.startswith(prefix)}
        candidate_specs = []
        for spec in all_specs.values():
            if not self.store.has_acl_visible_chunks(acl=acl, index=spec):
                continue
            spec.assert_matches(embedder.model_id, embedder.dim)
            if self.store.has_searchable_chunks(acl=acl, index=spec, model_id=embedder.model_id):
                candidate_specs.append(spec)
        if not candidate_specs:
            return []

        try:
            vector = embedder.embed_query(embedding_text(query), tenant_id=acl.tenant_id)
        except Exception as exc:  # noqa: BLE001
            self._degraded = f"embedding provider failed: {type(exc).__name__}"
            raise RuntimeError(f"تعذّر إنشاء تضمين حقيقي للسؤال: {type(exc).__name__}") from exc

        do_rerank = self.reranker is not None if use_rerank is None else (use_rerank and self.reranker is not None)
        candidate_k = max(top_k * 3, top_k) if do_rerank else top_k

        merged: list[Any] = []
        seen: set[str] = set()
        for spec in candidate_specs:
            if len(vector) != spec.embedding_dim:
                from rag.pg_store import EmbeddingModelMismatch
                raise EmbeddingModelMismatch(
                    f"embedding dimension {len(vector)} != index {spec.embedding_dim}",
                    expected=(spec.embedding_model_id, spec.embedding_dim),
                    got=(embedder.model_id, len(vector)))
            for hit in self.store.search(query_vector=vector, query_text=query,
                                         acl=acl, top_k=candidate_k, index=spec,
                                         model_id=embedder.model_id):
                if hit.chunk_id not in seen:
                    seen.add(hit.chunk_id)
                    merged.append(self.map_hit(hit, acl.tenant_id))
        merged.sort(key=lambda h: h.score, reverse=True)
        if do_rerank and self.reranker is not None and merged:
            try:
                scores = self.reranker.rerank(
                    query, [h.snippet for h in merged], tenant_id=acl.tenant_id
                )
            except TypeError:
                scores = self.reranker.rerank(query, [h.snippet for h in merged])
            if scores is not None and len(scores) == len(merged):
                for hit, score in zip(merged, scores):
                    hit.rerank_score = float(score)
                merged.sort(key=lambda h: h.rerank_score if h.rerank_score is not None else 0.0, reverse=True)
        return merged[:top_k]


# ---------------------------------------------------------------------------
# 2) سجل التدقيق على PostgreSQL (سلسلة تجزئة + قفل استشاري داخل القاعدة)
# ---------------------------------------------------------------------------
class PgLedger:
    """واجهة مطابقة لـ `HashChainedLedger` لكن السلسلة محفوظة في `audit_log`."""

    def __init__(self, audit_repo) -> None:
        self.repo = audit_repo

    def append(self, **fields: Any) -> dict[str, Any]:
        tenant_id = _as_uuid(fields.get("tenant_id"))
        outcome = self.repo.append_with_retry(
            action=fields.get("action", "event"),
            tenant_id=tenant_id,
            user_id=_as_uuid(fields.get("user_id"), tenant_id),
            provider_id=_as_uuid(fields.get("provider_id")),
            model_name=fields.get("model_name"),
            sovereignty_tier=_tier_value(fields.get("sovereignty_tier")),
            doc_ids=[_as_uuid(doc_id, tenant_id) for doc_id in (fields.get("doc_ids") or ())],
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

    def to_rows(self, limit: int = 500, *, tenant_id: str | None = None) -> list[dict[str, Any]]:
        rows = self.repo.entries(tenant_id=tenant_id, limit=limit)
        return [dict(r) for r in rows]


def _as_uuid(value: Any, tenant_id: str | None = None) -> str | None:
    """يحافظ على UUID الحقيقي ويحوّل المعرّفات غير UUID إلى مساحة المستأجر."""
    if value in (None, ""):
        return None
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        if tenant_id is None:
            raise ValueError(f"identifier must be a UUID: {value!r}") from None
        namespace = uuid.uuid5(uuid.NAMESPACE_URL, f"sovereign-tenant:{tenant_id}")
        return str(uuid.uuid5(namespace, str(value)))


def _parse_any(data: bytes, filename: str, mime: str, *, ocr=None, tenant_id: str | None = None):
    """محلل موحّد يحفظ أرقام الصفحات وأوراق العمل والترميز العربي ويدعم OCR لـ PDF المصوّر."""
    import io

    from rag.ingest_api import IngestRejected, _assert_pdf_header, extract, extracted_to_parsed

    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext == "pdf":
        from pypdf import PdfReader
        from pypdf.errors import FileNotDecryptedError
        from rag.parsers import TextPdfParser

        _assert_pdf_header(data)
        try:
            reader = PdfReader(io.BytesIO(data))
            if reader.is_encrypted and reader.decrypt("") == 0:
                raise IngestRejected("ملف PDF مشفّر بكلمة مرور — أزل الحماية ثم أعد الرفع")
        except IngestRejected:
            raise
        except FileNotDecryptedError as exc:
            raise IngestRejected("ملف PDF مشفّر بكلمة مرور — أزل الحماية ثم أعد الرفع") from exc
        except Exception as exc:  # noqa: BLE001
            raise IngestRejected(f"تعذّر قراءة PDF: {type(exc).__name__}") from exc
        return TextPdfParser(ocr=ocr).parse(data, filename, mime, tenant_id=tenant_id)

    out = extract(data, filename, mime_type=mime, ocr=ocr, tenant_id=tenant_id)
    return extracted_to_parsed(out, mime_type=mime)


def _tier_value(tier: Any) -> str | None:
    if tier is None:
        return None
    return str(getattr(tier, "label", getattr(tier, "value", tier)))


# ---------------------------------------------------------------------------
# 3) التهيئة
# ---------------------------------------------------------------------------
def _apply_migrations(factory) -> None:
    """يشغّل migrations متكررة وآمنة قبل تحميل أي مستودع يحتاج أعمدتها."""
    candidates = (
        Path(__file__).resolve().parent / "infra" / "migrations",
        Path(__file__).resolve().parents[1] / "infra" / "migrations",
    )
    migration_dir = next(
        (path for path in candidates if path.is_dir() and any(path.glob("*.sql"))),
        None,
    )
    if migration_dir is None:
        raise RuntimeError("required infra/migrations directory with SQL files is missing")
    migrations = sorted(migration_dir.glob("*.sql"))
    with factory.transaction() as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("wosol:schema:migrations",))
        for migration in migrations:
            cur.execute(migration.read_text(encoding="utf-8"), prepare=False)


class PgBoot:
    """يهيّئ اتصال PostgreSQL والمستأجر والمستودعات المطلوبة للتشغيل."""

    def __init__(self, dsn: str, *, tenant_slug: str, tenant_name_ar: str,
                 existing_tenant_id: str | None = None, create_tenant: bool = False) -> None:
        from db.connection import PoolFactory, ensure_tenant
        from db.audit_repo import AuditRepo
        from db.repositories import AclPolicyRepo, ConversationRepo, HitlRepo, ProviderRepo

        self.dsn = dsn
        self.factory = PoolFactory(dsn, min_size=1, max_size=5)
        _apply_migrations(self.factory)
        # نشترط معرّف المستأجر الثابت من البيئة/وضع العرض المحلي.
        if existing_tenant_id is None:
            raise RuntimeError("an explicit tenant UUID is required")
        self.tenant_id = str(uuid.UUID(existing_tenant_id))
        if create_tenant:
            ensure_tenant(self.factory, self.tenant_id, slug=tenant_slug, name_ar=tenant_name_ar,
                          max_tier="egypt_sovereign")
        else:
            with self.factory.connection() as conn, conn.cursor() as cur:
                cur.execute("SELECT id FROM tenants WHERE id = %s", (self.tenant_id,))
                if cur.fetchone() is None:
                    raise RuntimeError("DEFAULT_TENANT_ID does not exist in PostgreSQL")
        self.rag = PgRag(self.factory, tenant_id=self.tenant_id)
        self.rag.load_collections()
        self.rag.load_aliases()
        self.ledger = PgLedger(AuditRepo(self.factory))
        self.providers = ProviderRepo(self.factory)
        self.hitl = HitlRepo(self.factory)
        self.conversations = ConversationRepo(self.factory)
        self.acl_policies = AclPolicyRepo(self.factory)


def boot_pg(*, tenant_slug: str, tenant_name_ar: str,
            existing_tenant_id: str | None = None, create_tenant: bool = False) -> PgBoot:
    """محاولة واحدة للاتصال. في الإنتاج: أي فشل = استثناء (fail-closed)."""
    dsn = os.getenv("DATABASE_DSN") or os.getenv("DB_DSN")
    if not dsn:
        raise RuntimeError("DATABASE_DSN or DB_DSN is required; memory storage is disabled")
    try:
        return PgBoot(dsn, tenant_slug=tenant_slug, tenant_name_ar=tenant_name_ar,
                      existing_tenant_id=existing_tenant_id, create_tenant=create_tenant)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"PostgreSQL is required; startup refused: {type(exc).__name__}") from exc
