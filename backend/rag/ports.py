"""
backend/rag/ports.py  ·  Agent 03
=================================
واجهات (Ports) لكل مكوّن ثقيل: OCR، Embedder، VectorStore، Reranker.

الفائدة:
  1) الاختبار بلا GPU ولا شبكة (Fakes).
  2) إبقاء النظام "model-agnostic" — تنفيذ جديد = ملف جديد بنفس الواجهة.
  3) كل تنفيذ حقيقي (Docling/Paddle/Falcon/vLLM/BGE) يُحمَّل بشكل lazy
     حتى لا يتعطّل اختبار الوحدة لغياب مكتبة.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from typing import Protocol, Sequence

from .acl import AclFilter


# ------------------------------------------------------------------ نموذج
@dataclass
class ParsedPage:
    page: int
    text: str
    tables: list[list[list[str]]] | None = None
    is_ocr: bool = False
    confidence: float | None = None
    section_path: str | None = None
    location_meta: dict[str, object] | None = None


@dataclass
class ParsedDocument:
    pages: list[ParsedPage]
    mime_type: str
    ocr_used: bool = False
    warnings: list[str] | None = None
    ocr_confidence: float | None = None
    ocr_engine: str | None = None

    @property
    def full_text(self) -> str:
        return "\n\n".join(p.text for p in self.pages)


@dataclass
class Chunk:
    ordinal: int
    content: str
    page: int | None
    section_path: str | None
    acl_tags: tuple[str, ...]
    embedding_model_id: str
    embedding: list[float] | None = None

    def searchable_text(self) -> str:
        return self.content


# --------------------------------------------------------------- البروتوكولات
class DocumentParser(Protocol):
    """Docling / PaddleOCR / Falcon-OCR — أي تنفيذ يتبع هذه الواجهة."""

    name: str

    def parse(self, data: bytes, filename: str, mime_type: str) -> ParsedDocument: ...


class Embedder(Protocol):
    model_id: str
    dim: int

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class Reranker(Protocol):
    model_id: str

    def rerank(self, query: str, candidates: Sequence[str]) -> list[float]: ...


class VectorStore(Protocol):
    """Qdrant أو pgvector — نفس الواجهة، والفلتر ملزم في التوقيع نفسه."""

    def upsert(self, chunks: Sequence[Chunk], *, tenant_id: str, document_id: str,
               filename: str = "") -> int: ...

    def search(
        self,
        *,
        query_vector: Sequence[float],
        query_text: str,
        acl: AclFilter,
        top_k: int = 8,
    ) -> list["ScoredChunk"]: ...


@dataclass
class ScoredChunk:
    chunk_id: str
    document_id: str
    filename: str
    page: int | None
    section_path: str | None
    snippet: str
    dense_score: float = 0.0
    sparse_score: float = 0.0
    rerank_score: float | None = None
    acl_tags: tuple[str, ...] = ()

    @property
    def score(self) -> float:
        """الدرجة النهائية = دمج مرجّح (0.65 متجهي / 0.35 نصي) — نفس أوزان pg_store."""
        if self.rerank_score is not None:
            return self.rerank_score
        return 0.65 * self.dense_score + 0.35 * self.sparse_score


# ------------------------------------------------------------------ Fakes
class HashingEmbedder:
    """بديل حتمي للتضمين: bag-of-tokens مُسقَط على بُعد ثابت.

    ليس دقيقاً دلالياً، لكنه يُجري مسار الاسترجاع كاملاً في الاختبارات
    ويُثبت أن فلتر الـ ACL يعمل (وهو ما نختبره فعلاً).
    """

    def __init__(self, dim: int = 64, model_id: str = "fake-hashing-v1") -> None:
        self.dim = dim
        self.model_id = model_id

    def _vec(self, text: str) -> list[float]:
        text = _stem_text(text)
        v = [0.0] * self.dim
        for token in text.split():
            h = int(hashlib.sha256(token.encode("utf-8")).hexdigest()[:8], 16)
            v[h % self.dim] += 1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


class InMemoryVectorStore:
    """متجر متجهي في الذاكرة يطبّق فلتر ACL **قبل** الترتيب (مثل Qdrant).
    الواجهة مطابقة لما سيُستخدم في الإنتاج."""

    def __init__(self) -> None:
        self.rows: list[dict] = []

    def upsert(self, chunks: Sequence[Chunk], *, tenant_id: str, document_id: str,
               filename: str = "") -> int:
        from .arabic_normalize import index_text
        for c in chunks:
            self.rows.append({
                "chunk_id": f"{document_id}:{c.ordinal}",
                "document_id": document_id,
                "tenant_id": tenant_id,
                "acl_tags": list(c.acl_tags),
                "content": c.content,                    # للعرض والاستشهاد
                "content_norm": index_text(c.content),  # للبحث فقط (تطبيع + تجذير خفيف)
                "page": c.page,
                "section_path": c.section_path,
                "embedding": c.embedding or [],
                "filename": filename,
            })
        return len(chunks)

    def search(self, *, query_vector, query_text, acl: AclFilter, top_k: int = 8) -> list[ScoredChunk]:
        allowed = set(acl.allowed_tags)
        out: list[ScoredChunk] = []
        for row in self.rows:
            # 1) فلتر الصلاحيات أولاً — قبل أي حساب تشابه
            if row["tenant_id"] != acl.tenant_id:
                continue
            if not (set(row["acl_tags"]) & allowed):
                continue
            dense = _cosine(query_vector, row["embedding"])
            sparse = _overlap(query_text.split(), row.get("content_norm", "").split())
            out.append(ScoredChunk(
                chunk_id=row["chunk_id"], document_id=row["document_id"],
                filename=row["filename"], page=row["page"], section_path=row["section_path"],
                snippet=row["content"][:280], dense_score=dense, sparse_score=sparse,
                acl_tags=tuple(row["acl_tags"]),
            ))
        out.sort(key=lambda s: (0.6 * s.dense_score + 0.4 * s.sparse_score), reverse=True)
        return out[:top_k]


def _stem_text(text: str) -> str:
    from .arabic_normalize import index_text
    return index_text(text)


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


def _overlap(q: Sequence[str], d: Sequence[str]) -> float:
    if not q:
        return 0.0
    dset = set(d)
    return sum(1 for t in q if t in dset) / len(q)
