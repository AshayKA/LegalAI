# 12. Extending the System

## Swap to a different LLM provider

1. In `src/core/llm.py`, add a branch in `_get_sync` and `_get_async` for
   your provider (e.g. `openai`, `anthropic`, `gemini`).
2. In `src/core/embeddings.py`, add a parallel branch in `_get_client` and
   adjust `embed_text` / `embed_batch` if the SDK shape differs.
3. Update `.env`:
   ```
   LLM_PROVIDER=openai
   OPENAI_API_KEY=...
   ```
4. Restart `app.py`. The singleton caches are per-process, so no clear is
   needed.

If you change the embedding model dimensions, you'll need to delete the
existing Chroma collections under `data/vectorstore/` so they rebuild at the
new dimensionality.

## Add a new field to the structured analysis

1. Add the field to `LegalAnalysis` in `src/analysis/schema.py`.
2. Update the schema block inside `ANALYSIS_SYSTEM` in
   `src/analysis/prompts.py` to describe the new field.
3. Add a rendering block to `web/templates/doc.html`.
4. Add a rendering block to `src/report/pdf_builder.py`.

No migration is needed for stored JSONs — Pydantic ignores unknown fields
and fills missing ones with defaults.

## Add support for a new document type / file extension

1. Add the extension to `SUPPORTED_PDF` / `SUPPORTED_DOCX` /
   `SUPPORTED_IMAGE` in `src/ingestion/extractor.py`.
2. If it needs a new extraction path (e.g. RTF), add a method like
   `_extract_rtf` and dispatch in `extract(...)`.
3. The chunker, embeddings, vectorstore, analysis, and chat layers are
   format-agnostic — they operate on `PageText` and `Chunk`.

## Add a new RAG retrieval stage

The orchestrator in `src/chat/qa.py:_retrieve` is the integration point.
Insert your stage between MMR and the cross-encoder (or wherever fits).
Each stage takes `List[SearchResult]` in and returns `List[SearchResult]` out,
so they compose freely.
