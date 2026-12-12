"""
Slow, Resumable Crawler & Daily Sync for Part 1 (Knowledge Brain).
- Reads https://support.brilliantdirectories.com/support/sitemap.xml
- Sleeps politely (CRAWL_DELAY_SEC) so the server is never overloaded
- Saves raw article cache + SQLite metadata + images + ChromaDB embeddings
- If stopped in the middle, "resume" mode skips already-saved articles and continues
- "daily" mode checks sitemap for added/deleted articles and verifies content_hash
  (even when lastmod looks unchanged) to update modified articles
"""

import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import urljoin, urlparse
import xml.etree.ElementTree as ET
from bs4 import BeautifulSoup
import httpx

import db
import vector_store

DATA_DIR = Path(__file__).resolve().parent / "data"
SITEMAP_CACHE_PATH = DATA_DIR / "sitemap_cache.json"
ARTICLE_CACHE_DIR = DATA_DIR / "cache" / "articles"
IMAGES_DIR = DATA_DIR / "images"

DEFAULT_SITEMAP_URL = "https://support.brilliantdirectories.com/support/sitemap.xml"
HEADERS = {"User-Agent": "ConsultDesk-PoliteCrawler/1.0"}

_SYNC_LOCK = threading.Lock()
_STOP_EVENT = threading.Event()
_SYNC_THREAD: threading.Thread | None = None


def _crawl_delay() -> float:
    try:
        return max(0.1, float(os.getenv("CRAWL_DELAY_SEC", "0.4")))
    except ValueError:
        return 0.4


def _article_id_from_url(url: str) -> str:
    slug = url.rstrip("/").split("/")[-1]
    match = re.match(r"^(\d+)", slug)
    if match:
        return match.group(1)
    return hashlib.md5(url.encode("utf-8")).hexdigest()[:12]


def _slug_to_title(url: str) -> str:
    slug = url.rstrip("/").split("/")[-1]
    slug = re.sub(r"^\d+-", "", slug)
    return slug.replace("-", " ").strip().title() or url


def fetch_sitemap(force_refresh: bool = True) -> list[dict]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if SITEMAP_CACHE_PATH.exists() and not force_refresh:
        try:
            data = json.loads(SITEMAP_CACHE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                return data
        except Exception:
            pass

    sitemap_url = os.getenv("BD_SITEMAP_URL", DEFAULT_SITEMAP_URL)
    resp = httpx.get(sitemap_url, headers=HEADERS, timeout=25.0, follow_redirects=True)
    resp.raise_for_status()

    root = ET.fromstring(resp.text)
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    entries: list[dict] = []
    for url_el in root.findall("sm:url", ns):
        loc_el = url_el.find("sm:loc", ns)
        if loc_el is None or not loc_el.text:
            continue
        url = loc_el.text.strip()
        if "/support/solutions/articles/" not in url:
            continue
        lastmod_el = url_el.find("sm:lastmod", ns)
        lastmod = lastmod_el.text.strip() if lastmod_el is not None and lastmod_el.text else ""
        entries.append({"url": url, "lastmod": lastmod})

    SITEMAP_CACHE_PATH.write_text(json.dumps(entries, indent=2), encoding="utf-8")
    return entries


def parse_article_html(url: str, html: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    article_el = soup.find("article", id="article-body") or soup.find("article") or soup.body

    title_el = (article_el.find("h1", class_="post-title") if article_el else None) or soup.find("h1")
    title = " ".join(title_el.get_text(" ", strip=True).split()) if title_el else _slug_to_title(url)

    headings: list[str] = []
    links: list[dict] = []
    images: list[dict] = []

    if article_el:
        for h in article_el.find_all(["h1", "h2", "h3", "h4"]):
            h_text = " ".join(h.get_text(" ", strip=True).split())
            if h_text and h_text not in headings:
                headings.append(h_text)

        seen_links: set[str] = set()
        for a in article_el.find_all("a", href=True):
            href = urljoin(url, a["href"].strip())
            if href.startswith(("http://", "https://")) and href not in seen_links:
                seen_links.add(href)
                links.append({
                    "text": " ".join(a.get_text(" ", strip=True).split())[:120],
                    "url": href,
                })

        seen_imgs: set[str] = set()
        for img in article_el.find_all("img"):
            src = (img.get("src") or img.get("data-src") or "").strip()
            if not src or src.startswith("data:"):
                continue
            abs_img = urljoin(url, src)
            if abs_img not in seen_imgs:
                seen_imgs.add(abs_img)
                images.append({
                    "image_url": abs_img,
                    "alt_text": (img.get("alt") or "").strip()[:200],
                })

        # Remove script/style/permalink noise before extracting clean text
        for noisy in article_el.select("script, style, .the-article-link"):
            noisy.decompose()
        raw_text = article_el.get_text("\n", strip=True)
    else:
        raw_text = soup.get_text("\n", strip=True)

    text_content = re.sub(r"\n{3,}", "\n\n", raw_text).strip()
    hash_input = f"{title}\n{headings}\n{text_content}\n{[i['image_url'] for i in images]}"
    content_hash = hashlib.sha256(hash_input.encode("utf-8")).hexdigest()

    return {
        "url": url,
        "article_id": _article_id_from_url(url),
        "title": title,
        "headings": headings,
        "links": links,
        "images": images,
        "text_content": text_content,
        "content_hash": content_hash,
    }


def download_article_images(article_id: str, images: list[dict]) -> list[dict]:
    """Download screenshots/images slowly and return paths relative to data/images."""
    if not images:
        return []

    dest_dir = IMAGES_DIR / article_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    saved: list[dict] = []

    for idx, img in enumerate(images[:10], start=1):  # Cap per article to avoid overload
        img_url = img["image_url"]
        ext = os.path.splitext(urlparse(img_url).path)[1].lower()
        if ext not in {".png", ".jpg", ".jpeg", ".gif", ".webp"}:
            ext = ".png"
        filename = f"img_{idx}{ext}"
        file_path = dest_dir / filename
        rel_path = f"{article_id}/{filename}"

        if not file_path.exists():
            try:
                time.sleep(min(0.2, _crawl_delay() / 2))
                resp = httpx.get(img_url, headers=HEADERS, timeout=12.0, follow_redirects=True)
                if resp.status_code == 200 and len(resp.content) <= 5_000_000:
                    file_path.write_bytes(resp.content)
                else:
                    rel_path = ""
            except Exception:
                rel_path = ""

        saved.append({
            "image_url": img_url,
            "alt_text": img.get("alt_text", ""),
            "local_path": rel_path,
        })
    return saved


def _save_article_json_cache(article: dict) -> None:
    ARTICLE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = ARTICLE_CACHE_DIR / f"{article['article_id']}.json"
    cache_path.write_text(json.dumps(article, indent=2), encoding="utf-8")


def sync_articles(mode: str = "resume", max_articles: int | None = None) -> dict:
    """
    Synchronize Brilliant Directories articles into SQLite + local images + ChromaDB.
    - mode='resume': crawls only URLs not yet in SQLite (continues if stopped earlier).
    - mode='daily': checks sitemap for new, deleted, and changed (content_hash) articles.
    """
    db.init_db()
    _STOP_EVENT.clear()

    entries = fetch_sitemap(force_refresh=True)
    sitemap_map = {e["url"]: e["lastmod"] for e in entries}
    existing_meta = db.get_all_articles_meta()

    # 1. Remove articles deleted from sitemap
    deleted_urls = [url for url in existing_meta if url not in sitemap_map]
    deleted_count = 0
    for url in deleted_urls:
        vector_store.delete_article_chunks(url)
        db.delete_article(url)
        deleted_count += 1

    # 2. Decide which URLs to process
    if mode == "daily":
        queue = entries
    else:
        # Resume mode: skip articles already synced in SQLite
        queue = [e for e in entries if e["url"] not in existing_meta]

    if max_articles is not None and max_articles > 0:
        queue = queue[:max_articles]

    run_id = db.create_sync_run(mode=mode, total_urls=len(queue))
    processed = 0
    added = 0
    updated = 0
    delay = _crawl_delay()

    try:
        for entry in queue:
            if _STOP_EVENT.is_set():
                db.update_sync_run(
                    run_id,
                    status="stopped",
                    processed_count=processed,
                    added_count=added,
                    updated_count=updated,
                    deleted_count=deleted_count,
                    finished=True,
                    message="Stopped by user; next resume sync will continue from here.",
                )
                return db.get_latest_sync_run() or {}

            url = entry["url"]
            lastmod = entry.get("lastmod", "")

            try:
                resp = httpx.get(url, headers=HEADERS, timeout=20.0, follow_redirects=True)
                if resp.status_code == 429:
                    time.sleep(3.0)
                    resp = httpx.get(url, headers=HEADERS, timeout=20.0, follow_redirects=True)
                resp.raise_for_status()

                parsed = parse_article_html(url, resp.text)
                prev = existing_meta.get(url)

                if prev is None:
                    saved_images = download_article_images(parsed["article_id"], parsed["images"])
                    db.upsert_article(
                        url=url,
                        article_id=parsed["article_id"],
                        title=parsed["title"],
                        lastmod=lastmod,
                        content_hash=parsed["content_hash"],
                        headings=parsed["headings"],
                        links=parsed["links"],
                        text_content=parsed["text_content"],
                    )
                    db.replace_article_images(url, saved_images)
                    screenshot_notes = "\n".join(
                        f"Screenshot ({img['local_path']}): {img['alt_text']}"
                        for img in saved_images
                        if img.get("alt_text")
                    )
                    chunk_source_text = (
                        f"{parsed['text_content']}\n\nScreenshots:\n{screenshot_notes}"
                        if screenshot_notes
                        else parsed["text_content"]
                    )
                    vector_store.upsert_article_chunks(
                        article_url=url,
                        article_id=parsed["article_id"],
                        title=parsed["title"],
                        headings=parsed["headings"],
                        text=chunk_source_text,
                    )
                    _save_article_json_cache(parsed)
                    added += 1
                elif prev["content_hash"] != parsed["content_hash"]:
                    # Even if lastmod looks the same, content hash changed -> update!
                    saved_images = download_article_images(parsed["article_id"], parsed["images"])
                    db.upsert_article(
                        url=url,
                        article_id=parsed["article_id"],
                        title=parsed["title"],
                        lastmod=lastmod,
                        content_hash=parsed["content_hash"],
                        headings=parsed["headings"],
                        links=parsed["links"],
                        text_content=parsed["text_content"],
                    )
                    db.replace_article_images(url, saved_images)
                    screenshot_notes = "\n".join(
                        f"Screenshot ({img['local_path']}): {img['alt_text']}"
                        for img in saved_images
                        if img.get("alt_text")
                    )
                    chunk_source_text = (
                        f"{parsed['text_content']}\n\nScreenshots:\n{screenshot_notes}"
                        if screenshot_notes
                        else parsed["text_content"]
                    )
                    vector_store.upsert_article_chunks(
                        article_url=url,
                        article_id=parsed["article_id"],
                        title=parsed["title"],
                        headings=parsed["headings"],
                        text=chunk_source_text,
                    )
                    _save_article_json_cache(parsed)
                    updated += 1
                else:
                    db.touch_article_checked(url, lastmod)

                processed += 1
                db.update_sync_run(
                    run_id,
                    processed_count=processed,
                    added_count=added,
                    updated_count=updated,
                    deleted_count=deleted_count,
                    last_url=url,
                )
            except Exception as exc:
                processed += 1
                db.update_sync_run(
                    run_id,
                    processed_count=processed,
                    last_url=url,
                    message=f"Skipped {url}: {exc}",
                )

            time.sleep(delay)

        db.update_sync_run(
            run_id,
            status="completed",
            processed_count=processed,
            added_count=added,
            updated_count=updated,
            deleted_count=deleted_count,
            finished=True,
            message="Sync completed cleanly.",
        )
    except Exception as exc:
        db.update_sync_run(
            run_id,
            status="failed",
            processed_count=processed,
            added_count=added,
            updated_count=updated,
            deleted_count=deleted_count,
            finished=True,
            message=str(exc),
        )

    return db.get_latest_sync_run() or {}


def is_sync_running() -> bool:
    return _SYNC_THREAD is not None and _SYNC_THREAD.is_alive()


def start_sync_background(mode: str = "resume", max_articles: int | None = None) -> dict:
    global _SYNC_THREAD
    with _SYNC_LOCK:
        if is_sync_running():
            return {"started": False, "message": "A sync is already running.", "latest": db.get_latest_sync_run()}

        _SYNC_THREAD = threading.Thread(
            target=sync_articles,
            kwargs={"mode": mode, "max_articles": max_articles},
            daemon=True,
        )
        _SYNC_THREAD.start()
        return {"started": True, "mode": mode, "max_articles": max_articles}


def stop_sync() -> dict:
    _STOP_EVENT.set()
    return {"stop_requested": True, "running": is_sync_running()}


if __name__ == "__main__":
    print("Starting polite resumable sync (Ctrl+C to pause anytime)...")
    result = sync_articles(mode="resume")
    print("Result:", result)
