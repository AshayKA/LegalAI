# 3. Tech Stack

| Layer            | Library                                    | Why                                   |
|------------------|--------------------------------------------|---------------------------------------|
| Backend          | Flask 3.0 + Python 3.12                    | Minimal, well-known, fast to iterate  |
| PDF extraction   | PyMuPDF (primary), pdfplumber (fallback)   | Two complementary engines             |
| DOCX extraction  | python-docx                                | Text + table content                  |
| OCR              | pytesseract + Pillow                       | Free, runs on the binary on $PATH     |
| Embeddings       | Azure OpenAI text-embedding-3-large (3072d)| Reuses existing project credentials   |
| Vector DB        | ChromaDB (PersistentClient)                | Local, no server process              |
| Sparse retrieval | rank-bm25                                  | Pure-Python BM25 for hybrid search    |
| Reranker         | sentence-transformers cross-encoder        | Optional, lazy-loaded                 |
| LLM              | Azure OpenAI gpt-4o-mini                   | Provider-abstracted                   |
| PDF reports      | ReportLab                                  | Pure-Python, programmable             |
| UI               | Jinja2 + Tailwind CDN + Lucide icons       | No build pipeline                     |
| Storage          | SQLite (history) + JSON files (reports)    | Local, no DB server                   |
| Caching          | diskcache                                  | Persistent embedding + expansion cache|

## What we explicitly did NOT use

- **No React / Vue / SvelteKit** — vanilla JS + server-rendered Jinja keeps
  the surface area tiny and reload cycle instant.
- **No FastAPI** — Flask's synchronous model fits the single-user case and
  avoids the async-everywhere refactor.
- **No external auth provider** — v1 is single-user local. Auth gets added
  if/when the product is multi-user.
- **No managed vector DB (Pinecone / Weaviate / Qdrant cloud)** — Chroma
  PersistentClient on disk is free and ships with the app.
