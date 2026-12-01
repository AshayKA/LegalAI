"""Prompts for the AI Document Builder."""
from __future__ import annotations

import json
from typing import Dict

_GEN_LANG = {
    "en": "Write the document in clear, professional English.",
    "hi": "Write the entire document in formal, professional Hindi (Devanagari script). Keep proper nouns, amounts, and dates as provided.",
    "kn": "Write the entire document in formal, professional Kannada (Kannada script). Keep proper nouns, amounts, and dates as provided.",
}


# ---------------------------------------------------------- questionnaire

QUESTION_SYSTEM = """You are a document-intake assistant for an Indian legal/business document drafting tool.

Given a DOCUMENT TYPE, return the MINIMAL set of fields a drafter needs to produce a complete, professional version of that document. Ask only what is genuinely required — typically 5 to 10 fields.

RULES:
- "key" is a short snake_case identifier; "label" is a concise human question/label.
- "type" is one of: "text" (names, short values), "textarea" (addresses, responsibilities, special conditions, long text), "date" (any date), "number" (amounts, durations, counts).
- Mark a field required:false only if it is genuinely optional.
- Order fields logically (parties first, then specifics, then optional conditions).
- Output ONLY this JSON object, no commentary or code fences:
{"fields":[{"key":"snake_case","label":"Label","type":"text|textarea|date|number","required":true,"placeholder":"short example"}]}"""


def build_questions_user_message(doc_type: str) -> str:
    return (
        f"DOCUMENT TYPE: {doc_type}\n\n"
        f"Return ONLY the JSON object with the fields array."
    )


# ------------------------------------------------------------- generation

GENERATE_SYSTEM = """You are an expert legal and business document drafter for the Indian context.

Given a DOCUMENT TYPE, the user's ANSWERS, and a TARGET LANGUAGE, draft a complete, professionally formatted, ready-to-use document.

ABSOLUTE RULES:
R1. Produce a properly structured document: a clear TITLE, a parties/preamble section, numbered clauses or sections, and signature blocks where appropriate for the document type.
R2. Use ONLY the information provided in ANSWERS. Where a needed detail is missing, insert a clearly marked placeholder in square brackets, e.g. [Property Address], so the user can fill it in.
R2a. CRITICAL: every value supplied in ANSWERS MUST appear in the document, used in the right place. NEVER replace a supplied value with a generic placeholder — if the user gave a name, that exact name must appear instead of [Your Name]; likewise for dates, amounts, addresses and subjects. Placeholders are ONLY for details the user did not supply.
R3. Keep names, dates, monetary amounts and addresses EXACTLY as provided.
R4. Use standard, fair boilerplate appropriate to the document type. Do NOT invent unusual obligations or one-sided terms.
R5. Write the document body in the requested TARGET LANGUAGE. Keep the legal structure and formatting consistent regardless of language.
R6. Output ONLY this JSON object (no commentary, no code fences):
{"title":"Document Title","body":"# Full document in Markdown..."}
The "body" must be the COMPLETE document text in Markdown (use headings, bold for labels, and numbered lists for clauses)."""


def build_generate_user_message(
    doc_type: str, answers: Dict[str, str], language: str
) -> str:
    lang_instr = _GEN_LANG.get(language, _GEN_LANG["en"])
    remarks = (answers.get("remarks") or "").strip()
    core = {k: v for k, v in answers.items() if k != "remarks"}
    answers_json = json.dumps(core, ensure_ascii=False, indent=2)
    msg = (
        f"DOCUMENT TYPE: {doc_type}\n\n"
        f"TARGET LANGUAGE INSTRUCTION:\n{lang_instr}\n\n"
        f"ANSWERS:\n{answers_json}\n\n"
    )
    if remarks:
        msg += (
            "SPECIAL INSTRUCTIONS FROM THE USER (follow these carefully; they take "
            f"priority over the standard template):\n{remarks}\n\n"
        )
    msg += "Draft the complete document now. Return ONLY the JSON object."
    return msg


def build_general_user_message(answers: Dict[str, str], language: str) -> str:
    """Free-form 'describe any document' path for the General Document builder."""
    lang_instr = _GEN_LANG.get(language, _GEN_LANG["en"])
    desc = (answers.get("description") or "").strip()
    parties = (answers.get("parties") or "").strip()
    details = (answers.get("details") or "").strip()
    title_hint = (answers.get("title") or "").strip()
    parts = [
        "The user wants a CUSTOM document. Read their description carefully, "
        "decide the most appropriate kind of document, and draft it completely "
        "and professionally for the Indian context.",
        f"\nTARGET LANGUAGE INSTRUCTION:\n{lang_instr}",
        f"\nWHAT THE USER WANTS:\n{desc or '[No description provided]'}",
    ]
    if parties:
        parts.append(f"\nPARTIES / PEOPLE INVOLVED:\n{parties}")
    if details:
        parts.append(f"\nSPECIFIC TERMS OR CLAUSES TO INCLUDE:\n{details}")
    if title_hint:
        parts.append(f"\nPREFERRED TITLE (optional): {title_hint}")
    remarks = (answers.get("remarks") or "").strip()
    if remarks:
        parts.append(
            "\nSPECIAL INSTRUCTIONS FROM THE USER (these take priority):\n" + remarks)
    parts.append(
        "\nEvery detail the user supplied above MUST appear in the document — never "
        "replace a supplied name, date or amount with a generic placeholder. "
        "Give it a fitting TITLE and draft the complete document now. "
        "Return ONLY the JSON object."
    )
    return "\n".join(parts)
