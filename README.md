# Catalyst LegalAI™

**Upload. Understand. Decide.** — AI Copilot for legal documents.

A locally-hosted, single-user document intelligence platform for legal and
commercial documents — contracts, leases, NDAs, employment offers, invoices,
insurance policies, Indian property documents (Sale Deeds, Khata, RTC,
Mutation, Encumbrance Certificates, Tax Receipts), and more.

Upload a PDF, DOCX, or scanned image. Get a structured Risk-First report
in 10–20 seconds. Then chat with the document, switch the report between
English / Hindi / Kannada, compare two versions side-by-side, and download
a branded PDF.

> Catalyst LegalAI™ provides AI-generated analysis for informational
> purposes only and is not a substitute for professional legal advice.

---

## Read this first (handover note for another Claude agent)

This is a personal project being built incrementally. The product vision is
captured in three source documents in the project root:

- `Catalist Legal AInew.docx` — vision + 16-module catalog
- `Catalyst Legal AI_UIUX.doc`   — UX philosophy ("show risk first", lawyer workflow)
- `Catalyst Legal AI_WireFrame.docx` — information architecture / page map

You don't need to read them to extend the codebase — this README is the
single source of truth for "what's built, why, and how to add to it".
But if anything below conflicts with those docs, the docs are the
ground truth for product intent.

**Scope discipline matters here.** The original vision lists 16 modules,
voice assistant, mobile app, billing, multi-user team management, WhatsApp
imports, etc. The owner has explicitly deferred most of those. The
[Scope](#scope) section below lists what's IN and OUT for this MVP. If a
request seems to land in OUT territory, surface it before building.

---

## What's built (v2 — 5 user-facing capabilities)

### 1. Lawyer-centric workspace: Client → Matter → Documents
Every document lives inside a **Matter** (a single engagement / case),
which belongs to a **Client** (the person or company you're working for).
This is the Harvey AI / Notion-style structure the UIUX doc demanded
instead of a flat document dashboard. A sentinel `Unassigned` client +
`Inbox` matter exists so quick uploads never need a Client first.

**Where:** dashboard → click a client → click a matter → click a document.
The breadcrumb on every page walks the full hierarchy.

### 2. Risk-First, 3-panel document view
- **Left panel** — Risk-First card with overall score + **4-axis risk
  heatmap** (Liability / Termination / Financial / Compliance). Section
  navigation below.
- **Center panel** — Tabbed **Report ↔ PDF**. Embedded PDF viewer.
  Clicking any `[p. N]` citation in the report or chat auto-switches to
  the PDF tab and jumps to that page.
- **Right panel** — Sticky **Ask AI** chat with Deep-search toggle and
  reply-language picker.

The report itself is ordered **Red Flags first**, then Summary, then
Property Profile (if applicable), then everything else — explicitly NOT
"summary first". This is per Principle 1 of the UIUX doc: lawyers want
risk before context.

### 3. Live async upload pipeline
`POST /api/upload` returns `202 + job_id` immediately. The browser polls
`/api/jobs/<id>` every ~600ms. The user sees a progress bar + 4-stage
checklist filling in real-time:

```
Extracting text → Identifying sections → Indexing for search → Analyzing document
```

Each stage flips circle → spinner → green-check. State lives in a
thread-safe in-memory `ProgressStore` ([src/analysis/progress.py](src/analysis/progress.py)).
Old jobs are GC'd after 10 minutes. No queue, no Redis — it's single-user
local.

### 4. Multi-language: English / Hindi / Kannada
**Four surfaces** where language matters:

| Surface | Where | Behaviour |
|---|---|---|
| **Source detection** | Doc page header chip "Source: Hindi" | Auto, no UI toggle. Devanagari/Kannada Unicode-block count first; `langdetect` fallback. |
| **Report output language** | Top-right `EN \| HI \| KN` picker | First switch ~8s (LLM call). Cached as `data/reports/<doc_id>.<lang>.json`. Subsequent switches instant. |
| **Chat reply language** | Chat panel `EN \| HI \| KN` picker | Independent of report language. Citations stay as `[p. N]` regardless. |
| **PDF download** | "Download PDF" button | Honors current report language. Bundled Noto Sans Devanagari + Kannada fonts in `src/report/fonts/`. |

What translates: prose fields (summary, clause descriptions, risk
rationale, recommendations, questions). What stays verbatim: party names,
dates, money amounts, clause excerpts, page-number citations, severity
enum, risk level enum.

### 5. Property AI profile
When a Matter is tagged `matter_type=property`, the analyzer appends a
~70-line property prompt addendum and the LLM populates an additional
`property_details` block on the analysis:

- Property doc-type classification (Sale Deed / Khata / RTC / Mutation /
  EC / Tax Receipt / Lease Deed / Other)
- Identifiers: address, Survey No, Khata No, extent
- Ownership: current owner, previous owners (title chain), chain-complete
  flag, ownership status
- Registration: number, date, sub-registrar office
- Encumbrance: status + list
- Missing-documents checklist
- Verification checklist with verified / missing / unclear per row
- **Property-specific 4-axis risk** (Ownership / Documentation /
  Encumbrance / Compliance) — separate from the generic risk dimensions

The doc page renders a dedicated amber-tinted Property Profile section.
Non-property docs never see the addendum (saves tokens).

### 6. Contract Comparison (bonus 5th feature)
Inside a Matter with ≥2 ready documents, a **"Compare versions"** button
appears. Pick A (baseline) and B (proposed). One LLM call diffs both
analyses + raw text and returns a `ContractComparison` with:

- Verdict + risk delta (A score → B score, `higher_in_b | lower_in_b |
  unchanged` direction)
- Three columns: **Added in B** / **Removed from A** / **Modified** with
  severity + favors-A/B/both/neither chips per row
- Side-by-side A excerpt | B excerpt for each modified clause
- Financial / date change sub-tables
- Recommendations + questions

Results cached at `data/comparisons/<a>__<b>.json`. Direction is
sanity-checked against scores in the prompt rules (R5) so the LLM cannot
return `lower_in_b` when B's score is higher.

### Plus the v1 fundamentals (kept from earlier phases)

- **12-field structured analysis** (single JSON-mode call): Executive
  Summary, Document Type, Purpose, Parties, Important Dates, Financial
  Terms, Termination + Renewal + Liability + Confidentiality clauses,
  Other clauses, Red Flags (with severity + page), Risk (level + score
  0–100 + rationale + 4-axis dimensions), Recommendations, Recommended
  Questions.
- **8-stage Ask-AI RAG pipeline** (see [RAG section](#rag-pipeline-8-stages-detail))
- **Explain to Client** (formerly "Explain Like I'm 15") — one-click
  plain-English rewrite of any clause via a separate `ELI15_SYSTEM` prompt.
- **PDF report export** — branded ReportLab, per-language fonts.

---

## Quick start

### Prerequisites
- Python 3.12+
- An LLM API key (see **LLM Provider** section — Gemini is the recommended
  default outside the Volvo network)
- *(Optional)* Tesseract binary for OCR fallback on scanned docs

### 5-line setup

```bash
git clone https://github.com/AshayKA/LegalAI.git
cd LegalAI
python -m venv .venv
.venv\Scripts\Activate.ps1            # Windows PowerShell
# source .venv/bin/activate            # macOS / Linux
pip install -r requirements.txt
cp .env.example .env                  # then edit with your API key
python app.py
```

Open http://127.0.0.1:5000

### Tesseract (optional, for scanned-PDF OCR)
- **Windows**: https://github.com/UB-Mannheim/tesseract/wiki
- **macOS**: `brew install tesseract`
- **Linux**: `sudo apt install tesseract-ocr`

If Tesseract isn't installed, scanned PDFs and images fail gracefully —
text-based PDFs still work perfectly.

---

## LLM Provider

The codebase ships with a provider abstraction in [src/core/llm.py](src/core/llm.py)
and [src/core/embeddings.py](src/core/embeddings.py). Two providers are
recognised in the settings:

| Provider | Status | Use case |
|---|---|---|
| **`gemini`** (Google AI Studio) | **Implemented and the current default.** Reached via Gemini's OpenAI-compatible endpoint, so the existing OpenAI-SDK call sites work unchanged. Set `LLM_PROVIDER=gemini` + `GOOGLE_API_KEY` in `.env`. Free key: https://aistudio.google.com/apikey | **Recommended default for any non-Volvo machine.** |
| `genai_hub` (Volvo internal) | **Won't work outside Volvo's corporate network.** Endpoint is `api.volvogenaihubqa.volvogroup.net`. Mentioned only because the author developed against it; do not assume it's available. | Original development only. |
| `azure_openai` (generic Azure OpenAI) | Implemented but untested. Should work if you have an Azure OpenAI deployment. | If you have your own Azure tenant. |
| `openai` / `anthropic` | Not implemented yet — add a branch in `src/core/llm.py` / `embeddings.py` (same shape as the `gemini` branch). | Personal / public deployment. |

> **Gemini wiring (added 2026-06):** the `gemini` branch in
> [src/core/llm.py](src/core/llm.py) and [src/core/embeddings.py](src/core/embeddings.py)
> builds a plain `OpenAI`/`AsyncOpenAI` client pointed at
> `gemini_base_url` (default `https://generativelanguage.googleapis.com/v1beta/openai/`).
> Chat model comes from `LLM_MODEL_NAME` (default `gemini-2.0-flash`),
> embedding model from `AZURE_EMBED_DEPLOYMENT` (default `gemini-embedding-001`).
> JSON-mode, streaming, and embeddings all go through the compat endpoint.

### Swap the LLM provider (recommended: Gemini)

1. Pick a provider. **Gemini Free** is the easiest start: free tier covers
   ~1500 requests/day on `gemini-1.5-flash`, supports JSON-mode, supports
   streaming. Get a key at https://aistudio.google.com/.

2. Add a branch in [src/core/llm.py](src/core/llm.py)'s `_get_sync()` and
   `_get_async()`. The interface to honor is on the existing AzureOpenAI
   branch: `client.chat.completions.create(...)` accepting `messages`,
   `max_tokens`, `temperature`, `response_format`, `stream`.

3. Add a parallel branch in [src/core/embeddings.py](src/core/embeddings.py)'s
   `_get_client()`. The interface is `client.embeddings.create(input=...,
   model=...)` returning `.data[0].embedding`.

   - **If your provider doesn't have embeddings** (e.g. Anthropic does
     not), fall back to local `sentence-transformers` — e.g.
     `BAAI/bge-small-en-v1.5` (384-dim) or `all-MiniLM-L6-v2`. Both run
     on CPU, take ~30 MB RAM, are free. The vectorstore code is
     dimension-agnostic — change once in `.env` and **delete
     `data/vectorstore/` to rebuild** (existing collections were stored
     at 3072 dim).

4. Update [src/config/settings.py](src/config/settings.py) — add the new
   provider name to the `Literal` in `LLMSettings.provider`. Add env-var
   plumbing for the new key (look at how `GENAIHUB_API_KEY` /
   `AZURE_OPENAI_API_KEY` are wired in `_build_settings()` — same pattern).

5. Update `.env`:
   ```
   LLM_PROVIDER=gemini
   GOOGLE_API_KEY=...
   LLM_MODEL_NAME=gemini-1.5-flash
   ```

6. Restart `python app.py`. Singletons are per-process so no cache flush
   needed.

**Important note for JSON-mode**: the structured analyzer relies on
`response_format={"type": "json_object"}`. Gemini supports this via the
SDK's `response_mime_type="application/json"`. The parser in
`LLMClient.complete_json()` already tolerates fenced-JSON output, so
provider quirks are mostly absorbed there.

---

## Architecture

```
┌──────────────────────────────────────────────────────────────────────────┐
│  Browser  (Jinja2 + Tailwind CDN + Lucide icons + vanilla JS)            │
└────────────────────────────────┬─────────────────────────────────────────┘
                                 │  HTTP + SSE
┌────────────────────────────────▼─────────────────────────────────────────┐
│  Flask app  (src/api/routes.py)                                          │
│  ──────────────────────────────────────────────────────────────────      │
│   Pages: /, /client/<id>, /matter/<id>, /matter/<id>/compare, /doc/<id>  │
│   API:   /api/upload   /api/jobs   /api/clients   /api/matters           │
│          /api/recents  /api/doc/<id>   /api/chat  /api/chat/stream       │
│          /api/eli15    /api/compare   /api/report.pdf                    │
└────────────────────────────────┬─────────────────────────────────────────┘
                                 │
        ┌────────────────────────┼───────────────────────────────┐
        │                        │                               │
┌───────▼──────────┐  ┌──────────▼─────────┐  ┌─────────────────▼─────┐
│ DocumentService  │  │ ChatOrchestrator   │  │ ContractComparator    │
│ (analysis/       │  │ (chat/qa.py)       │  │ (analysis/            │
│  service.py)     │  │                    │  │  comparator.py)       │
│                  │  │  8-stage RAG       │  │                       │
│  process_upload  │  │  pipeline          │  │  One JSON-mode call   │
│  load_analysis   │  │                    │  │  diffs two analyses   │
│  compare         │  │                    │  │                       │
│  delete          │  │                    │  │                       │
└───┬──────────────┘  └──┬─────────────────┘  └────┬──────────────────┘
    │                    │                         │
    ▼                    ▼                         ▼
┌──────────────────────────────────────────────────────────────────────────┐
│  Core services  (singletons, lazy-init, all in src/core/)                │
│  ──────────────────────────────────────────────────────────────────      │
│  EmbeddingsService    VectorStore (ChromaDB)    LLMClient                │
│  - persistent cache   - one collection per doc  - sync + async + JSON    │
│  - provider abstr.    - delete = clean cascade  - provider abstraction   │
└──────────────────────────────────────────────────────────────────────────┘
    │
    ▼
┌──────────────────────────────────────────────────────────────────────────┐
│  Persistence (filesystem only — no DB server)                            │
│  ──────────────────────────────────────────────────────────────────      │
│  data/uploads/<doc_id><ext>       canonical source file                  │
│  data/reports/<doc_id>.json       English analysis                       │
│  data/reports/<doc_id>.<lang>.json translated analyses (lazy)            │
│  data/comparisons/<a>__<b>.json   cached comparisons                     │
│  data/vectorstore/                Chroma persistent dir                  │
│  data/cache/embeddings/           diskcache for embedding vectors        │
│  data/cache/query_expansion/      diskcache for LLM paraphrases          │
│  data/app.db                      SQLite history (clients/matters/docs)  │
│  data/app.log                     rolling log                            │
└──────────────────────────────────────────────────────────────────────────┘
```

### Key design decisions worth knowing before extending

1. **One Chroma collection per document.** Named `doc_<doc_id>`. Deleting
   a document deletes one collection — no orphan chunks possible, no
   global filter needed at query time. Tradeoff: doesn't support
   cross-document RAG. Contract Comparison sidesteps this by using both
   structured analyses + raw page text in a single LLM call instead of
   cross-doc retrieval.

2. **All translations are LLM re-analyses, not text translation.** When
   the user switches a report to Hindi, the analyzer runs again with an
   `output_language="hi"` instruction. The model translates prose fields
   itself while keeping party names / dates / amounts verbatim. Cached at
   `data/reports/<doc_id>.hi.json`. This is more reliable than running a
   separate translation pass over the JSON.

3. **Async upload uses Python `threading`, not Celery / RQ.** v1 is
   single-user local. A background daemon thread + an in-memory
   `ProgressStore` is enough. If you ever go multi-user / multi-process,
   replace `ProgressStore` with a Redis-backed implementation —
   the interface (`new() / update() / get() / gc()`) is small.

4. **Comparison ordering is preserved.** `compare(A, B)` and `compare(B, A)`
   produce different `favors` judgments and hit different cache files.
   This is intentional — A is "baseline", B is "proposed", and the
   model is told which is which.

---

## RAG pipeline (8 stages) detail

Code lives mostly in `src/retrieval/` and `src/chat/qa.py`.

```
User question
    │
    ▼
[1] Query Analyzer  (regex; no LLM)
    └─ intent: date / amount / clause / yes_no / party / general
    └─ keywords + entities

    ▼
[2] Query Expansion  (LLM, cached)
    └─ Generates 2-3 paraphrases per query → broader recall
    └─ diskcache keyed by lowercased query
    └─ Skip via RAG_USE_QUERY_EXPANSION=false

    ▼
[3] Hybrid Retrieval  (parallel for each expanded query)
    ├─ Dense:  Chroma.query → top-RAG_DENSE_TOP_K (default 20)
    └─ Sparse: BM25 (rank_bm25) → top-RAG_SPARSE_TOP_K (default 20)
       └─ BM25 index built once per doc, cached in process memory

    ▼
[4] Reciprocal Rank Fusion  (k=60)
    └─ Robustly merges all rankings without score normalisation

    ▼
[5] MMR Diversity  (always on)
    └─ Picks RAG_FINAL_TOP_K diverse chunks from the fused top-N
    └─ Lambda 0.5 default (1.0 = pure relevance, 0.0 = pure diversity)
    └─ Uses Chroma's returned embeddings — no extra embed calls

    ▼
[6] Cross-Encoder Rerank  (optional — "Deep search" toggle in UI)
    └─ sentence-transformers cross-encoder/ms-marco-MiniLM-L-6-v2
    └─ First call downloads ~80 MB. ~30 ms per chunk on CPU.

    ▼
[7] Context Assembly + Streaming LLM
    └─ Chunks → "[chunk <id> | Page <n> | Section: <heading>]\n<text>"
    └─ AsyncAzureOpenAI stream=True
    └─ Server emits SSE: meta → token* → done

    ▼
[8] Citation Validation  (regex)
    └─ Extract every [p. N] from the answer
    └─ Validate each cited page is among retrieved chunks
    └─ Confidence: high / medium / low → shown as badge in UI
```

Every stage can be tuned via `.env` — see [Configuration](#configuration).

---

## File map (where each piece of code lives)

### Application entry + config

| File | Purpose |
|---|---|
| [app.py](app.py) | Flask entry. `create_app()`, log setup, route blueprint registration. Run with `python app.py`. |
| [src/config/settings.py](src/config/settings.py) | Pydantic `Settings` singleton. Loads `.env` once via `lru_cache`. Reads both Volvo GenAI Hub names and generic Azure OpenAI names. `configure_logging()` set up here. |

### Ingestion (file → chunks)

| File | Purpose |
|---|---|
| [src/ingestion/extractor.py](src/ingestion/extractor.py) | `DocumentExtractor`. PDF (PyMuPDF primary, pdfplumber fallback), DOCX (python-docx incl. tables), images (always OCR). Per-page OCR rescue for mixed PDFs where some pages are scans. |
| [src/ingestion/ocr.py](src/ingestion/ocr.py) | Tesseract wrapper. Silently no-ops if binary missing. |
| [src/ingestion/chunker.py](src/ingestion/chunker.py) | `LegalChunker`. Splits on legal-document headings (Section/Article/Clause/Schedule/Annex/Exhibit + numbered + ALL-CAPS short lines). Targets ~1000 chars with 150 overlap. Preserves `page_num`, `section_heading`, `char_start/end`. |
| [src/ingestion/language.py](src/ingestion/language.py) | Language detection. Unicode-block heuristic for Devanagari (`hi`) and Kannada (`kn`), `langdetect` fallback for Latin-script langs. Returns ISO 639-1: `en | hi | kn | und`. |
| [src/ingestion/models.py](src/ingestion/models.py) | Pydantic: `PageText`, `Chunk`, `Document`. `Chunk.to_chroma_metadata()` flattens for Chroma. |
| [src/ingestion/pipeline.py](src/ingestion/pipeline.py) | `IngestionPipeline.ingest(path, filename)` → `Document`. Canonicalises file to `data/uploads/<doc_id><ext>`, extracts, chunks, detects language. |

### Core (embeddings + vectorstore + LLM)

| File | Purpose |
|---|---|
| [src/core/embeddings.py](src/core/embeddings.py) | `EmbeddingsService`. Provider abstraction (currently honors `genai_hub` and `azure_openai`). Persistent diskcache at `data/cache/embeddings/` keyed by `md5(text)`. Batch + single embed. **Note**: embeddings use a different `api_version` than chat completions on Volvo GenAI Hub (`2025-01-01-preview` vs `2024-10-21`) — kept as separate settings fields. |
| [src/core/vectorstore.py](src/core/vectorstore.py) | `VectorStore`. ChromaDB `PersistentClient`. One collection per doc named `doc_<doc_id>`. `index_chunks` / `search` (with optional embeddings return for MMR) / `get_all_chunks` (for BM25) / `delete_doc`. |
| [src/core/llm.py](src/core/llm.py) | `LLMClient`. Three call surfaces: `complete()`, `complete_json()` (JSON-mode + fenced-JSON-tolerant parser), `stream()` (async generator). Provider abstraction (same `genai_hub` / `azure_openai` switch). |

### Analysis (the LLM logic)

| File | Purpose |
|---|---|
| [src/analysis/schema.py](src/analysis/schema.py) | `LegalAnalysis` Pydantic model + nested `Party`, `ImportantDate`, `FinancialItem`, `Clause`, `RedFlag`, `RiskAssessment`, `RiskDimensions`, `PropertyDetails`, `PropertyRisk`, `VerificationItem`. All defaults make "missing field" indistinguishable from "field intentionally omitted". |
| [src/analysis/prompts.py](src/analysis/prompts.py) | Three system prompts: `ANALYSIS_SYSTEM` (12-field structured report, 8 rules), `ELI15_SYSTEM` (plain-English rewriter), `CHAT_SYSTEM` (RAG-grounded Q&A, 6 rules incl. reply-language). Plus `PROPERTY_PROFILE_ADDENDUM` (appended only when `matter_type=property`) and `_LANG_INSTRUCTIONS` per output language. |
| [src/analysis/analyzer.py](src/analysis/analyzer.py) | `LegalAnalyzer.analyze(doc, output_language, matter_type)`. Builds paged text with `---- PAGE n ----` markers, truncates at ~110k chars, calls LLM in JSON mode, validates → `LegalAnalysis`. |
| [src/analysis/service.py](src/analysis/service.py) | `DocumentService` — the top-level orchestrator. `process_upload(path, filename, matter_id, job_id)` runs ingest → index → analyze → persist → history. `load_analysis(doc_id, language)` lazily generates + caches translations. `compare(a, b)` + `load_comparison`. `delete(doc_id)` cascades all artifacts (Chroma collection, reports, translations, upload file, comparison cache, history row). |
| [src/analysis/progress.py](src/analysis/progress.py) | `ProgressStore` — thread-safe in-memory job tracker for async uploads. 6-stage lifecycle: queued → extracting → chunking → indexing → analyzing → done (or `error`). GCs completed/errored jobs older than 10 minutes. |
| [src/analysis/compare_schema.py](src/analysis/compare_schema.py) | `ContractComparison` Pydantic model + nested `ClauseAdded`, `ClauseRemoved`, `ClauseModified`, `FinancialChange`, `DateChange`, `RiskDelta`. Direction enum is `higher_in_b \| lower_in_b \| unchanged` — deliberately verbose so the LLM can't reverse it. |
| [src/analysis/compare_prompts.py](src/analysis/compare_prompts.py) | `COMPARISON_SYSTEM` prompt — 7 rules including a hard sanity check that direction matches score delta. `build_compare_user_message` trims each side's analysis to the diff-relevant fields before sending to the LLM. |
| [src/analysis/comparator.py](src/analysis/comparator.py) | `ContractComparator.compare(doc_a, doc_b, a_analysis, b_analysis)` → `ContractComparison`. One JSON-mode LLM call. |

### Retrieval (8-stage RAG)

| File | Purpose |
|---|---|
| [src/retrieval/query_analyzer.py](src/retrieval/query_analyzer.py) | Regex intent classifier (date / amount / clause / yes_no / party / general) + keyword + entity extraction. Zero LLM cost. |
| [src/retrieval/query_expander.py](src/retrieval/query_expander.py) | LLM paraphrase expansion → returns `[original, alt1, alt2, alt3]`. Cached in diskcache per lowercased query. |
| [src/retrieval/hybrid_search.py](src/retrieval/hybrid_search.py) | Dense (Chroma) + Sparse (BM25) + Reciprocal Rank Fusion. BM25 indices cached at module level per doc. |
| [src/retrieval/mmr.py](src/retrieval/mmr.py) | Maximal Marginal Relevance. Falls back to plain top-k if embeddings missing. |
| [src/retrieval/reranker.py](src/retrieval/reranker.py) | Optional cross-encoder rerank. Model lazy-loaded only when "Deep search" toggle is on. No-op if sentence-transformers not installed. |
| [src/retrieval/citation_validator.py](src/retrieval/citation_validator.py) | Parses `[p. N]` citations from LLM answers. Validates each cited page is among retrieved chunks. Returns `high / medium / low` confidence + lists of valid/invalid pages. |

### Chat (orchestrator + ELI15)

| File | Purpose |
|---|---|
| [src/chat/qa.py](src/chat/qa.py) | `ChatOrchestrator`. Sync `answer(doc_id, question, deep, reply_lang)` and async `stream_answer(...)`. Runs the full 8-stage pipeline. SSE event shape: `meta` → many `token` → `done` with citation check. |

### Storage (SQLite)

| File | Purpose |
|---|---|
| [src/storage/history.py](src/storage/history.py) | `HistoryStore`. Three tables: `clients`, `matters`, `documents`. Auto-migrates on every startup (adds `matter_id` and `language` columns idempotently if missing). Creates sentinel `Unassigned` client + `Inbox` matter on first run. CRUD methods + derived counts. Foreign-key `ON DELETE` semantics: deleting a client cascades to matters; deleting a matter moves its docs back to Inbox. |

### API + UI

| File | Purpose |
|---|---|
| [src/api/routes.py](src/api/routes.py) | Flask blueprint. All routes. ~20 endpoints. Reading this file gives you the entire API surface. |
| [web/templates/base.html](web/templates/base.html) | Shared header (Lucide-only, no emojis) + footer disclaimer + Lucide CDN load. |
| [web/templates/index.html](web/templates/index.html) | Dashboard — Clients list + Quick upload + Recent activity. |
| [web/templates/_clients_list.html](web/templates/_clients_list.html) | Clients list partial (re-rendered live by JS on search). |
| [web/templates/_recents.html](web/templates/_recents.html) | Recents table partial. |
| [web/templates/client.html](web/templates/client.html) | Client profile — Matters list + new-matter modal. |
| [web/templates/matter.html](web/templates/matter.html) | Matter detail — counts tiles + upload zone + documents table + Compare button. |
| [web/templates/doc.html](web/templates/doc.html) | The 3-panel Risk-First doc page. Conditional Property Profile section. Lang pickers in header + chat. PDF iframe tab. |
| [web/templates/compare.html](web/templates/compare.html) | Side-by-side comparison page. A/B pickers + verdict + risk delta + 3-column diff + financial/date sub-tables. |
| [web/static/css/styles.css](web/static/css/styles.css) | Chat bubbles, citation chips, language-loading overlay, drop-zone drag state. Tailwind handles everything else via CDN. |
| [web/static/js/upload.js](web/static/js/upload.js) | Shared `LegalAIUpload.run(file, opts)` — async upload + job polling + stage rendering. Used by dashboard + matter pages. |
| [web/static/js/dashboard.js](web/static/js/dashboard.js) | Dashboard: client search, quick upload, new-client modal, delete client. |
| [web/static/js/client.js](web/static/js/client.js) | Client page: new-matter modal, delete matter. |
| [web/static/js/matter.js](web/static/js/matter.js) | Matter page: per-matter upload, delete document. |
| [web/static/js/doc.js](web/static/js/doc.js) | Doc page: tab switcher, PDF page jumps, citation chip handlers, SSE streaming chat, reply-lang picker, language-switch loading overlay, ELI15 modal. |

### Report generators

| File | Purpose |
|---|---|
| [src/report/pdf_builder.py](src/report/pdf_builder.py) | `build_report_pdf(analysis, ..., language)` → bytes. ReportLab. Per-language font registration (Noto Sans Devanagari for `hi`, Noto Sans Kannada for `kn`, Helvetica for `en`). |
| [src/report/fonts/](src/report/fonts/) | Bundled Noto fonts (~620 KB each). Required for Hindi/Kannada PDFs. SIL OFL licensed. |
| [docs/build_technical_doc.py](docs/build_technical_doc.py), [docs/build_user_guide.py](docs/build_user_guide.py) | Build the two documentation PDFs from markdown chapters in `docs/content/`. Run with `python docs/build_technical_doc.py`. |
| [docs/common.py](docs/common.py) | Shared markdown → ReportLab pipeline. Tiny parser supporting headings / paragraphs / lists / blockquotes / fenced code / `[SCREENSHOT: ...]` placeholders. |

---

## Configuration

All from `.env`. Read by [src/config/settings.py](src/config/settings.py).

### LLM (the bit you'll most likely change)

| Env var | Default | Notes |
|---|---|---|
| `LLM_PROVIDER` | `genai_hub` | `genai_hub`, `azure_openai`, or any new provider you add |
| `GENAIHUB_API_KEY` | — | **Volvo internal — won't work outside Volvo network** |
| `OPENAI_SDK_ENDPOINT` | — | Volvo GenAI Hub URL |
| `LLM_MODEL_NAME` | `gpt-4o-mini_dz-eu_2024-07-08` | The chat completion deployment name |
| `AZURE_OPENAI_API_VERSION` | `2024-10-21` | For chat completions |
| `AZURE_EMBED_DEPLOYMENT` | `text-embedding-3-large_rg-swc_3` | Embedding deployment |
| `AZURE_EMBED_API_VERSION` | `2025-01-01-preview` | Embeddings need a different api_version than chat on GenAI Hub |
| `AZURE_EMBED_DIMENSIONS` | `3072` | Match your embedding model |
| `LLM_MAX_TOKENS` | `4096` | |
| `LLM_TEMPERATURE` | `0.1` | Default for arbitrary completions |
| `LLM_ANALYSIS_TEMPERATURE` | `0.0` | Structured 12-field report. Deterministic. |
| `LLM_CHAT_TEMPERATURE` | `0.2` | Ask AI |

For Azure OpenAI direct, `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_ENDPOINT`,
`AZURE_OPENAI_DEPLOYMENT`, `AZURE_OPENAI_EMBEDDING_DEPLOYMENT` are also
honored as fallbacks (see `_build_settings()`).

### RAG

| Env var | Default | Notes |
|---|---|---|
| `RAG_CHUNK_SIZE` | `1000` | Target chunk size in chars |
| `RAG_CHUNK_OVERLAP` | `150` | Overlap between adjacent chunks |
| `RAG_DENSE_TOP_K` | `20` | Dense retrieval top-k per query |
| `RAG_SPARSE_TOP_K` | `20` | BM25 top-k per query |
| `RAG_FINAL_TOP_K` | `8` | Chunks passed to the LLM after MMR |
| `RAG_MMR_LAMBDA` | `0.5` | 1.0 = pure relevance; 0.0 = pure diversity |
| `RAG_USE_RERANKER` | `false` | Global toggle. User can also turn on per-question via UI. |
| `RAG_RERANKER_MODEL` | `cross-encoder/ms-marco-MiniLM-L-6-v2` | sentence-transformers model |
| `RAG_USE_QUERY_EXPANSION` | `true` | LLM paraphrase expansion (cached) |

### Ingestion

| Env var | Default | Notes |
|---|---|---|
| `INGEST_USE_OCR_FALLBACK` | `true` | OCR pages with < `OCR_MIN_TEXT_LENGTH` chars |
| `INGEST_OCR_MIN_TEXT_LENGTH` | `50` | |
| `INGEST_MAX_FILE_MB` | `25` | Hard upload limit |

### Storage / web / logging — defaults are sensible; see `.env.example`

---

## Database schema (`data/app.db`)

```sql
CREATE TABLE clients (
    client_id   TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    kind        TEXT,                    -- 'individual' | 'company' | NULL
    created_at  TEXT NOT NULL
);

CREATE TABLE matters (
    matter_id    TEXT PRIMARY KEY,
    client_id    TEXT NOT NULL REFERENCES clients(client_id) ON DELETE CASCADE,
    name         TEXT NOT NULL,
    matter_type  TEXT,                   -- 'contract' | 'property' | 'other'
    status       TEXT NOT NULL DEFAULT 'open',
    created_at   TEXT NOT NULL
);

CREATE TABLE documents (
    doc_id              TEXT PRIMARY KEY,
    matter_id           TEXT REFERENCES matters(matter_id) ON DELETE SET NULL,
    original_filename   TEXT NOT NULL,
    file_ext            TEXT NOT NULL,
    file_size_bytes     INTEGER NOT NULL DEFAULT 0,
    total_pages         INTEGER NOT NULL DEFAULT 0,
    total_chars         INTEGER NOT NULL DEFAULT 0,
    used_ocr            INTEGER NOT NULL DEFAULT 0,
    status              TEXT NOT NULL,   -- ingesting | analyzing | ready | error
    error               TEXT,
    analysis_json_path  TEXT,
    document_type       TEXT,            -- denormalised from analysis for fast listing
    risk_level          TEXT,            -- denormalised
    language            TEXT,            -- 'en' | 'hi' | 'kn' | 'und'
    uploaded_at         TEXT NOT NULL,
    analyzed_at         TEXT
);
```

Two sentinel rows are auto-created and protected from deletion:
- `clients(client_id='unassigned', name='Unassigned')`
- `matters(matter_id='inbox', name='Inbox', client_id='unassigned')`

Migrations run idempotently in `_migrate()` on every startup — safe to
add new columns by extending `_SCHEMA` and adding a guarded
`ALTER TABLE`.

---

## API reference

All registered by [src/api/routes.py](src/api/routes.py).

### Pages

| Method | Path | Returns |
|---|---|---|
| GET | `/` | Dashboard |
| GET | `/client/<id>` | Client profile |
| GET | `/matter/<id>` | Matter detail |
| GET | `/matter/<id>/compare?a=&b=` | Side-by-side comparison |
| GET | `/doc/<id>?lang=en\|hi\|kn` | Doc detail (Risk-First 3-panel) |

### Clients

```
GET    /api/clients?q=                 list with derived counts
POST   /api/clients                    { name, kind? } → { client_id }
GET    /api/clients/<id>
PATCH  /api/clients/<id>               { name?, kind? }
DELETE /api/clients/<id>               cascades to matters + docs
```

### Matters

```
GET    /api/matters?client_id=&q=      list
POST   /api/matters                    { client_id, name, matter_type? }
GET    /api/matters/<id>
PATCH  /api/matters/<id>               { name?, matter_type?, status? }
DELETE /api/matters/<id>               docs move back to Inbox (NOT deleted)
```

### Documents

```
POST   /api/upload                     multipart: file, matter_id?
                                       → 202 { job_id, matter_id }
GET    /api/jobs/<job_id>              live progress
GET    /api/recents?q=&matter_id=      counts + recents list
GET    /api/doc/<id>?lang=             { meta, analysis, language }
PATCH  /api/doc/<id>                   { matter_id } — move between matters
DELETE /api/doc/<id>                   cascades all artifacts
GET    /api/doc/<id>/file              raw uploaded file (for embedded PDF viewer)
GET    /api/report.pdf/<id>?lang=      branded PDF download
```

### Chat + ELI15 + Compare

```
POST   /api/chat                       { doc_id, question, deep?, reply_lang? }
POST   /api/chat/stream                same body → text/event-stream
POST   /api/eli15                      { text } → { rewritten }
POST   /api/compare                    { doc_a_id, doc_b_id, force? }
```

### Health

```
GET    /healthz                        { status: 'ok', version: '0.2.0' }
```

---

## Scope

### IN scope (built and shippable)
1. Client → Matter → Documents workspace
2. Risk-First lawyer-centric UI
3. Live async upload pipeline
4. 12-field structured analysis
5. 8-stage RAG Ask-AI chat
6. Multi-language: English / Hindi / Kannada (report + chat + PDF)
7. Property AI profile (Sale Deed / Khata / RTC / EC / etc.)
8. Contract Comparison (side-by-side, cached)
9. ELI15 "Explain to Client" plain-English rewriter
10. Branded PDF report export with per-language fonts
11. Documentation PDFs (technical + user guide) built from markdown

### OUT of scope (the user has explicitly deferred — ASK before building)
- Voice Legal Assistant
- Billing / Razorpay / Stripe / subscriptions / MRR / pricing
- Multi-factor auth / SSO / RBAC / multi-user
- Mobile app
- Knowledge Hub (firm-wide RAG over Acts / Judgments)
- Client Portal (clients log in to view their reports)
- Team Management (Partners / Associates / Paralegals roles)
- WhatsApp / Email / SMS notifications + imports
- Google Drive / OneDrive integration
- Legal Research (precedent / Supreme Court search) — no corpus
- ComplianceAI — needs jurisdiction rules engine
- Due Diligence bulk workflows (250-doc batches)
- Admin / Super Admin panel
- Version control / duplicate detection on upload
- Productivity / time-saved analytics

If a user request maps to an OUT item, confirm with them before
implementing. Defaults are conservative — say no, ask first.

---

## Conventions

### UI conventions
- **Lucide icons only. No emojis anywhere.** Templates, buttons, headings,
  alerts, toasts, PDF reports — all use Lucide SVG icons via the CDN.
  Initialize with `lucide.createIcons()` after DOM ready (already done in
  `base.html`). This is non-negotiable per the user's "enterprise look"
  preference.
- **Tailwind via CDN.** No build step. Don't introduce one without asking.
- **No new frontend frameworks.** Vanilla JS only. The user explicitly
  rejected React / Vue / SvelteKit.

### Prompt conventions
- All prompts live in [src/analysis/prompts.py](src/analysis/prompts.py)
  and [src/analysis/compare_prompts.py](src/analysis/compare_prompts.py).
  When tuning: number rules (R1, R2, R3, ...), spell out "ABSOLUTE RULES"
  near the top, embed the literal JSON schema for structured calls.
- For multi-language prompts: keep JSON keys in English, translate only
  prose fields. Keep names / dates / amounts / citations verbatim. This
  pattern is in `_LANG_INSTRUCTIONS` — reuse it for any new translated
  output.
- For enum fields the LLM populates, use **verbose self-documenting
  values** (e.g. `higher_in_b` not `towards_a`) so the model can't reverse
  the meaning. We learned this the hard way during Phase 13.

### Code conventions
- All settings come from `get_settings()` — never read `os.environ`
  directly inside business logic.
- Service classes use lazy singletons (`get_llm()`, `get_chat()`, etc.).
- When adding storage paths, route them through
  `settings.storage.<dir>` — never hardcode `data/...`.
- The provider abstraction in `core/llm.py` and `core/embeddings.py` is
  the only place provider-specific code should live. Don't sprinkle
  provider checks into other modules.

---

## Verifying changes

When you make a change, test it end-to-end with the Flask test client. The
pattern that works (and is used throughout the build history):

```python
import sys, warnings; warnings.filterwarnings('ignore'); sys.path.insert(0, '.')
import src.storage.history as H; H._singleton = None    # reset for clean DB
from app import create_app
cl = create_app().test_client()

cid = cl.post('/api/clients', json={'name': 'X', 'kind': 'company'}).get_json()['client_id']
mid = cl.post('/api/matters', json={'client_id': cid, 'name': 'M', 'matter_type': 'contract'}).get_json()['matter_id']

# Upload + poll the job
with open('test.pdf', 'rb') as f:
    j = cl.post('/api/upload',
                data={'matter_id': mid, 'file': (f, 'test.pdf')},
                content_type='multipart/form-data').get_json()
import time
for _ in range(120):
    time.sleep(1)
    s = cl.get(f"/api/jobs/{j['job_id']}").get_json()
    if s['stage'] in ('done', 'error'): break
assert s['stage'] == 'done'

# Inspect the analysis
a = cl.get(f"/api/doc/{s['doc_id']}").get_json()['analysis']
print(a['risk']['level'], len(a['red_flags']))

# Clean up
cl.delete(f'/api/clients/{cid}')
```

For deeper integration tests, build synthetic PDFs with PyMuPDF (`fitz`)
in the test — that's how the build history validated each phase against
real LLM calls.

---

## Troubleshooting

### "Lost track of upload job" or job stuck at `extracting`
The background thread crashed. Check `data/app.log` — the upload route
catches everything, marks the job as `error`, and surfaces the message.

### Embedding calls fail
Most likely an LLM provider config issue. Verify `.env` has the right
provider and credentials. The error in the log will be specific:
`AADSTS7000215` = expired Volvo SPN secret; `Connection error` = endpoint
unreachable (Volvo VPN not connected, or wrong URL).

### `ValueError: Could not connect to tenant default_tenant`
ChromaDB version mismatch with the persisted store. The store auto-recovers
on the next call (you'll see the error logged once then "Chroma client
initialised" right after). Safe to ignore; if it persists, delete
`data/vectorstore/` to rebuild.

### Hindi / Kannada chars render as boxes in the PDF
The bundled Noto fonts in `src/report/fonts/` weren't loaded. Check the
file exists; on first build the path resolution log says
"Registered NotoSansDevanagari for language=hi".

### Streaming chat shows no tokens
Browser dev tools → Network → `/api/chat/stream` → response type must be
`text/event-stream`. If a reverse proxy is in front (only if deployed),
it needs `proxy_buffering off;`.

---

## License

Personal project. All rights reserved.

---

## Acknowledgements

- **ChromaDB** for the local vector store
- **rank-bm25** for sparse retrieval
- **sentence-transformers** for the optional cross-encoder
- **Noto Sans** (SIL OFL) for Indic-script PDF rendering
- **Lucide** for the icon set
- **Tailwind CSS** for the CDN-served styles
- **ReportLab** for PDF generation
- **PyMuPDF**, **pdfplumber**, **python-docx**, **pytesseract**, **Pillow**
  for the ingestion stack
