"""
Document-type catalog for the AI Document Builder.

Organised by category for the picker UI. The questionnaire for each type is
generated dynamically by the LLM (see builder.py), so adding a type here is
enough — no per-type field coding required.
"""
from __future__ import annotations

from typing import Dict, List

CATALOG: Dict[str, Dict[str, object]] = {
    "legal": {
        "label": "Legal Documents",
        "icon": "scale",
        "types": [
            "Rental Agreement", "Sale Agreement", "Service Agreement",
            "Partnership Agreement", "Legal Notice", "Affidavit",
            "Declaration", "Undertaking", "Power of Attorney", "Memorandum",
        ],
    },
    "business": {
        "label": "Business Documents",
        "icon": "briefcase",
        "types": [
            "Non-Disclosure Agreement (NDA)", "Vendor Agreement",
            "Consultancy Agreement", "Service Contract", "Purchase Order",
            "Business Proposal", "Contract Letter", "Terms & Conditions",
        ],
    },
    "hr": {
        "label": "HR Documents",
        "icon": "users",
        "types": [
            "Offer Letter", "Appointment Letter", "Employment Contract",
            "Experience Certificate", "Relieving Letter", "Warning Letter",
            "Performance Notice", "HR Policy",
        ],
    },
    "personal": {
        "label": "Personal Documents",
        "icon": "user",
        "types": [
            "Application", "Request Letter", "Authorization Letter",
            "Consent Letter", "Personal Declaration", "Personal Undertaking",
            "Personal Agreement",
        ],
    },
}


def all_types() -> List[str]:
    out: List[str] = []
    for cat in CATALOG.values():
        out.extend(cat["types"])  # type: ignore[arg-type]
    return out


def is_known_type(doc_type: str) -> bool:
    return doc_type in set(all_types())
