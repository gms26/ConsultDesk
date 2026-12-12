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
SITEMAP_STRUCTURE_PATH = DATA_DIR / "sitemap_structure.json"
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
    structure_urls: list[dict] = []
    for url_el in root.findall("sm:url", ns):
        loc_el = url_el.find("sm:loc", ns)
        if loc_el is None or not loc_el.text:
            continue
        url = loc_el.text.strip()
        lastmod_el = url_el.find("sm:lastmod", ns)
        lastmod = lastmod_el.text.strip() if lastmod_el is not None and lastmod_el.text else ""
        if "/support/solutions/articles/" in url:
            entries.append({"url": url, "lastmod": lastmod})
        else:
            # Category/folder/portal pages saved only as structure info (never crawled as articles)
            structure_urls.append({"url": url, "lastmod": lastmod})

    SITEMAP_CACHE_PATH.write_text(json.dumps(entries, indent=2), encoding="utf-8")
    SITEMAP_STRUCTURE_PATH.write_text(json.dumps(structure_urls, indent=2), encoding="utf-8")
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

        article_id = _article_id_from_url(url)
        seen_imgs: set[str] = set()
        for img in article_el.find_all("img"):
            src = (img.get("src") or img.get("data-src") or "").strip()
            if not src or src.startswith("data:"):
                continue
            abs_img = urljoin(url, src)
            if abs_img not in seen_imgs:
                seen_imgs.add(abs_img)
                prev_h = img.find_previous(["h1", "h2", "h3", "h4"])
                nearby_heading = (
                    " ".join(prev_h.get_text(" ", strip=True).split())[:180]
                    if prev_h
                    else title
                )
                images.append({
                    "article_id": article_id,
                    "image_url": abs_img,
                    "alt_text": (img.get("alt") or "").strip()[:200],
                    "nearby_heading": nearby_heading,
                    "local_path": "",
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


def download_article_images(
    article_id: str, images: list[dict], client: httpx.Client | None = None
) -> list[dict]:
    """Download screenshots/images slowly and return paths relative to data/images."""
    if not images:
        return []

    dest_dir = IMAGES_DIR / article_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    saved: list[dict] = []
    own_client = client is None
    http = client or httpx.Client(headers=HEADERS, timeout=8.0, follow_redirects=True)

    try:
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
                    time.sleep(min(0.1, _crawl_delay() / 4))
                    resp = http.get(img_url, timeout=8.0)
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
    finally:
        if own_client:
            http.close()
    return saved


def _save_article_json_cache(article: dict) -> None:
    ARTICLE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = ARTICLE_CACHE_DIR / f"{article['article_id']}.json"
    cache_path.write_text(json.dumps(article, indent=2), encoding="utf-8")


EMBED_BATCH_SIZE = 25
VISION_CACHE_PATH = DATA_DIR / "vision_cache.json"


def _build_chunk_item(parsed: dict, image_rows: list[dict]) -> dict:
    screenshot_notes = "\n".join(
        f"Screenshot under '{img.get('nearby_heading') or parsed['title']}': "
        f"{img['alt_text']} (URL: {img['image_url']})"
        for img in image_rows
        if img.get("alt_text")
    )
    chunk_source_text = (
        f"{parsed['text_content']}\n\nScreenshots:\n{screenshot_notes}"
        if screenshot_notes
        else parsed["text_content"]
    )
    return {
        "article_url": parsed["url"],
        "article_id": parsed["article_id"],
        "title": parsed["title"],
        "headings": parsed["headings"],
        "text": chunk_source_text,
    }


def _store_parsed_article_only(
    parsed: dict,
    lastmod: str,
    http: httpx.Client,
    download_images: bool = False,
) -> tuple[dict, float, float]:
    """
    Save article + image metadata (image_url, alt_text, nearby_heading, article_id) to SQLite & JSON cache.
    Returns (chunk_item, image_meta_sec, db_save_sec).
    """
    url = parsed["url"]
    t_img0 = time.perf_counter()
    if download_images:
        saved_images = download_article_images(parsed["article_id"], parsed["images"], client=http)
    else:
        saved_images = [
            {
                "article_id": parsed["article_id"],
                "image_url": img["image_url"],
                "alt_text": img.get("alt_text", ""),
                "nearby_heading": img.get("nearby_heading", parsed["title"]),
                "local_path": "",
            }
            for img in parsed["images"]
        ]
    img_sec = time.perf_counter() - t_img0

    t_db0 = time.perf_counter()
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
    db.replace_article_images(url, saved_images, article_id=parsed["article_id"])
    _save_article_json_cache(parsed)
    db_sec = time.perf_counter() - t_db0

    return _build_chunk_item(parsed, saved_images), img_sec, db_sec


def sync_articles(
    mode: str = "resume",
    max_articles: int | None = None,
    download_images: bool = False,
    batch_size: int = EMBED_BATCH_SIZE,
) -> dict:
    """
    Fast, polite, resumable Brilliant Directories article crawler:
    - Skips downloading screenshot images during main crawl (download_images=False);
      saves image_url, alt_text, nearby_heading, and article_id for every image.
    - Saves progress to SQLite + JSON cache after EVERY article so stop/resume is safe.
    - Embeds chunks in batches (batch_size=25) via ChromaDB instead of 1 call per article.
    - Tracks speed (articles/min) and exact step timings (page_download, image_meta, db_save, batch_embed).
    """
    db.init_db()
    _STOP_EVENT.clear()
    started_at = time.perf_counter()

    # Keep sample mode and full crawl strictly separate (never mix both)
    if db.get_kb_mode() == "sample":
        db.clear_articles_for_mode_switch()
        vector_store.clear_collection()
    db.set_kb_mode("full_crawl")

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

    # 2. Decide queue (never re-crawl saved articles in resume mode)
    if mode == "daily":
        queue = entries
        skipped_cached = 0
    else:
        queue = [e for e in entries if e["url"] not in existing_meta]
        skipped_cached = len(entries) - len(queue)

    if max_articles is not None and max_articles > 0:
        queue = queue[:max_articles]

    total_sitemap = len(entries)
    run_id = db.create_sync_run(mode=mode, total_urls=len(queue))
    processed = 0
    added = 0
    updated = 0
    failed = 0
    delay = _crawl_delay()

    embed_buffer: list[dict] = []
    timings = {"page_download_s": 0.0, "image_meta_s": 0.0, "db_save_s": 0.0, "batch_embed_s": 0.0}

    def _flush_embed_buffer() -> None:
        if not embed_buffer:
            return
        t_eb0 = time.perf_counter()
        vector_store.upsert_batch_chunks(embed_buffer)
        timings["batch_embed_s"] += time.perf_counter() - t_eb0
        embed_buffer.clear()

    def _speed_summary() -> tuple[float, float, str]:
        elapsed = max(0.01, time.perf_counter() - started_at)
        apm = round((processed / elapsed) * 60.0, 1)
        slowest = max(timings.items(), key=lambda kv: kv[1])[0] if any(timings.values()) else "none"
        return round(elapsed, 1), apm, slowest

    print(
        f"[Crawl Start] Sitemap articles: {total_sitemap} | Skipped (already cached): {skipped_cached} | "
        f"To crawl: {len(queue)} | Delay: {delay}s | Download images: {download_images} | Embed batch: {batch_size}",
        flush=True,
    )

    try:
        with httpx.Client(headers=HEADERS, timeout=20.0, follow_redirects=True) as http:
            for entry in queue:
                if _STOP_EVENT.is_set():
                    _flush_embed_buffer()
                    elapsed, apm, slowest = _speed_summary()
                    msg = (
                        f"Stopped. Total: {total_sitemap} | Done: {processed} | "
                        f"Skipped: {skipped_cached} | Failed: {failed} | Speed: {apm}/min | Slowest: {slowest} | Time: {elapsed}s"
                    )
                    print(f"[Progress] {msg}", flush=True)
                    db.update_sync_run(
                        run_id,
                        status="stopped",
                        processed_count=processed,
                        added_count=added,
                        updated_count=updated,
                        deleted_count=deleted_count,
                        finished=True,
                        message=msg,
                    )
                    return db.get_latest_sync_run() or {}

                url = entry["url"]
                lastmod = entry.get("lastmod", "")

                try:
                    t_pg0 = time.perf_counter()
                    resp = http.get(url)
                    if resp.status_code == 429:
                        time.sleep(3.0)
                        resp = http.get(url)
                    resp.raise_for_status()
                    parsed = parse_article_html(url, resp.text)
                    timings["page_download_s"] += time.perf_counter() - t_pg0

                    prev = existing_meta.get(url)
                    if prev is None:
                        chunk_item, img_s, db_s = _store_parsed_article_only(
                            parsed, lastmod, http, download_images=download_images
                        )
                        timings["image_meta_s"] += img_s
                        timings["db_save_s"] += db_s
                        embed_buffer.append(chunk_item)
                        added += 1
                    elif prev["content_hash"] != parsed["content_hash"]:
                        chunk_item, img_s, db_s = _store_parsed_article_only(
                            parsed, lastmod, http, download_images=download_images
                        )
                        timings["image_meta_s"] += img_s
                        timings["db_save_s"] += db_s
                        embed_buffer.append(chunk_item)
                        updated += 1
                    else:
                        db.touch_article_checked(url, lastmod)

                    if len(embed_buffer) >= batch_size:
                        _flush_embed_buffer()

                    processed += 1
                except Exception as exc:
                    failed += 1
                    processed += 1
                    db.update_sync_run(
                        run_id,
                        processed_count=processed,
                        last_url=url,
                        message=f"Failed ({failed}) at {url}: {exc}",
                    )

                # Save progress after EVERY article so stop/resume is safe
                if processed % 100 == 0 or processed == len(queue):
                    _flush_embed_buffer()
                    elapsed, apm, slowest = _speed_summary()
                    prog_msg = (
                        f"Total: {total_sitemap} | Done: {skipped_cached + processed}/{total_sitemap} "
                        f"(this run: {processed}) | Added: {added} | Skipped: {skipped_cached} | "
                        f"Failed: {failed} | Speed: {apm}/min | Slowest: {slowest} | Time: {elapsed}s"
                    )
                    print(f"[Progress] {prog_msg}", flush=True)
                    db.update_sync_run(
                        run_id,
                        processed_count=processed,
                        added_count=added,
                        updated_count=updated,
                        deleted_count=deleted_count,
                        last_url=url,
                        message=prog_msg,
                    )
                else:
                    db.update_sync_run(
                        run_id,
                        processed_count=processed,
                        added_count=added,
                        updated_count=updated,
                        deleted_count=deleted_count,
                        last_url=url,
                    )

                time.sleep(delay)

        _flush_embed_buffer()
        elapsed, apm, slowest = _speed_summary()
        final_msg = (
            f"Completed. Total: {total_sitemap} | Done: {skipped_cached + processed} | "
            f"Added: {added} | Updated: {updated} | Skipped: {skipped_cached} | "
            f"Failed: {failed} | Speed: {apm}/min | Slowest: {slowest} | Time: {elapsed}s"
        )
        print(f"[Crawl Done] {final_msg}", flush=True)
        db.update_sync_run(
            run_id,
            status="completed",
            processed_count=processed,
            added_count=added,
            updated_count=updated,
            deleted_count=deleted_count,
            finished=True,
            message=final_msg,
        )
    except KeyboardInterrupt:
        _flush_embed_buffer()
        elapsed, apm, slowest = _speed_summary()
        msg = (
            f"Interrupted. Total: {total_sitemap} | Done: {skipped_cached + processed} | "
            f"Skipped: {skipped_cached} | Failed: {failed} | Speed: {apm}/min | Time: {elapsed}s"
        )
        print(f"\n[Crawl Paused] {msg}", flush=True)
        db.update_sync_run(
            run_id,
            status="stopped",
            processed_count=processed,
            added_count=added,
            updated_count=updated,
            deleted_count=deleted_count,
            finished=True,
            message=msg,
        )
    except Exception as exc:
        _flush_embed_buffer()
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

    latest = db.get_latest_sync_run() or {}
    latest["timings_sec"] = {k: round(v, 2) for k, v in timings.items()}
    return latest


def sample_vision_screenshots(limit: int = 5) -> dict:
    """
    Download and describe ONLY a small capped sample of screenshots (<= 10)
    using Gemini Vision, caching results in data/vision_cache.json.
    """
    import llm

    db.init_db()
    capped = max(1, min(int(limit), 10))
    candidates = db.get_sample_images(limit=capped)

    cache: dict[str, dict] = {}
    if VISION_CACHE_PATH.exists():
        try:
            cache = json.loads(VISION_CACHE_PATH.read_text(encoding="utf-8"))
        except Exception:
            cache = {}

    results: list[dict] = []
    with httpx.Client(headers=HEADERS, timeout=12.0, follow_redirects=True) as http:
        for row in candidates:
            img_url = row["image_url"]
            cached_entry = cache.get(img_url)
            if cached_entry and cached_entry.get("vision_provider") == "gemini" and cached_entry.get("gemini_description"):
                results.append(cached_entry)
                continue

            downloaded = download_article_images(
                row["article_id"],
                [{"image_url": img_url, "alt_text": row["alt_text"]}],
                client=http,
            )
            local_path = downloaded[0].get("local_path", "") if downloaded else ""
            img_file = IMAGES_DIR / local_path if local_path else None
            gemini_desc = ""
            vision_model = ""
            vision_err = ""

            if img_file and img_file.exists():
                ext = img_file.suffix.lower()
                mime = "image/jpeg" if ext in {".jpg", ".jpeg"} else "image/webp" if ext == ".webp" else "image/png"
                try:
                    vres = llm.describe_image_with_gemini(
                        image_bytes=img_file.read_bytes(),
                        mime_type=mime,
                        article_title=row["article_title"],
                        nearby_heading=row.get("nearby_heading", ""),
                    )
                    gemini_desc = vres["description"]
                    vision_model = vres["model"]
                except Exception as exc:
                    vision_err = str(exc)

            entry = {
                "article_id": row["article_id"],
                "article_url": row["article_url"],
                "article_title": row["article_title"],
                "image_url": img_url,
                "nearby_heading": row.get("nearby_heading", ""),
                "alt_text": row.get("alt_text", ""),
                "local_path": local_path,
                "vision_provider": "gemini" if gemini_desc else "error",
                "vision_model": vision_model,
                "gemini_description": gemini_desc,
                "error": vision_err,
            }
            if gemini_desc:
                cache[img_url] = entry
            results.append(entry)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    VISION_CACHE_PATH.write_text(json.dumps(cache, indent=2), encoding="utf-8")
    return {"sampled": len(results), "limit_cap": 10, "results": results}


def rebuild_embeddings() -> dict:
    """Rebuild all ChromaDB embeddings in batches from cached SQLite articles + image metadata."""
    db.init_db()
    started_at = time.perf_counter()
    urls = list(db.get_all_articles_meta().keys())
    rebuilt = 0
    batch: list[dict] = []

    for idx, url in enumerate(urls, start=1):
        art = db.get_article(url)
        if not art:
            continue
        imgs = db.get_images_for_urls([url])
        parsed_stub = {
            "url": url,
            "article_id": art["article_id"],
            "title": art["title"],
            "headings": json.loads(art["headings_json"]),
            "text_content": art["text_content"],
        }
        batch.append(_build_chunk_item(parsed_stub, imgs))
        rebuilt += 1
        if len(batch) >= EMBED_BATCH_SIZE:
            vector_store.upsert_batch_chunks(batch)
            batch.clear()
        if idx % 100 == 0 or idx == len(urls):
            if batch:
                vector_store.upsert_batch_chunks(batch)
                batch.clear()
            print(f"[Rebuild Index] {idx}/{len(urls)} articles | Total chunks in ChromaDB: {vector_store.count_chunks()}", flush=True)

    if batch:
        vector_store.upsert_batch_chunks(batch)

    return {
        "articles_reindexed": rebuilt,
        "total_chunks": vector_store.count_chunks(),
        "elapsed_sec": round(time.perf_counter() - started_at, 1),
    }


def load_sample_mode() -> dict:
    """
    Load the small 5-article offline sample dataset for quick demo.
    Clearly labeled SAMPLE MODE and kept strictly separate from full crawl.
    """
    db.init_db()
    sample_path = Path(__file__).resolve().parent / "sample_articles.json"
    if not sample_path.exists():
        raise FileNotFoundError(f"Sample file not found: {sample_path}")

    items = json.loads(sample_path.read_text(encoding="utf-8"))
    db.clear_articles_for_mode_switch()
    vector_store.clear_collection()
    db.set_kb_mode("sample")

    run_id = db.create_sync_run(mode="sample", total_urls=len(items))
    chunk_batch: list[dict] = []

    for art in items:
        url = art["url"]
        text_content = art["text_content"]
        content_hash = hashlib.sha256(text_content.encode("utf-8")).hexdigest()
        db.upsert_article(
            url=url,
            article_id=art["article_id"],
            title=art["title"],
            lastmod="sample",
            content_hash=content_hash,
            headings=art.get("headings", []),
            links=[],
            text_content=text_content,
        )
        imgs = art.get("images", [])
        db.replace_article_images(url, imgs, article_id=art["article_id"])
        chunk_batch.append(_build_chunk_item(art, imgs))

    chunks_added = vector_store.upsert_batch_chunks(chunk_batch)
    db.update_sync_run(
        run_id,
        status="completed",
        processed_count=len(items),
        added_count=len(items),
        finished=True,
        message=f"SAMPLE MODE: Loaded {len(items)} sample articles ({chunks_added} chunks). Not full crawl.",
    )
    return {
        "kb_mode": "sample",
        "articles_loaded": len(items),
        "chunks_created": chunks_added,
        "note": "SAMPLE MODE active (5 demo articles). Run full crawl to switch to all 1,560 BD articles.",
    }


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
    import sys
    if "--rebuild" in sys.argv:
        print("Rebuilding ChromaDB embeddings from SQLite...")
        print(rebuild_embeddings())
    elif "--vision-sample" in sys.argv:
        print("Running capped sample vision screenshot test (limit=5)...")
        print(sample_vision_screenshots(limit=5))
    else:
        print("Starting polite resumable crawl (Ctrl+C to pause anytime)...")
        result = sync_articles(mode="resume")
        print("Crawl Result:", result)
