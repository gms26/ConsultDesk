# ConsultDesk — Part 1: Knowledge Brain

Python + FastAPI service that crawls the Brilliant Directories Help Center sitemap (`https://support.brilliantdirectories.com/support/sitemap.xml`), saves article text/headings/links/images to SQLite and local disk, stores chunk embeddings in local ChromaDB, and answers questions with source links, screenshots, confidence scores, model call metrics, and human expert fallback tasks.

## Folder Contents

- `main.py` — FastAPI server (`/health`, `/ask`, `/search`, `/chat`, `/sync/*`, `/tasks`, `/metrics`)
- `crawler.py` — Polite, resumable sitemap crawler and daily `content_hash` sync
- `vector_store.py` — Text chunker and local persistent ChromaDB embeddings
- `db.py` — SQLite schema & queries (`articles`, `article_images`, `human_tasks`, `sync_status`, `model_calls`)
- `llm.py` — Claude (dummy unless `ANTHROPIC_API_KEY` set), Gemini, and Groq client with token/time/cost tracking
- `chat.html` — Simple built-in FastAPI chat UI (`GET /chat`)
- `requirements.txt` — Python dependencies

## Run Steps (Part 1 Standalone)

1. From the repository root (`d:\Project\ConsultDesk`), copy `.env.example` to `.env` and fill `GEMINI_API_KEY` and/or `GROQ_API_KEY` (leave `ANTHROPIC_API_KEY=` empty for Dummy Claude mode).
2. Install dependencies (if not already installed):
   ```bash
   pip install -r part1-knowledge-brain/requirements.txt
   ```
3. (Optional) Run or resume the slow crawler from CLI (press `Ctrl+C` anytime; the next run resumes from where it stopped):
   ```bash
   python part1-knowledge-brain/crawler.py
   ```
4. Start the Part 1 FastAPI server:
   ```bash
   cd part1-knowledge-brain
   uvicorn main:app --host 0.0.0.0 --port 8001
   ```
   Or start all 3 parts together from the root folder:
   ```bash
   python start.py
   ```
5. Open:
   - Chat UI: http://localhost:8001/chat
   - Health check: http://localhost:8001/health
   - Swagger API docs: http://localhost:8001/docs
