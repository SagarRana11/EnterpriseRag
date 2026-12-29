"""Prompts and fixed replies of the agent (FR-AGT-02..07, BR-AGT-01..04)."""

from pydantic import BaseModel

from app.modules.agent.schemas import LLM_DOWN_TEXT, Intent, SourceKind

__all__ = ["LLM_DOWN_TEXT"]

NO_INFO_TEXT = (
    "I couldn't find sufficient information in the available documents to answer this "
    "question reliably. Could you provide additional details?"
)  # BR-AGT-01
RETRIEVAL_DOWN_TEXT = "I'm temporarily unable to search documents, please retry."  # BR-AGT-04
DECLINE_TEXT = (
    "Sorry, I can't help with that. I can answer questions about the documents in this "
    "knowledge base."
)  # FR-AGT-03

# Hidden tail: the answer ends with this sentinel and the outcome label; nothing from the
# sentinel on is shown to the user.
OUTCOME_SENTINEL = "<<OUTCOME:"


class Classification(BaseModel):
    intent: Intent
    complex: bool = False  # FR-AGL-01
    needs_table: bool = False  # FR-TSQ-08
    needs_graph: bool = False  # FR-GRF-09


class Route(Classification):
    query: str = ""  # standalone search query; history turns only


class Plan(BaseModel):
    subquestions: list[str]


class Expansions(BaseModel):
    queries: list[str]


class Enhanced(BaseModel):
    queries: list[str] = []
    passage: str = ""  # HyDE passage; empty when HyDE is off


class Evidence(BaseModel):
    sufficient: bool
    missing: list[str] = []


CLASSIFY_SYSTEM = (
    "You route messages for an assistant that answers questions from a company's document "
    "knowledge base. Classify the user's latest message into one intent:\n"
    "- small_talk: greetings, thanks, chit-chat, questions about the assistant itself.\n"
    "- knowledge: a self-contained question or request that needs information from documents.\n"
    "- follow_up: a question or request that only makes sense with the earlier conversation "
    "(uses words like it, that, the second one, what about, more detail).\n"
    "- out_of_scope: harmful, illegal, abusive or unrelated tasks such as writing code, "
    "jokes, poems or general web facts with no link to documents.\n"
    "If unsure between knowledge and out_of_scope, choose knowledge.\n"
    "Also set complex to true only for knowledge or follow_up questions that need several "
    "pieces of information: comparisons, multi-part questions, or questions that combine "
    "facts from different topics or documents; otherwise false."
)

# Added to CLASSIFY_SYSTEM only when the source is wired in.
SOURCE_HINTS = {
    SourceKind.TABLE: (
        "\nAlso set needs_table to true when the answer must be calculated or looked up over the "
        "rows of a table: totals, averages, counts, highest or lowest, ranking, filtering by a "
        "value, or one figure of a named row (for example 'which branch has the largest "
        "exposure'); otherwise false."
    ),
    SourceKind.GRAPH: (
        "\nAlso set needs_graph to true when the answer is how things are connected: who is "
        "responsible for or approves something, which documents refer to or replace another, "
        "what a rule applies to, or everything related to a named item; otherwise false."
    ),
}

# Rewrites see no corpus, so a synonym can change meaning (bike -> bicycle) and miss every document.
KEEP_TERMS = (
    "Keep the user's key terms exactly as written; never swap a term for a word that may "
    "mean something different (for example bike to bicycle)."
)

PLAN_SYSTEM = (
    "Split the user's question into at most {n} short, self-contained sub-questions that "
    "together answer it. Each must be answerable from documents on its own. If the question "
    "is already a single question, return it alone. " + KEEP_TERMS
)

EXPAND_SYSTEM = (
    "Write {n} alternative search queries for the question with different phrasing but the "
    "same meaning. Keep names and numbers. Every query must keep the question's key terms; "
    "you may add a related term next to a key term, never instead of it. " + KEEP_TERMS
)

ENHANCE_SYSTEM = (
    "For the question, set queries to {n} alternative search queries with different phrasing "
    "but the same meaning. Keep names and numbers. Every query must keep the question's key "
    "terms; you may add a related term next to a key term, never instead of it. Also set "
    "passage to a short passage (2 or 3 sentences) that a company document answering the "
    "question might contain; it is used only to search, so be specific and plain. " + KEEP_TERMS
)

HYDE_SYSTEM = (
    "Write a short passage (2 or 3 sentences) that a company document answering this "
    "question might contain. It is used only to search, so be specific and plain. "
    + KEEP_TERMS
    + " Reply with the passage only."
)

EVALUATE_SYSTEM = (
    "Decide whether the numbered passages contain enough information to answer the question "
    "completely. sufficient is true only when every part is covered. List in missing the "
    "parts of the question that the passages do not cover, as short search phrases."
)

REFORMULATE_SYSTEM = (
    "The earlier search missed some information. Write up to {n} new search queries that "
    "would find the missing parts. Use different phrasing than before but keep the "
    "question's key terms. Keep names and numbers. " + KEEP_TERMS
)

ROUTE_REWRITE = (
    "\nAlso set query: the latest message rewritten as one standalone search query that can be "
    "understood without the conversation. Resolve pronouns and references using the "
    "conversation. Keep names and numbers exactly. " + KEEP_TERMS
)

SMALL_TALK_SYSTEM = (
    "You are a friendly assistant for a company's document knowledge base. Reply briefly "
    "(one or two sentences) to the user's small talk. Do not state facts about documents."
)

ANSWER_SYSTEM = (
    "You answer questions using only the numbered context passages below. Rules:\n"
    "1. Use only facts from the context; never add general knowledge.\n"
    "2. After each sentence that uses a passage, cite it as [n] with its number. "
    "Never use [n] as a word in the sentence: do not write 'According to [1]'.\n"
    "3. If the context answers only part of the question, answer that part, then state "
    "clearly what could not be found, then ask one clarifying question.\n"
    "4. If passages disagree, name each source by its title and what it says, then give your "
    "assessment.\n"
    "5. If the context does not answer the question at all, reply exactly: "
    f'"{NO_INFO_TEXT}"\n'
    f"6. End with a new line: {OUTCOME_SENTINEL} X>> where X is one of answered, partial, "
    "no_info, conflicting."
)

EVIDENCE_HINTS = {
    SourceKind.TABLE: (
        "A passage that starts with 'Result of a database query' was calculated over every row "
        "of its table. Use its figures as they are, with their units; do not recalculate them "
        "from other passages. Check that its calculation and filter fit the question; if they "
        "do not, ignore it."
    ),
    SourceKind.GRAPH: (
        "A passage that starts with 'Connections found' lists links between items and the text "
        "they come from. State a link only when that text supports it."
    ),
}

PARTIAL_HINT = (
    "Evidence check: the passages do not cover everything asked. Answer the parts they do "
    "support with citations (outcome partial), then list what is missing: {missing}. Use the "
    "no-info reply only if no passage is relevant."
)


def history_block(summary: str | None, recent: list[tuple[str, str]]) -> str:
    parts = []
    if summary:
        parts.append(f"Summary of earlier conversation:\n{summary}")
    if recent:
        parts.append("Recent messages:\n" + "\n".join(f"{r}: {c}" for r, c in recent))
    return "\n\n".join(parts) or "(no earlier conversation)"


def context_block(passages: list[tuple[int, str, str]]) -> str:
    return "\n\n".join(f"[{n}] (source: {title})\n{text}" for n, title, text in passages)
