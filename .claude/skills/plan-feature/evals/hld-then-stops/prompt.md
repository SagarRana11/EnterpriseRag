---
tags: [skill-creator]
max_turns: 80
timeout_seconds: 1800
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash, Agent]
---

I want to plan a feature: people should see a list of their own past chats, open one again, and delete one. backend part only, frontend gets its own spec later.

you already asked me your questions yesterday, here are my answers so don't ask again:
1. who: every signed-in user, only their own chats. Super Admin routes stay as they are
2. list: newest activity first, 20 per page. title = first message cut to 80 characters, no LLM titles
3. empty chats (no messages) are not shown
4. delete: permanent, one chat at a time, no bulk delete
5. rename and search: not now
6. whether people get an undo window after delete: haven't decided, leave it open

go to the next step
