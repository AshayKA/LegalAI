# 9. API Reference

All routes are registered in `src/api/routes.py` under the default Flask
blueprint.

## Pages

| Method | Path                  | Response                              |
|--------|-----------------------|---------------------------------------|
| GET    | `/`                   | Dashboard HTML                        |
| GET    | `/doc/<doc_id>`       | Result page HTML (404 if doc unknown) |

## JSON API

### POST `/api/upload`

`multipart/form-data` with a `file` field. Synchronously runs the full
pipeline.

```
200 → { doc_id, status: "ready", filename, pages, chunks, document_type, risk_level }
400 → { error } — bad file type / missing field
500 → { doc_id, status: "error", error }
```

### GET `/api/recents?q=<query>`

```
200 → {
  counts: { total, ready, pending, errors },
  documents: [ { doc_id, original_filename, document_type, risk_level,
                 total_pages, status, uploaded_at, ... }, ... ]
}
```

### GET `/api/doc/<doc_id>`

```
200 → { meta: <history row>, analysis: <LegalAnalysis JSON or null> }
404 → { error: "Not found" }
```

### DELETE `/api/doc/<doc_id>`

Removes the Chroma collection, report JSON, and history row.

```
200 → { deleted: <doc_id> }
```

### POST `/api/chat`

```
body → { doc_id, question, deep?: false }
200  → ChatResult.to_dict() — see src/chat/qa.py
```

### POST `/api/chat/stream`

Same body. Returns Server-Sent Events.

```
data: { "event": "meta", "intent": ..., "expanded_queries": [...], "chunks": [...], "used_reranker": ... }
data: { "event": "token", "text": "..." }
... (many)
data: { "event": "done", "citation": { "confidence": "high|medium|low", "cited_pages": [...], ... }, "no_context": false }
```

### POST `/api/eli15`

```
body → { text: "..." }    (max 8000 chars; truncated)
200  → { rewritten: "..." }
```

### GET `/api/report.pdf/<doc_id>`

Returns `application/pdf` with `Content-Disposition: attachment`.

```
200 → <PDF bytes>
404 → { error: "Not found" }
409 → { error: "Document not ready (status=...)" }
```

### GET `/healthz`

```
200 → { status: "ok", version: "0.1.0" }
```
