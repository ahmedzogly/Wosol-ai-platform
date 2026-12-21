"""
backend/rag/chunker.py  ·  Agent 03
===================================
تجزئة واعية بالبنية العربية: تحترم المواد/البنود/العناوين ولا تقطع رقماً أو جدولاً.

استراتيجية:
  1) تقسيم على حدود بنيوية: "المادة/مادة/البند/الفصل/الباب" أو عناوين Markdown.
  2) أي وحدة أطول من `max_chars` تُقسَّم على حدود الجمل (۔ . ؟ ! ؛) مع تداخل.
  3) **لا نقطع داخل جدول**: السطور التي تحتوي "|" تُعامل كوحدة واحدة غير قابلة للقطع.
  4) كل قطعة تحمل section_path يمكّن الواجهة من "معاينة الفقرة الأصلية".
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .arabic_normalize import normalize_arabic
from .ports import Chunk, ParsedDocument

_SECTION_START = re.compile(
    r"^\s*(?:#+\s*|(?:المادة|مادة|البند|الفقرة|الفصل|الباب|القسم|الملحق)\s*[\(\[]?\s*[0-9\u0660-\u0669]{0,4})",
    re.MULTILINE,
)
_SENTENCE_END = re.compile(r"(?<=[.!?؟۔؛])\s+|\n{2,}")
_TABLE_LINE = re.compile(r"\|")
_MD_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$")


@dataclass
class ChunkingConfig:
    max_chars: int = 1400
    min_chars: int = 120
    overlap_chars: int = 150


def _split_structural(text: str) -> list[tuple[str | None, str]]:
    """يعيد [(section_title, block)] بحسب بدايات المواد/العناوين."""
    marks = [m.start() for m in _SECTION_START.finditer(text)]
    if not marks:
        return [(None, text)]
    blocks: list[tuple[str | None, str]] = []
    if marks[0] > 0 and text[: marks[0]].strip():
        blocks.append((None, text[: marks[0]].strip()))
    for i, start in enumerate(marks):
        end = marks[i + 1] if i + 1 < len(marks) else len(text)
        block = text[start:end].strip()
        if block:
            title = re.sub(r"\s+", " ", block.splitlines()[0])[:120]
            blocks.append((title, block))
    return blocks


def _split_segments(block: str) -> list[tuple[str, list[str]]]:
    """يقسّم الكتلة إلى مقاطع نصية ('prose') وجداول متصلة ('table') للحفاظ على رؤوس الأعمدة."""
    segments: list[tuple[str, list[str]]] = []
    prose_buf: list[str] = []
    table_buf: list[str] = []

    def _flush_prose() -> None:
        nonlocal prose_buf
        if prose_buf:
            pieces = [p for p in _SENTENCE_END.split("\n".join(prose_buf)) if p.strip()]
            if pieces:
                segments.append(("prose", pieces))
            prose_buf = []

    def _flush_table() -> None:
        nonlocal table_buf
        if table_buf:
            segments.append(("table", table_buf))
            table_buf = []

    for line in block.splitlines():
        if _TABLE_LINE.search(line):
            _flush_prose()
            table_buf.append(line)
        else:
            _flush_table()
            prose_buf.append(line)
    _flush_prose()
    _flush_table()
    return segments


def _split_sentences_preserving_tables(block: str) -> list[str]:
    """لا يقطع سطراً يحتوي جدولاً؛ يفصل بقية النص إلى جمل."""
    out: list[str] = []
    for _kind, lines in _split_segments(block):
        out.extend(lines)
    return out


def chunk_document(
    doc: ParsedDocument,
    *,
    acl_tags: tuple[str, ...],
    embedding_model_id: str,
    config: ChunkingConfig | None = None,
) -> list[Chunk]:
    cfg = config or ChunkingConfig()
    chunks: list[Chunk] = []
    ordinal = 0

    for page in doc.pages:
        if not page.text.strip():
            continue
        page_section = getattr(page, "section_path", None)
        for section_title, block in _split_structural(page.text):
            if page_section and section_title and page_section not in section_title:
                effective_section = f"{page_section} > {section_title}"[:160]
            else:
                effective_section = section_title or page_section
            current = ""
            for seg_kind, items in _split_segments(block):
                if seg_kind == "table" and len(items) >= 2:
                    if len(items) >= 2 and _MD_TABLE_SEP.match(items[1]):
                        header_lines = items[:2]
                        data_rows = items[2:]
                    else:
                        header_lines = items[:1]
                        data_rows = items[1:]
                    header_prefix = "\n".join(header_lines)
                    # Check whether the whole table fits into the current chunk with zero duplication.
                    full_table = "\n".join(items)
                    if current and len(current) + len(full_table) + 1 <= cfg.max_chars:
                        current = f"{current}\n{full_table}".strip()
                        continue
                    if not current and len(full_table) <= cfg.max_chars:
                        current = full_table
                        continue
                    # Flush any preceding prose/heading before splitting the long table so each chunk starts cleanly.
                    # Keep short standalone heading line attached to the first table chunk when it fits with header+first row.
                    first_needed = len(header_prefix) + (len(data_rows[0]) + 1 if data_rows else 0)
                    if current and len(current) + first_needed + 1 <= cfg.max_chars:
                        current = f"{current}\n{header_prefix}".strip()
                    else:
                        if current:
                            chunks.append(_mk(ordinal, current, page.page, effective_section, acl_tags, embedding_model_id))
                            ordinal += 1
                        current = header_prefix
                    for row in data_rows:
                        if len(current) + len(row) + 1 <= cfg.max_chars:
                            current = f"{current}\n{row}".strip()
                            continue
                        if current:
                            chunks.append(_mk(ordinal, current, page.page, effective_section, acl_tags, embedding_model_id))
                            ordinal += 1
                        if len(header_prefix) + len(row) + 1 <= cfg.max_chars:
                            current = f"{header_prefix}\n{row}".strip()
                        else:
                            for forced in _hard_split(row, max(cfg.max_chars - len(header_prefix) - 1, 100)):
                                chunks.append(_mk(ordinal, f"{header_prefix}\n{forced}".strip(), page.page, effective_section, acl_tags, embedding_model_id))
                                ordinal += 1
                            current = ""
                    continue

                for piece in items:
                    if len(current) + len(piece) + 1 <= cfg.max_chars:
                        current = f"{current}\n{piece}".strip()
                        continue
                    if current:
                        chunks.append(_mk(ordinal, current, page.page, effective_section, acl_tags, embedding_model_id))
                        ordinal += 1
                        tail = current[-cfg.overlap_chars:] if cfg.overlap_chars else ""
                        current = f"{tail}\n{piece}".strip()
                    else:
                        for forced in _hard_split(piece, cfg.max_chars):
                            chunks.append(_mk(ordinal, forced, page.page, effective_section, acl_tags, embedding_model_id))
                            ordinal += 1
                        current = ""
            if len(current) >= cfg.min_chars or (current and not chunks):
                chunks.append(_mk(ordinal, current, page.page, effective_section, acl_tags, embedding_model_id))
                ordinal += 1
            elif current:
                if (
                    chunks
                    and chunks[-1].section_path == effective_section
                    and chunks[-1].page == page.page
                    and len(chunks[-1].content) + len(current) + 1 <= cfg.max_chars
                ):
                    merged = chunks[-1].content + "\n" + current
                    chunks[-1] = _mk(chunks[-1].ordinal, merged, chunks[-1].page, effective_section, acl_tags, embedding_model_id)
                else:
                    chunks.append(_mk(ordinal, current, page.page, effective_section, acl_tags, embedding_model_id))
                    ordinal += 1
    return chunks


def _hard_split(text: str, limit: int) -> list[str]:
    out, buf = [], ""
    for word in text.split():
        if len(buf) + len(word) + 1 > limit and buf:
            out.append(buf)
            buf = word
        else:
            buf = f"{buf} {word}".strip()
    if buf:
        out.append(buf)
    return out


def _mk(ordinal, content, page, section, acl_tags, model) -> Chunk:
    return Chunk(
        ordinal=ordinal,
        content=content.strip(),
        page=page,
        section_path=section,
        acl_tags=tuple(acl_tags),
        embedding_model_id=model,
    )


def normalized_for_index(chunk: Chunk) -> str:
    return normalize_arabic(chunk.content)
