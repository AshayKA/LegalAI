# 10. Database Schema

## SQLite (`data/app.db`)

One table:

```
CREATE TABLE documents (
    doc_id              TEXT PRIMARY KEY,
    original_filename   TEXT NOT NULL,
    file_ext            TEXT NOT NULL,
    file_size_bytes     INTEGER NOT NULL DEFAULT 0,
    total_pages         INTEGER NOT NULL DEFAULT 0,
    total_chars         INTEGER NOT NULL DEFAULT 0,
    used_ocr            INTEGER NOT NULL DEFAULT 0,
    status              TEXT NOT NULL,
    error               TEXT,
    analysis_json_path  TEXT,
    document_type       TEXT,
    risk_level          TEXT,
    uploaded_at         TEXT NOT NULL,
    analyzed_at         TEXT
);
CREATE INDEX idx_documents_uploaded_at ON documents(uploaded_at DESC);
```

`status` values: `ingesting`, `analyzing`, `ready`, `error`.

The `document_type` and `risk_level` are denormalised from the analysis JSON
so the recents list doesn't have to load every JSON file.

## ChromaDB (`data/vectorstore/`)

PersistentClient. One collection per document, named `doc_<safe_doc_id>`.
Each collection stores per-chunk:

- `id` — chunk_id (e.g. `<doc_id>_chunk_0042`)
- `document` — chunk text
- `embedding` — 3072-dim float vector
- `metadata` — flat dict (Chroma constraint): `doc_id`, `page_num`,
  `chunk_index`, `char_start`, `char_end`, `section_heading`

Delete a document → delete the entire collection. No orphan chunks possible.

## Filesystem

```
data/
├── uploads/<doc_id>.<ext>           canonical copy of every uploaded file
├── reports/<doc_id>.json            one LegalAnalysis serialisation per doc
├── vectorstore/<chroma-internals>
├── cache/embeddings/                diskcache for embedding vectors
├── cache/query_expansion/           diskcache for LLM paraphrases
├── app.db                           SQLite history
└── app.log                          rolling log file
```
