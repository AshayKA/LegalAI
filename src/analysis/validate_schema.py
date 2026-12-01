"""
Pydantic schema for Change Validation (Contract Intelligence — mode 2).

Given an ORIGINAL (A) and a REVISED (B) document plus optional change-request
notes, the LLM reports whether each requested change was actually implemented in
B, and flags any changes that were NOT requested.
"""
from __future__ import annotations

from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field

ChangeStatus = Literal["completed", "partial", "missed", "unclear"]
Severity = Literal["Low", "Medium", "High"]
FavorSide = Literal["you", "counterparty", "neutral"]


class RequestedChange(BaseModel):
    """One requested modification and whether B implements it."""
    request: str                          # the change that was asked for
    status: ChangeStatus = "unclear"
    evidence: str = ""                    # what was found in the revised doc (B)
    page_b: Optional[int] = None


class UnrequestedChange(BaseModel):
    """A change present in B that was NOT asked for."""
    description: str
    severity: Severity = "Medium"
    page_b: Optional[int] = None
    favors: FavorSide = "neutral"         # who the unrequested change benefits


class ChangeValidation(BaseModel):
    """Full validation result for an (original, revised) pair."""

    # Metadata
    doc_a_id: str
    doc_b_id: str
    a_filename: str = ""
    b_filename: str = ""
    had_notes: bool = False

    # Outcome
    summary: str = "Not specified"
    requested_changes: List[RequestedChange] = Field(default_factory=list)
    unrequested_changes: List[UnrequestedChange] = Field(default_factory=list)
    compliance_notes: str = ""
    recommendations: List[str] = Field(default_factory=list)

    # Bookkeeping
    generated_at: datetime = Field(default_factory=datetime.utcnow)
    model: Optional[str] = None
    tokens_used: Optional[int] = None
    notes: Optional[str] = None
