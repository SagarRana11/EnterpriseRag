# Plan: Picture and diagram description (FIG)

Spec: [spec.md](spec.md). HLD: [hld.md](hld.md).

## Approach
Parser keeps picture images and emits `figure` placeholders carrying the PNG in a non-serialised field; a new pipeline step calls the `PictureDescriber` port and fills or drops them; then the existing injection scan and redaction run. Counts go to two new version columns and feed a new check.

## Module changes
- core/config.py: VISION_ENABLED, VISION_BASE_URL (default = EMBED_BASE_URL value), VISION_MODEL, VISION_TIMEOUT_S, VISION_MAX_PICTURES, VISION_MIN_AREA; .env.example, Compose worker env.
- core/ai/vision.py: `PictureDescriber` Protocol, `OllamaVisionDescriber`, `FakeDescriber`.
- ingestion/schemas.py: `ParsedElement.kind` + `figure`, transient `image_png`; `CheckName` + `picture_description`.
- ingestion/parsing.py: picture images on for PDF/DOCX/PPTX, `figure` emission with area filter.
- ingestion/pipeline.py: describe step before injection/redaction; counts stored.
- ingestion/models.py + alembic 0006; checks.py.
- docs/getting-started.md: `ollama pull qwen2.5vl:7b`.

## Dependencies needing approval
None (openai client already approved, D-0068). Model pull ~6 GB on the owner machine.

## Risks
See HLD. Ingest time grows by seconds per picture.
