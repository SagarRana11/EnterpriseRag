# Chunking and Embedding Flow

How an ingested document becomes chunks, how each chunk is embedded (dense + sparse BM25), and how it is stored in Qdrant. Stage outputs below come from running the real code (`backend/app/modules/chunking/`) on a sample document. The one exception is the dense vector, which is illustrative because the Ollama model was not pulled when this was written.

## Pipeline

```
ingestion → parsed.json → chunker → [dense embed + BM25 sparse] → Qdrant point
                          (tiktoken)   (Qwen3 via Ollama) (FastEmbed)
```

Trigger: an ingestion hook queues an Arq job. The job runs `index_document()` (`indexer.py`), which calls `_points()` to build the points and then `store.upsert()`.

---

## Stage 0: Input (`ParsedDocument`)

Ingestion turns any file into a list of elements in reading order:

```python
E(kind="heading", text="Leave Policy", page=1, section=["Leave Policy"])
E(kind="text", text="Employees get 24 days of paid leave per year. Unused leave carries over up to 10 days. Leave must be approved by the manager.", page=1, section=["Leave Policy"])
E(kind="heading", text="Sick Leave", page=2, section=["Leave Policy", "Sick Leave"])
E(kind="text", text="Sick leave needs a medical certificate after 3 days. Sick leave is separate from paid leave.", page=2, section=["Leave Policy", "Sick Leave"])
E(kind="table", text="| Grade | Days |\n|---|---|\n| L1 | 20 |\n| L2 | 24 |", page=2, section=["Leave Policy", "Sick Leave"])
```

`section` is the heading path. The chunker uses it to keep each chunk inside one section.

## Stage 1: Tokenize

Chunk size is counted in **tokens**, not characters. The tokenizer is tiktoken `cl100k_base`:

```
"Employees get 24 days" → [55352, 636, 220, 1187, 2919]   (5 tokens)
```

A token is a subword ID. Defaults are `chunk_tokens=512` and `chunk_overlap=64`. The demo used 25 and 8 so the splitting is visible.

## Stage 2: Chunk (`chunker.py`)

1. **Group by section.** A chunk never crosses a heading boundary.
2. **Split recursively** until each piece fits: paragraph `\n\n` → line `\n` → sentence `.!?` → word → hard token windows.
3. **Pack greedily.** Pieces are added to a chunk until the next one would exceed `max_tokens`. The next chunk then starts with the last pieces of the previous one, up to `overlap` tokens, so context carries across the boundary.
4. **Tables** stay whole if they fit. Otherwise they are split by rows, the header is repeated in every part, and there is no overlap.

Real output:

```
[chunk 0] text  ('Leave Policy',)              p1  24 tok
'Leave Policy\n\nEmployees get 24 days of paid leave per year. Unused leave carries over up to 10 days.'
[chunk 1] text  ('Leave Policy',)              p1   8 tok
'Leave must be approved by the manager.'
[chunk 2] text  ('Leave Policy','Sick Leave')  p2  24 tok
'Sick Leave\n\nSick leave needs a medical certificate after 3 days. Sick leave is separate from paid leave.'
[chunk 3] table ('Leave Policy','Sick Leave')  p2  24 tok
'| Grade | Days |\n|---|---|\n| L1 | 20 |\n| L2 | 24 |'
```

Chunk 1 has no overlap. Overlap is chosen in **whole pieces**: the previous sentence was about 13 tokens, more than the overlap of 8, so it was dropped rather than cut in half. A table flushes any pending text and becomes its own chunk.

## Stage 3a: Dense embedding (`embedding.py`) captures meaning

**Basics:** an embedding model maps text to a point in a high-dimensional space, here **1024 floats**. Training puts texts with similar *meaning* close together, so "employee time off" and "paid leave" end up near each other even though they share no words.

- Model: Qwen3-Embedding-0.6B on Ollama, called through the OpenAI-compatible API in batches of 100.
- Output per chunk: `[0.0123, -0.0456, …]`, 1024 values. A reply with the wrong dimension is rejected.
- Similarity: **cosine**, the angle between two vectors. Higher means closer in meaning.
- Good at: paraphrases, synonyms, matches across languages.
- Weak at: exact IDs, rare codes ("ERR-4021") and names, because they get blurred into the general meaning.

## Stage 3b: Sparse BM25 (`sparse.py`) matches exact words

**Basics:** a sparse vector has one slot per vocabulary word, and almost all slots are 0. Only the non-zero entries are stored, as `indices` (which word) and `values` (its weight).

FastEmbed `Qdrant/bm25` builds it like this:

1. Lowercase the text, drop stopwords ("the", "by"), then apply Snowball stemming ("approved" → "approv", "leave" → "leav").
2. Hash each stem with **murmur hash** to get its index, so no fixed vocabulary is needed.
3. Compute the value with the **term-frequency part of BM25 only**:
   `tf·(k1+1) / (tf + k1·(1−b+b·doclen/avglen))`, with k1=1.2, b=0.75, avglen=256.

Real output for chunk 1 ("Leave must be approved by the manager."):

```
indices=[1943443462, 844849131, 327841461, 2135986242]
values =[1.674,      1.674,     1.674,     1.674]
```

That is 4 stems, each appearing once. Check: 2.2 / (1 + 1.2·(0.25 + 0.75·4/256)) = **1.674**.

Query "sick leave certificate":

```
indices=[1972815051, 1943443462, 1381971367]  values=[1, 1, 1]
```

Index `1943443462` is the stem "leav", which appears in both the chunk and the query. That shared index is the match.

**IDF is not in the stored values.** The collection is created with `Modifier.IDF`, so Qdrant computes IDF across all stored chunks at query time: rare words count more, common words count less. Existing documents therefore never need re-encoding when the corpus grows.

Score = Σ over shared terms of (doc value × query value × IDF). Good at exact keywords, IDs and names. Blind to synonyms.

## Stage 4: Store in Qdrant (`vectorstore.py`)

All chunks go into one collection, `chunks`. Each point carries **two named vectors**:

```json
{
  "id": "c6ae59cd-4100-5d14-850d-f8202b722a98",
  "vector": {
    "dense": [0.0123, -0.0456, "... 1024 floats"],
    "bm25":  {"indices": [1943443462, "..."], "values": [1.674, "..."]}
  },
  "payload": {
    "tenant_id": "…", "document_id": "…", "version_id": "…", "version": 1,
    "chunk_index": 1, "text": "Leave must be approved by the manager.",
    "section": ["Leave Policy"], "page_start": 1, "page_end": 1, "kind": "text",
    "source": "upload", "title": "…", "filename": "…"
  }
}
```

- **Deterministic ID:** `uuid5(version_id, chunk_index)`, so re-running the job overwrites points instead of duplicating them.
- **Payload indexes:** `tenant_id` (marked `is_tenant`), `document_id` and `version_id`. Every filter includes `tenant_id`, which keeps tenants isolated.
- **Version swap** (`_swap`): the new version's points are written first, then the state is set to `indexed`, then older versions' points are deleted. Search never sees a gap. If the delete fails, a `cleanup pending` marker is set and the sweep retries it.
- **Failures:** if embedding or Qdrant fails, the job retries after 10, 20 and 40 s, then marks the document `failed`. The old version's chunks stay searchable.

## Why both vectors

At query time the same two encoders run on the question (`encode_query` for BM25). Qdrant searches both vectors and fuses the results (hybrid retrieval). Dense search catches "time off" ≈ "leave". BM25 catches "ERR-4021" exactly. Each covers the other's weak spot.
