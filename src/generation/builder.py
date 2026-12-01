"""
DocumentBuilder — generates a dynamic questionnaire for a document type, then
drafts the full document from the user's answers (in EN/HI/KN).
"""
from __future__ import annotations

import logging
from typing import Dict, Optional

from ..core.llm import LLMClient, get_llm
from .prompts import (
    GENERATE_SYSTEM, QUESTION_SYSTEM,
    build_general_user_message, build_generate_user_message,
    build_questions_user_message,
)
from .schema import GeneratedDocument, Questionnaire, QuestionField

logger = logging.getLogger(__name__)

# Sentinel type for the free-form "describe any document" builder.
GENERAL_DOC_TYPE = "General Document"


class DocumentBuilder:
    def __init__(self, llm: Optional[LLMClient] = None, settings=None):
        from ..config import get_settings
        self.settings = settings or get_settings()
        self.llm = llm or get_llm()
        self._q_cache: Dict[str, Questionnaire] = {}

    # ---------------------------------------------------------- questions

    def questions(self, doc_type: str) -> Questionnaire:
        doc_type = (doc_type or "").strip()

        # Free-form builder: a fixed, simple intake — no LLM round-trip needed.
        if doc_type == GENERAL_DOC_TYPE:
            return Questionnaire(doc_type=doc_type, fields=[
                QuestionField(
                    key="description", label="Describe the document you need",
                    type="textarea", required=True,
                    placeholder="e.g. A 6-month consulting agreement between Acme Pvt Ltd and "
                                "Ravi Kumar for software work at ₹50,000/month with a 30-day notice period."),
                QuestionField(
                    key="parties", label="Who is it between? (names / roles)",
                    type="text", required=False,
                    placeholder="e.g. Acme Pvt Ltd and Ravi Kumar"),
                QuestionField(
                    key="details", label="Any specific terms or clauses to include",
                    type="textarea", required=False,
                    placeholder="e.g. Confidentiality, IP ownership, payment schedule"),
                QuestionField(
                    key="title", label="Preferred title (optional)",
                    type="text", required=False,
                    placeholder="e.g. Consulting Agreement"),
            ])

        if doc_type in self._q_cache:
            return self._q_cache[doc_type]

        messages = [
            {"role": "system", "content": QUESTION_SYSTEM},
            {"role": "user", "content": build_questions_user_message(doc_type)},
        ]
        raw = self.llm.complete_json(messages, max_tokens=1500, temperature=0.0)

        fields = []
        for f in raw.get("fields", []):
            try:
                fields.append(QuestionField.model_validate(f))
            except Exception:
                continue
        if not fields:
            # Safe generic fallback so the UI never dead-ends.
            fields = [
                QuestionField(key="party_one", label="First Party / Sender", type="text"),
                QuestionField(key="party_two", label="Second Party / Recipient", type="text"),
                QuestionField(key="subject", label="Subject / Purpose", type="text"),
                QuestionField(key="details", label="Key details", type="textarea"),
                QuestionField(key="date", label="Date", type="date"),
                QuestionField(key="place", label="Place", type="text"),
            ]
        # Always offer a free-form remarks field last, so users can add anything
        # the fixed fields missed or give the AI special instructions.
        fields.append(QuestionField(
            key="remarks",
            label="Additional remarks or instructions",
            type="textarea",
            required=False,
            placeholder="Anything else the AI should include or change? e.g. add a witness section, keep it to one page, use a formal tone.",
        ))
        q = Questionnaire(doc_type=doc_type, fields=fields)
        self._q_cache[doc_type] = q
        logger.info("Generated %d questions for %r", len(fields), doc_type)
        return q

    # --------------------------------------------------------- generation

    def generate(
        self, doc_type: str, answers: Dict[str, str], language: str = "en",
    ) -> GeneratedDocument:
        if (doc_type or "").strip() == GENERAL_DOC_TYPE:
            user_msg = build_general_user_message(answers, language)
        else:
            user_msg = build_generate_user_message(doc_type, answers, language)
        messages = [
            {"role": "system", "content": GENERATE_SYSTEM},
            {"role": "user", "content": user_msg},
        ]
        raw = self.llm.complete_json(
            messages,
            max_tokens=self.settings.llm.max_tokens,
            temperature=0.1,
        )
        doc = GeneratedDocument(
            doc_type=doc_type,
            title=raw.get("title") or doc_type,
            body=raw.get("body") or "",
            language=language,
        )
        doc.model = self.settings.llm.azure_deployment
        usage = self.llm.get_stats().get("last_usage")
        if usage:
            doc.tokens_used = usage["total_tokens"]
        logger.info(
            "Generated %r (%s): %d chars", doc_type, language, len(doc.body)
        )
        return doc


_singleton: Optional[DocumentBuilder] = None


def get_builder() -> DocumentBuilder:
    global _singleton
    if _singleton is None:
        _singleton = DocumentBuilder()
    return _singleton
