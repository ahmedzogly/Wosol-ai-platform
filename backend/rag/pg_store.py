"""
backend/rag/pg_store.py  ·  Agent 03 (WP-2)
===========================================
مخزن متجهات حقيقي على pgvector يطبّق واجهة `VectorStore` نفسها المستخدمة في الذاكرة.

ما يضمنه هذا الملف (معايير AC-2):
  1. **قفل الأبعاد:** كل مجموعة لها `(embedding_model_id, embedding_dim)`؛ أي إدراج أو
     استعلام بأبعاد/نموذج مختلف يُرفض بـ `EmbeddingModelMismatch` قبل لمس البيانات.
  2. **ACL داخل الاستعلام:** `acl_tags && ARRAY[...]` شرط في نفس استعلام pgvector،
     قبل حساب المسافة (`<=>`)، لا بعده. بلا وسوم = صفر نتائج (fail-closed).
  3. **بحث هجين:** دمج متجهي (cosine) + نصي (tsvector) بإعادة ترتيب مرجّحة.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .acl import AclFilter
from .ports import Chunk, ScoredChunk


class EmbeddingModelMismatch(ValueError):
    code = "EMBEDDING_MODEL_MISMATCH"

    def __init__(self, message: str, *, expected: tuple[str, int], got: tuple[str, int]) -> None:
        super().__init__(message)
        self.expected = expected
        self.got = got


def format_embedding_mismatch(exc: EmbeddingModelMismatch) -> tuple[str, str]:
    """يعيد (رسالة عربية غير سرية للمستخدم، وسبب تشخيصي مختصر للسجل والتدقيق)."""
    exp_model, exp_dim = exc.expected
    got_model, got_dim = exc.got
    exp_label = f"{exp_model}/{exp_dim}d"
    got_label = f"{got_model}/{got_dim}d"
    message = (
        "نموذج التضمين أو أبعاده لا تطابق المجموعة المفهرسة "
        f"(المتوقع: {exp_label}، الفعلي: {got_label})."
    )
    reason = f"expected={exp_label};got={got_label}"
    return message, reason


@dataclass(frozen=True)
class IndexSpec:
    """بصمة الفهرس: النموذج + الأبعاد. تُستخدم للتحقق قبل أي عملية."""
    collection_id: str
    embedding_model_id: str
    embedding_dim: int

    SUPPORTED_DIMS = (768, 1024)

    def __post_init__(self) -> None:
        if self.embedding_dim not in self.SUPPORTED_DIMS:
            raise EmbeddingModelMismatch(
                f"unsupported embedding dimension {self.embedding_dim}; "
                f"allowed: {self.SUPPORTED_DIMS} (no silent re-dimensioning)",
                expected=(self.embedding_model_id, self.embedding_dim),
                got=(self.embedding_model_id, self.embedding_dim))

    @property
    def vector_table(self) -> str:
        """الجدول الذي يحمل المتجهات لهذا البُعد (RFC-002: جدول لكل بُعد)."""
        return "chunks" if self.embedding_dim == 1024 else f"chunks_{self.embedding_dim}"

    def assert_matches(self, model_id: str, dim: int) -> None:
        if (model_id, dim) != (self.embedding_model_id, self.embedding_dim):
            raise EmbeddingModelMismatch(
                f"index is built with {self.embedding_model_id}/{self.embedding_dim}d "
                f"but request uses {model_id}/{dim}d — re-index required (no silent mixing)",
                expected=(self.embedding_model_id, self.embedding_dim),
                got=(model_id, dim),
            )


class PgVectorStore:
    """تنفيذ `VectorStore` على PostgreSQL + pgvector."""

    def __init__(self, factory) -> None:
        self.f = factory

    # ------------------------------------------------------------ writes
    def upsert(self, chunks: Sequence[Chunk], *, tenant_id: str, document_id: str,
               filename: str = "", collection: IndexSpec | None = None) -> int:
        if not chunks:
            return 0
        model_ids = {c.embedding_model_id for c in chunks}
        if len(model_ids) > 1:
            raise EmbeddingModelMismatch(
                "mixed embedding models inside one document are forbidden",
                expected=(next(iter(model_ids)), -1), got=(tuple(model_ids), -1))  # type: ignore[arg-type]
        if collection is not None:
            collection.assert_matches(chunks[0].embedding_model_id,
                                      len(chunks[0].embedding or []))

        dim = collection.embedding_dim if collection else len(chunks[0].embedding or [])
        with self.f.transaction() as conn, conn.cursor() as cur:
            for c in chunks:
                # 1024 فقط يُكتب في العمود chunks.embedding؛ بقية الأبعاد في جدولها
                vec = _pg_vector(c.embedding) if (c.embedding is not None and dim == 1024) else None
                own_vec = _pg_vector(c.embedding) if (c.embedding is not None and dim != 1024) else None
                if vec is not None and c.embedding is not None and len(c.embedding) != (
                        collection.embedding_dim if collection else len(c.embedding)):
                    raise EmbeddingModelMismatch(
                        "vector length differs from the collection dimension",
                        expected=("", collection.embedding_dim if collection else -1),
                        got=(c.embedding_model_id, len(c.embedding or [])),
                    )
                safe_content = _clean_pg_text(c.content)
                safe_norm = _clean_pg_text(_norm(safe_content))
                safe_section = _clean_pg_text(c.section_path) if c.section_path is not None else None
                safe_tags = [_clean_pg_text(t) for t in c.acl_tags]
                safe_model_id = _clean_pg_text(c.embedding_model_id)
                cur.execute("""
                    INSERT INTO chunks (document_id, tenant_id, ordinal, page, section_path,
                                        content, content_norm, acl_tags, embedding, tsv)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::vector, to_tsvector('simple', %s))
                    ON CONFLICT (document_id, ordinal) DO UPDATE SET
                        content = EXCLUDED.content, content_norm = EXCLUDED.content_norm,
                        acl_tags = EXCLUDED.acl_tags, embedding = EXCLUDED.embedding,
                        tsv = EXCLUDED.tsv""",
                    (document_id, tenant_id, c.ordinal, c.page, safe_section, safe_content,
                     safe_model_id and safe_norm, safe_tags, vec, safe_norm))
                if own_vec is not None:
                    # RFC-002: المتجهات غير 1024 تُحفظ في جدولها الخاص، مربوطةً بالمقطع
                    cur.execute(f"""
                        INSERT INTO {('chunks_%d' % dim)} (chunk_id, document_id, tenant_id,
                                                           embedding, embedding_model_id)
                        SELECT id, document_id, tenant_id, %s::vector, %s
                        FROM chunks WHERE document_id = %s AND ordinal = %s
                        ON CONFLICT (chunk_id) DO UPDATE SET embedding = EXCLUDED.embedding""",
                        (own_vec, safe_model_id, document_id, c.ordinal))
            return len(chunks)

    # ------------------------------------------------------------ search
    def has_acl_visible_chunks(self, *, acl: AclFilter, index: IndexSpec) -> bool:
        """Check ACL and lifecycle eligibility in PostgreSQL before any model call."""
        if not acl.allowed_tags:
            return False
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute("""
                SELECT EXISTS (
                    SELECT 1 FROM chunks c JOIN documents d ON d.id = c.document_id
                    WHERE c.tenant_id = %s AND d.collection_id = %s AND d.status = 'indexed'
                      AND d.lifecycle = 'active'
                      AND (d.effective_date IS NULL OR d.effective_date <= CURRENT_DATE)
                      AND c.acl_tags && %s::text[]
                ) AS found""", (acl.tenant_id, index.collection_id, list(acl.allowed_tags)))
            return bool(cur.fetchone()["found"])

    def has_searchable_chunks(self, *, acl: AclFilter, index: IndexSpec,
                              model_id: str) -> bool:
        """Check that an ACL-visible row has a vector in this exact index."""
        if not acl.allowed_tags:
            return False
        dim = index.embedding_dim
        if dim == 1024:
            vector_join = ""
            vector_expr = "c.embedding"
            model_params: tuple[str, ...] = ()
        else:
            vector_join = (f"JOIN chunks_{dim} v ON v.chunk_id = c.id "
                           "AND v.embedding_model_id = %s")
            vector_expr = "v.embedding"
            model_params = (model_id,)
        query = f"""
            SELECT EXISTS (
                SELECT 1 FROM chunks c JOIN documents d ON d.id = c.document_id
                {vector_join}
                WHERE c.tenant_id = %s AND d.collection_id = %s AND d.status = 'indexed'
                  AND d.lifecycle = 'active'
                  AND (d.effective_date IS NULL OR d.effective_date <= CURRENT_DATE)
                  AND c.acl_tags && %s::text[] AND {vector_expr} IS NOT NULL
            ) AS found"""
        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute(query, (*model_params, acl.tenant_id, index.collection_id,
                                list(acl.allowed_tags)))
            return bool(cur.fetchone()["found"])

    def search(self, *, query_vector: Sequence[float], query_text: str, acl: AclFilter,
               top_k: int = 8, index: IndexSpec | None = None, model_id: str | None = None,
               include_superseded: bool = False) -> list[ScoredChunk]:
        if index is not None:
            index.assert_matches(model_id or index.embedding_model_id, len(query_vector))
        if not acl.allowed_tags:
            return []

        dim = index.embedding_dim if index is not None else len(query_vector)
        if dim == 1024:
            vec_expr, vec_join = "c.embedding", ""
        else:
            vec_join = ("LEFT JOIN chunks_%d v ON v.chunk_id = c.id "
                        "AND v.embedding_model_id = %%(model)s" % dim)
            vec_expr = "v.embedding"
        lifecycle_filter = ("" if include_superseded else
                            "AND d.lifecycle = 'active' "
                            "AND (d.effective_date IS NULL OR d.effective_date <= CURRENT_DATE)")
        if dim == 1024:
            vec_join = ""
        dense_sql = f"""
            WITH scored AS (
                SELECT c.id AS chunk_id, c.document_id, c.page, c.section_path, c.content,
                       c.acl_tags, d.filename,
                       1 - ({vec_expr} <=> %(vec)s::vector) AS dense_score
                FROM chunks c
                JOIN documents d ON d.id = c.document_id
                {vec_join}
                WHERE c.tenant_id = %(tenant)s
                  AND d.status = 'indexed'
                  {lifecycle_filter}
                  AND {vec_expr} IS NOT NULL
                  AND c.acl_tags && %(tags)s::text[]
            )
            SELECT * FROM scored ORDER BY dense_score DESC LIMIT %(k)s
        """
        lex_sql = f"""
            SELECT c.id AS chunk_id, c.document_id, c.page, c.section_path, c.content,
                   c.acl_tags, d.filename,
                   ts_rank(c.tsv, plainto_tsquery('simple', %(q)s)) AS sparse_score
            FROM chunks c JOIN documents d ON d.id = c.document_id
            WHERE c.tenant_id = %(tenant)s AND d.status='indexed'
              {lifecycle_filter}
              AND c.acl_tags && %(tags)s::text[]
              AND c.tsv @@ plainto_tsquery('simple', %(q)s)
            ORDER BY sparse_score DESC LIMIT %(k)s
        """
        params = {"vec": _pg_vector(query_vector), "tenant": acl.tenant_id,
                  "tags": list(acl.allowed_tags), "k": max(top_k * 3, top_k), "q": query_text,
                  "model": model_id or (index.embedding_model_id if index else "")}

        with self.f.connection() as conn, conn.cursor() as cur:
            cur.execute(dense_sql, params)
            dense_rows = cur.fetchall()
            sparse_rows: list[dict] = []
            if query_text.strip():
                cur.execute(lex_sql, params)
                sparse_rows = cur.fetchall()

        merged: dict[str, ScoredChunk] = {}
        for r in dense_rows:
            merged[r["chunk_id"]] = ScoredChunk(
                chunk_id=str(r["chunk_id"]), document_id=str(r["document_id"]),
                filename=r["filename"], page=r["page"], section_path=r["section_path"],
                snippet=(r["content"] or "")[:280], dense_score=float(r["dense_score"]), sparse_score=0.0,
                acl_tags=tuple(r["acl_tags"] or ()))
        for r in sparse_rows:
            key = str(r["chunk_id"])
            if key in merged:
                merged[key].sparse_score = float(r["sparse_score"])
            else:
                merged[key] = ScoredChunk(
                    chunk_id=key, document_id=str(r["document_id"]), filename=r["filename"],
                    page=r["page"], section_path=r["section_path"],
                    snippet=(r["content"] or "")[:280], dense_score=0.0,
                    sparse_score=float(r["sparse_score"]), acl_tags=tuple(r["acl_tags"] or ()))

        # دمج مرجّح: 0.65 متجهي + 0.35 نصي
        ranked = sorted(merged.values(), key=lambda s: 0.65 * s.dense_score + 0.35 * s.sparse_score,
                        reverse=True)
        return ranked[:top_k]


def _pg_vector(vec: Sequence[float]) -> str:
    return "[" + ",".join(f"{float(x):.6f}" for x in vec) + "]"


def _clean_pg_text(value: str) -> str:
    """PostgreSQL TEXT/tsvector reject embedded NUL (0x00) bytes emitted by some PDF CMaps."""
    return (value or "").replace("\x00", "")


def _norm(text: str) -> str:
    from .arabic_normalize import index_text
    return index_text(_clean_pg_text(text))
