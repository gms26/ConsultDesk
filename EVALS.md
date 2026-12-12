# ConsultDesk — Evaluations (`EVALS.md`)

## 1. Evaluation Dataset Summary

All evaluation datasets live in `eval/` and use at least 20 checks per part:

| Part | File | Count | Coverage |
| :--- | :--- | :---: | :--- |
| **Part 1: Knowledge Brain** | [eval/part1_questions.json](file:///d:/Project/ConsultDesk/eval/part1_questions.json) | **21** | 8 answerable BD docs, 4 screenshot questions, 4 out-of-scope ("I don't know"), 4 unclear/nonsense questions, 1 gap test (`p1-q21` Stripe recurring billing) |
| **Part 2: Inbox Agent** | [eval/part2_emails_eval.json](file:///d:/Project/ConsultDesk/eval/part2_emails_eval.json) + [eval/part2_true_labels.json](file:///d:/Project/ConsultDesk/eval/part2_true_labels.json) | **20** | All 9 email types (`how to question`, `bug or problem`, `billing`, `account`, `pricing`, `feature request`, `complaint`, `spam`, `other`); true labels kept separate from model |
| **Part 3: Meeting to Scope** | [eval/part3_checks.json](file:///d:/Project/ConsultDesk/eval/part3_checks.json) | **20** | Atomic requirement splitting, speaker/line proof, product status, source links, scope sections, scaled task hours, clean client proposal, QA gate, draft status, 6 SQLite handoffs, follow-up diff, preserved approved baseline, long-transcript tail preservation |

Run command:
```bash
python eval/run_eval.py
```
To evaluate your own 50 emails in Part 2:
```bash
python eval/run_eval.py --part2-emails part2-inbox-agent/data/emails.json --part2-labels part2-inbox-agent/data/true_labels.json
```

---

## 2. Knowledge Base Crawl & Retrieval Metrics (Real Observed Numbers)

- **Sitemap articles**: `1,560` total article URLs (category/folder URLs excluded from article crawl and saved to `sitemap_structure.json`).
- **Indexed in SQLite + ChromaDB**: **`1,559` articles**, **`10,616` chunks**, **`4,393` image records**.
- **Crawl speed improvement (100-article benchmark, `0.4s` polite delay)**:
  - Before (downloading every screenshot per article + single-article embedding): `~10 articles/min` (`1h 49m 49s` for 1,552 articles).
  - After (saving `image_url`, `alt_text`, `nearby_heading`, `article_id` only + `batch_size=25` embeddings): **`49.2 articles/min`** (`121.9s` for 100 articles; estimated `31.7 min` for 1,560 articles).
  - Breakdown for 100 articles: `page_download_s` + delay = `47.41s` + `40.0s`, `batch_embed_s` = `30.34s`, `db_save_s` = `1.57s`, `image_meta_s` = `0.00s`.
- **Post-crawl retrieval check (ChromaDB + Part 1 `/ask`, Claude Dummy mode for generation)**:
  - Stripe recurring billing (`p1-q21`): **Confidence `0.659`** (`needs_human: false`), matched `Finance » Payment Settings - Setting Up A Payment Gateway`, `Setting Up A New Stripe Account`, `Supported Payment Gateways`.
  - 5 cross-category questions: Domains & SSL (`0.707`), Lead Management (`0.693`), Coupons (`0.727`), SEO (`0.572`), Events (`0.614`) — all `needs_human: false` with matching Brilliant Directories links.

---

## 3. Gemini vs Groq Comparison (Live Eval Table)

> **Status: PENDING** — `GEMINI_API_KEY` and `GROQ_API_KEY` were **missing** in `.env` at the time this document was generated. Per evaluation policy, **dummy Claude numbers are never included here**.

| Provider | Key Status | Total Tests | Passed | Failed | Avg Latency (ms) | Total Tokens | Est. Cost (USD) |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Gemini (`gemini-2.5-flash`)** | `MISSING` | `61` *(pending key)* | `TODO` | `TODO` | `TODO` | `TODO` | `TODO` |
| **Groq (`llama-3.3-70b-versatile`)** | `MISSING` | `61` *(pending key)* | `TODO` | `TODO` | `TODO` | `TODO` | `TODO` |

*Last pre-key dry run (`eval/results/eval_results.csv`, before full crawl) recorded `7/61` pass per provider solely on low-confidence `"I don't know"` guardrails (which short-circuit before calling an LLM) and `54/61` exact missing-key errors.*

### Per-Part Breakdown (TODO after adding keys to `.env`)

- **Part 1 (`/ask`)**: Gemini `TODO / 21` pass | Groq `TODO / 21` pass
- **Part 2 (`/api/inbox/analyze`)**: Gemini `TODO / 20` pass | Groq `TODO / 20` pass
- **Part 3 (`/generate`)**: Gemini `TODO / 20` pass | Groq `TODO / 20` pass
- **Capped Vision Sample (`POST /vision/sample?limit=5` with Gemini)**: `PENDING` (cached alt-text/heading metadata verified for 5 screenshots; live Gemini multimodal image description pending `GEMINI_API_KEY`).

---

## 4. Genuine Failures Found & Fixes Done

1. **Knowledge Gap on Stripe (`p1-q21`) & 1 Failed Sitemap URL**
   - **What failed**: Before the full crawl (8 articles), asking about Stripe recurring billing returned `"I don't know"`. After the full crawl (`1,559 / 1,560` articles), `1` URL failed: `https://support.brilliantdirectories.com/support/solutions/articles/12000030833-800-essential-business-categories`.
   - **Reason**: The live page returned **`HTTP 404`**, even though it is still listed in `sitemap.xml`.
   - **Fix done**: Re-indexed `1,559` valid articles (`10,616` chunks); `p1-q21` now retrieves 3 Stripe guides at `0.659` confidence, and failed URLs are skipped cleanly without crashing the crawler.

2. **ChromaDB ONNX Memory Error (`bad allocation`)**
   - **What failed**: ChromaDB 1.5.9's `DefaultEmbeddingFunction()` instantiated a new `ONNXMiniLM_L6_V2` inference session per query, failing on repeated `/ask` calls.
   - **Fix done**: Cached a single `ONNXMiniLM_L6_V2` instance in `vector_store.py` and added batched chunk upserts (`batch_size=25`).

3. **Part 3 Proposal Leak & Compound Requirement Splitting**
   - **What failed**: Early Part 3 runs grouped `"newsletter and CSV import"` into one requirement, truncated task names in proposals, and duplicated follow-up sentences across `new_points` and `out_of_scope_extra_quote`.
   - **Fix done**: Added atomic clause splitting, cleaned client-facing proposals in Agent 5, separated item-level follow-up diffs in Agent 3, and made Agent 6 fail QA automatically on any internal leak, joined need, or mismatched source link.

4. **Part 2 Duplicate Approval Counting**
   - **What failed**: Approving the same `email_id` repeatedly incremented the Rule-of-20 counter.
   - **Fix done**: Added a SQLite uniqueness check per `(email_id, email_type)` in `part2-inbox-agent/src/lib/db.ts` so duplicate approvals do not increment the count.
