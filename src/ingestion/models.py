"""Pydantic models for ingested documents."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class PageText(BaseModel):
    """Text extracted from a single page."""
    page_num: int
    text: str
    char_count: int = 0
    extracted_via: str = "pymupdf"  # "pymupdf" | "pdfplumber" | "docx" | "ocr"


class Chunk(BaseModel):
    """A chunk of a document ready for embedding and retrieval."""
    chunk_id: str
    doc_id: str
    text: str
    page_num: int
    section_heading: Optional[str] = None
    chunk_index: int
    char_start: int = 0
    char_end: int = 0
    char_count: int = 0
    extra_metadata: Dict[str, Any] = Field(default_factory=dict)

    def to_chroma_metadata(self) -> Dict[str, Any]:
        """Flatten for ChromaDB - all values must be scalar."""
        md: Dict[str, Any] = {
            "chunk_id": self.chunk_id,
            "doc_id": self.doc_id,
            "page_num": self.page_num,
            "chunk_index": self.chunk_index,
            "char_start": self.char_start,
            "char_end": self.char_end,
        }
        if self.section_heading:
            md["section_heading"] = self.section_heading
        for k, v in self.extra_metadata.items():
            if isinstance(v, (str, int, float, bool)) or v is None:
                md[k] = v
        return md


class Document(BaseModel):
    """An ingested document: source file + extracted pages + chunks."""
    doc_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    original_filename: str
    stored_path: str
    file_ext: str  # ".pdf" | ".docx" | ".jpg" | ".png"
    file_size_bytes: int = 0
    total_pages: int = 0
    total_chars: int = 0
    pages: List[PageText] = Field(default_factory=list)
    chunks: List[Chunk] = Field(default_factory=list)
    ingested_at: datetime = Field(default_factory=datetime.utcnow)
    used_ocr: bool = False
    language: str = "und"   # ISO 639-1: "en" | "hi" | "kn" | "und"

    @property
    def num_chunks(self) -> int:
        return len(self.chunks)

    def full_text(self) -> str:
        return "\n\n".join(p.text for p in self.pages)
