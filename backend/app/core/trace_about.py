"""What each Langfuse observation is for (FR-TRC-10): one plain sentence per span name, shown as
`metadata.about` when content tracing is on. A test fails when a span has no entry here."""

_ABOUT = {
    # Chat turn
    "agent.turn": "One chat turn, from the user's message to the final answer. Metadata has the "
    "intent, outcome, skipped stages, time to first token and total time.",
    "agent.classify": "Decides what kind of message this is (knowledge, small talk, out of "
    "scope), whether it needs the multi-step route, and rewrites a follow-up as a full question.",
    "agent.rewrite": "Picks the question to search with: the rewrite from the classify "
    "step, or the message as it is. No LLM call.",
    "agent.small_talk": "Replies to small talk without searching documents.",
    "agent.decline": "Returns the fixed reply for a question outside the assistant's scope.",
    "agent.plan": "Splits a complex question into sub-questions.",
    "agent.enhance": "Writes extra search queries and a hypothetical answer passage (HyDE) for "
    "each sub-question, to find more matching text.",
    "agent.lookup": "Asks the table and graph sources for evidence beside passage search.",
    "agent.retrieve": "Searches the documents once: for a simple question, or when planning a "
    "complex one failed.",
    "agent.retrieve_many": "Searches the documents with all sub-questions and extra queries.",
    "agent.evaluate": "Checks whether the passages found are enough to answer every part.",
    "agent.reformulate": "Writes new queries for the parts still missing, for one more search.",
    "agent.answer": "Writes the answer from the passages found.",
    # Search
    "retrieval.search": "One whole document search: the question in, the final passages out.",
    "retrieval.encode": "Turns the question into a dense vector (meaning) and a sparse vector "
    "(keywords). With several queries it also runs the hybrid search of each one.",
    "retrieval.hybrid": "Searches each allowed department by meaning and by keywords and merges "
    "both rankings (RRF). `score` is the merged score, not a probability.",
    "retrieval.rerank": "A reranker model scores each candidate against the question. "
    "`rrf_rank` is the place before, `rerank` the new relevance score; higher is better.",
    "retrieval.mmr": "Picks the final passages, trading relevance against repetition (MMR). "
    "`lambda` near 1 favours relevance, near 0 favours variety.",
    # Guardrails: verdict is pass, block, error or cancelled
    "guardrail.input_injection": "Checks the user's message, alone and joined with the "
    "previous ones, for prompt injection. `score` is the probability of an attack, "
    "or 1 when a fixed rule matched; a failed check blocks the turn.",
    "guardrail.topic": "Checks the user's message for forbidden topics. A failed check lets the "
    "message pass.",
    "guardrail.output_prompt_leak": "Checks that the answer does not repeat the system prompt.",
    "guardrail.output_pii": "Masks personal data in the answer. `changed` tells whether anything "
    "was masked; a failed check blocks the answer.",
    "guardrail.output_toxicity": "Checks the answer for toxic language. `score` is the highest "
    "toxic-label probability; a failed check lets the answer pass.",
    # Tables and graph
    "tables.answer": "Answers a question from stored tables with a checked query plan.",
    "graph.answer": "Answers a question from the links between documents in the graph.",
    "graph.extract": "The LLM reads one passage and lists its things and links for the graph.",
    # Evaluation and memory
    "eval.judge": "The judge model grades one answer on one metric. 1 is best, 0 is worst.",
    "eval.draft": "The LLM drafts one test question from a passage, for a person to review.",
    "memory.summary": "Shortens the older messages of a chat so later turns can still use them.",
    # Upload
    "ingest_version": "Processes one uploaded file version: read, describe pictures, scan, redact.",
    "docling.convert": "Docling reads the file: page layout, OCR text, tables and pictures.",
    "docling.structure": "Turns Docling's result into ordered elements (headings, text, tables).",
    "describe_figures": "Replaces pictures with text descriptions. A picture without one is "
    "dropped and only its caption is kept.",
    "vision.describe": "The vision model describes one picture.",
    "injection_scan": "Scans the document for hidden instructions aimed at the AI. `level` is the "
    "risk found and `score` its strength.",
    "pii_redaction": "Masks personal data before the text is stored. `entities` counts what was "
    "masked, by type.",
    # Index
    "index_document": "Makes one document searchable: chunk, add context, embed, store.",
    "chunk": "Splits the document into passages. `tokens` is the length of each passage.",
    "chunk.context": "The LLM writes a short context line per chunk. `fallbacks` counts chunks "
    "that got the heading path because the LLM failed or returned nothing.",
    "embed.dense": "Embeds each chunk by meaning. `dim` is the vector size; `head` shows its "
    "first 8 values.",
    "embed.sparse": "Encodes each chunk by keywords (BM25). `nnz` is the number of distinct terms.",
    "qdrant.upsert": "Stores the chunks and vectors in the search index of each department.",
    # LLM calls
    "llm.complete": "One LLM call that returns plain text. Its parent span tells what for.",
    "llm.stream": "One LLM call whose text is streamed to the user.",
}


def about(name: str) -> str | None:
    if name.startswith("llm.json."):
        schema = name.removeprefix("llm.json.")
        return (
            f"One LLM call that must return JSON of type {schema}. Its parent span tells what for."
        )
    return _ABOUT.get(name)
