# 4. Repository Layout

```
LegalAI/
├── app.py                          Flask entry point
├── requirements.txt
├── .env.example                    template — copy to .env, fill in keys
├── README.md
│
├── src/
│   ├── config/
│   │   └── settings.py             Pydantic-validated settings from .env
│   ├── ingestion/
│   │   ├── extractor.py            PDF + DOCX + image text extraction
│   │   ├── ocr.py                  Tesseract OCR fallback
│   │   ├── chunker.py              legal-aware section chunker
│   │   ├── models.py               Document, Chunk, PageText
│   │   └── pipeline.py             orchestrator
│   ├── core/
│   │   ├── embeddings.py           Azure OpenAI + diskcache
│   │   ├── vectorstore.py          ChromaDB per-doc collections
│   │   └── llm.py                  sync + streaming + JSON-mode client
│   ├── analysis/
│   │   ├── schema.py               LegalAnalysis + nested Pydantic models
│   │   ├── prompts.py              ANALYSIS_SYSTEM, ELI15_SYSTEM, CHAT_SYSTEM
│   │   ├── analyzer.py             runs the 12-field structured analysis
│   │   └── service.py              end-to-end DocumentService
│   ├── retrieval/
│   │   ├── query_analyzer.py       intent classification (regex)
│   │   ├── query_expander.py       LLM paraphrase expansion (cached)
│   │   ├── hybrid_search.py        dense + BM25 + RRF
│   │   ├── mmr.py                  Maximal Marginal Relevance
│   │   ├── reranker.py             cross-encoder (optional)
│   │   └── citation_validator.py   [p. N] post-process check
│   ├── chat/
│   │   └── qa.py                   ChatOrchestrator (sync + async stream)
│   ├── storage/
│   │   └── history.py              SQLite upload + analysis history
│   ├── report/
│   │   └── pdf_builder.py          ReportLab branded report
│   └── api/
│       └── routes.py               Flask blueprint
│
├── web/
│   ├── templates/                  base.html, index.html, doc.html, _recents.html
│   └── static/
│       ├── css/styles.css
│       └── js/dashboard.js, doc.js
│
├── data/                           Local user data — gitignored
│   ├── uploads/                    canonical copies of uploaded files
│   ├── reports/                    one JSON per analysis
│   ├── vectorstore/                Chroma persistent dir
│   ├── cache/                      diskcache for embeddings + expansions
│   └── app.db                      SQLite history
│
└── docs/                           Documentation generators
    ├── common.py                   shared markdown -> ReportLab pipeline
    ├── build_technical_doc.py
    ├── build_user_guide.py
    ├── content/{technical,user_guide}/*.md
    ├── assets/{screenshots,diagrams}/
    └── output/                     generated PDFs
```
