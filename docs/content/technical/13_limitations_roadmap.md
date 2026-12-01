# 13. Limitations and Roadmap

## Current v1 limitations

- **Single-user only.** No auth. No user separation. If you put it on a
  shared machine, everyone sees everything.
- **Long documents.** Documents over ~110k chars are truncated for the
  structured analysis. The chat still has full RAG access to the whole doc.
- **DOCX page numbers.** Word repaginates dynamically, so the extractor
  emits one synthetic "page 1" for the whole file. Citations in chat will
  all read `[p. 1]` for DOCX uploads.
- **OCR quality.** Tesseract is decent for clean scans but struggles with
  multi-column layouts and stamps/handwriting.
- **JSON mode reliability.** Azure OpenAI's JSON mode is reliable but
  occasionally the model wraps the object in code fences; the parser
  tolerates this. If you swap providers without JSON mode, expect more
  parse failures.

## Roadmap (Phase 2)

| Idea                            | Notes                                        |
|---------------------------------|----------------------------------------------|
| Multi-language documents        | Detect language → swap embedding model      |
| Compare two contracts side-by-side | Reuse VectorStore across docs               |
| Voice summary                   | TTS the executive summary                   |
| Chrome extension                | Upload from any browser tab                 |
| Multi-user + auth               | Add user_id column, scope all queries       |
| Team collaboration              | Comments, sharing, role-based access        |
| Persistent LLM cache            | The patent project has a similar backlog item ([[deferred-fixes-phase4]]) |
