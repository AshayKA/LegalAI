# 6. Configuration Reference

All configuration is read from `.env` via `src/config/settings.py`. The
`Settings` model is a singleton — first call to `get_settings()` parses and
caches; subsequent calls return the cached instance.

## LLM

| Env var                              | Default                        | Purpose                                  |
|--------------------------------------|--------------------------------|------------------------------------------|
| `LLM_PROVIDER`                       | `azure_openai`                 | Currently `azure_openai`; abstraction in place to add `openai`, `anthropic`, `gemini` |
| `AZURE_OPENAI_API_KEY`               | —                              | Required                                  |
| `AZURE_OPENAI_ENDPOINT`              | —                              | Required                                  |
| `AZURE_OPENAI_API_VERSION`           | `2024-08-01-preview`           |                                          |
| `AZURE_OPENAI_DEPLOYMENT`            | `gpt-4o-mini`                  | Generation deployment name                |
| `AZURE_OPENAI_EMBEDDING_DEPLOYMENT`  | `text-embedding-3-large`       | Embedding deployment name                 |
| `AZURE_OPENAI_EMBEDDING_DIMENSIONS`  | `3072`                         |                                          |
| `LLM_MAX_TOKENS`                     | `4096`                         |                                          |
| `LLM_TEMPERATURE`                    | `0.1`                          | Default for arbitrary completions        |
| `LLM_ANALYSIS_TEMPERATURE`           | `0.0`                          | Structured 12-field report — deterministic |
| `LLM_CHAT_TEMPERATURE`               | `0.2`                          | Ask-AI                                   |

## RAG

| Env var                  | Default | Purpose                                       |
|--------------------------|---------|-----------------------------------------------|
| `RAG_CHUNK_SIZE`         | `1000`  | Target chunk size in chars                    |
| `RAG_CHUNK_OVERLAP`      | `150`   | Char overlap between adjacent chunks          |
| `RAG_DENSE_TOP_K`        | `20`    | Top-k from dense retrieval per query          |
| `RAG_SPARSE_TOP_K`       | `20`    | Top-k from BM25 per query                     |
| `RAG_FINAL_TOP_K`        | `8`     | Final number of chunks passed to the LLM      |
| `RAG_MMR_LAMBDA`         | `0.5`   | 1.0 = pure relevance, 0.0 = pure diversity    |
| `RAG_USE_RERANKER`       | `false` | Always-on cross-encoder; user can also enable per-question via UI |
| `RAG_RERANKER_MODEL`     | `cross-encoder/ms-marco-MiniLM-L-6-v2` | sentence-transformers model name |
| `RAG_USE_QUERY_EXPANSION`| `true`  | LLM-paraphrase expansion (cached)             |

## Ingestion

| Env var                          | Default | Purpose                                      |
|----------------------------------|---------|----------------------------------------------|
| `INGEST_USE_OCR_FALLBACK`        | `true`  | OCR pages with < `OCR_MIN_TEXT_LENGTH` chars |
| `INGEST_OCR_MIN_TEXT_LENGTH`     | `50`    |                                              |
| `INGEST_MAX_FILE_MB`             | `25`    | Hard upload limit                            |

## Storage

| Env var             | Default                  |
|---------------------|--------------------------|
| `DATA_DIR`          | `data`                   |
| `UPLOADS_DIR`       | `data/uploads`           |
| `REPORTS_DIR`       | `data/reports`           |
| `VECTORSTORE_DIR`   | `data/vectorstore`       |
| `CACHE_DIR`         | `data/cache`             |
| `SQLITE_DB_PATH`    | `data/app.db`            |

## Web app

| Env var       | Default       |
|---------------|---------------|
| `FLASK_HOST`  | `127.0.0.1`   |
| `FLASK_PORT`  | `5000`        |
| `FLASK_DEBUG` | `true`        |

## Logging

| Env var      | Default          |
|--------------|------------------|
| `LOG_LEVEL`  | `INFO`           |
| `LOG_FILE`   | `data/app.log`   |
