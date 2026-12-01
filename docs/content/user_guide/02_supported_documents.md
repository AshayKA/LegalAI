# Supported Documents

## File types

- **PDF** (`.pdf`) — both real-text PDFs and scanned image PDFs
- **Word** (`.docx`)
- **Images** (`.jpg`, `.png`, `.tiff`, `.bmp`) — processed by OCR

Maximum file size: **25 MB** (you can change this in settings if you need
more).

## Examples of documents that work well

- Residential and commercial leases
- Non-disclosure agreements (NDAs)
- Employment offer letters and contracts
- Vendor agreements and purchase orders
- Service agreements (SaaS, consulting, freelance)
- Insurance policies (auto, health, home)
- Loan agreements
- Tax notices and government letters
- Invoices and statements
- Academic certificates and offer letters
- General "what does this mean?" PDFs

## What doesn't work as well

- Handwritten documents — OCR struggles with cursive
- Very long documents (over ~120 pages) — the structured analysis is based
  on the first ~110k characters, though the chat has access to everything
- Heavy tables-only documents (financial statements) — works, but the chat
  is better than the structured report for these
- Foreign language documents — v1 is tuned for English. Multilingual
  support is planned for Phase 2.
