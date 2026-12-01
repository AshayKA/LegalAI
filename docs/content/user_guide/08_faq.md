# Frequently Asked Questions

## Is my data private?

Yes. Catalyst Legal AI runs locally on your machine. Your uploaded documents
are stored in a `data/` folder on your computer. The text of each document
is sent to the AI provider you configured (e.g. Azure OpenAI) so it can be
analyzed; the AI provider's own terms govern what happens to that text on
their side. No other party sees your documents.

If privacy is a critical concern, consult your AI provider's enterprise
data-handling agreement and consider local-only inference (see the
*Extending* chapter of the Technical Documentation).

## Is this legal advice?

No. Catalyst Legal AI generates analysis based on the text of one
document. It does not know your full situation, your jurisdiction, or any
relevant case law. For any decision that legally binds you, consult a
qualified lawyer.

## How accurate is the analysis?

The AI is good at extracting facts that are clearly stated in the document
(dates, amounts, parties, named clauses). It can be wrong when:

- The document is ambiguous or contradicts itself
- The document is very long and important content sits past the analysis
  cutoff (the chat still has full access)
- The document is heavily image-based and OCR garbled the text

Always cross-check important facts against the source document. The page
citations make this easy.

## Can I delete my documents?

Yes. On the dashboard, hover over any document in the recents list and
click the trash icon. This deletes:

- The uploaded file from `data/uploads/`
- The analysis JSON from `data/reports/`
- The chat search index from `data/vectorstore/`
- The history row from `data/app.db`

## Why does the chat sometimes refuse to answer?

The AI is configured to refuse rather than guess. If your document doesn't
actually contain the answer, it'll tell you it can't find it instead of
making something up. This is a feature, not a bug — try rephrasing or
checking the original.

## Can I use this for documents in other languages?

v1 is tuned for English. Other languages may work for the chat but the
structured 12-field analysis is calibrated for English documents.
Multilingual support is on the Phase 2 roadmap.
