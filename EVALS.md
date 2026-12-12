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
- **Indexed in SQLite + ChromaDB**: **`1,559` articles**, **`10,628` chunks** (`10,616` initial + `12` from resumed 2-article delta), **`4,393` image records**.
- **Crawl speed improvement (100-article benchmark, `0.4s` polite delay)**:
  - Before (downloading every screenshot per article + single-article embedding): `~10 articles/min` (`1h 49m 49s` for 1,552 articles).
  - After (saving `image_url`, `alt_text`, `nearby_heading`, `article_id` only + `batch_size=25` embeddings): **`49.2 articles/min`** (`121.9s` for 100 articles; estimated `31.7 min` for 1,560 articles).
  - Breakdown for 100 articles: `page_download_s` + delay = `47.41s` + `40.0s`, `batch_embed_s` = `30.34s`, `db_save_s` = `1.57s`, `image_meta_s` = `0.00s`.
- **Post-crawl live checks (`Part 1 /ask`, real Gemini & Groq)**:
  - Stripe recurring billing (`How does Stripe recurring billing or subscriptions work in Brilliant Directories?`): **Confidence `0.643`** (`needs_human: false` on both Gemini and Groq), matched `Managing Member Credit Cards`, `Stripe or PayPal Express/Standard?`, `Getting Stripe Credentials - Existing Account`.
  - 5 cross-category questions (`gemini-3.5-flash-lite`): Payments/Gateways (`0.646`, `needs_human: false`), DNS/Domain (`0.600`, `needs_human: false`), Members/Plans (`0.777`, `needs_human: false`), Email/Deliverability (`0.594`, `needs_human: false`), SEO/Forms (`0.715`, `needs_human: true` — refused to guess when snippets lacked form-edit steps).

---

## 3. Gemini vs Groq Comparison (Live Eval Table)

Full run via `python eval/run_eval.py` across all **61 checks per provider** (`eval/results/eval_results.json` and `eval/results/eval_results.csv`, dummy Claude excluded):

| Provider | Key Status | Total Tests | Passed | Failed | Avg Latency (ms) | Total Tokens | Est. Cost (USD) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Gemini (`gemini-3.5-flash-lite`)** | `present` | `61` | **53** | **8** | `6,450.4` | `60,889` | `$0.014468` |
| **Groq (`openai/gpt-oss-20b`)** | `present` | `61` | **60** | **1** | `14,707.0` | `78,279` | `$0.051520` |

*Note: Groq average latency (`14,707.0 ms`) includes polite HTTP `429` retry delays under Groq's 8,000 tokens/min free-tier quota.*

### Per-Part Breakdown (Real Observed Numbers)

| Part | Gemini (`gemini-3.5-flash-lite`) | Groq (`openai/gpt-oss-20b`) |
| :--- | :--- | :--- |
| **Part 1 (`/ask`, 21 tests)** | **18 / 21** pass (`avg 1,558.4 ms`, `15,447` tok, `$0.002837`) | **21 / 21** pass (`avg 3,828.2 ms`, `18,077` tok, `$0.011512`) |
| **Part 2 (`/api/inbox/analyze`, 20 tests)** | **17 / 20** pass (`avg 8,508.1 ms`, `13,632` tok, `$0.004058`) | **20 / 20** pass (`avg 15,929.6 ms`, `24,396` tok, `$0.016472`) |
| **Part 3 (`/generate`, 20 checks)** | **18 / 20** pass (`avg 26,975.7 ms`, `31,810` tok, `$0.007573`) | **19 / 20** pass (`avg 82,707.7 ms`, `35,806` tok, `$0.023536`) |
| **Capped Vision Sample (`limit=5`)** | **5 / 5** screenshots described (`gemini-3.5-flash-lite`) | *N/A (vision uses Gemini)* |

**Capped Vision Sample (`POST /vision/sample?limit=5`):** Described 5 cached screenshots across 3 BD articles (`Emails » Email Accounts`, `Settings » General Settings » Social Media Tab`, and `How To Import Members Via CSV File`) with `error: ""`.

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

5. **Real Eval Failures Recorded (9 / 122 rows — Not Hidden)**
   - **Gemini Part 1 (`p1-q03`, `p1-q06`, `p1-q21`)**: Over-conservative abstention — `gemini-3.5-flash-lite` replied `"I don't know"` (`needs_human: true`) despite retrieving valid BD articles at `0.589–0.700` confidence (`openai/gpt-oss-20b` passed all 21/21).
   - **Gemini Part 2 (`p2-ev-04`, `p2-ev-11`, `p2-ev-18`)**: Hit Gemini Free Tier `15 RPM` rate limit (`429 RESOURCE_EXHAUSTED`); Part 2 handled errors safely and kept those emails for human review.
   - **Gemini Part 3 (`p3-c09`, `p3-c16`)**: `p3-c09` returned an empty scope section; `p3-c16` left `followup_diff.new_points` empty.
   - **Groq Part 3 (`p3-c12`)**: Agent 6 strict QA gate flagged the baseline run (`qa_passed_on_clean_run = False`).
   - **Model & Quota Fixes Done**: Replaced deprecated `gemini-2.5-flash` / `llama-3.3-70b-versatile` with active `gemini-3.5-flash-lite` / `openai/gpt-oss-20b`, switched Gemini auth from `?key=` query string to `x-goog-api-key` header, and added HTTP `429` retry backoff across LLM clients.
