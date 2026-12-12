# ConsultDesk

One consulting workspace with 3 connected parts for **Brilliant Directories** agencies. Built with strict language separation per part and a single shared Knowledge Brain API.

## The 3 Parts

1. **Part 1 — Knowledge Brain (`part1-knowledge-brain/`, Python + FastAPI, Port `8001`)**
   - Crawls Brilliant Directories help center articles from `https://support.brilliantdirectories.com/support/sitemap.xml` (`1,559` articles indexed, `10,616` chunks in local ChromaDB, `4,393` image records in SQLite).
   - Answers questions with source links, confidence scores, and `"I don't know"` + SQLite human task creation when confidence is low.
   - Built-in FastAPI chat UI at `http://localhost:8001/chat`.

2. **Part 2 — Inbox Agent (`part2-inbox-agent/`, TypeScript Strict + Next.js, Port `3000`)**
   - Reads customer emails (`data/emails.json`), classifies into 9 types + priority + reason, calls **Part 1 `/ask`** for product facts (no duplicate search code), and drafts replies.
   - Inbox Review UI at `http://localhost:3000/inbox` (and unified 3-tab UI at `http://localhost:3000`) with Approve / Edit & Send / Reject / Human Expert actions, learning from past approved/edited examples in SQLite (`node:sqlite`), and the Rule of 20 simulated auto-send.

3. **Part 3 — Meeting to Scope (`part3-meeting-scope/`, Python + FastAPI, Port `8003`)**
   - 6-agent pipeline that splits long transcripts, extracts requirements with speaker/line proof, checks each requirement against **Part 1 `/ask`**, writes a Scope of Work + task hours + clean client proposal, runs QA checks, and tracks follow-up diffs against approved Meeting 1 scopes.
   - Web UI at `http://localhost:8003`.

## One-Command Run

```bash
python start.py
```

- Part 1 Chat & API: http://localhost:8001/chat (`/docs` for Swagger)
- Part 2 Inbox Review & Main UI: http://localhost:3000/inbox (`/`)
- Part 3 Meeting to Scope UI: http://localhost:8003 (`/docs` for Swagger)

## `.env` Setup

1. Copy `.env.example` to `.env` (never commit `.env`):
   ```bash
   cp .env.example .env
   ```
2. Add your real `GEMINI_API_KEY` and `GROQ_API_KEY`.
3. Keep `ANTHROPIC_API_KEY=` empty to run Claude in **DUMMY / MOCK** mode (clearly labeled in UI/API). Paste your Claude key later and restart to enable real Claude with zero code changes.

## Folder Structure

```text
ConsultDesk/
├── .env.example              # API key & port template (keys kept empty)
├── .gitignore                # Excludes .env, *.db, cache/data, node_modules, .next
├── start.py                  # One-command launcher for all 3 parts
├── README.md / DESIGN.md / EVALS.md / AI_LOG.md
├── part1-knowledge-brain/    # Python + FastAPI + ChromaDB + SQLite
├── part2-inbox-agent/        # TypeScript strict + Next.js + node:sqlite
├── part3-meeting-scope/      # Python + FastAPI (6-agent pipeline) + SQLite
└── eval/                     # Eval datasets (20+ per part) & run_eval.py
```
