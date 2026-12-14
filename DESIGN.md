# ConsultDesk — System Design (`DESIGN.md`)

## 1. Problem in Simple Words

Consultants working with **Brilliant Directories** spend hours doing three repetitive tasks every day:
1. Searching 1,500+ help center articles to verify whether a feature exists, requires admin settings, or needs custom code.
2. Reading incoming customer emails, classifying what kind of issue it is, checking the help center, and writing accurate replies.
3. Turning messy client discovery and follow-up meeting transcripts into a verified Scope of Work, realistic hour estimates, and a clean client proposal.

If all three tasks invent answers or search independently, consultants risk promising unsupported features, duplicating search logic across languages, and wasting engineering time. **ConsultDesk** solves this by putting one shared **Knowledge Brain (Part 1)** at the center and connecting **Inbox Agent (Part 2)** and **Meeting to Scope (Part 3)** strictly to Part 1's `/ask` API.

---

## 2. How the 3 Parts Connect

```mermaid
flowchart LR
    U[Consultant / User] --> P1UI[Part 1 Chat UI :8001/chat]
    U --> P2UI[Part 2 Inbox Review :3000/inbox]
    U --> P3UI[Part 3 Meeting to Scope :8003]

    P2UI --> P2API[Part 2 API - TypeScript / Next.js]
    P3UI --> P3API[Part 3 API - Python / FastAPI 6-Agent Team]

    P2API -->|POST /ask| P1API[Part 1 API - Python / FastAPI]
    P3API -->|POST /ask| P1API

    P1UI --> P1API
    P1API --> CHROMA[(Local ChromaDB\n10,616 Chunks)]
    P1API --> KBDB[(SQLite: consultdesk_kb.db\nArticles, Images, Tasks, Metrics)]

    P2API --> INBOXDB[(SQLite: inbox_agent.db\nActions, Learning, 20-Rule)]
    P3API --> SCOPEDB[(SQLite: scopes.db\nRuns, Drafts, Agent Handoffs)]
```

**Key Rule**: Neither Part 2 nor Part 3 has any sitemap, scraping, or ChromaDB search code. Both call `POST http://localhost:8001/ask` over HTTP.

---

## 3. Features Selected and Why

| Feature | Why Selected |
| :--- | :--- |
| **Strict 1-language-per-folder split** | Keeps Part 1 (`Python/FastAPI`), Part 2 (`TypeScript strict/Next.js`), and Part 3 (`Python/FastAPI`) clean, isolated, and easy to explain in a live code review. |
| **Polite resumable crawler (`0.4s` delay + JSON/SQLite cache)** | Crawling 1,560 live help center pages without rate-limiting risks blocking or overloading `support.brilliantdirectories.com`. Saving after every article guarantees safe stop-and-resume. |
| **Image metadata-only during crawl + capped vision sample** | Downloading 4,393+ screenshots during the main crawl slowed speed to ~10 articles/min. Saving `image_url`, `alt_text`, `nearby_heading`, and `article_id` during the main crawl and downloading only a capped sample (`<= 10`) for vision tests boosted speed to **49.2 articles/min** (~31.7 min total). |
| **Confidence threshold + `"I don't know"` human tasks** | Guessing answers for unsupported questions breaks client trust. Any Part 1 query below `CONFIDENCE_THRESHOLD=0.35` (or flagged `INSUFFICIENT_CONTEXT`) refuses to guess and logs a SQLite task in `human_tasks`. |
| **Daily sync using `content_hash` + `lastmod`** | Many help center pages share the same `lastmod` date in XML sitemaps, so checking `sha256` `content_hash` ensures edited articles are still detected and re-embedded. |
| **Prompt-based learning + Rule of 20 in Part 2** | Saving both old AI drafts and human-edited replies in `node:sqlite` lets future prompts reuse same-type examples without fine-tuning. Requiring **20 distinct approved `email_id`s in a row** (resetting to 0 on 1 edit/reject) prevents premature auto-sending. |
| **Small 6-agent pipeline + mandatory draft approval in Part 3** | Splitting transcript analysis, Part 1 checking, scoping, estimation, proposal writing, and QA into 6 small steps makes errors easy to trace in `agent_steps`, enforces client-safe proposals, and protects old approved scopes during follow-up meetings. |

---

## 4. Features Dropped (and Why)

- **Real SMTP/Gmail email sending**: Dropped to eliminate credential risk and accidental emails during review; Part 2 clearly displays **`[SIMULATED SEND ONLY]`**.
- **Cloud vector databases (Pinecone / Qdrant Cloud) & Postgres**: Dropped to keep setup zero-config and local-first (`ChromaDB` + `SQLite` + `node:sqlite`) under a tight deadline.
- **Live audio/video transcription**: Dropped; no audio recording was done — Part 3 uses 3 written role-play Q&A meeting transcripts (`data/transcripts.json`), keeping the pipeline deterministic and easy to review.
- **Complex agent orchestration frameworks (LangGraph / CrewAI)**: Dropped in favor of 6 plain typed Python functions in `agents.py` so every prompt, input, and output can be read top-to-bottom in a live review.
- **Crawling category/folder pages as documents**: Dropped to avoid noisy navigation boilerplate in embeddings; category/folder URLs are stored only in `sitemap_structure.json`.

---

## 5. Model Choices & Claude Dummy Design

- **Claude (`claude-sonnet-4-20250514`) as main model, kept in Dummy Mode**: Because no Anthropic credits are available right now, leaving `ANTHROPIC_API_KEY=` empty in `.env` triggers clearly labeled `[DUMMY CLAUDE]` mock responses across Parts 1, 2, and 3. As soon as a real key is pasted into `.env`, all three parts switch to the Anthropic Messages API with **zero code changes**.
- **Gemini (`gemini-3.5-flash-lite`) and Groq (`openai/gpt-oss-20b`) for real work**: Both are called via plain HTTP (`httpx` in Python, `fetch` in TypeScript) with strict error surfacing — if a real provider key is missing or fails, the app **never** silently falls back to dummy mode.
- **All keys in root `.env` only**: Loaded via `python-dotenv` in Parts 1 & 3 and `src/lib/config.ts` in Part 2.

---

## 6. Local Embedding Choice

- **Choice**: ChromaDB's local `ONNXMiniLM_L6_V2` (`all-MiniLM-L6-v2`, 384-dim cosine space) persisted in `part1-knowledge-brain/data/chroma_db`.
- **Why**: Runs 100% locally on CPU with zero API cost, zero rate limits when embedding 10,616 chunks, and deterministic cosine similarity scores (`confidence = 1 - distance`).
- **Fixes applied during testing**:
  1. Instantiated `ONNXMiniLM_L6_V2()` as a **singleton** (`_get_embedder()`) after discovering ChromaDB 1.5.9's `DefaultEmbeddingFunction` re-loaded the 90 MB ONNX model per query and caused `bad allocation` errors.
  2. Batched embeddings across `25` articles (`upsert_batch_chunks`) during crawling and index rebuilds.

---

## 7. What Can Break & How It Is Handled

| Failure Scenario | Impact & Safeguard |
| :--- | :--- |
| **Part 1 API stopped or unreachable** | Part 2 returns `HTTP 200` with `ok: false`, `keep_for_human: true`, and keeps the email in the queue. Part 3 saves extracted requirements as `status: "draft"`, logs Step 2 `error`, and never invents product facts. |
| **Missing or failing Gemini / Groq key** | Errors surface directly to the UI/API response (`GEMINI_API_KEY is missing` or exact HTTP error) with zero silent fallback to dummy mode. |
| **Crawl interrupted mid-way** | Each article is written to SQLite & JSON cache immediately; `mode="resume"` skips all saved URLs and continues from the remaining queue. |
| **Long meeting transcript hits context limits or drops end decisions** | `split_transcript()` splits by character budget with 2-line overlap and active-speaker tracking (`Speaker (cont.): ...`), ensuring final meeting decisions are always extracted. |
| **Client proposal leaks internal proof or follow-up mixes out-of-scope work** | Agent 6 (`agent_6_qa_review`) runs programmatic regex + link-matching checks and fails QA if internal tags (`Agent 1`, `L1`, `proof:`, status words), compound needs, or mismatched URLs appear. |

---

## 8. Next Work

1. Add real `GEMINI_API_KEY` and `GROQ_API_KEY` in `.env` and run `python eval/run_eval.py` to populate live model comparison numbers in `EVALS.md`.
2. Loaded `50` customer emails (`part2-inbox-agent/data/emails.json` + `true_labels.json`) and `3` written role-play meeting transcripts (`part3-meeting-scope/data/transcripts.json`, no audio recording done).
3. Retry the 1 remaining sitemap URL (`12000030833-800-essential-business-categories`) or add `ANTHROPIC_API_KEY` when Claude credits are ready.
