# HLD: My conversations (CNV)

Diagram: [hld.html](hld.html)

## Concept
A signed-in user sees a list of their own past chats, opens one again and continues it, or deletes it for good. Backend only; the pages get a spec in the frontend repo.

## Owner answers
1. Every signed-in user, only their own chats. The Super Admin routes stay as they are.
2. Newest activity first, 20 per page. The title is the first message cut to 80 characters; no LLM titles.
3. Chats without messages are not shown.
4. Delete is permanent, one chat at a time.
5. Rename, search and bulk delete are not in scope.
6. Undo window after a delete: not decided.

## Architecture
- Only the `conversation` module gains routes: `GET /conversations` and `DELETE /conversations/{id}`. Opening a chat uses the existing `GET /conversations/{id}/messages`.
- What the `evaluation` module keeps about deleted messages goes first, through its interface, the way retention does it (spec 020, FR-OPS-02).

## Data flow
1. List: route, `ConversationService`, repository query by `tenant_id` and `user_id`, one page of id, title and last activity.
2. Delete: check the owner, delete related evaluation data, delete the conversation; its messages go with it.

## Key decisions
- Someone else's chat answers 404, as today.
- Rejected: storing a title column, because the first message is always there.

## Risks and open questions
- Deleting while an answer is still streaming: the turn is saved at the end and the chat may be gone.
- Undo window: TBD - Requires confirmation.
