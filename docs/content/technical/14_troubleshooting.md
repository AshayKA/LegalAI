# 14. Troubleshooting

## "OCR fallback skipped — Tesseract not on PATH"

The Tesseract binary isn't installed (or isn't on `PATH`). The app still
works for text-based PDFs and DOCX — only scanned-image PDFs/images are
affected. Install Tesseract (see Chapter 5) and restart.

## Embedding calls fail with `AADSTS7000215`

The Azure App Registration client secret has expired. Regenerate it in
Azure Portal → App Registrations → Certificates & Secrets, update
`AZURE_OPENAI_API_KEY` in `.env`, and restart the app.

## "Document not ready (status=analyzing)" when downloading PDF

The pipeline is still running. Check `data/app.log` for progress; typical
analysis takes 5–15 seconds for a 10-page document.

## ChromaDB collection name errors

Chroma collection names must match `^[a-zA-Z0-9_-]{3,63}$`. The
`_safe_collection_name` helper sanitises doc IDs, but if you ever rename
a doc_id manually, make sure it still passes.

## Streaming chat hangs / no tokens appear

Browser dev tools → Network → `chat/stream` request. Check the response
type is `text/event-stream`. If a reverse proxy is in front (only relevant
if you've deployed it), it likely needs `proxy_buffering off;`.

## Large file upload returns 413

You hit `INGEST_MAX_FILE_MB`. Increase it in `.env`, restart. Note that
analysis cost scales with document size.

## Logs

All logs go to stdout AND `data/app.log` (rotated by the OS when needed).
For more detail, set `LOG_LEVEL=DEBUG` in `.env`.
