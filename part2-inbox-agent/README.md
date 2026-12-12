# ConsultDesk — Part 2: Inbox Agent & Inbox Review

TypeScript (`strict: true`) + Next.js App Router service for classifying customer emails, fetching product facts from **Part 1 (`POST /ask`)**, drafting replies, reviewing drafts, learning from past edits/approvals, and applying the **Rule of 20**.

## Folder Structure & Data Files

- `data/emails.json` — Customer emails array (`id`, `from`, `subject`, `body`). Comes with **1 sample email**; add your 50 emails here.
- `data/true_labels.json` — Separate ground-truth labels (`id`, `true_type`, `true_priority`). **Never sent to the AI model or `/api/inbox/analyze`.**
- `data/inbox_agent.db` — Local SQLite database (via Node's built-in `node:sqlite`) saving every email, type, priority, original draft, human action, edited text, timestamp, model name, prompt version, and Rule-of-20 counters.
- `src/app/inbox/page.tsx` — Standalone Inbox Review page (`/inbox`)
- `src/components/InboxReview.tsx` — Review UI (original email, type, priority, reason, Part 1 source links, editable draft, Approve/Edit/Reject/Expert buttons, simulated send status, 20-rule counts, SQLite action log)
- `src/app/api/inbox/analyze/route.ts` — Calls Part 1 `/ask`, classifies into the 9 allowed types, uses same-type learning examples, enforces Rule of 20, and handles Part 1 / model errors gracefully
- `src/app/api/inbox/action/route.ts` — Saves human actions to SQLite and updates Rule-of-20 counters

## How Learning Works (in Simple Words)

When a human reviews an AI draft:
1. If the human **approves** it, we save that email and reply in SQLite (`inbox_actions`).
2. If the human **edits** the draft and clicks **Edit & Send**, we save **both the old AI draft and the human's new edited text** in SQLite.
3. Next time a new email arrives with the **same type** (for example, `how to question` or `billing`), Part 2 looks up up to 3 recent approved or edited examples of that exact same type from SQLite and includes them inside the prompt (`Past Approved & Edited Examples`).
4. This way, the AI copies the human team's real tone and fixes mistakes it made earlier — without retraining any model weights!

## How the Rule of 20 Works

- Each of the 9 email types (`how to question`, `bug or problem`, `billing`, `account`, `pricing`, `feature request`, `complaint`, `spam`, `other`) tracks how many drafts were **approved without any edit in a row**.
- When a type reaches **20 consecutive unedited approvals**, **Auto-Send (Simulated Mode)** turns **ON** for that type (as long as Part 1 is confident and didn't say "I don't know").
- If a human **edits** or **rejects** even **1 time**, the count immediately resets to **0** and Auto-Send turns **OFF**.
- No real email is ever sent — all sends are clearly marked **`[SIMULATED SEND ONLY]`**.

## Run Steps (Part 2)

1. Start Part 1 on `http://localhost:8001` (or run everything with `python start.py` from the root folder).
2. Or run Part 2 standalone:
   ```bash
   cd part2-inbox-agent
   npm install
   npm run dev
   ```
3. Open **http://localhost:3000/inbox** (or **http://localhost:3000** for all 3 parts).
