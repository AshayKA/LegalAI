"""
Pydantic schemas for the structured 12-field legal analysis.

The LLM returns one JSON blob that conforms to LegalAnalysis. Each nested
model represents one section of the result page. If any field is uncertain
or absent from the document, the LLM is instructed to use the explicit
sentinel "Not specified" (string) or empty list — never to invent.
"""
from __future__ import annotations

from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field, field_validator


RiskLevel = Literal["Low", "Medium", "High", "Unknown"]


class Party(BaseModel):
    name: str
    role: str = "Not specified"  # e.g. "Landlord", "Tenant", "Disclosing Party"


class ImportantDate(BaseModel):
    label: str          # e.g. "Agreement Date", "Expiry Date"
    value: str          # date string as it appears in the doc (no parsing)
    page: Optional[int] = None


class FinancialItem(BaseModel):
    label: str          # e.g. "Monthly Rent", "Security Deposit"
    amount: str         # e.g. "USD 2,000" — preserve currency + formatting
    notes: Optional[str] = None
    page: Optional[int] = None


class Clause(BaseModel):
    name: str           # e.g. "Termination", "Renewal", "Indemnity"
    summary: str        # 1-3 sentence plain summary
    excerpt: Optional[str] = None  # short verbatim quote
    page: Optional[int] = None


class RedFlag(BaseModel):
    title: str          # short label, e.g. "Automatic renewal without consent"
    description: str    # 1-3 sentences of why it matters
    severity: Literal["Low", "Medium", "High"] = "Medium"
    page: Optional[int] = None


class RiskDimensions(BaseModel):
    """Four sub-scores (0-100) used to render the risk heatmap.

    Each measures how much risk this document exposes the user to along that
    axis. 0 = no risk found, 100 = severe risk. They're independent — a doc
    can be high financial-risk but low liability-risk.
    """
    liability: int = Field(default=0, ge=0, le=100)
    termination: int = Field(default=0, ge=0, le=100)
    financial: int = Field(default=0, ge=0, le=100)
    compliance: int = Field(default=0, ge=0, le=100)


class RiskAssessment(BaseModel):
    level: RiskLevel = "Unknown"
    score: int = Field(default=0, ge=0, le=100)  # 0..100, overall
    rationale: str = "Not specified"
    dimensions: RiskDimensions = Field(default_factory=RiskDimensions)


VerificationStatus = Literal["verified", "missing", "unclear"]


class VerificationItem(BaseModel):
    """One row of the property-doc verification checklist."""
    label: str
    status: VerificationStatus = "unclear"
    note: str = ""


class PropertyRisk(BaseModel):
    """Property-specific 4-axis risk breakdown.

    Independent of LegalAnalysis.risk.dimensions (which stays generic across
    all doc types). For property docs both are populated — the generic block
    gives portfolio-comparable scores; this one drills into property concerns.
    """
    ownership:     int = Field(default=0, ge=0, le=100)
    documentation: int = Field(default=0, ge=0, le=100)
    encumbrance:   int = Field(default=0, ge=0, le=100)
    compliance:    int = Field(default=0, ge=0, le=100)


PropertyDocType = Literal[
    "Sale Deed", "Khata", "RTC", "Mutation", "Encumbrance Certificate",
    "Tax Receipt", "Lease Deed", "Other", "Not specified",
]


class PropertyDetails(BaseModel):
    """Property-specific structured extract.

    Populated ONLY when the analyzer is told the document is a property
    document (i.e. its containing Matter has matter_type='property').
    For all other doc types this stays None.
    """
    # Document classification within the property family
    property_doc_type: PropertyDocType = "Not specified"

    # Identifying the property
    property_address: str = "Not specified"
    survey_number:   Optional[str] = None
    khata_number:    Optional[str] = None
    extent:          Optional[str] = None  # area / dimensions / boundaries

    # Ownership
    current_owner:       Optional[str] = None
    previous_owners:     List[str] = Field(default_factory=list)
    ownership_status:    Literal["Verified", "Unclear", "Concerns", "Unknown"] = "Unknown"
    ownership_chain_complete: bool = False

    # Registration
    registration_number:    Optional[str] = None
    registration_date:      Optional[str] = None
    sub_registrar_office:   Optional[str] = None

    # Encumbrance
    encumbrance_status: Literal["Clear", "Has encumbrance", "Unknown"] = "Unknown"
    encumbrances:       List[str] = Field(default_factory=list)

    # Checklists
    missing_documents:        List[str] = Field(default_factory=list)
    verification_checklist:   List[VerificationItem] = Field(default_factory=list)

    # Property-specific risk view
    property_risk: PropertyRisk = Field(default_factory=PropertyRisk)


_VALIDITY = {"active", "expired", "not_yet_started", "no_end_date", "not_specified"}


class LegalAnalysis(BaseModel):
    """The 12-field structured result for one document."""

    # 1. Executive Summary
    executive_summary: str = "Not specified"

    # 1b. Is the document still in force? Compared against the current date at
    # analysis time. Defaults keep older stored reports loading unchanged.
    validity_status: str = "not_specified"   # active|expired|not_yet_started|
                                             # no_end_date|not_specified
    validity_note: str = ""

    @field_validator("validity_status", mode="before")
    @classmethod
    def _known_validity(cls, v: object) -> str:
        """The model occasionally answers off-enum ("currently active"). Map it
        back, and fall through to not_specified — an unexpected value must never
        reach the template."""
        s = str(v or "").strip().lower().replace(" ", "_").replace("-", "_")
        if s in _VALIDITY:
            return s
        for known in _VALIDITY:
            if known != "not_specified" and known in s:
                return known
        if "expire" in s or "lapsed" in s:
            return "expired"
        if "active" in s or "in_force" in s or "current" in s:
            return "active"
        return "not_specified"

    # 2. Document classification
    document_type: str = "Not specified"  # "Lease Agreement" / "NDA" / etc.
    purpose: str = "Not specified"

    # 3. Parties
    parties: List[Party] = Field(default_factory=list)

    # 4. Important dates
    important_dates: List[ImportantDate] = Field(default_factory=list)

    # 5. Financial terms
    financial_terms: List[FinancialItem] = Field(default_factory=list)

    # 6. Termination & Renewal
    termination: Optional[Clause] = None
    renewal: Optional[Clause] = None

    # 7. Liability & Indemnity
    liability: Optional[Clause] = None

    # 8. Confidentiality
    confidentiality: Optional[Clause] = None

    # 9. Other notable clauses (governing law, dispute resolution, etc.)
    other_clauses: List[Clause] = Field(default_factory=list)

    # 10. Red flags
    red_flags: List[RedFlag] = Field(default_factory=list)

    # 11. Overall risk
    risk: RiskAssessment = Field(default_factory=RiskAssessment)

    # 12. Recommendations + questions
    recommendations: List[str] = Field(default_factory=list)
    recommended_questions: List[str] = Field(default_factory=list)

    # 13. Property profile (only populated when analyzing property documents)
    property_details: Optional[PropertyDetails] = None

    # ------------------- metadata about the analysis itself -------------------
    generated_at: datetime = Field(default_factory=datetime.utcnow)
    model: Optional[str] = None
    tokens_used: Optional[int] = None
    notes: Optional[str] = None      # e.g. "Doc truncated to first 30k chars"
