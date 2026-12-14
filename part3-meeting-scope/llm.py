"""
Unified LLM Client for Part 3 (Meeting to Scope).
- Claude: Main model. Runs in DUMMY/MOCK mode if ANTHROPIC_API_KEY is empty.
  When a real ANTHROPIC_API_KEY is set, failures raise errors (no silent fallback).
- Gemini: Real LLM via Google Gemini REST API.
- Groq: Real LLM via Groq OpenAI-compatible REST API.
"""

import os
from pathlib import Path
import re
import time
from typing import Any
import httpx
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

DUMMY_MARKERS: set[str] = {"", "dummy", "mock", "none", "your-key-here"}


def _is_real_key(value: str | None) -> bool:
    if not value:
        return False
    return value.strip().lower() not in DUMMY_MARKERS


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


def get_provider_status() -> dict[str, Any]:
    return {
        "default_provider": os.getenv("DEFAULT_PROVIDER", "gemini").lower(),
        "claude": {
            "configured": _is_real_key(os.getenv("ANTHROPIC_API_KEY")),
            "mode": "real" if _is_real_key(os.getenv("ANTHROPIC_API_KEY")) else "dummy",
            "model": os.getenv("CLAUDE_MODEL", "claude-sonnet-4-20250514"),
        },
        "gemini": {
            "configured": _is_real_key(os.getenv("GEMINI_API_KEY")),
            "mode": "real" if _is_real_key(os.getenv("GEMINI_API_KEY")) else "missing_key",
            "model": os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        },
        "groq": {
            "configured": _is_real_key(os.getenv("GROQ_API_KEY")),
            "mode": "real" if _is_real_key(os.getenv("GROQ_API_KEY")) else "missing_key",
            "model": os.getenv("GROQ_MODEL", "openai/gpt-oss-20b"),
        },
    }


def _call_claude(prompt: str, system: str, dummy_fallback: str | None = None) -> dict[str, Any]:
    api_key: str = os.getenv("ANTHROPIC_API_KEY", "").strip()
    model: str = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-20250514")

    if not _is_real_key(api_key):
        text: str = dummy_fallback or "[DUMMY CLAUDE RESPONSE - Add ANTHROPIC_API_KEY in .env for real Claude]"
        return {
            "text": text,
            "provider": "claude",
            "model": model,
            "is_dummy": True,
            "input_tokens": _estimate_tokens(system + prompt),
            "output_tokens": _estimate_tokens(text),
        }

    resp = httpx.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": model,
            "max_tokens": 1800,
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
        },
        timeout=60.0,
    )
    resp.raise_for_status()
    data: dict[str, Any] = resp.json()
    text = "".join(
        str(block.get("text", ""))
        for block in data.get("content", [])
        if block.get("type") == "text"
    ).strip()
    usage: dict[str, Any] = data.get("usage", {})
    return {
        "text": text,
        "provider": "claude",
        "model": model,
        "is_dummy": False,
        "input_tokens": int(usage.get("input_tokens", _estimate_tokens(system + prompt))),
        "output_tokens": int(usage.get("output_tokens", _estimate_tokens(text))),
    }


def _post_with_429_retry(url: str, *, headers: dict[str, str], json: dict[str, Any], timeout: float = 60.0) -> httpx.Response:
    """Retry HTTP 429 rate limits briefly while failing loudly on all other errors."""
    for attempt in range(4):
        resp = httpx.post(url, headers=headers, json=json, timeout=timeout)
        if resp.status_code != 429 or attempt == 3:
            return resp
        wait_s = 6.0 * (attempt + 1)
        m = re.search(r"try again in\s+([0-9.]+)s", resp.text, re.I)
        if m:
            wait_s = max(float(m.group(1)) + 2.0, 4.0)
        elif resp.headers.get("retry-after", "").replace(".", "", 1).isdigit():
            wait_s = max(float(resp.headers["retry-after"]) + 1.5, 4.0)
        time.sleep(min(wait_s, 45.0))
    return resp


def _call_gemini(prompt: str, system: str) -> dict[str, Any]:
    api_key: str = os.getenv("GEMINI_API_KEY", "").strip()
    model: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    if not _is_real_key(api_key):
        raise ValueError("GEMINI_API_KEY is missing in .env. Please add it or switch provider.")

    url: str = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    resp = _post_with_429_retry(
        url,
        headers={
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        },
        json={
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2},
        },
        timeout=60.0,
    )
    if not resp.is_success:
        raise RuntimeError(f"Gemini API error ({resp.status_code}): {resp.text[:400]}")
    data: dict[str, Any] = resp.json()
    candidates: list[dict[str, Any]] = data.get("candidates", [])
    parts: list[dict[str, Any]] = candidates[0].get("content", {}).get("parts", []) if candidates else []
    text: str = "".join(str(p.get("text", "")) for p in parts).strip()
    usage: dict[str, Any] = data.get("usageMetadata", {})
    return {
        "text": text,
        "provider": "gemini",
        "model": model,
        "is_dummy": False,
        "input_tokens": int(usage.get("promptTokenCount", _estimate_tokens(system + prompt))),
        "output_tokens": int(usage.get("candidatesTokenCount", _estimate_tokens(text))),
    }


def _call_groq(prompt: str, system: str) -> dict[str, Any]:
    api_key: str = os.getenv("GROQ_API_KEY", "").strip()
    model: str = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
    if not _is_real_key(api_key):
        raise ValueError("GROQ_API_KEY is missing in .env. Please add it or switch provider.")

    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.2,
    }
    if "gpt-oss" in model:
        payload["reasoning_effort"] = "low"

    resp = _post_with_429_retry(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=60.0,
    )
    if not resp.is_success:
        raise RuntimeError(f"Groq API error ({resp.status_code}): {resp.text[:400]}")
    data: dict[str, Any] = resp.json()
    text: str = str(data["choices"][0]["message"].get("content") or "").strip()
    usage: dict[str, Any] = data.get("usage", {})
    return {
        "text": text,
        "provider": "groq",
        "model": model,
        "is_dummy": False,
        "input_tokens": int(usage.get("prompt_tokens", _estimate_tokens(system + prompt))),
        "output_tokens": int(usage.get("completion_tokens", _estimate_tokens(text))),
    }


def generate_text(
    prompt: str,
    system: str,
    provider: str | None = None,
    dummy_fallback: str | None = None,
) -> dict[str, Any]:
    chosen: str = (provider or os.getenv("DEFAULT_PROVIDER", "gemini")).strip().lower()
    started: float = time.perf_counter()

    if chosen == "claude":
        res = _call_claude(prompt, system, dummy_fallback=dummy_fallback)
    elif chosen == "gemini":
        res = _call_gemini(prompt, system)
    elif chosen == "groq":
        res = _call_groq(prompt, system)
    else:
        raise ValueError(f"Unsupported provider '{chosen}'. Use 'claude', 'gemini', or 'groq'.")

    duration_ms: int = int((time.perf_counter() - started) * 1000)
    in_tok: int = int(res["input_tokens"])
    out_tok: int = int(res["output_tokens"])
    return {
        "text": res["text"],
        "provider": res["provider"],
        "model": res["model"],
        "is_dummy": res["is_dummy"],
        "duration_ms": duration_ms,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "total_tokens": in_tok + out_tok,
    }
