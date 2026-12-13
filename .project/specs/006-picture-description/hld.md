# HLD: Picture and diagram description (FIG)

Status: Draft, awaiting owner confirmation. Diagram: [hld.html](hld.html).

## Concept
Today `to_parsed` (ingestion/parsing.py) drops every Docling `PictureItem`: pictures carry no text, so a flow diagram such as "1. STEMI order set → … → 6. Case is created" loses its meaning in search. This feature keeps the picture's image from Docling and asks a local vision model, **Qwen2.5-VL 7B on Ollama** (owner choice), for a **one-paragraph summary plus a Mermaid outline** of boxes and arrows. The answer becomes a new `figure` element in parsed.json, in reading order where the picture sits, so the chunker, BM25 and dense search pick it up with no retrieval change.

## Architecture
- **ingestion** (changed): `parsing.py` turns on `generate_picture_images=True` (images_scale 2) for PDF, DOCX and PPTX; `to_parsed` emits a `figure` placeholder per picture above the size floor (5 % of the page area; smaller ones such as logos are skipped).
- **core/ai** (new port + adapter): `PictureDescriber` Protocol; `OllamaVisionDescriber` calls Ollama's OpenAI-compatible `/v1/chat/completions` with the PNG crop (base64), the fixed prompt, a per-picture timeout and a per-document cap. Same pattern as the embedder (D-0068 openai client, `max_retries=0`). A fake for tests.
- **ingestion pipeline**: after parse, before PII redaction, describe the figures (bounded concurrency 1, Ollama serialises anyway). Descriptions then go through the existing Presidio redaction and prompt-injection scan with the rest of the text (BR: model output is untrusted).
- **Checks** (FR-ING-17): new check `picture_description`: `passed` (all described), `issue_found` (some failed or capped, detail "3 of 7 pictures described"), `not_run` (no pictures). Stored as two nullable int columns on `document_versions` (`figures_total`, `figures_described`), migration 0006.
- **chunking**: no code change expected; `figure` kind is treated like `text` (verify in a test). Seams unchanged (C-ARCH-1).

## Data flow
upload → malware scan → Docling convert (with picture images) → describe each figure via Ollama → PII redact + injection scan → parsed.json (figure elements) → index job → Qdrant (dense + BM25) → `/retrieval/search` returns the figure chunk with page citation.

## Key decisions
- Own describer step instead of Docling `do_picture_description` + `PictureDescriptionApiOptions`. Docling's built-in option would also work, but a failed call there is hard to tell apart from a parse failure and gives no count. A separate step gives degrade-and-flag (owner choice), counting for the check, timeouts and a fake for unit tests. The model, prompt and Ollama endpoint are the same either way. **Owner may overrule.**
- Failure degrades: document indexes without those descriptions; check shows `issue_found`. Filling them later needs a re-parse (re-index only re-chunks parsed.json): open question.
- Vision host: native Ollama on the Mac (GPU/Metal) at `VISION_BASE_URL` (default = `EMBED_BASE_URL`); Compose `ollama` profile pulls `qwen2.5vl:7b` too. Worker memory unchanged (model runs in Ollama, not the worker; D-0044 holds).
- Rejected: SmolVLM (weak on arrows), Granite-Vision in worker (+6 GB, breaks D-0044), hosted API (image leaves the machine; can be a later adapter behind the same port).

## Risks and open questions
- Docling's layout model may label a vector diagram as text blocks, not a picture: then no figure is produced. Acceptance test runs on the owner's Careflow PDF (local path, not committed). Fallback (page-region render) TBD - Requires confirmation if the test fails.
- Ingest time: ~5-15 s per picture on Metal (estimate, to be measured); cap `VISION_MAX_PICTURES` (default 30) per document.
- Hallucinated Mermaid: summary is indexed as written; citations point at the page so a reader can check.
- Re-describe for already-ingested documents: TBD - Requires confirmation (re-upload works today).
