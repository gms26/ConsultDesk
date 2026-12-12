# ConsultDesk Evaluation Suite (`eval/`)

Runs automated checks across **Part 1** (21 questions), **Part 2** (20+ emails with separate true labels), and **Part 3** (20 pipeline checks) using **Gemini** and **Groq** (dummy Claude numbers are never included in eval summaries).

## Files

- `part1_questions.json` — 21 questions covering answerable BD docs, screenshot questions, no-answer questions, unclear/wrong questions, and 1 genuine gap failure (`p1-q21` Stripe billing until the rest of the sitemap is synced)
- `part2_emails_eval.json` & `part2_true_labels.json` — 20 sample emails and separate ground-truth labels
- `part3_checks.json` — 20 checks for atomic requirement splitting, proof, product status, source links, hours scaling, clean proposal, QA pass, draft/approval status, SQLite handoffs, follow-up diff, and long-transcript splitting
- `run_eval.py` — Runs the suite, prints the Gemini/Groq summary table, and writes `results/eval_results.json` and `results/eval_results.csv`

## Run Steps

1. Add `GEMINI_API_KEY` and `GROQ_API_KEY` in the root `.env`.
2. Start all 3 services in one terminal:
   ```bash
   python start.py
   ```
3. Run the evaluation suite in another terminal:
   ```bash
   python eval/run_eval.py
   ```
4. To evaluate your own 50 emails + separate true labels in Part 2:
   ```bash
   python eval/run_eval.py --part2-emails part2-inbox-agent/data/emails.json --part2-labels part2-inbox-agent/data/true_labels.json
   ```
