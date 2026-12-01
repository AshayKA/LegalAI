"""
Pydantic schemas for contract comparison.

The structure is intentionally close to LegalAnalysis so the UI can reuse
existing rendering patterns (clause cards, risk badges, page citations).
"""
from __future__ import annotations

from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field


# Risk-delta direction is named in plain terms so the LLM cannot reverse it.
# "higher_in_b" = B is riskier than A (worse than baseline)
# "lower_in_b"  = B is safer than A  (better than baseline)
# "unchanged"   = no material risk shift
ChangeDirection = Literal["higher_in_b", "lower_in_b", "unchanged"]
ImpactSide = Literal["A", "B", "both", "neither"]
Severity = Literal["Low", "Medium", "High"]


class ClauseAdded(BaseModel):
    """A clause present in B but not in A."""
    name: str
    summary: str
    excerpt: Optional[str] = None
    page_b: Optional[int] = None
    severity: Severity = "Medium"  # how concerning is the new clause
    favors: ImpactSide = "neither"


class ClauseRemoved(BaseModel):
    """A clause present in A but not in B."""
    name: str
    summary: str
    excerpt: Optional[str] = None
    page_a: Optional[int] = None
    severity: Severity = "Medium"
    favors: ImpactSide = "neither"


class ClauseModified(BaseModel):
    """A clause present in both but with material differences."""
    name: str
    change_description: str        # plain-English explanation of what changed
    a_text: Optional[str] = None   # short excerpt or paraphrase of A's version
    b_text: Optional[str] = None   # short excerpt or paraphrase of B's version
    page_a: Optional[int] = None
    page_b: Optional[int] = None
    severity: Severity = "Medium"  # how impactful the change is
    favors: ImpactSide = "neither"


class FinancialChange(BaseModel):
    """A money amount that changed between versions."""
    label: str         # e.g. "Monthly Rent", "Security Deposit"
    a_value: Optional[str] = None
    b_value: Optional[str] = None
    delta_summary: str = ""   # e.g. "Increased by 10%", "Removed entirely"
    favors: ImpactSide = "neither"


class DateChange(BaseModel):
    """A date that changed between versions."""
    label: str         # e.g. "Notice Period", "Expiry"
    a_value: Optional[str] = None
    b_value: Optional[str] = None
    delta_summary: str = ""


class RiskDelta(BaseModel):
    """How risk shifted from A to B."""
    a_level: str = "Unknown"        # Low / Medium / High / Unknown
    b_level: str = "Unknown"
    a_score: int = 0
    b_score: int = 0
    direction: ChangeDirection = "unchanged"  # higher_in_b = B is riskier than A
    rationale: str = "Not specified"


class ContractComparison(BaseModel):
    """The full comparison result for one (A, B) ordered pair."""

    # Metadata
    doc_a_id: str
    doc_b_id: str
    a_filename: str = ""
    b_filename: str = ""
    a_doc_type: str = ""
    b_doc_type: str = ""

    # High-level verdict
    verdict: str = "Not specified"
    # Whose interests does B favor relative to A?
    favors: ImpactSide = "neither"

    # Structural diff
    added:    List[ClauseAdded] = Field(default_factory=list)
    removed:  List[ClauseRemoved] = Field(default_factory=list)
    modified: List[ClauseModified] = Field(default_factory=list)

    # Targeted diffs
    financial_changes: List[FinancialChange] = Field(default_factory=list)
    date_changes:      List[DateChange] = Field(default_factory=list)
    parties_changes:   List[str] = Field(default_factory=list)

    # Risk delta
    risk_delta: RiskDelta = Field(default_factory=RiskDelta)

    # Recommendations
    recommendations:        List[str] = Field(default_factory=list)
    recommended_questions:  List[str] = Field(default_factory=list)

    # Metadata about the comparison itself
    generated_at: datetime = Field(default_factory=datetime.utcnow)
    model: Optional[str] = None
    tokens_used: Optional[int] = None
    notes: Optional[str] = None
