"""Pydantic schemas for the AI Document Builder."""
from __future__ import annotations

from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field

FieldType = Literal["text", "textarea", "date", "number"]


class QuestionField(BaseModel):
    key: str                       # snake_case identifier
    label: str                     # human-readable question/label
    type: FieldType = "text"
    required: bool = True
    placeholder: str = ""
    help: str = ""


class Questionnaire(BaseModel):
    doc_type: str
    fields: List[QuestionField] = Field(default_factory=list)


class GeneratedDocument(BaseModel):
    doc_type: str
    title: str = ""
    body: str = ""                 # full document, Markdown
    language: str = "en"
    generated_at: datetime = Field(default_factory=datetime.utcnow)
    model: Optional[str] = None
    tokens_used: Optional[int] = None
