# 8. RAG Pipeline Deep-Dive

The Ask-AI chat uses an 8-stage retrieval pipeline. Code lives mostly in
`src/retrieval/*` and `src/chat/qa.py`.

[DIAGRAM: rag_pipeline.png | 8-stage RAG pipeline overview]

## Stage 1 — Query Analyzer (`retrieval/query_analyzer.py`)

Pure regex classification — zero LLM cost. Returns:

- `intent` ∈ {date_lookup, amount_lookup, clause_lookup, yes_no, party_lookup, general}
- `keywords` — content tokens with stopwords removed
- `entities` — capitalised tokens (rough proper-noun guess)

## Stage 2 — Query Expansion (`retrieval/query_expander.py`)

When `RAG_USE_QUERY_EXPANSION=true`, an LLM is asked to produce 2–3
paraphrases that approach the same intent with different vocabulary. Results
are cached in `diskcache` (`data/cache/query_expansion/`) keyed by lowercased
query, so repeat queries are free.

## Stage 3 — Hybrid Retrieval (`retrieval/hybrid_search.py`)

For each query in `[original, paraphrase1, paraphrase2, ...]`:

- **Dense:** embed → `Chroma.query` → top-`RAG_DENSE_TOP_K` chunks.
- **Sparse:** BM25 (rank-bm25) over the doc's chunk corpus → top-`RAG_SPARSE_TOP_K`.

A BM25 index is built once per doc and cached at module level. Results
across all queries are merged with **Reciprocal Rank Fusion** (k=60), which
robustly combines rankings from heterogeneous sources without needing score
normalisation.

## Stage 4 — MMR Diversity (`retrieval/mmr.py`)

Maximal Marginal Relevance picks `RAG_FINAL_TOP_K` chunks from the fused
top-N, balancing relevance to the query against dissimilarity to
already-picked chunks. Uses the embeddings Chroma returns alongside results,
so no extra embed call. `lambda_mult=0.5` is a good default — closer to
1.0 favours pure relevance, closer to 0.0 over-diversifies.

## Stage 5 — Optional Cross-Encoder Rerank (`retrieval/reranker.py`)

When the user toggles "Deep search" on the result page (or
`RAG_USE_RERANKER=true` globally), the candidates go through a
`sentence-transformers` cross-encoder (default
`cross-encoder/ms-marco-MiniLM-L-6-v2`). First call downloads ~80 MB; later
calls are ~30 ms per chunk on CPU. Big precision gain on tricky queries.

## Stage 6 — Context Assembly (`chat/qa.py:_build_context`)

Each chunk becomes:

```
[chunk <id> | Page <n> | Section: <heading>]
<chunk text>
```

Separated by `---`. The page and section markers let the LLM cite specific
pages and reason about section structure.

## Stage 7 — Streaming LLM (`core/llm.py:stream`)

`AsyncAzureOpenAI` with `stream=True`. Token fragments are yielded as they
arrive; the orchestrator wraps each fragment in an SSE event:

```
data: {"event": "token", "text": "..."}
```

Frontend (`web/static/js/doc.js`) consumes the event stream and renders
fragments incrementally, highlighting `[p. N]` citations as styled chips.

## Stage 8 — Citation Validation (`retrieval/citation_validator.py`)

Once streaming completes, the final answer text is scanned for `[p. N]` (or
`[p. N, M]`) markers. Each cited page is checked against the pages of the
retrieved chunks. Result:

- **high** — every cited page was in the retrieved set
- **medium** — at least one cited page was not retrieved (potential hallucination)
- **low** — no citations at all on a factual question

The UI surfaces this as a small confidence badge under the answer.
