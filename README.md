# ConsultDesk

One app with 3 connected parts for **Brilliant Directories** consulting.

## 3 Connected Parts

1. **Part 1 — Knowledge Brain (`part1-knowledge-brain/`, Python + FastAPI, `:8001`)**: Indexes Brilliant Directories docs (`support.brilliantdirectories.com/support/sitemap.xml`) into SQLite + local ChromaDB; answers questions with source links, confidence scores, and `"I don't know"` human tasks (`http://localhost:8001/chat`).
2. **Part 2 — Inbox Agent (`part2-inbox-agent/`, TypeScript strict + Next.js, `:3000`)**: Classifies emails into 9 types, calls Part 1 `/ask`, drafts replies, logs edits/approvals in `node:sqlite`, learns from past examples, and runs Rule-of-20 simulated auto-send (`http://localhost:3000/inbox`).
3. **Part 3 — Meeting to Scope (`part3-meeting-scope/`, Python + FastAPI, `:8003`)**: 6-agent pipeline that reads written role-play meeting transcripts (no audio recording done), extracts requirements with speaker/line proof, checks Part 1 `/ask`, estimates hours, writes clean client proposals, checks QA, and compares follow-up meetings (`http://localhost:8003`).

## Run & Timing

- **Normal run (`~3–5s`)**: `python start.py`
- **First run (fresh clone)**: `python start.py` takes `~1–2 min` to install `node_modules`, starts all 3 pages immediately, and runs the full polite crawl in the background (`~32 min` for 1,560 articles at `49.2 articles/min`).
- **Quick offline demo (`~5s`)**: `python start.py --sample` loads 5 sample articles in clearly labeled **SAMPLE MODE** (never mixed with full crawl). Switch back anytime via `python start.py --full`.
- **Check crawl progress**: Open `http://localhost:8001/sync/status`, `http://localhost:8001/health`, or the top bar in `http://localhost:8001/chat`.

## `.env` Setup & Structure

Copy `.env.example` to `.env` (never commit `.env`), set `GEMINI_API_KEY` and `GROQ_API_KEY`, and leave `ANTHROPIC_API_KEY=` empty for Dummy Claude mode (add it later to enable live Claude).

```text
ConsultDesk/
├── .env.example / .gitignore / start.py
├── README.md / DESIGN.md / EVALS.md / AI_LOG.md
├── part1-knowledge-brain/   # Python + FastAPI + ChromaDB + SQLite
├── part2-inbox-agent/       # TypeScript strict + Next.js + node:sqlite
├── part3-meeting-scope/     # Python + FastAPI (6-agent team) + SQLite
└── eval/                    # Eval datasets, check_inputs.py, run_eval.py
```
