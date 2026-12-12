"""
SQLite Storage for Part 1 (Knowledge Brain).
Stores:
  - articles: crawled BD articles, headings, links, content_hash, lastmod
  - article_images: exact mapping of which image belongs to which article
  - human_tasks: unanswered / low-confidence questions assigned to human experts
  - sync_status: resumable crawl & daily sync progress history
  - model_calls: provider, model, tokens, latency, and cost estimate per LLM call
"""

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import threading

DATA_DIR = Path(__file__).resolve().parent / "data"
DB_PATH = DATA_DIR / "consultdesk_kb.db"

_DB_LOCK = threading.Lock()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with _DB_LOCK:
        conn = get_conn()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS articles (
                    url TEXT PRIMARY KEY,
                    article_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    lastmod TEXT DEFAULT '',
                    content_hash TEXT NOT NULL,
                    headings_json TEXT NOT NULL DEFAULT '[]',
                    links_json TEXT NOT NULL DEFAULT '[]',
                    text_content TEXT NOT NULL,
                    synced_at TEXT NOT NULL,
                    last_checked_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS article_images (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    article_url TEXT NOT NULL,
                    article_id TEXT NOT NULL DEFAULT '',
                    image_url TEXT NOT NULL,
                    alt_text TEXT DEFAULT '',
                    nearby_heading TEXT DEFAULT '',
                    local_path TEXT DEFAULT '',
                    FOREIGN KEY (article_url) REFERENCES articles(url) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS human_tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    question TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    candidate_urls_json TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'open',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sync_status (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    mode TEXT NOT NULL,
                    status TEXT NOT NULL,
                    total_urls INTEGER NOT NULL DEFAULT 0,
                    processed_count INTEGER NOT NULL DEFAULT 0,
                    added_count INTEGER NOT NULL DEFAULT 0,
                    updated_count INTEGER NOT NULL DEFAULT 0,
                    deleted_count INTEGER NOT NULL DEFAULT 0,
                    last_url TEXT DEFAULT '',
                    started_at TEXT NOT NULL,
                    finished_at TEXT DEFAULT '',
                    message TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS model_calls (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    endpoint TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    input_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    total_tokens INTEGER NOT NULL DEFAULT 0,
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    cost_estimate_usd REAL NOT NULL DEFAULT 0.0,
                    is_dummy INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS kb_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            conn.commit()
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(article_images)").fetchall()}
            if "article_id" not in cols:
                conn.execute("ALTER TABLE article_images ADD COLUMN article_id TEXT NOT NULL DEFAULT ''")
            if "nearby_heading" not in cols:
                conn.execute("ALTER TABLE article_images ADD COLUMN nearby_heading TEXT DEFAULT ''")
            conn.execute(
                """
                UPDATE article_images
                SET article_id = COALESCE(
                    (SELECT a.article_id FROM articles a WHERE a.url = article_images.article_url),
                    ''
                )
                WHERE article_id = ''
                """
            )
            conn.commit()
        finally:
            conn.close()


# ---------------- Articles & Images ----------------

def get_all_articles_meta() -> dict[str, dict]:
    with _DB_LOCK:
        conn = get_conn()
        try:
            rows = conn.execute(
                "SELECT url, article_id, title, lastmod, content_hash, synced_at, last_checked_at FROM articles"
            ).fetchall()
            return {r["url"]: dict(r) for r in rows}
        finally:
            conn.close()


def get_article(url: str) -> dict | None:
    with _DB_LOCK:
        conn = get_conn()
        try:
            row = conn.execute("SELECT * FROM articles WHERE url = ?", (url,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def upsert_article(
    url: str,
    article_id: str,
    title: str,
    lastmod: str,
    content_hash: str,
    headings: list[str],
    links: list[dict],
    text_content: str,
) -> None:
    now = _utc_now()
    with _DB_LOCK:
        conn = get_conn()
        try:
            conn.execute(
                """
                INSERT INTO articles (
                    url, article_id, title, lastmod, content_hash,
                    headings_json, links_json, text_content, synced_at, last_checked_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(url) DO UPDATE SET
                    article_id = excluded.article_id,
                    title = excluded.title,
                    lastmod = excluded.lastmod,
                    content_hash = excluded.content_hash,
                    headings_json = excluded.headings_json,
                    links_json = excluded.links_json,
                    text_content = excluded.text_content,
                    synced_at = excluded.synced_at,
                    last_checked_at = excluded.last_checked_at
                """,
                (
                    url,
                    article_id,
                    title,
                    lastmod,
                    content_hash,
                    json.dumps(headings),
                    json.dumps(links),
                    text_content,
                    now,
                    now,
                ),
            )
            conn.commit()
        finally:
            conn.close()


def touch_article_checked(url: str, lastmod: str) -> None:
    with _DB_LOCK:
        conn = get_conn()
        try:
            conn.execute(
                "UPDATE articles SET last_checked_at = ?, lastmod = ? WHERE url = ?",
                (_utc_now(), lastmod, url),
            )
            conn.commit()
        finally:
            conn.close()


def delete_article(url: str) -> None:
    with _DB_LOCK:
        conn = get_conn()
        try:
            conn.execute("DELETE FROM article_images WHERE article_url = ?", (url,))
            conn.execute("DELETE FROM articles WHERE url = ?", (url,))
            conn.commit()
        finally:
            conn.close()


def replace_article_images(
    article_url: str, images: list[dict], article_id: str = ""
) -> None:
    with _DB_LOCK:
        conn = get_conn()
        try:
            conn.execute("DELETE FROM article_images WHERE article_url = ?", (article_url,))
            for img in images:
                conn.execute(
                    """
                    INSERT INTO article_images (
                        article_url, article_id, image_url, alt_text, nearby_heading, local_path
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        article_url,
                        img.get("article_id", article_id),
                        img.get("image_url", ""),
                        img.get("alt_text", ""),
                        img.get("nearby_heading", ""),
                        img.get("local_path", ""),
                    ),
                )
            conn.commit()
        finally:
            conn.close()


def get_images_for_urls(urls: list[str]) -> list[dict]:
    if not urls:
        return []
    placeholders = ",".join("?" for _ in urls)
    with _DB_LOCK:
        conn = get_conn()
        try:
            rows = conn.execute(
                f"""
                SELECT article_url, article_id, image_url, alt_text, nearby_heading, local_path
                FROM article_images
                WHERE article_url IN ({placeholders})
                """,
                urls,
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def get_sample_images(limit: int = 5) -> list[dict]:
    with _DB_LOCK:
        conn = get_conn()
        try:
            rows = conn.execute(
                """
                SELECT ai.article_url, ai.article_id, a.title AS article_title,
                       ai.image_url, ai.alt_text, ai.nearby_heading, ai.local_path
                FROM article_images ai
                JOIN articles a ON a.url = ai.article_url
                WHERE ai.image_url != '' AND ai.alt_text != ''
                ORDER BY ai.id ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def get_kb_mode() -> str:
    init_db()
    with _DB_LOCK:
        conn = get_conn()
        try:
            row = conn.execute("SELECT value FROM kb_meta WHERE key = 'kb_mode'").fetchone()
            if row and row["value"]:
                return str(row["value"])
            cnt = conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
            if cnt == 0:
                return "empty"
            return "full_crawl" if cnt > 20 else "sample"
        finally:
            conn.close()


def set_kb_mode(mode: str) -> None:
    init_db()
    with _DB_LOCK:
        conn = get_conn()
        try:
            conn.execute(
                """
                INSERT INTO kb_meta (key, value) VALUES ('kb_mode', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (mode,),
            )
            conn.commit()
        finally:
            conn.close()


def clear_articles_for_mode_switch() -> None:
    """Clear articles & images when switching cleanly between sample mode and full crawl."""
    init_db()
    with _DB_LOCK:
        conn = get_conn()
        try:
            conn.execute("DELETE FROM article_images")
            conn.execute("DELETE FROM articles")
            conn.commit()
        finally:
            conn.close()


def get_kb_counts() -> dict:
    with _DB_LOCK:
        conn = get_conn()
        try:
            articles_count = conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
            images_count = conn.execute("SELECT COUNT(*) FROM article_images").fetchone()[0]
            open_tasks = conn.execute(
                "SELECT COUNT(*) FROM human_tasks WHERE status = 'open'"
            ).fetchone()[0]
            return {
                "articles_indexed": articles_count,
                "images_saved": images_count,
                "open_human_tasks": open_tasks,
            }
        finally:
            conn.close()


# ---------------- Human Tasks ----------------

def create_human_task(
    question: str,
    reason: str,
    confidence: float,
    candidate_urls: list[str] | None = None,
) -> int:
    with _DB_LOCK:
        conn = get_conn()
        try:
            cur = conn.execute(
                """
                INSERT INTO human_tasks (question, reason, confidence, candidate_urls_json, status, created_at)
                VALUES (?, ?, ?, ?, 'open', ?)
                """,
                (
                    question,
                    reason,
                    round(float(confidence), 3),
                    json.dumps(candidate_urls or []),
                    _utc_now(),
                ),
            )
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()


def list_human_tasks(limit: int = 50) -> list[dict]:
    with _DB_LOCK:
        conn = get_conn()
        try:
            rows = conn.execute(
                "SELECT * FROM human_tasks ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            result = []
            for r in rows:
                item = dict(r)
                item["candidate_urls"] = json.loads(item.pop("candidate_urls_json", "[]"))
                result.append(item)
            return result
        finally:
            conn.close()


def resolve_human_task(task_id: int) -> bool:
    with _DB_LOCK:
        conn = get_conn()
        try:
            cur = conn.execute(
                "UPDATE human_tasks SET status = 'resolved' WHERE id = ?",
                (task_id,),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


# ---------------- Sync Status ----------------

def create_sync_run(mode: str, total_urls: int) -> int:
    with _DB_LOCK:
        conn = get_conn()
        try:
            cur = conn.execute(
                """
                INSERT INTO sync_status (mode, status, total_urls, started_at)
                VALUES (?, 'running', ?, ?)
                """,
                (mode, total_urls, _utc_now()),
            )
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()


def update_sync_run(
    run_id: int,
    *,
    status: str | None = None,
    total_urls: int | None = None,
    processed_count: int | None = None,
    added_count: int | None = None,
    updated_count: int | None = None,
    deleted_count: int | None = None,
    last_url: str | None = None,
    finished: bool = False,
    message: str | None = None,
) -> None:
    fields: list[str] = []
    values: list = []
    for name, val in [
        ("status", status),
        ("total_urls", total_urls),
        ("processed_count", processed_count),
        ("added_count", added_count),
        ("updated_count", updated_count),
        ("deleted_count", deleted_count),
        ("last_url", last_url),
        ("message", message),
    ]:
        if val is not None:
            fields.append(f"{name} = ?")
            values.append(val)
    if finished:
        fields.append("finished_at = ?")
        values.append(_utc_now())

    if not fields:
        return

    values.append(run_id)
    with _DB_LOCK:
        conn = get_conn()
        try:
            conn.execute(
                f"UPDATE sync_status SET {', '.join(fields)} WHERE id = ?",
                values,
            )
            conn.commit()
        finally:
            conn.close()


def get_latest_sync_run() -> dict | None:
    with _DB_LOCK:
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT * FROM sync_status ORDER BY id DESC LIMIT 1"
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def list_sync_runs(limit: int = 10) -> list[dict]:
    with _DB_LOCK:
        conn = get_conn()
        try:
            rows = conn.execute(
                "SELECT * FROM sync_status ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


# ---------------- Model Call Metrics ----------------

def log_model_call(
    *,
    endpoint: str,
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    total_tokens: int,
    duration_ms: int,
    cost_estimate_usd: float,
    is_dummy: bool,
) -> int:
    with _DB_LOCK:
        conn = get_conn()
        try:
            cur = conn.execute(
                """
                INSERT INTO model_calls (
                    endpoint, provider, model, input_tokens, output_tokens,
                    total_tokens, duration_ms, cost_estimate_usd, is_dummy, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    endpoint,
                    provider,
                    model,
                    int(input_tokens),
                    int(output_tokens),
                    int(total_tokens),
                    int(duration_ms),
                    round(float(cost_estimate_usd), 6),
                    1 if is_dummy else 0,
                    _utc_now(),
                ),
            )
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()


def list_model_calls(limit: int = 30) -> list[dict]:
    with _DB_LOCK:
        conn = get_conn()
        try:
            rows = conn.execute(
                "SELECT * FROM model_calls ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def get_metrics_summary() -> dict:
    with _DB_LOCK:
        conn = get_conn()
        try:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_calls,
                    COALESCE(SUM(total_tokens), 0) AS total_tokens,
                    COALESCE(SUM(cost_estimate_usd), 0.0) AS total_cost_usd,
                    COALESCE(AVG(duration_ms), 0) AS avg_duration_ms
                FROM model_calls
                """
            ).fetchone()
            return {
                "total_calls": row["total_calls"],
                "total_tokens": row["total_tokens"],
                "total_cost_usd": round(float(row["total_cost_usd"]), 6),
                "avg_duration_ms": round(float(row["avg_duration_ms"]), 1),
            }
        finally:
            conn.close()
