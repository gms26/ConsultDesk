AI_LOG.md

Prompt 1 – Part 1: Knowledge Brain

I asked Antigravity to crawl the Brilliant Directories website politely, with the ability to resume interrupted crawls. It collected article text, headings, links, and image details, then created chunks and embeddings for local vector search. I also requested answers with source links and confidence scores, with human escalation whenever the answer was uncertain.

The final knowledge base contained **1,559 articles, 10,616 chunks, and 4,393 image records**.

Prompt 2 – Crawl Speed Fix

The initial crawl was slow because it downloaded every screenshot. I asked Antigravity to save image URLs, alt text, nearby headings, and article IDs instead, while using batch embeddings and resuming from saved articles. Only a small screenshot sample was needed for vision testing.

Prompt 3 – Part 2: Inbox Agent

I asked Antigravity to build a strict TypeScript Next.js inbox that uses the Part 1 API for product facts. It identifies email type, priority, reason, suggested reply, and source links, with approve, edit, reject, and escalate actions.

I added human review and learning from edits. Automation requires **20 consecutive approvals for the same email type**. Editing or rejecting a reply resets that count. If the API or model fails, the email stays with a human.

Prompt 4 – Part 3: Meeting-to-Scope Quality Fix

The first result combined different client needs and exposed internal details in the proposal. The follow-up also mixed new work with out-of-scope items. I asked Antigravity to create one requirement per need, remove internal details, separate changed, new, removed, and optional items, and apply strict QA checks. The result was a cleaner, more accurate client proposal.

Prompt 5 – Real Gemini and Groq Evaluation

I asked Antigravity to verify API keys without exposing them, make real Gemini and Groq calls, and evaluate both on the same 61 tests. The evaluation included pass/fail results, time, tokens, cost, and failed test IDs without hiding failures or changing tests.

**Gemini: 53/61 passed. Groq: 60/61 passed.** Gemini was faster and cheaper, while Groq achieved better quality but was slower due to free-tier retries.

Rejected Approach – Downloading Every Screenshot

I rejected downloading every screenshot because it slowed crawling to around **10 articles per minute**, making a full crawl take approximately **2–2.5 hours**. Instead, I saved image metadata during the main crawl and downloaded only a small sample for vision testing. This increased speed to **49.2 articles per minute**.