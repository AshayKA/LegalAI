# 7. Data Flow per Feature

## 7.1 Upload + Ingestion

[SCREENSHOT: dashboard_upload.png | Drop a file on the dashboard]

Frontend: `web/static/js/dashboard.js` posts the file as multipart to
`/api/upload`.

Server side (`src/api/routes.py:api_upload`):

1. Saves to a temp directory.
2. Calls `DocumentService.process_upload(tmp_path, filename)`.
3. `IngestionPipeline.ingest`:
   - Allocates `doc_id = uuid4().hex[:12]`
   - Copies the file to `data/uploads/<doc_id><ext>` (canonical name)
   - Runs `DocumentExtractor.extract(stored)` — PyMuPDF, pdfplumber fallback,
     per-page OCR rescue for pages with under `OCR_MIN_TEXT_LENGTH` chars
   - Runs `LegalChunker.chunk(doc_id, pages)`
4. SQLite history is updated to `status="analyzing"`.
5. `VectorStore.index_chunks(doc_id, chunks)` — `EmbeddingsService.embed_batch`
   then `chroma_collection.upsert(...)` into a new collection named `doc_<id>`.
6. `LegalAnalyzer.analyze(doc)` is run (see 7.2).
7. Analysis JSON is written to `data/reports/<doc_id>.json` and the history
   row is updated to `status="ready"`.

## 7.2 Structured Analysis (12 fields)

[DIAGRAM: analysis_call.png | Single JSON call with paged document text]

`src/analysis/analyzer.py:LegalAnalyzer.analyze`:

1. `build_paged_text(doc)` joins all `PageText` objects with `---- PAGE n ----`
   markers; truncates at ~110k chars to leave room for the response.
2. Builds messages: ANALYSIS_SYSTEM prompt + paged text as user message.
3. Calls `LLMClient.complete_json(...)` (JSON-mode, `temperature=0.0`).
4. Validates the response against `LegalAnalysis` Pydantic schema.
5. Returns the validated object, with `notes` populated if truncation
   happened.

## 7.3 Ask-AI Chat (RAG)

See Chapter 8 for the full pipeline.

[SCREENSHOT: doc_chat_panel.png | The sticky chat panel on the result page]

## 7.4 Explain Like I'm 15

Frontend: a "Sparkles" button inside each collapsible clause card sends the
clause text to `/api/eli15`. Server returns a single non-streamed completion
using `ELI15_SYSTEM`. UI shows the rewritten text in a centered modal.

## 7.5 PDF Report Export

GET `/api/report.pdf/<doc_id>`:

1. Loads the stored analysis JSON.
2. Calls `report.pdf_builder.build_report_pdf(...)`.
3. Streams the bytes back as `application/pdf`, content-disposition attachment.
