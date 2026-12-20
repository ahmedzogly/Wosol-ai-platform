"""
backend/rag/pipeline.py  ·  Agent 03
====================================
خط الأنابيب الكامل: رفع → استخراج → (تصنيف PII) → تجزئة → تضمين → فهرسة → بحث هجين + rerank.

هذه هي الوحدة التي يستدعيها الـ API:
  pipeline.ingest(...)   →  Document (pending/processing/indexed/quarantined)
  pipeline.search(...)   →  list[ScoredChunk] بفلتر ACL ملزم
"""
from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from typing import Sequence

from .acl import AclContext, AclFilter, build_filter
from .arabic_normalize import index_text, normalize_query, tokenize
from .chunker import chunk_document
from .parsers import ParserUnavailable, detect_mime, pick_parser
from .ports import (
    Chunk,
    Embedder,
    InMemoryVectorStore,
    Reranker,
    ScoredChunk,
    VectorStore,
)


class IngestionError(RuntimeError):
    pass


@dataclass
class DocumentRecord:
    id: str
    filename: str
    mime_type: str
    sha256: str
    status: str = "pending"
    pages: int = 0
    chunks: int = 0
    ocr_used: bool = False
    ocr_confidence: float | None = None
    ocr_engine: str | None = None
    pii_redacted: bool = False
    warnings: list[str] = field(default_factory=list)
    error: str | None = None


class ArabicRagPipeline:
    def __init__(
        self,
        *,
        collection_tag: str,
        embedder: Embedder,
        store: VectorStore | None = None,
        reranker: Reranker | None = None,
        ocr=None,
        redact=None,
    ) -> None:
        self.collection_tag = collection_tag
        self.embedder = embedder
        self.store = store or InMemoryVectorStore()
        self.reranker = reranker
        self.ocr = ocr
        self.redact = redact          # دالة اختيارية من Agent 04 لإخفاء PII قبل الفهرسة

    # ---------------------------------------------------------------- ingest
    def ingest(
        self,
        data: bytes,
        *,
        filename: str,
        tenant_id: str,
        document_id: str | None = None,
        mime_type: str = "",
        acl_tags: Sequence[str] | None = None,
        min_chars_per_page_ratio: float = 0.0,
    ) -> DocumentRecord:
        document_id = document_id or str(uuid.uuid4())
        mime = detect_mime(filename, mime_type)
        sha = hashlib.sha256(data).hexdigest()
        rec = DocumentRecord(id=document_id, filename=filename, mime_type=mime, sha256=sha)
        # fail-closed: بلا وسوم صريحة وبلا وسم مجموعة ⇒ لا فهرسة إطلاقاً
        explicit = [t for t in (acl_tags or []) if t]
        tags = tuple(explicit) if explicit else tuple([self.collection_tag] if self.collection_tag else [])
        if not tags:
            raise IngestionError("acl_tags are required (fail-closed): document would be unreadable")

        rec.status = "processing"
        parser = pick_parser(filename, mime, ocr=self.ocr)
        try:
            try:
                parsed = parser.parse(data, filename, mime, tenant_id=tenant_id)
            except TypeError:
                parsed = parser.parse(data, filename, mime)
        except (ParserUnavailable, Exception) as exc:  # noqa: BLE001
            rec.status = "failed"
            rec.error = str(exc)
            return rec

        rec.pages = len(parsed.pages)
        rec.ocr_used = parsed.ocr_used
        rec.ocr_confidence = getattr(parsed, "ocr_confidence", None)
        rec.ocr_engine = getattr(parsed, "ocr_engine", None)
        rec.warnings = list(parsed.warnings or [])

        # فحص الجودة: مستند بلا نص كافٍ لا يُفهرس (quarantined) بدل إنتاج إجابات تخمينية
        total_chars = sum(len(p.text) for p in parsed.pages)
        if total_chars == 0 or (rec.pages and total_chars / rec.pages < 20):
            rec.status = "quarantined"
            rec.error = "no extractable text (likely scanned document without OCR backend)"
            return rec

        if self.redact is not None:
            for page in parsed.pages:
                page.text, _hits = self.redact(page.text)
            rec.pii_redacted = True

        chunks = chunk_document(
            parsed,
            acl_tags=tags,
            embedding_model_id=self.embedder.model_id,
        )
        if not chunks:
            rec.status = "quarantined"
            rec.error = "chunking produced no chunks"
            return rec

        # التضمين على النص المُطبَّع (نفس مساحة الاستعلام) — النص الأصلي يبقى للعرض
        vectors = self.embedder.embed_documents([index_text(c.content) for c in chunks])
        if any(len(v) != self.embedder.dim for v in vectors):
            rec.status = "failed"
            rec.error = "embedding dimension mismatch"
            return rec
        for c, v in zip(chunks, vectors):
            c.embedding = v

        n = self.store.upsert(chunks, tenant_id=tenant_id, document_id=document_id, filename=filename)
        rec.chunks = n
        rec.status = "indexed"
        return rec

    # ---------------------------------------------------------------- search
    def search(
        self,
        query: str,
        *,
        ctx: AclContext,
        policies,
        top_k: int = 8,
        use_rerank: bool | None = None,
        min_score: float = 0.0,
    ) -> list[ScoredChunk]:
        if not query or len(query.strip()) < 2:
            return []
        acl: AclFilter = build_filter(ctx, policies)
        if not acl.allowed_tags:
            return []                      # fail-closed

        q_norm = normalize_query(query)
        q_vec = self.embedder.embed_query(q_norm)
        hits = self.store.search(
            query_vector=q_vec,
            query_text=" ".join(tokenize(query)),
            acl=acl,
            top_k=max(top_k * 3, top_k),
        )
        hits = [h for h in hits if h.score >= min_score]

        do_rerank = self.reranker is not None if use_rerank is None else use_rerank
        if do_rerank and self.reranker and hits:
            scores = self.reranker.rerank(query, [h.snippet for h in hits])
            if scores is not None:
                for h, s in zip(hits, scores):
                    h.rerank_score = s
                hits.sort(key=lambda h: h.rerank_score or 0.0, reverse=True)

        return hits[:top_k]

    # ------------------------------------------------------------ helpers
    def index_stats(self, tenant_id: str) -> dict:
        rows = [r for r in getattr(self.store, "rows", []) if r["tenant_id"] == tenant_id]
        return {
            "chunks": len(rows),
            "tags": sorted({t for r in rows for t in r["acl_tags"]}),
            "embedding_model_id": self.embedder.model_id,
            "embedding_dim": self.embedder.dim,
        }
