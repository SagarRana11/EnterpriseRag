# Spec: Picture and diagram description (FIG)

Feature code: FIG
Status: Approved
Approved by: sagar rana      Approved on: 2026-12-12 (D-0088)
Related ADRs: -
HLD: [hld.md](hld.md) ([diagram](hld.html))

## Objective
Make pictures and diagrams in uploaded documents searchable by turning each into a text description at ingestion time.

## Problem
`to_parsed` drops every Docling `PictureItem`, so a flow diagram's steps, order and labels are lost from parsed.json, chunks and search.

## Scope
PDF, DOCX and PPTX pictures; a local vision model (Qwen2.5-VL 7B on Ollama, D-0087); description = summary + Mermaid outline; degrade-and-flag on failure; new upload check.

## Non-scope
Hosted vision APIs; describing pictures in spreadsheets, audio or video; re-describing already-ingested documents without re-upload; a page-region fallback for diagrams Docling does not label as pictures (open question).

## Functional requirements
- FR-FIG-01: The PDF, DOCX and PPTX parse keeps the image of each picture (`generate_picture_images`, scale 2) and emits a `figure` element in reading order with its page and section path.
- FR-FIG-02: Pictures smaller than `VISION_MIN_AREA` (default 0.05 of the page area) are skipped; when the area is unknown (no page size) the picture is kept.
- FR-FIG-03: A `PictureDescriber` port in `core/ai` with an `OllamaVisionDescriber` adapter sends each figure image to the OpenAI-compatible chat API at `VISION_BASE_URL` with model `VISION_MODEL` (default `qwen2.5vl:7b`) and a fixed prompt asking for a one-paragraph summary and a Mermaid outline of boxes, labels and arrows.
- FR-FIG-04: At most `VISION_MAX_PICTURES` (default 30) figures per version are described, in reading order; each call has a `VISION_TIMEOUT_S` (default 120) timeout.
- FR-FIG-05: A figure that is not described (failure, timeout, cap) is removed from parsed.json; the version still proceeds (degrade).
- FR-FIG-06: Descriptions are added to the parsed document before the prompt-injection scan and PII redaction, so both cover them.
- FR-FIG-07: `document_versions` stores `figures_total` and `figures_described` (nullable ints, migration 0006); `checks` gains `picture_description`: `not_run` when total is 0 or null, `passed` when all were described, `issue_found` with detail "N of M pictures described" otherwise; pending/not_run on the same rules as `pii`.
- FR-FIG-08: The chunker indexes `figure` elements like text (no retrieval change).
- FR-FIG-09 (D-0090): After parsing, a heading followed directly by a figure becomes that figure's caption (prepended to the figure text after description), and a heading that reads like a sentence (more than 12 words, or containing `;` or `!`) becomes a `text` element. In both cases the heading leaves the section path: it and the elements under it continue the section in effect before the heading.
- FR-FIG-11 (D-0092, amends FR-FIG-02): A picture under `VISION_MIN_AREA` is still kept when its width is at least `VISION_MIN_WIDTH` (default 0.4, 0 turns it off) of the page width.
- FR-FIG-12 (D-0092): Text elements (not headings or tables) of 1-2 characters whose box centre lies inside a kept picture's box on the same page are dropped. They stay dropped if the figure is later not described (accepted: arrow glyphs only).
- FR-FIG-13 (D-0093): Text that Docling nests inside a picture is kept as normal elements. A picture whose box contains the centre of a heading that is not its own text is a background (title banner), not a figure. Text inside a picture read just before a heading drawn directly above it, in the same column, is moved after that heading (subtitle).
- FR-FIG-14 (D-0093): A bare number of 1-2 digits followed on the same page by a short label (up to 6 words, at least one letter, no closing `.`, `:` or `;`) becomes one heading ("01 Commuter"). FR-FIG-12 glyph text is dropped only after this merge.
- FR-FIG-15 (D-0093): A heading at least 2.5 times the median heading height and at least 0.8 of the tallest heading on its page is a display heading, level 0. A display heading is never turned into a figure caption (FR-FIG-09).
- FR-FIG-16 (D-0093): Short headings that share a row (top within 4 pt, not overlapping) with another short heading on the page, or sit between two such headings in reading order, are grid cells one level below the last other heading above them. A picture's own leading title text (headings, a number, the label after it) is placed before the picture, and is never its caption.
- FR-FIG-18 (D-0093): A kept picture with a prose child text (at least 6 words ending in `.`) is a layout container (card, text box): its text is kept and it is not described. Any other kept picture is a chart or diagram: its non-heading child texts are left out of the body and sent to the vision model as "Text printed in the figure: ..."; with figures off or the picture not kept, they stay as text. A short text at least 4 characters long, as tall as a display heading, becomes a display heading. A number merges with a label (FR-FIG-14) only when left-aligned just above it or just left of it on the same line. A heading is a grid cell (FR-FIG-16) only when its body has at most 40 words. A text inside a display heading's band is moved after it (page subtitle).
- FR-FIG-19 (D-0093): A figure whose child labels are at least 30 % numeric is a chart; any Mermaid block in its description is removed.
- FR-FIG-17 (D-0093): The vision prompt asks for Mermaid only for diagrams whose boxes are joined by arrows or lines; photos, illustrations, icons and charts get no Mermaid, charts get axes, series and readable values.
- FR-FIG-10 (D-0090): Up to `VISION_CONTEXT_WORDS` (default 80, 0 turns it off) words of text before and after each figure are sent with the image as context; the prompt tells the model to describe only the figure.
- FR-FIG-20 (D-0095): Each vision call sends `max_tokens` = `VISION_MAX_TOKENS` (default 512).
- FR-FIG-21 (D-0095): Up to `VISION_CONCURRENCY` (default 2, 1..8) figures are described at once; the output keeps reading order, and a failed call drops only its own figure (FR-FIG-05).
- FR-FIG-22 (D-0095): The prompt asks for Mermaid only for diagrams with visible arrows; a Mermaid block in the answer is kept only when it is closed and has a directed edge (`-->`, `==>`, `-.->`), otherwise it is removed.
- FR-FIG-23 (D-0200): A picture with more than `VISION_MAX_PIXELS` (default 1200000) pixels is shrunk to that size, keeping its shape, before it is sent to the vision model.
- FR-FIG-24 (D-0200): When a picture is not described, the log names its page and a fixed reason: `timeout`, `too_large`, `connection`, `http_<status>`, `empty_answer`, `unavailable` or `unknown`; never text from the service (NFR-FIG-02).
- FR-FIG-25 (D-0206): A formula that Docling finds in a PDF but does not read is cut out of its page, whatever its size, and the vision model copies it as one line of plain text with its own prompt. It becomes a `text` element in its section; the heading above it stays a heading. Formulas count in `figures_total` and `figures_described`, and pictures come first under `VISION_MAX_PICTURES`.
- FR-FIG-26 (D-0206): Each number of 3 or more digits that text recognition read in a formula must be in the model's answer with the same digits. Otherwise the formula is dropped and counted as not described, with the reason `numbers_differ` (FR-FIG-24).

## Non-functional requirements
- NFR-FIG-01: Vision calls run in Ollama, not the worker; worker memory limit is unchanged (D-0044).
- NFR-FIG-02: Logs carry ids, counts and error type names only, never image bytes or description text (NFR-ING-04).
- NFR-FIG-03: `VISION_ENABLED=false` turns the step off (figures dropped, check `not_run`).

## Business rules
- BR-FIG-01: Model output is untrusted document content: it gets the same injection scan and redaction as parsed text.

## User scenarios
Given an Admin uploads a PDF with a flow diagram, When ingestion finishes, Then parsed.json has a `figure` element on that page and a search for a step label returns its chunk.

## Edge cases
Document with no pictures; only tiny logos; more pictures than the cap; Ollama down; model returns empty text.

## Error handling
Vision errors never fail the version (FR-FIG-05); they lower `figures_described`.

## Security and permissions
Images stay on the machine (local Ollama). Admin-only endpoints unchanged.

## Acceptance criteria
- AC-FIG-01: Unit: `to_parsed` emits `figure` elements with page and section for pictures above the area floor and skips smaller ones.
- AC-FIG-02: Unit: the pipeline with a fake describer stores descriptions in parsed.json and sets the counts; with a failing describer the version reaches `ready` with `figures_described` < `figures_total`.
- AC-FIG-03: Unit: `compute_checks` returns the `picture_description` states of FR-FIG-07.
- AC-FIG-04: Unit: descriptions pass through the injection scan and redaction (a description with an email is redacted).
- AC-FIG-05: Live (owner machine, Ollama with `qwen2.5vl:7b`): the owner's Careflow PDF yields a figure on page 1 whose text names the six steps; a search for "Epic Bridges" returns it.
- AC-FIG-06: Migration 0006 upgrades and downgrades cleanly.
- AC-FIG-07: Unit: a heading before a figure becomes its caption and its following elements continue the previous section (child or sibling-level heading); a sentence-like heading becomes text; real section headings are unchanged.
- AC-FIG-08: Unit: the describer receives the surrounding text as context, trimmed to `VISION_CONTEXT_WORDS` each side; with 0 it receives none.
- AC-FIG-10: Unit: a wide, short picture under the area floor is kept, a small one is skipped; a 1-2 character text inside a kept picture is dropped and one outside is kept.
- AC-FIG-13: Unit: chart labels go to the figure context, not the body, and an axis tick is not merged with the axis title; a chart description loses its Mermaid; a page subtitle read before its page title follows it; two article columns with long bodies are not a grid. Live: Bikes field guide, every page title, page subtitle, chart title and page-8 article heading in its own section; chart values match the page.
- AC-FIG-12: Unit: a banner picture's subtitle follows its heading and the banner is not a figure; numbered card titles inside card pictures become headings nested under the page heading, title before picture before body; a display heading stays a heading before a figure. Live: Bikes field guide page 3 yields all eight card titles under "02 TYPES OF BIKES".
- AC-FIG-11: Live: motorcycle_guide.pdf page 2 yields a figure naming Engine, Clutch, Gearbox, Final drive and Rear wheel.
- AC-FIG-09: Live: re-ingesting the owner's Careflow Order-Set PDF puts the "How it works" intro and the flow-chart description in one chunk.
- AC-FIG-14: Unit: the request carries `max_tokens` 512; a Mermaid block with arrows is kept, one with only `---` lines or cut off is removed.
- AC-FIG-15: Unit: with concurrency 2 and 4 of 5 pictures within the cap, at most 2 calls run at once, descriptions come back in reading order and a failed one is dropped. Live: Bikes PDF describe time measured in Langfuse at concurrency 1 vs 2.
- AC-FIG-16: Unit: a 2402 x 1213 picture is sent with at most 1200000 pixels and the same shape, a small one unchanged; each failure is logged with its page and reason. Live: the HR board deck (5 pictures) has all 5 described.
- AC-FIG-17: Unit: an unread formula under the size limits becomes text in its section; one whose long number changed is dropped, counted and logged; pictures come before formulas under the cap. Live: both formulas of HR-CMP-007 (pages 2 and 4) match the page, including `20,00,000`.

## Dependencies
Ollama with `qwen2.5vl:7b` pulled (owner action); no new Python dependency (openai client exists).

## Open questions
- Docling may not label vector diagrams as pictures: page-region fallback TBD - Requires confirmation (decided after AC-FIG-05).
- Re-describing existing documents: TBD - Requires confirmation.
