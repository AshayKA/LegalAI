"""
Legal-aware chunker.

Strategy:
  1. Identify structural boundaries within each page using regex patterns
     common in legal documents:
       - Section N / Article N / Clause N / Schedule N / Annex N / Exhibit N
       - Numbered headings: "1.", "1.1", "1.2.3", "(a)", "(i)"
       - ALL-CAPS short lines (often section titles)
       - Paragraph breaks (blank-line-separated)
  2. Build "blocks": (section_heading, body_text, char_offset) per page.
  3. Pack blocks into chunks of ~chunk_size characters with chunk_overlap.
  4. Each chunk preserves page_num, section_heading, char_start, char_end.

This keeps the chunk boundary aligned with semantic boundaries in legal docs,
which is what makes hybrid (dense + BM25) retrieval surgical.
"""
from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass
from typing import List, Optional

from .models import Chunk, PageText

logger = logging.getLogger(__name__)


# ---------------------------------------------------------- heading patterns

# A line that "looks like" a structural heading. We deliberately match a
# superset and let the chunker fall back to paragraphs if no headings found.
HEADING_PATTERNS = [
    # "Section 1", "Article 4.2", "Clause 5", "Schedule A", "Annex II"
    re.compile(
        r"^(section|article|clause|schedule|annex|exhibit|appendix)"
        r"\s+[\dIVXLCDM]+(\.[\dIVXLCDM]+)*",
        re.IGNORECASE,
    ),
    # Pure numbered: "1.", "1.1", "1.2.3" possibly followed by a heading word
    re.compile(r"^\d+(\.\d+){0,4}\.?\s+[A-Z][^.\n]{2,}$"),
    # Lettered: "(a)", "(i)" at start
    re.compile(r"^\([a-z]{1,3}\)\s+[A-Z]"),
    # ALL-CAPS short line (4..60 chars, no terminal period)
    re.compile(r"^[A-Z][A-Z0-9\s,&/\-]{3,60}$"),
    # "DEFINITIONS", "GOVERNING LAW", etc. — uppercase single word/phrase
    re.compile(r"^[A-Z][A-Z\s]{2,40}$"),
]


def looks_like_heading(line: str) -> bool:
    s = line.strip()
    if not s or len(s) > 120:
        return False
    return any(p.match(s) for p in HEADING_PATTERNS)


# ----------------------------------------------------------------- blocks

@dataclass
class TextBlock:
    """A semantic block: a heading and the body text that follows it."""
    page_num: int
    section_heading: Optional[str]
    text: str
    char_start: int  # absolute offset in the full document
    char_end: int


def split_into_blocks(pages: List[PageText]) -> List[TextBlock]:
    """
    Walk pages line by line. Whenever we hit a heading-like line, start a new
    block. Track absolute char offsets across the whole document so the UI
    can later highlight the chunk in the original PDF.
    """
    blocks: List[TextBlock] = []
    current_heading: Optional[str] = None
    current_lines: List[str] = []
    current_page = pages[0].page_num if pages else 1
    current_start = 0
    abs_offset = 0

    def _flush(end_offset: int) -> None:
        nonlocal current_lines, current_start
        text = "\n".join(current_lines).strip()
        if text:
            blocks.append(
                TextBlock(
                    page_num=current_page,
                    section_heading=current_heading,
                    text=text,
                    char_start=current_start,
                    char_end=end_offset,
                )
            )
        current_lines = []
        current_start = end_offset

    for page in pages:
        # Each page starts on a fresh line set, but we carry the current
        # heading forward (a clause can span pages).
        for raw_line in page.text.split("\n"):
            line = raw_line.rstrip()
            line_len = len(line) + 1  # +1 for the newline
            if looks_like_heading(line):
                if current_lines:
                    _flush(abs_offset)
                current_heading = line.strip()
                # The heading line itself goes into the next block's text
                current_lines = [line]
                current_page = page.page_num
                current_start = abs_offset
            else:
                if not current_lines:
                    current_page = page.page_num
                    current_start = abs_offset
                current_lines.append(line)
            abs_offset += line_len
        # extra newline between pages
        abs_offset += 1

    _flush(abs_offset)
    return blocks


# ----------------------------------------------------------------- chunker


class LegalChunker:
    """Pack semantic blocks into chunks of target size with overlap."""

    def __init__(
        self,
        chunk_size: int = 1000,
        chunk_overlap: int = 150,
        min_chunk_size: int = 200,
    ):
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.min_chunk_size = min_chunk_size

    def chunk(self, doc_id: str, pages: List[PageText]) -> List[Chunk]:
        """Produce a list of Chunks ready for embedding."""
        if not pages:
            return []

        blocks = split_into_blocks(pages)
        if not blocks:
            # Fallback: no structure detected — use raw page text as blocks
            blocks = [
                TextBlock(
                    page_num=p.page_num,
                    section_heading=None,
                    text=p.text,
                    char_start=0,
                    char_end=len(p.text),
                )
                for p in pages
            ]

        chunks: List[Chunk] = []
        cur_text_parts: List[str] = []
        cur_page = blocks[0].page_num
        cur_heading = blocks[0].section_heading
        cur_start = blocks[0].char_start
        cur_len = 0
        chunk_idx = 0

        def _emit(end_offset: int) -> None:
            nonlocal cur_text_parts, cur_len, chunk_idx
            text = "\n".join(cur_text_parts).strip()
            if len(text) < self.min_chunk_size and chunks:
                # Too small — merge into previous chunk
                prev = chunks[-1]
                merged = prev.text + "\n" + text
                chunks[-1] = Chunk(
                    chunk_id=prev.chunk_id,
                    doc_id=prev.doc_id,
                    text=merged,
                    page_num=prev.page_num,
                    section_heading=prev.section_heading,
                    chunk_index=prev.chunk_index,
                    char_start=prev.char_start,
                    char_end=end_offset,
                    char_count=len(merged),
                )
            elif text:
                chunks.append(
                    Chunk(
                        chunk_id=f"{doc_id}_chunk_{chunk_idx:04d}",
                        doc_id=doc_id,
                        text=text,
                        page_num=cur_page,
                        section_heading=cur_heading,
                        chunk_index=chunk_idx,
                        char_start=cur_start,
                        char_end=end_offset,
                        char_count=len(text),
                    )
                )
                chunk_idx += 1
            cur_text_parts = []
            cur_len = 0

        for block in blocks:
            block_text = block.text
            block_len = len(block_text)

            if block_len > self.chunk_size:
                # Block itself is bigger than chunk size — flush current first,
                # then split this block on paragraph then sentence boundaries.
                if cur_text_parts:
                    _emit(block.char_start)
                cur_page = block.page_num
                cur_heading = block.section_heading
                cur_start = block.char_start
                for sub_start, sub_text in self._split_long_block(block_text):
                    chunks.append(
                        Chunk(
                            chunk_id=f"{doc_id}_chunk_{chunk_idx:04d}",
                            doc_id=doc_id,
                            text=sub_text,
                            page_num=block.page_num,
                            section_heading=block.section_heading,
                            chunk_index=chunk_idx,
                            char_start=block.char_start + sub_start,
                            char_end=block.char_start + sub_start + len(sub_text),
                            char_count=len(sub_text),
                        )
                    )
                    chunk_idx += 1
                cur_start = block.char_end
                continue

            # Will this block fit?
            if cur_len + block_len + 1 > self.chunk_size and cur_text_parts:
                _emit(block.char_start)
                # Start new chunk with overlap from the tail of the previous
                if chunks and self.chunk_overlap > 0:
                    tail = chunks[-1].text[-self.chunk_overlap:]
                    cur_text_parts = [tail]
                    cur_len = len(tail)
                cur_page = block.page_num
                cur_heading = block.section_heading
                cur_start = block.char_start

            cur_text_parts.append(block_text)
            cur_len += block_len + 1
            # If we just opened a new chunk, capture its heading/page
            if len(cur_text_parts) == 1 or (
                len(cur_text_parts) == 2 and cur_text_parts[0].startswith(" ")
            ):
                cur_page = block.page_num
                cur_heading = block.section_heading
                cur_start = block.char_start

        if cur_text_parts:
            end = blocks[-1].char_end if blocks else cur_start
            _emit(end)

        logger.info(
            "Chunked %s into %d chunks from %d blocks (avg %d chars)",
            doc_id,
            len(chunks),
            len(blocks),
            (sum(c.char_count for c in chunks) // len(chunks)) if chunks else 0,
        )
        return chunks

    def _split_long_block(self, text: str) -> List[tuple[int, str]]:
        """Split a block larger than chunk_size on paragraphs, then sentences."""
        out: List[tuple[int, str]] = []
        # First try paragraph split
        paragraphs = text.split("\n\n")
        if len(paragraphs) > 1:
            cur: List[str] = []
            cur_len = 0
            cur_start = 0
            running_offset = 0
            for para in paragraphs:
                if cur_len + len(para) + 2 > self.chunk_size and cur:
                    out.append((cur_start, "\n\n".join(cur).strip()))
                    cur_start = running_offset
                    cur = []
                    cur_len = 0
                if not cur:
                    cur_start = running_offset
                cur.append(para)
                cur_len += len(para) + 2
                running_offset += len(para) + 2
            if cur:
                out.append((cur_start, "\n\n".join(cur).strip()))
            if out:
                return out

        # Fallback: sentence split on ". "
        sentences = re.split(r"(?<=[.!?])\s+", text)
        cur = []
        cur_len = 0
        cur_start = 0
        running_offset = 0
        for sent in sentences:
            if cur_len + len(sent) + 1 > self.chunk_size and cur:
                out.append((cur_start, " ".join(cur).strip()))
                cur_start = running_offset
                cur = []
                cur_len = 0
            if not cur:
                cur_start = running_offset
            cur.append(sent)
            cur_len += len(sent) + 1
            running_offset += len(sent) + 1
        if cur:
            out.append((cur_start, " ".join(cur).strip()))
        return out
