---
name: web-research
description: Research a topic on the web with websearch/webfetch and summarize findings with sources.
---

# Web research skill

Use this workflow when the user asks for up-to-date information:

1. Call `websearch` with a focused query. Try at most three variants.
2. Open the two or three most relevant URLs with `webfetch` (format `text`).
3. Cross-check claims. Prefer primary sources.
4. Answer in the user's language, with a short bullet list and inline source links.
5. State clearly when information could not be verified.

Keep the final answer under 300 words unless the user asks for a long report.
