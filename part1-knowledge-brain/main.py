"""
Part 1: Knowledge Brain (Python + FastAPI + ChromaDB + SQLite)
- Slow, resumable Brilliant Directories sitemap & article crawler (text, headings, links, images)
- Local ChromaDB vector embeddings for chunked retrieval
- /ask returns answer, source article links, images, confidence, and model call metrics
- When answer is not in articles (low confidence), clearly replies "I don't know"
  and creates a human expert task in SQLite (no guessing!)
- Daily sync detects added, deleted, and content_hash-changed articles
- Simple built-in FastAPI chat UI at GET / and GET /chat
"""

from contextlib import asynccontextmanager
import os
from pathlib import Path
import threading
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import crawler
import db
import llm
import vector_store

CONFIDENCE_THRESHOLD = float(os.getenv("CONFIDENCE_THRESHOLD", "0.35"))
CHAT_HTML_PATH = Path(__file__).resolve().parent / "chat.html"
IMAGES_DIR = Path(__file__).resolve().parent / "data" / "images"

_DAILY_TIMER: threading.Timer | None = None


def _schedule_daily_sync() -> None:
    """Schedule automatic daily sync every 24 hours while the server stays running."""
    global _DAILY_TIMER

    def _run_and_reschedule() -> None:
        if not crawler.is_sync_running():
            crawler.start_sync_background(mode="daily")
        _schedule_daily_sync()

    _DAILY_TIMER = threading.Timer(86400.0, _run_and_reschedule)
    _DAILY_TIMER.daemon = True
    _DAILY_TIMER.start()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    _schedule_daily_sync()
    yield
    if _DAILY_TIMER is not None:
        _DAILY_TIMER.cancel()


app = FastAPI(
    title="ConsultDesk Part 1 - Knowledge Brain",
    description="Brilliant Directories Knowledge Brain (FastAPI + ChromaDB + SQLite)",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

IMAGES_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/images", StaticFiles(directory=str(IMAGES_DIR)), name="images")


class AskRequest(BaseModel):
    question: str
    provider: str | None = None
    limit: int = 5


class SyncRequest(BaseModel):
    mode: str = "resume"  # "resume" or "daily"
    max_articles: int | None = None


@app.get("/", response_class=HTMLResponse)
@app.get("/chat", response_class=HTMLResponse)
def chat_page() -> str:
    return CHAT_HTML_PATH.read_text(encoding="utf-8")


@app.get("/health")
def health() -> dict:
    db.init_db()
    counts = db.get_kb_counts()
    counts["chroma_chunks"] = vector_store.count_chunks()
    kb_mode = db.get_kb_mode()
    if kb_mode == "empty" or counts["articles_indexed"] == 0:
        kb_mode = "empty"
        kb_note = (
            "Knowledge Base is EMPTY (0 articles). Start crawl via POST /sync/start "
            "(~32 min for 1,560 articles) or load 5 sample articles via POST /sync/sample."
        )
    elif kb_mode == "sample":
        kb_note = (
            f"SAMPLE MODE ({counts['articles_indexed']} demo articles only — NOT full 1,560-article crawl). "
            "Run python start.py --full or POST /sync/start to switch to Full Crawl."
        )
    else:
        kb_note = f"FULL CRAWL MODE ({counts['articles_indexed']} articles indexed)."

    return {
        "status": "ok",
        "part": "Part 1 - Knowledge Brain",
        "tech": "Python / FastAPI / ChromaDB / SQLite",
        "kb_mode": kb_mode,
        "kb_mode_note": kb_note,
        "stats": counts,
        "sync": {
            "running": crawler.is_sync_running(),
            "latest": db.get_latest_sync_run(),
        },
        "providers": llm.get_provider_status(),
    }


@app.get("/search")
def search(q: str = Query(..., min_length=2), limit: int = Query(5, ge=1, le=10)) -> dict:
    chunks = vector_store.query_chunks(q, n_results=limit * 2)
    by_url: dict[str, dict] = {}
    for ch in chunks:
        url = ch["article_url"]
        if url not in by_url or ch["confidence"] > by_url[url]["confidence"]:
            by_url[url] = {
                "title": ch["article_title"],
                "url": url,
                "snippet": ch["text"][:260],
                "confidence": ch["confidence"],
            }

    results = sorted(by_url.values(), key=lambda x: x["confidence"], reverse=True)[:limit]
    return {"query": q, "count": len(results), "results": results}


@app.post("/ask")
def ask(req: AskRequest) -> dict:
    question = req.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question cannot be empty.")

    db.init_db()
    chunks = vector_store.query_chunks(question, n_results=max(req.limit, 5))

    if not chunks:
        task_id = db.create_human_task(
            question=question,
            reason="Knowledge base has no matching chunks yet (empty or unrelated).",
            confidence=0.0,
            candidate_urls=[],
        )
        return {
            "question": question,
            "answer": "I don't know. No matching articles were found in the Brilliant Directories knowledge base, so I created a task for a human expert.",
            "sources": [],
            "images": [],
            "confidence": 0.0,
            "needs_human": True,
            "human_task_id": task_id,
            "provider": req.provider or llm.get_provider_status()["default_provider"],
            "model": "none",
            "is_dummy": False,
            "call_metrics": None,
        }

    # Aggregate best chunk per article URL
    articles_by_url: dict[str, dict] = {}
    for ch in chunks:
        url = ch["article_url"]
        if url not in articles_by_url:
            articles_by_url[url] = {
                "title": ch["article_title"],
                "url": url,
                "snippet": ch["text"][:260],
                "confidence": ch["confidence"],
                "chunks": [ch["text"]],
            }
        else:
            articles_by_url[url]["chunks"].append(ch["text"])
            articles_by_url[url]["confidence"] = max(
                articles_by_url[url]["confidence"], ch["confidence"]
            )

    sources = sorted(
        articles_by_url.values(), key=lambda x: x["confidence"], reverse=True
    )[: req.limit]
    top_confidence = sources[0]["confidence"] if sources else 0.0

    # Strict guardrail: low confidence -> do NOT guess; say "I don't know" + create human task
    if top_confidence < CONFIDENCE_THRESHOLD:
        task_id = db.create_human_task(
            question=question,
            reason=f"Top ChromaDB similarity confidence ({top_confidence}) is below threshold ({CONFIDENCE_THRESHOLD}).",
            confidence=top_confidence,
            candidate_urls=[s["url"] for s in sources],
        )
        return {
            "question": question,
            "answer": (
                "I don't know. The Brilliant Directories articles indexed so far do not cover this "
                f"with enough confidence ({round(top_confidence * 100)}%). "
                f"I have created Human Task #{task_id} for an expert to review."
            ),
            "sources": [
                {"title": s["title"], "url": s["url"], "snippet": s["snippet"], "confidence": s["confidence"]}
                for s in sources
            ],
            "images": [],
            "confidence": top_confidence,
            "needs_human": True,
            "human_task_id": task_id,
            "provider": req.provider or llm.get_provider_status()["default_provider"],
            "model": "none",
            "is_dummy": False,
            "call_metrics": None,
        }

    # Fetch images belonging to these source articles
    raw_images = db.get_images_for_urls([s["url"] for s in sources])
    images = [
        {
            "article_id": img.get("article_id", ""),
            "article_url": img["article_url"],
            "image_url": img["image_url"],
            "alt_text": img["alt_text"],
            "nearby_heading": img.get("nearby_heading", ""),
            "local_url": f"/images/{img['local_path']}" if img.get("local_path") else "",
        }
        for img in raw_images
    ]

    context_blocks = []
    for i, s in enumerate(sources, start=1):
        merged_chunks = "\n...\n".join(s["chunks"][:2])
        art_imgs = [img for img in images if img["article_url"] == s["url"] and img.get("alt_text")]
        img_lines = "\n".join(
            f"  - Screenshot ({img['local_url'] or img['image_url']}): {img['alt_text']}"
            for img in art_imgs[:5]
        )
        img_section = f"\nScreenshots:\n{img_lines}" if img_lines else ""
        context_blocks.append(f"[Source {i}] {s['title']}\nURL: {s['url']}\n{merged_chunks}{img_section}")
    context_text = "\n\n---\n\n".join(context_blocks)

    system_prompt = (
        "You are ConsultDesk's Brilliant Directories Knowledge Brain. "
        "Answer ONLY using the provided help center article chunks. "
        "If the provided articles do not actually answer the question, reply with the exact token: INSUFFICIENT_CONTEXT. "
        "Never guess or invent steps. Cite source numbers like [Source 1]."
    )
    user_prompt = f"Question: {question}\n\nRetrieved Article Chunks:\n{context_text}"

    screenshot_lines = [
        f"- [{img['local_url'] or img['image_url']}] {img['alt_text']}"
        for img in images
        if img.get("alt_text")
    ][:5]
    dummy_text = (
        "[DUMMY CLAUDE RESPONSE - Add ANTHROPIC_API_KEY in .env to enable real Claude]\n\n"
        f"Relevant Brilliant Directories articles retrieved from ChromaDB for \"{question}\":\n\n"
        + "\n".join(
            f"- {s['title']} (confidence {round(s['confidence'] * 100)}%): {s['url']}"
            for s in sources
        )
        + ("\n\nMatching article screenshots:\n" + "\n".join(screenshot_lines) if screenshot_lines else "")
    )

    try:
        llm_res = llm.generate_text(
            prompt=user_prompt,
            system=system_prompt,
            provider=req.provider,
            dummy_fallback=dummy_text,
            endpoint="/ask",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"LLM error: {exc}") from exc

    # Even if vector similarity passed, if the LLM finds context insufficient -> don't guess!
    if "INSUFFICIENT_CONTEXT" in llm_res["text"]:
        task_id = db.create_human_task(
            question=question,
            reason="LLM verified retrieved articles do not answer the question.",
            confidence=top_confidence,
            candidate_urls=[s["url"] for s in sources],
        )
        return {
            "question": question,
            "answer": (
                "I don't know. The retrieved Brilliant Directories articles do not contain the answer to this question. "
                f"I have created Human Task #{task_id} for an expert."
            ),
            "sources": [
                {"title": s["title"], "url": s["url"], "snippet": s["snippet"], "confidence": s["confidence"]}
                for s in sources
            ],
            "images": images,
            "confidence": top_confidence,
            "needs_human": True,
            "human_task_id": task_id,
            "provider": llm_res["provider"],
            "model": llm_res["model"],
            "is_dummy": llm_res["is_dummy"],
            "call_metrics": llm_res["call_metrics"],
        }

    return {
        "question": question,
        "answer": llm_res["text"],
        "sources": [
            {"title": s["title"], "url": s["url"], "snippet": s["snippet"], "confidence": s["confidence"]}
            for s in sources
        ],
        "images": images,
        "confidence": top_confidence,
        "needs_human": False,
        "human_task_id": None,
        "provider": llm_res["provider"],
        "model": llm_res["model"],
        "is_dummy": llm_res["is_dummy"],
        "call_metrics": llm_res["call_metrics"],
    }


@app.post("/sync/start")
def sync_start(req: SyncRequest) -> dict:
    if req.mode not in {"resume", "daily"}:
        raise HTTPException(status_code=400, detail="mode must be 'resume' or 'daily'.")
    return crawler.start_sync_background(mode=req.mode, max_articles=req.max_articles)


@app.post("/sync/daily")
def sync_daily(max_articles: int | None = None) -> dict:
    return crawler.start_sync_background(mode="daily", max_articles=max_articles)


@app.post("/sync/sample")
def sync_sample() -> dict:
    if crawler.is_sync_running():
        raise HTTPException(status_code=409, detail="Stop running crawl before switching to sample mode.")
    return crawler.load_sample_mode()


@app.post("/sync/stop")
def sync_stop() -> dict:
    return crawler.stop_sync()


@app.get("/sync/status")
def sync_status() -> dict:
    return {
        "running": crawler.is_sync_running(),
        "latest": db.get_latest_sync_run(),
        "history": db.list_sync_runs(limit=10),
    }


@app.get("/tasks")
def list_tasks() -> dict:
    return {"tasks": db.list_human_tasks()}


@app.post("/tasks/{task_id}/resolve")
def resolve_task(task_id: int) -> dict:
    ok = db.resolve_human_task(task_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Task not found")
    return {"resolved": True, "task_id": task_id}


@app.get("/metrics")
def metrics() -> dict:
    return {
        "summary": db.get_metrics_summary(),
        "recent_calls": db.list_model_calls(limit=30),
    }


@app.post("/vision/sample")
def vision_sample(limit: int = Query(5, ge=1, le=10)) -> dict:
    return crawler.sample_vision_screenshots(limit=limit)
