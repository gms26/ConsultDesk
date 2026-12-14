"""
Unified LLM Client for Part 1 (Knowledge Brain).
- Claude: Main model. Runs in DUMMY/MOCK mode if ANTHROPIC_API_KEY is empty.
  To enable real Claude later, simply set ANTHROPIC_API_KEY in root .env.
- Gemini: Real LLM via Google Gemini REST API.
- Groq: Real LLM via Groq OpenAI-compatible REST API.
Logs every model call (provider, model, tokens, time taken, cost estimate) to SQLite.
"""

import base64
import os
from pathlib import Path
import re
import time
import httpx
from dotenv import load_dotenv

import db

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

DUMMY_MARKERS = {"", "dummy", "mock", "none", "your-key-here"}

# Approximate USD cost per 1M tokens (input, output)
PRICING_PER_1M = {
    "claude": (3.00, 15.00),
    "gemini": (0.15, 0.60),
    "groq": (0.59, 0.79),
}


def _is_real_key(value: str | None) -> bool:
    if not value:
        return False
    return value.strip().lower() not in DUMMY_MARKERS


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


def _estimate_cost(provider: str, input_tokens: int, output_tokens: int, is_dummy: bool) -> float:
    if is_dummy:
        return 0.0
    in_rate, out_rate = PRICING_PER_1M.get(provider, (0.5, 1.5))
    return round((input_tokens * in_rate + output_tokens * out_rate) / 1_000_000, 6)


def get_provider_status() -> dict:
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


def _call_claude(prompt: str, system: str, dummy_fallback: str | None = None) -> dict:
    api_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    model = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-20250514")

    if not _is_real_key(api_key):
        text = dummy_fallback or (
            "[DUMMY CLAUDE RESPONSE - No ANTHROPIC_API_KEY in .env]\n"
            "Claude is configured as the main model in dummy/mock mode. "
            "Add ANTHROPIC_API_KEY in .env to enable real Claude, or choose Gemini / Groq."
        )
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
            "max_tokens": 1200,
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
        },
        timeout=45.0,
    )
    resp.raise_for_status()
    data = resp.json()
    text = "".join(
        block.get("text", "") for block in data.get("content", []) if block.get("type") == "text"
    ).strip()
    usage = data.get("usage", {})
    return {
        "text": text,
        "provider": "claude",
        "model": model,
        "is_dummy": False,
        "input_tokens": int(usage.get("input_tokens", _estimate_tokens(system + prompt))),
        "output_tokens": int(usage.get("output_tokens", _estimate_tokens(text))),
    }


def _post_with_429_retry(url: str, *, headers: dict, json: dict, timeout: float = 45.0) -> httpx.Response:
    """Retry HTTP 429 rate limits briefly before raising an error."""
    for attempt in range(4):
        resp = httpx.post(url, headers=headers, json=json, timeout=timeout)
        if resp.status_code != 429 or attempt == 3:
            return resp
        retry_after = resp.headers.get("retry-after", "")
        wait_s = 6.0 * (attempt + 1)
        m = re.search(r"try again in\s+([0-9.]+)s", resp.text, re.I)
        if m:
            wait_s = max(float(m.group(1)) + 2.0, 4.0)
        elif retry_after.replace(".", "", 1).isdigit():
            wait_s = max(float(retry_after) + 1.5, 4.0)
        time.sleep(min(wait_s, 45.0))
    return resp


def _call_gemini(prompt: str, system: str) -> dict:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    if not _is_real_key(api_key):
        raise ValueError("GEMINI_API_KEY is missing in .env. Please add it or switch provider.")

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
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
        timeout=45.0,
    )
    if not resp.is_success:
        raise RuntimeError(f"Gemini API error ({resp.status_code}): {resp.text[:400]}")
    data = resp.json()
    candidates = data.get("candidates", [])
    parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
    text = "".join(p.get("text", "") for p in parts).strip()
    usage = data.get("usageMetadata", {})
    return {
        "text": text,
        "provider": "gemini",
        "model": model,
        "is_dummy": False,
        "input_tokens": int(usage.get("promptTokenCount", _estimate_tokens(system + prompt))),
        "output_tokens": int(usage.get("candidatesTokenCount", _estimate_tokens(text))),
    }


def _call_groq(prompt: str, system: str) -> dict:
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    model = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
    if not _is_real_key(api_key):
        raise ValueError("GROQ_API_KEY is missing in .env. Please add it or switch provider.")

    payload = {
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
        timeout=45.0,
    )
    if not resp.is_success:
        raise RuntimeError(f"Groq API error ({resp.status_code}): {resp.text[:400]}")
    data = resp.json()
    text = (data["choices"][0]["message"].get("content") or "").strip()
    usage = data.get("usage", {})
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
    system: str = "You are a helpful Brilliant Directories support assistant.",
    provider: str | None = None,
    dummy_fallback: str | None = None,
    endpoint: str = "/ask",
) -> dict:
    chosen = (provider or os.getenv("DEFAULT_PROVIDER", "gemini")).strip().lower()
    start = time.perf_counter()

    if chosen == "claude":
        raw = _call_claude(prompt, system, dummy_fallback=dummy_fallback)
    elif chosen == "gemini":
        raw = _call_gemini(prompt, system)
    elif chosen == "groq":
        raw = _call_groq(prompt, system)
    else:
        raise ValueError(f"Unsupported provider '{chosen}'. Use 'claude', 'gemini', or 'groq'.")

    duration_ms = int((time.perf_counter() - start) * 1000)
    in_tok = raw["input_tokens"]
    out_tok = raw["output_tokens"]
    total_tok = in_tok + out_tok
    cost = _estimate_cost(raw["provider"], in_tok, out_tok, raw["is_dummy"])

    call_id = db.log_model_call(
        endpoint=endpoint,
        provider=raw["provider"],
        model=raw["model"],
        input_tokens=in_tok,
        output_tokens=out_tok,
        total_tokens=total_tok,
        duration_ms=duration_ms,
        cost_estimate_usd=cost,
        is_dummy=raw["is_dummy"],
    )

    return {
        "text": raw["text"],
        "provider": raw["provider"],
        "model": raw["model"],
        "is_dummy": raw["is_dummy"],
        "call_metrics": {
            "call_id": call_id,
            "provider": raw["provider"],
            "model": raw["model"],
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": total_tok,
            "duration_ms": duration_ms,
            "cost_estimate_usd": cost,
            "is_dummy": raw["is_dummy"],
        },
    }


def describe_image_with_gemini(
    *,
    image_bytes: bytes,
    mime_type: str,
    article_title: str,
    nearby_heading: str,
) -> dict:
    """Describe a Brilliant Directories screenshot using Gemini multimodal vision."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    if not _is_real_key(api_key):
        raise ValueError("GEMINI_API_KEY is missing in .env for vision sample.")

    prompt = (
        f"This screenshot belongs to the Brilliant Directories help article '{article_title}'"
        + (f" under section '{nearby_heading}'" if nearby_heading else "")
        + ". Describe what UI menu, button, setting, or steps are visible in 1-2 clear sentences."
    )
    b64 = base64.b64encode(image_bytes).decode("ascii")
    start = time.perf_counter()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    resp = httpx.post(
        url,
        headers={
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        },
        json={
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": prompt},
                        {"inlineData": {"mimeType": mime_type, "data": b64}},
                    ],
                }
            ],
            "generationConfig": {"temperature": 0.2},
        },
        timeout=45.0,
    )
    if not resp.is_success:
        raise RuntimeError(f"Gemini Vision API error ({resp.status_code}): {resp.text[:400]}")
    data = resp.json()
    candidates = data.get("candidates", [])
    parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
    text = "".join(p.get("text", "") for p in parts).strip()
    usage = data.get("usageMetadata", {})
    in_tok = int(usage.get("promptTokenCount", 300))
    out_tok = int(usage.get("candidatesTokenCount", _estimate_tokens(text)))
    duration_ms = int((time.perf_counter() - start) * 1000)
    cost = _estimate_cost("gemini", in_tok, out_tok, False)

    db.log_model_call(
        endpoint="/vision/sample",
        provider="gemini",
        model=model,
        input_tokens=in_tok,
        output_tokens=out_tok,
        total_tokens=in_tok + out_tok,
        duration_ms=duration_ms,
        cost_estimate_usd=cost,
        is_dummy=False,
    )
    return {
        "description": text,
        "provider": "gemini",
        "model": model,
        "duration_ms": duration_ms,
        "total_tokens": in_tok + out_tok,
    }
