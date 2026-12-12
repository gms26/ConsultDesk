# ConsultDesk

A simple 3-part consulting app for **Brilliant Directories** agencies.

## Architecture (3 Connected Parts)

1. **`part1-knowledge-brain/` (Python + FastAPI — Port 8001)**
   - Loads Brilliant Directories help center articles from `https://support.brilliantdirectories.com/support/sitemap.xml`
   - Searches matching articles, fetches & caches content on demand, and answers questions with clickable source links (`GET /search`, `POST /ask`)
2. **`part2-inbox-agent/` (TypeScript + Next.js — Port 3000)**
   - Unified web UI for all 3 parts + Inbox Agent API (`POST /api/inbox/analyze`)
   - Reads customer emails, detects email type & urgency, **calls Part 1 API** (`POST http://localhost:8001/ask`) for BD knowledge (no duplicated search code), and writes a draft reply
3. **`part3-meeting-scope/` (Python + FastAPI — Port 8003)**
   - Reads meeting transcripts, **calls Part 1 API** (`POST http://localhost:8001/ask`) to verify BD features (no duplicated search code), and generates Project Scope, Time Estimate, and Client Proposal (`POST /generate`)

## Setup

1. Open `.env` (copied from `.env.example`) and add your keys:
   - `GEMINI_API_KEY=...` (real work)
   - `GROQ_API_KEY=...` (real work)
   - `ANTHROPIC_API_KEY=` (leave empty for **Dummy/Mock Claude mode**; paste your key later and restart to enable live Claude with zero code changes)
2. Never commit `.env` (already in `.gitignore`).

## Run Everything with One Command

```bash
python start.py
```

Then open:
- **App UI:** http://localhost:3000
- **Part 1 Swagger Docs:** http://localhost:8001/docs
- **Part 3 Swagger Docs:** http://localhost:8003/docs
