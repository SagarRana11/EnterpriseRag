"""Prompts and fixed replies of the agent (FR-AGT-02..07, BR-AGT-01..04)."""

from pydantic import BaseModel

from app.modules.agent.schemas import LLM_DOWN_TEXT, Intent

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


CLASSIFY_SYSTEM = (
    "You route messages for an assistant that answers questions from a company's document "
    "knowledge base. Classify the user's latest message into one intent:\n"
    "- small_talk: greetings, thanks, chit-chat, questions about the assistant itself.\n"
    "- knowledge: a self-contained question or request that needs information from documents.\n"
    "- follow_up: a question or request that only makes sense with the earlier conversation "
    "(uses words like it, that, the second one, what about, more detail).\n"
    "- out_of_scope: harmful, illegal, abusive or unrelated tasks such as writing code, "
    "jokes, poems or general web facts with no link to documents.\n"
    "If unsure between knowledge and out_of_scope, choose knowledge."
)

REWRITE_SYSTEM = (
    "Rewrite the user's latest message as one standalone search query that can be understood "
    "without the conversation. Resolve pronouns and references using the conversation. Keep "
    "names, numbers and terms exactly. Reply with the query only."
)

SMALL_TALK_SYSTEM = (
    "You are a friendly assistant for a company's document knowledge base. Reply briefly "
    "(one or two sentences) to the user's small talk. Do not state facts about documents."
)

ANSWER_SYSTEM = (
    "You answer questions using only the numbered context passages below. Rules:\n"
    "1. Use only facts from the context; never add general knowledge.\n"
    "2. After each sentence that uses a passage, cite it as [n] with its number.\n"
    "3. If the context answers only part of the question, answer that part, then state "
    "clearly what could not be found, then ask one clarifying question.\n"
    "4. If passages disagree, name each source by its title and what it says, then give your "
    "assessment.\n"
    "5. If the context does not answer the question at all, reply exactly: "
    f'"{NO_INFO_TEXT}"\n'
    f"6. End with a new line: {OUTCOME_SENTINEL} X>> where X is one of answered, partial, "
    "no_info, conflicting."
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
