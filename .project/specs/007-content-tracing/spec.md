# Spec: Content tracing of ingestion and indexing (TRC)

Feature code: TRC
Status: Approved
Approved by: sagar rana      Approved on: 2026-12-13 (D-0094)
Related ADRs: -

## Objective
Let the owner inspect, in the local Langfuse, every step from upload to embedding with the real content each step saw and produced.

## Scope
Ingest job (download, Docling convert, structure, vision describe, injection scan, PII redaction, parsed.json) and index job (read, chunk, dense embed, sparse encode, Qdrant upsert). Local development only.

## Non-scope
Production use; trace retention policy. (Retrieval content was added later: D-0149, D-0176.)

## Functional requirements
- FR-TRC-01: Setting `LANGFUSE_TRACE_CONTENT` (bool, default false) turns on content in spans; settings validation fails when it is true and `APP_ENV` is `prod`.
- FR-TRC-02: With the flag off, spans keep names only (FR-FND-06 unchanged); a failed step adds the exception type name, never its message; with tracing off, every trace call is a no-op.
- FR-TRC-03: The ingest job is one trace named `ingest_version` and the index job one trace named `index_document`; both carry Langfuse session id = document id so they show together.
- FR-TRC-04: The Docling step records, per page, the layout clusters (label, confidence, bbox), text cells with `from_ocr` and OCR confidence, the conversion confidence and timings, and every reading-order item (label, page, bbox, text); each picture with its area/width share, kept or skipped, and its crop as an image attachment.
- FR-TRC-05: The structure step records the parsed elements (kind, page, section, text, caption, context); the vision step records one `generation` per figure with the crop, prompt context, model and description.
- FR-TRC-06: The injection scan records rule and hit; the redaction step records raw text in, redacted elements out and entity types.
- FR-TRC-07: The index job records the chunks (index, kind, section, pages, token count, text), the dense embedding as an `embedding` observation (model, dimension, batch size, first 8 values per chunk), the sparse encoding (non-zero count per chunk) and the upsert count.
- FR-TRC-08: Tracing never fails the job: errors while building trace payloads are logged by type name and ignored.
- FR-TRC-09 (D-0176): With content on, every span carries both input and output. Added to the steps above: search stages (encode, hybrid, rerank, mmr) with candidates and scores, guardrail checks with the checked text, scores and verdict, and the inputs of the picture, scan, structure, chunk context, sparse encoding and upsert steps. A step that failed or was stopped has the reason as its output.
- FR-TRC-10 (D-0176): With content on, every span carries one plain sentence saying what it is for, in `metadata.about`; online evaluation scores carry it as the score comment (fixed text, so with the flag off too).

## Acceptance criteria
- AC-TRC-01: Flag true with `APP_ENV=prod` fails settings validation.
- AC-TRC-02: With a recording fake client and the flag on, one ingest run records the steps of FR-TRC-04..06 with content; with the flag off, the same run records the same names and no input/output.
- AC-TRC-03: With the flag on, one index run records chunk texts and the embedding observation of FR-TRC-07.
- AC-TRC-04: With the flag on, every span of a search, a guardrail check, an ingest run and an index run has input, output and a purpose, and every span name used in the code has a purpose; with the flag off the same spans carry names only, and a failed one its exception type (D-0182).
