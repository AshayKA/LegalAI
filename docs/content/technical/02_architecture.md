# 2. Architecture

The system is a small Flask app with five logical layers. Everything runs in
one Python process; persistence is on the local filesystem (SQLite for
metadata, Chroma for vectors, JSON files for analysis results).

[DIAGRAM: architecture.png | High-level request flow from upload to result page]

## Layers

1. **Web UI** — Jinja2 templates served by Flask, styled with Tailwind CDN and
   Lucide icons. Vanilla JavaScript handles drag-drop upload, search, the
   streaming chat, and the ELI15 modal. No build pipeline.

2. **API** — A Flask blueprint (`src/api/routes.py`) exposing JSON endpoints for
   upload, recents, doc retrieval, chat, ELI15, PDF download, and delete.

3. **Application services** — Coordination layer:
   - `analysis.service.DocumentService` runs the end-to-end pipeline for one
     upload: ingest → index → analyze → persist → history.
   - `chat.qa.ChatOrchestrator` runs the Ask-AI RAG pipeline per question.

4. **Core libraries** —
   - `core.embeddings` — Azure OpenAI text-embedding-3-large with persistent
     diskcache. Provider abstraction lets you swap to OpenAI / Gemini.
   - `core.vectorstore` — ChromaDB, one collection per document.
   - `core.llm` — Sync + streaming LLM client, supports JSON-mode for the
     structured analyzer.

5. **Ingestion + retrieval primitives** —
   - `ingestion.extractor`, `ingestion.ocr`, `ingestion.chunker`
   - `retrieval.query_analyzer`, `retrieval.query_expander`,
     `retrieval.hybrid_search`, `retrieval.mmr`, `retrieval.reranker`,
     `retrieval.citation_validator`

## Request flow: a new upload

[DIAGRAM: upload_flow.png | Sequence diagram of a single upload]

1. User drops a file on the dashboard.
2. Browser POSTs to `/api/upload` as `multipart/form-data`.
3. Flask saves it to a temp file, calls `DocumentService.process_upload`.
4. `IngestionPipeline.ingest` extracts text (PyMuPDF, pdfplumber fallback,
   per-page OCR rescue) and chunks it with `LegalChunker`.
5. `VectorStore.index_chunks` embeds each chunk and upserts into a new
   per-document Chroma collection.
6. `LegalAnalyzer.analyze` builds a paged-text view and asks the LLM for a
   JSON object conforming to `LegalAnalysis`.
7. The analysis JSON is written to `data/reports/<doc_id>.json`; the
   SQLite history row is updated to status="ready".
8. The API returns `{ doc_id, status, ... }` and the browser redirects to
   `/doc/<doc_id>`.

## Request flow: an Ask-AI question

[DIAGRAM: chat_flow.png | The 8-stage RAG pipeline]

See Chapter 8 for the full RAG pipeline walkthrough. The short version:
question → query analyzer → query expander → hybrid retriever → MMR →
optional cross-encoder → context assembly → streaming LLM → citation
validator → answer.
