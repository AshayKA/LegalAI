# 1. Overview

Catalyst Legal AI is a single-user, locally-hosted document intelligence
assistant for legal and commercial documents — contracts, leases, NDAs,
employment offers, invoices, insurance policies, and more.

A user uploads a PDF, DOCX, or scanned image. The system:

1. Extracts the text (with OCR fallback for scanned pages)
2. Chunks it along legal section boundaries (Section / Article / Clause / numbered headings)
3. Embeds the chunks into a per-document Chroma collection
4. Runs a single structured-JSON LLM call to produce a 12-field analysis report
5. Renders the report in a browser dashboard
6. Lets the user chat with the document using a hybrid RAG pipeline
7. Lets the user export a branded PDF report

The product is positioned not as a "summary tool" but as an
**AI-powered document intelligence assistant** that surfaces risks, important
dates, financial obligations, and recommended next steps.

## Who this document is for

A developer joining the project who needs to understand the codebase,
contribute, and operate it locally. Read this end-to-end once, then dip back
in by chapter.

## What you will not find here

- A user manual (see the *Catalyst Legal AI — User Guide* PDF for that)
- Legal advice or domain commentary on contract clauses
- A production deployment guide — v1 is local-only by design
