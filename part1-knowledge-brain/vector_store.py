"""
Local ChromaDB Vector Store for Part 1 (Knowledge Brain).
Splits article text into small overlapping chunks, computes local embeddings
(via Chroma's built-in DefaultEmbeddingFunction), and persists them locally.
"""

from pathlib import Path
import threading
import chromadb
from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2

CHROMA_DIR = Path(__file__).resolve().parent / "data" / "chroma_db"
COLLECTION_NAME = "bd_articles"

_CHROMA_LOCK = threading.Lock()
_COLLECTION = None
_EMBEDDER = None


def _get_embedder() -> ONNXMiniLM_L6_V2:
    global _EMBEDDER
    if _EMBEDDER is None:
        _EMBEDDER = ONNXMiniLM_L6_V2()
    return _EMBEDDER


def _get_collection():
    global _COLLECTION
    if _COLLECTION is None:
        CHROMA_DIR.mkdir(parents=True, exist_ok=True)
        client = chromadb.PersistentClient(path=str(CHROMA_DIR))
        _COLLECTION = client.get_or_create_collection(
            name=COLLECTION_NAME,
            metadata={"hnsw:space": "cosine"},
        )
    return _COLLECTION


def chunk_text(text: str, chunk_size: int = 700, overlap: int = 120) -> list[str]:
    """Split text into small overlapping chunks by words for clean retrieval."""
    words = text.split()
    if not words:
        return []

    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    for word in words:
        current.append(word)
        current_len += len(word) + 1
        if current_len >= chunk_size:
            chunks.append(" ".join(current))
            # Keep last `overlap` characters worth of words for continuity
            overlap_words: list[str] = []
            overlap_len = 0
            for w in reversed(current):
                overlap_words.insert(0, w)
                overlap_len += len(w) + 1
                if overlap_len >= overlap:
                    break
            current = overlap_words
            current_len = overlap_len

    if current:
        tail = " ".join(current)
        if not chunks or tail != chunks[-1]:
            chunks.append(tail)

    return chunks


def delete_article_chunks(article_url: str) -> None:
    with _CHROMA_LOCK:
        col = _get_collection()
        col.delete(where={"article_url": article_url})


def upsert_article_chunks(
    *,
    article_url: str,
    article_id: str,
    title: str,
    headings: list[str],
    text: str,
) -> int:
    chunks = chunk_text(text)
    if not chunks:
        return 0

    heading_prefix = f"Title: {title}"
    if headings:
        heading_prefix += "\nHeadings: " + " | ".join(headings[:8])

    ids = [f"{article_id}::chunk_{i}" for i in range(len(chunks))]
    documents = [f"{heading_prefix}\n\n{chunk}" for chunk in chunks]
    metadatas = [
        {
            "article_url": article_url,
            "article_id": article_id,
            "article_title": title,
            "chunk_index": i,
        }
        for i in range(len(chunks))
    ]

    with _CHROMA_LOCK:
        embeddings = _get_embedder()(documents)
        col = _get_collection()
        col.delete(where={"article_url": article_url})
        col.upsert(ids=ids, documents=documents, embeddings=embeddings, metadatas=metadatas)

    return len(chunks)


def query_chunks(query: str, n_results: int = 6) -> list[dict]:
    with _CHROMA_LOCK:
        col = _get_collection()
        total = col.count()
        if total == 0:
            return []
        q_emb = _get_embedder()([query])
        res = col.query(
            query_embeddings=q_emb,
            n_results=min(n_results, total),
            include=["documents", "metadatas", "distances"],
        )

    docs = (res.get("documents") or [[]])[0]
    metas = (res.get("metadatas") or [[]])[0]
    dists = (res.get("distances") or [[]])[0]

    hits: list[dict] = []
    for doc, meta, dist in zip(docs, metas, dists):
        # Cosine distance in [0, 2]; closer to 0 means higher similarity
        confidence = max(0.0, min(1.0, round(1.0 - float(dist), 3)))
        hits.append(
            {
                "text": doc,
                "article_url": meta.get("article_url", ""),
                "article_title": meta.get("article_title", ""),
                "article_id": meta.get("article_id", ""),
                "chunk_index": meta.get("chunk_index", 0),
                "distance": round(float(dist), 4),
                "confidence": confidence,
            }
        )
    return hits


def count_chunks() -> int:
    with _CHROMA_LOCK:
        return _get_collection().count()
