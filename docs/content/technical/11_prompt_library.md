# 11. Prompt Library

All system prompts live in `src/analysis/prompts.py`. Keeping them in one
file makes it easy to A/B test, version, and translate.

## ANALYSIS_SYSTEM

The 12-field structured analyzer. Eight rules:

1. **Source-bound** — only use the document text. Use `"Not specified"` /
   empty list when a field is absent. No hallucinated dates, amounts, names.
2. **Preserve numbers, dates, names** — quote exactly as they appear.
3. **Page numbers** — populate `page` from the `---- PAGE n ----` markers.
4. **Plain English** — summaries in non-lawyer language; use `excerpt` for
   verbatim quotes.
5. **Red flags** — list of common patterns to flag (auto-renewal, unilateral
   change, broad indemnity, no refund, mandatory arbitration with class
   waiver, etc.). Don't fabricate.
6. **Risk score** — integer 0–100, three bands with `risk.level` agreeing.
7. **JSON only** — one valid object, no prose, no fences.
8. **Schema** — embedded literal JSON schema with all 12 fields.

Tuned at `temperature=0` for determinism.

## ELI15_SYSTEM

Plain-English rewriter. Rules:

- Use everyday words; gloss any legal term on first mention.
- Preserve all substantive meaning — don't drop obligations, dates, amounts.
- Aim ~9th-grade reading level.
- Return only the rewritten text, no preamble.

Tuned at `temperature=0.3`.

## CHAT_SYSTEM

Ask-AI Q&A. Five rules:

1. **Source-bound** — only answer from the provided CONTEXT chunks.
2. **Cite pages** with `[p. N]`.
3. **Plain English** — minimise legalese; short quotes when needed.
4. **Be concise** — match length to the question.
5. **Disclaimer** appended only when the user is clearly asking for legal
   advice ("Should I sign this?", "Can they sue me?").

Tuned at `temperature=0.2`.
