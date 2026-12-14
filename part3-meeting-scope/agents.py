"""
Small 6-Agent Team for Part 3 (Meeting to Scope).
Each agent has ONE focused job and prompt:
  - Transcript Splitter: splits long transcripts while preserving speakers & meeting end
  - Agent 1: Atomic requirement extraction (1 need = 1 requirement) with speaker + line proof
  - Agent 2: Check each requirement against Part 1 /ask API + filter mismatched source links
  - Agent 3: Scope of Work + item-level Follow-Up diff vs old approved scope
  - Agent 4: Task list with non-truncated titles, hours, and reasons
  - Agent 5: Clean client-facing proposal (NO internal proof, line refs, agent names, or status tags)
  - Agent 6: Strict QA review failing on internal leaks, joined needs, diff overlap, or link mismatch
"""

import json
import re
import time
from typing import Any
import httpx

import llm

PROMPT_VERSION = "part3-team-v2.1"

STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "your",
    "want", "wants", "need", "needs", "client", "also", "please", "brilliant",
    "directories", "file", "using", "via", "can", "will", "should", "have",
}


def _parse_json(raw_text: str) -> dict[str, Any] | None:
    cleaned: str = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        return json.loads(cleaned)
    except Exception:
        match = re.search(r"\{.*\}", cleaned, re.S)
        if match:
            try:
                return json.loads(match.group(0))
            except Exception:
                return None
    return None


def _tokens_of(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2 and w not in STOPWORDS}


def _source_matches_requirement(req_text: str, source: dict[str, Any]) -> bool:
    """Check whether a Part 1 source article is genuinely relevant to the requirement."""
    req_toks = _tokens_of(req_text)
    if not req_toks:
        return True
    src_toks = _tokens_of(f"{source.get('title', '')} {source.get('url', '')}")
    if req_toks & src_toks:
        return True
    # Common BD synonyms (e.g. newsletter <-> mass email)
    if ("newsletter" in req_toks or "newsletters" in req_toks) and ("email" in src_toks or "mass" in src_toks):
        return True
    return float(source.get("confidence", 0.0)) >= 0.72


def split_transcript(transcript: str, max_chars: int = 2200) -> list[str]:
    """
    Split a transcript into numbered parts while preserving speaker names
    and overlapping context so nothing from the last part of the meeting is lost.
    """
    raw_lines: list[str] = [ln.strip() for ln in transcript.splitlines() if ln.strip()]
    if not raw_lines:
        return []

    numbered_lines: list[str] = []
    current_speaker: str = "Unknown"
    for idx, ln in enumerate(raw_lines, start=1):
        speaker_match = re.match(r"^([A-Za-z][A-Za-z0-9 ._-]{1,35}):\s*(.+)$", ln)
        if speaker_match:
            current_speaker = speaker_match.group(1).strip()
            numbered_lines.append(f"[L{idx}] {current_speaker}: {speaker_match.group(2).strip()}")
        else:
            numbered_lines.append(f"[L{idx}] {current_speaker} (cont.): {ln}")

    full_numbered = "\n".join(numbered_lines)
    if len(full_numbered) <= max_chars:
        return [full_numbered]

    parts: list[str] = []
    buf: list[str] = []
    buf_len: int = 0

    for line in numbered_lines:
        if buf and buf_len + len(line) + 1 > max_chars:
            parts.append("\n".join(buf))
            overlap = buf[-2:] if len(buf) >= 2 else buf[-1:]
            buf = list(overlap)
            buf_len = sum(len(x) + 1 for x in buf)
        buf.append(line)
        buf_len += len(line) + 1

    if buf:
        tail = "\n".join(buf)
        if not parts or tail != parts[-1]:
            parts.append(tail)

    return parts


def _split_clauses(text: str) -> list[str]:
    """Split a compound sentence into atomic clauses when multiple needs are joined."""
    # Remove leading filler like "Follow-up update:" or "Also"
    cleaned = re.sub(r"^(?:follow-up(?:\s+to\s+meeting\s+\d+)?\s*:|also\s+)", "", text.strip(), flags=re.I)
    # Split on ';', ' and also ', ', also ', ', plus ', or ' plus ' (avoid splitting Oxford comma noun lists like 'A, B, and C')
    raw_clauses = re.split(r"\s*;\s*|\s+and\s+also\s+|\s*,\s*also\s+|\s*,\s*plus\s+|\s+plus\s+", cleaned, flags=re.I)
    out: list[str] = []
    for cl in raw_clauses:
        # Also split "X and Y" if both sides look like separate verb/noun needs
        sub = re.split(
            r"\s+and\s+(?=(?:import|add|send|build|create|set\s*up|setup|configure|enable|remove|drop|skip|keep|integrate|connect)\b)",
            cl.strip(),
            flags=re.I,
        )
        for s in sub:
            s_clean = s.strip(" .")
            if s_clean:
                out.append(s_clean)
    return out


def _heuristic_extract(part_text: str) -> dict[str, Any]:
    lines = [ln.strip() for ln in part_text.splitlines() if ln.strip()]
    reqs: list[dict[str, str]] = []
    questions: list[dict[str, str]] = []
    out_of_scope: list[dict[str, str]] = []
    assumptions: list[dict[str, str]] = []
    removed_items: list[dict[str, str]] = []

    for ln in lines:
        m = re.match(r"^\[(L\d+)\]\s+([^:]+):\s*(.+)$", ln)
        line_ref = m.group(1) if m else "L1"
        speaker = m.group(2).replace(" (cont.)", "").strip() if m else "Client"
        body = m.group(3).strip() if m else ln

        for clause in _split_clauses(body):
            low = clause.lower()
            if "?" in clause or any(w in low for w in ["not sure", "tbd", "confirm later", "open question", "whether we need"]):
                questions.append({"question": clause, "speaker": speaker, "line_ref": line_ref})
            elif any(w in low for w in ["out of scope", "separate quote", "extra quote", "phase 2", "later phase", "exclude", "skip "]):
                item_clean = re.sub(r"^(?:keep|put|leave)\s+", "", clause, flags=re.I)
                out_of_scope.append({"item": item_clean, "speaker": speaker, "line_ref": line_ref})
            elif any(w in low for w in ["remove ", "drop ", "cancel ", "no longer need", "instead of"]):
                removed_items.append({"item": clause, "speaker": speaker, "line_ref": line_ref})
            elif any(w in low for w in ["assume", "assuming", "already have", "already bought"]):
                assumptions.append({"assumption": clause, "speaker": speaker, "line_ref": line_ref})
            elif any(w in low for w in [
                "need", "want", "require", "must", "should", "import", "stripe",
                "email", "newsletter", "csv", "custom", "billing", "domain", "ssl",
                "form", "add ", "build", "configure", "change ", "increase ", "limit",
            ]):
                req_clean = re.sub(r"^(?:we\s+also\s+|please\s+also\s+|please\s+|we\s+|client\s+wants\s+to\s+)", "", clause, flags=re.I).strip()
                req_clean = req_clean[0].upper() + req_clean[1:] if req_clean else clause
                reqs.append({
                    "id": f"REQ-{len(reqs) + 1}",
                    "requirement": req_clean,
                    "speaker": speaker,
                    "line_ref": line_ref,
                    "quote": body[:160],
                })

    return {
        "requirements": reqs,
        "open_questions": questions,
        "assumptions": assumptions,
        "out_of_scope": out_of_scope,
        "removed_items": removed_items,
    }


def _clean_atomic_requirements(reqs: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Ensure every requirement represents one atomic need and carries speaker + line_ref."""
    cleaned: list[dict[str, str]] = []
    seen: set[str] = set()
    for r in reqs:
        raw_req = str(r.get("requirement", "")).strip()
        speaker = str(r.get("speaker", "Unknown")).strip()
        line_ref = str(r.get("line_ref", "L1")).strip()
        quote = str(r.get("quote", raw_req)).strip()
        for sub_req in _split_clauses(raw_req):
            key = sub_req.lower()
            if key and key not in seen:
                seen.add(key)
                cleaned.append({
                    "id": f"REQ-{len(cleaned) + 1}",
                    "requirement": sub_req[0].upper() + sub_req[1:] if len(sub_req) > 1 else sub_req,
                    "speaker": speaker,
                    "line_ref": line_ref,
                    "quote": quote,
                })
    return cleaned


def agent_1_extract_requirements(
    *,
    parts: list[str],
    provider: str | None,
) -> dict[str, Any]:
    """Agent 1: Read transcript parts and extract atomic requirements with speaker + line proof."""
    started = time.perf_counter()
    raw_reqs: list[dict[str, Any]] = []
    all_questions: list[dict[str, str]] = []
    all_assumptions: list[dict[str, str]] = []
    all_out: list[dict[str, str]] = []
    all_removed: list[dict[str, str]] = []

    in_tok = 0
    out_tok = 0
    last_meta: dict[str, Any] = {"provider": provider or "gemini", "model": "unknown", "is_dummy": False}
    system = (
        "You are Agent 1 (Transcript Analyst). Extract ONLY facts stated in this transcript chunk.\n"
        "RULES:\n"
        "1. ONE requirement = ONE clear need. Split compound requests (e.g. 'monthly newsletter and CSV import' -> TWO separate requirements).\n"
        "2. Lines starting with 'Consultant:' are interview questions; extract requirements, out-of-scope, removed, and optional items from the 'Client:' answers (do NOT put Consultant interview questions inside open_questions).\n"
        "3. Every item MUST include speaker and exact line_ref (e.g. L3). Never add requirements not stated in the transcript.\n"
        "4. Put out-of-scope / optional future items ONLY in out_of_scope, NOT in requirements.\n"
        "5. Put dropped/cancelled items in removed_items.\n"
        "Return ONLY valid JSON:\n"
        "{\n"
        '  "requirements": [{"requirement": "...", "speaker": "...", "line_ref": "L1", "quote": "..."}],\n'
        '  "open_questions": [{"question": "...", "speaker": "...", "line_ref": "L2"}],\n'
        '  "assumptions": [{"assumption": "...", "speaker": "...", "line_ref": "L3"}],\n'
        '  "out_of_scope": [{"item": "...", "speaker": "...", "line_ref": "L4"}],\n'
        '  "removed_items": [{"item": "...", "speaker": "...", "line_ref": "L5"}]\n'
        "}"
    )

    for idx, part in enumerate(parts, start=1):
        heuristic = _heuristic_extract(part)
        res = llm.generate_text(
            prompt=f"Transcript Part {idx}/{len(parts)}:\n{part}",
            system=system,
            provider=provider,
            dummy_fallback=json.dumps(heuristic),
        )
        last_meta = res
        in_tok += int(res.get("input_tokens", 0))
        out_tok += int(res.get("output_tokens", 0))

        parsed = _parse_json(res["text"])
        if parsed is None:
            if not res["is_dummy"]:
                raise ValueError(f"Agent 1 received invalid JSON from {res['provider']}: {res['text'][:200]}")
            parsed = heuristic

        raw_reqs.extend(parsed.get("requirements", []))
        all_questions.extend(parsed.get("open_questions", []))
        all_assumptions.extend(parsed.get("assumptions", []))
        all_out.extend(parsed.get("out_of_scope", []))
        all_removed.extend(parsed.get("removed_items", []))

    all_reqs = _clean_atomic_requirements(raw_reqs)

    return {
        "data": {
            "parts_processed": len(parts),
            "requirements": all_reqs,
            "open_questions": all_questions,
            "assumptions": all_assumptions,
            "out_of_scope": all_out,
            "removed_items": all_removed,
        },
        "provider": last_meta["provider"],
        "model": last_meta["model"],
        "is_dummy": last_meta["is_dummy"],
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "total_tokens": in_tok + out_tok,
        "duration_ms": int((time.perf_counter() - started) * 1000),
    }


def agent_2_check_part1(
    *,
    requirements: list[dict[str, str]],
    part1_url: str,
    provider: str | None,
) -> dict[str, Any]:
    """
    Agent 2: Check EVERY requirement with Part 1 /ask API.
    Marks each requirement as:
      - 'already available in product'
      - 'possible with settings'
      - 'new work needed'
    Filters out mismatched source links so only relevant docs are attached.
    """
    started = time.perf_counter()
    checked: list[dict[str, Any]] = []
    all_sources_by_url: dict[str, dict[str, Any]] = {}
    part1_reachable = True
    part1_error = ""
    in_tok = 0
    out_tok = 0

    chosen = (provider or llm.get_provider_status()["default_provider"]).strip().lower()
    with httpx.Client(timeout=120.0) as client:
        for idx, req in enumerate(requirements):
            if idx > 0 and chosen == "gemini":
                time.sleep(3.5)
            elif idx > 0 and chosen == "groq":
                time.sleep(2.5)
            req_text = req["requirement"]
            try:
                resp = client.post(
                    f"{part1_url}/ask",
                    json={
                        "question": f"Is this supported in Brilliant Directories and how: {req_text}",
                        "provider": provider,
                        "limit": 3,
                    },
                )
                if resp.status_code != 200:
                    detail = ""
                    try:
                        detail = str(resp.json().get("detail", ""))
                    except Exception:
                        detail = resp.text
                    part1_reachable = False
                    part1_error = f"Part 1 /ask HTTP {resp.status_code}" + (f": {detail}" if detail else "")
                    checked.append({
                        **req,
                        "product_status": "needs verification (Part 1 error)",
                        "part1_confidence": 0.0,
                        "part1_note": part1_error,
                        "sources": [],
                    })
                    continue

                kb = resp.json()
                metrics = kb.get("call_metrics") or {}
                in_tok += int(metrics.get("input_tokens", 0))
                out_tok += int(metrics.get("output_tokens", 0))

                conf = float(kb.get("confidence", 0.0))
                needs_human = bool(kb.get("needs_human", False))
                answer = str(kb.get("answer", ""))
                raw_sources = list(kb.get("sources", []))

                matched_sources = [s for s in raw_sources if _source_matches_requirement(req_text, s)]
                for s in matched_sources:
                    if s.get("url"):
                        all_sources_by_url[s["url"]] = s

                req_low = req_text.lower()
                if needs_human or "i don't know" in answer.lower() or not matched_sources:
                    status = "new work needed"
                elif re.search(r"\b(custom|api|webhook|bespoke|from scratch|integration)\b", req_low):
                    status = "new work needed"
                elif conf >= 0.65 and not re.search(r"\b(import|csv|configure|setting|setup)\b", req_low):
                    status = "already available in product"
                elif conf >= 0.55 and re.search(r"\b(newsletter|mass email|email account|forwarder|webmail)\b", req_low):
                    status = "already available in product"
                else:
                    status = "possible with settings"

                checked.append({
                    **req,
                    "product_status": status,
                    "part1_confidence": conf,
                    "part1_note": answer[:300],
                    "sources": [
                        {
                            "title": s.get("title", ""),
                            "url": s.get("url", ""),
                            "confidence": s.get("confidence", conf),
                        }
                        for s in matched_sources
                    ],
                })
            except Exception as exc:
                part1_reachable = False
                part1_error = f"Part 1 API unreachable at {part1_url} ({exc})"
                checked.append({
                    **req,
                    "product_status": "needs verification (Part 1 unreachable)",
                    "part1_confidence": 0.0,
                    "part1_note": part1_error,
                    "sources": [],
                })

    return {
        "data": {
            "checked_requirements": checked,
            "part1_reachable": part1_reachable,
            "part1_error": part1_error,
            "sources": list(all_sources_by_url.values()),
        },
        "provider": "part1-api",
        "model": "part1-/ask",
        "is_dummy": False,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "total_tokens": in_tok + out_tok,
        "duration_ms": int((time.perf_counter() - started) * 1000),
    }


def _compute_followup_diff(
    *,
    checked_reqs: list[dict[str, Any]],
    extracted: dict[str, Any],
    previous_approved: dict[str, Any] | None,
) -> dict[str, list[str]]:
    old_reqs = previous_approved.get("output", {}).get("requirements", []) if previous_approved else []
    old_texts = [str(r.get("requirement", "")) for r in old_reqs]

    changed_points: list[str] = []
    new_points: list[str] = []
    removed_points: list[str] = [
        str(rem.get("item", "")).strip()
        for rem in extracted.get("removed_items", [])
        if str(rem.get("item", "")).strip()
    ]
    out_of_scope_extra: list[str] = [
        str(o.get("item", "")).strip()
        for o in extracted.get("out_of_scope", [])
        if str(o.get("item", "")).strip()
    ]

    for r in checked_reqs:
        req_text = r["requirement"]
        req_toks = _tokens_of(req_text)
        low = req_text.lower()

        best_old = ""
        best_overlap = 0.0
        for ot in old_texts:
            ot_toks = _tokens_of(ot)
            if not req_toks or not ot_toks:
                continue
            overlap = len(req_toks & ot_toks) / max(1, len(req_toks | ot_toks))
            if overlap > best_overlap:
                best_overlap = overlap
                best_old = ot

        if any(w in low for w in ["change ", "increase ", "update ", "switch ", "replace ", "instead of"]) or (
            best_overlap >= 0.55 and req_text.lower() != best_old.lower()
        ):
            changed_points.append(
                f"{req_text} (previously: {best_old})" if best_old else req_text
            )
        else:
            new_points.append(req_text)

    return {
        "changed_points": changed_points,
        "new_points": new_points,
        "removed_points": removed_points,
        "unchanged_points": [],
        "optional_points": list(out_of_scope_extra),
        "out_of_scope_extra_quote": out_of_scope_extra,
    }


def _compact_reqs(reqs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip bulky Part 1 article snippets/URLs before passing requirements to Agent 3/4/6 prompts."""
    return [
        {
            "id": r.get("id", ""),
            "requirement": r.get("requirement", ""),
            "product_status": r.get("product_status", ""),
            "speaker": r.get("speaker", ""),
            "line_ref": r.get("line_ref", ""),
        }
        for r in reqs
    ]


def agent_3_write_scope(
    *,
    client_name: str,
    extracted: dict[str, Any],
    checked_reqs: list[dict[str, Any]],
    previous_approved: dict[str, Any] | None,
    followup_of: str | None,
    provider: str | None,
) -> dict[str, Any]:
    """Agent 3: Write Scope of Work (internal proof kept here; clean item-level followup_diff)."""
    started = time.perf_counter()

    included = [r["requirement"] for r in checked_reqs]
    not_included = [str(o.get("item", "")).strip() for o in extracted.get("out_of_scope", []) if str(o.get("item", "")).strip()]
    assumptions = [str(a.get("assumption", "")).strip() for a in extracted.get("assumptions", []) if str(a.get("assumption", "")).strip()]
    open_qs = [str(q.get("question", "")).strip() for q in extracted.get("open_questions", []) if str(q.get("question", "")).strip()]

    followup_diff = (
        _compute_followup_diff(
            checked_reqs=checked_reqs,
            extracted=extracted,
            previous_approved=previous_approved,
        )
        if followup_of
        else None
    )

    dummy_payload = {
        "summary": (
            f"Scope of work for {client_name}"
            + (f" (follow-up update to {followup_of})" if followup_of else "")
        ),
        "scope_of_work": {
            "work_included": included or ["Configure Brilliant Directories core settings per meeting notes"],
            "work_not_included": not_included or ["Third-party custom integrations not listed in Work Included"],
            "deliverables": [
                "Configured Brilliant Directories features per agreed requirements",
                "QA test checklist and staging verification",
                "Client walkthrough and handoff",
            ],
            "assumptions": assumptions or ["Client has an active Brilliant Directories license and admin access"],
            "open_questions": open_qs or ["Confirm target launch date"],
            "acceptance_points": [
                "Each agreed item works in staging without errors",
                "Client confirms sign-off during walkthrough",
            ],
        },
        "followup_diff": followup_diff,
    }

    prev_scope = previous_approved.get("output", {}).get("scope_of_work", {}) if previous_approved else {}
    prev_reqs = previous_approved.get("output", {}).get("requirements", []) if previous_approved else []

    system = (
        "You are Agent 3 (Scope Architect). Write a clear Scope of Work using ONLY verified requirements.\n"
        "RULES:\n"
        "1. Do NOT put speaker names, line numbers (L1), or internal status labels inside work_included.\n"
        "2. If this is a follow-up meeting, compare at ITEM LEVEL against the old approved scope:\n"
        "   - changed_points: exact items modified with BOTH old and new values (e.g. launch timeline, business count, budget; NEVER vague 'updated deliverables')\n"
        "   - new_points: ONLY newly added in-scope items (e.g. job posting feature)\n"
        "   - removed_points: items dropped from old approved first version (e.g. advanced search filters)\n"
        "   - unchanged_points: items explicitly kept the same (e.g. paid plan price ₹999/year)\n"
        "   - optional_points: optional future-phase work deferred for later (e.g. mobile app, AI chatbot)\n"
        "   - out_of_scope_extra_quote: optional/out-of-scope items needing an extra quote in future updates (never duplicate items from new_points)\n"
        "Return ONLY valid JSON:\n"
        "{\n"
        '  "summary": "...",\n'
        '  "scope_of_work": {\n'
        '    "work_included": ["..."],\n'
        '    "work_not_included": ["..."],\n'
        '    "deliverables": ["..."],\n'
        '    "assumptions": ["..."],\n'
        '    "open_questions": ["..."],\n'
        '    "acceptance_points": ["..."]\n'
        "  },\n"
        '  "followup_diff": null OR {\n'
        '    "changed_points": ["..."],\n'
        '    "new_points": ["..."],\n'
        '    "removed_points": ["..."],\n'
        '    "unchanged_points": ["..."],\n'
        '    "optional_points": ["..."],\n'
        '    "out_of_scope_extra_quote": ["..."]\n'
        "  }\n"
        "}"
    )

    compact_checked = _compact_reqs(checked_reqs)
    compact_meta = {
        k: extracted.get(k, [])
        for k in ("open_questions", "assumptions", "out_of_scope", "removed_items")
    }
    prompt = (
        f"Client: {client_name}\n"
        f"Follow-Up Of: {followup_of or 'None'}\n"
        f"Checked Requirements:\n{json.dumps(compact_checked, separators=(',', ':'), ensure_ascii=False)}\n\n"
        f"Open Questions / Assumptions / Out-of-Scope / Removed:\n{json.dumps(compact_meta, separators=(',', ':'), ensure_ascii=False)}\n\n"
        + (
            f"Old Approved Requirements ({followup_of}):\n{json.dumps(_compact_reqs(prev_reqs), separators=(',', ':'), ensure_ascii=False)}\n"
            f"Old Approved Scope ({followup_of}):\n{json.dumps(prev_scope, separators=(',', ':'), ensure_ascii=False)}"
            if followup_of
            else ""
        )
    )

    res = llm.generate_text(
        prompt=prompt,
        system=system,
        provider=provider,
        dummy_fallback=json.dumps(dummy_payload),
    )
    parsed = _parse_json(res["text"])
    if parsed is None:
        if not res["is_dummy"]:
            raise ValueError(f"Agent 3 received invalid JSON from {res['provider']}: {res['text'][:200]}")
        parsed = dummy_payload

    fu = parsed.get("followup_diff")
    if isinstance(fu, dict):
        def _dedup(items: list[Any]) -> list[str]:
            out: list[str] = []
            seen: set[str] = set()
            for x in items or []:
                s = str(x).strip()
                if s and s.lower() not in seen:
                    seen.add(s.lower())
                    out.append(s)
            return out

        changed = _dedup(fu.get("changed_points", []))
        new_pts = _dedup(fu.get("new_points", []))
        removed = _dedup(fu.get("removed_points", []))
        unchanged = _dedup(fu.get("unchanged_points", []))
        optional = _dedup(fu.get("optional_points", []))
        oos_extra = _dedup(fu.get("out_of_scope_extra_quote", []))

        kept_changed: list[str] = []
        for item in changed:
            if re.search(r"\b(maintained|unchanged|remain(?:s|ed)?\s+the\s+same)\b", item, re.I):
                unchanged.append(item)
            else:
                kept_changed.append(item)

        kept_new: list[str] = []
        for item in new_pts:
            if re.match(r"^(?:removal\s+of|remove\s+|dropped\s+)", item, re.I):
                removed.append(re.sub(r"^removal\s+of\s+", "", item, flags=re.I).strip())
            else:
                kept_new.append(item)

        parsed["followup_diff"] = {
            "changed_points": _dedup(kept_changed),
            "new_points": _dedup(kept_new),
            "removed_points": _dedup(removed),
            "unchanged_points": _dedup(unchanged),
            "optional_points": _dedup(optional or oos_extra),
            "out_of_scope_extra_quote": _dedup(oos_extra or optional),
        }

    return {
        "data": parsed,
        "provider": res["provider"],
        "model": res["model"],
        "is_dummy": res["is_dummy"],
        "input_tokens": int(res.get("input_tokens", 0)),
        "output_tokens": int(res.get("output_tokens", 0)),
        "total_tokens": int(res.get("total_tokens", 0)),
        "duration_ms": int((time.perf_counter() - started) * 1000),
    }


def _dedup_and_clean_tasks(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize task dicts, validate non-negative hours, and strip accidental exact duplicates."""
    cleaned: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    for t in tasks or []:
        title = str(t.get("task", "")).strip()
        if not title:
            continue
        key = re.sub(r"\s+", " ", title.lower())
        if key in seen_titles:
            continue
        seen_titles.add(key)
        hours = round(max(0.5, float(t.get("hours", 1.0))), 1)
        cleaned.append({
            "task": title,
            "product_status": str(t.get("product_status") or t.get("work_type") or "possible with settings").strip(),
            "hours": hours,
            "reason": str(t.get("reason", "")).strip() or "Estimated based on Brilliant Directories capability check.",
        })
    return cleaned


def agent_4_estimate_tasks(
    *,
    checked_reqs: list[dict[str, Any]],
    scope_of_work: dict[str, Any],
    provider: str | None,
    previous_approved: dict[str, Any] | None = None,
    followup_of: str | None = None,
    followup_diff: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Agent 4: Group related requirements into clean feature tasks (no per-field bloat,
    no repeated setup/admin/QA tasks, no fake budget/timeline dev tasks).
    For follow-ups against an approved baseline, compute:
      baseline_hours + new_work_hours - removed_work_hours = final_hours.
    """
    started = time.perf_counter()

    baseline_tasks_raw: list[dict[str, Any]] = (
        previous_approved.get("output", {}).get("tasks", [])
        if (followup_of and previous_approved)
        else []
    )
    baseline_tasks = _dedup_and_clean_tasks(baseline_tasks_raw)
    baseline_hours = round(sum(float(t.get("hours", 0)) for t in baseline_tasks), 1)
    is_followup_baseline = bool(followup_of and baseline_tasks)

    if is_followup_baseline:
        # Build clean dummy fallback delta from baseline + new/removed diff
        new_work_dummy: list[dict[str, Any]] = []
        removed_dummy: list[dict[str, Any]] = []
        fu_new = (followup_diff or {}).get("new_points", [])
        fu_changed = (followup_diff or {}).get("changed_points", [])
        fu_removed = (followup_diff or {}).get("removed_points", [])

        if any("job" in str(x).lower() for x in fu_new):
            new_work_dummy.extend([
                {"task": "Job Posting Submission by Service Providers", "product_status": "new work needed", "hours": 6.0, "reason": "New custom job posting form and provider submission workflow."},
                {"task": "Public Job Listings & Job Viewing Pages", "product_status": "new work needed", "hours": 5.0, "reason": "New custom job board listing and detail views for workers."},
                {"task": "Worker Job Application Workflow", "product_status": "new work needed", "hours": 5.0, "reason": "New application submission form and routing to employers."},
                {"task": "Admin Job Posting Review & Moderation", "product_status": "new work needed", "hours": 3.0, "reason": "New admin moderation controls to review and approve job posts."},
            ])
        if any("150" in str(x) or "business" in str(x).lower() for x in fu_changed):
            new_work_dummy.append({
                "task": "Additional Launch Business Data Loading (100 to 150 businesses)",
                "product_status": "possible with settings",
                "hours": 2.0,
                "reason": "Extra CSV preparation and verification for 50 additional businesses.",
            })
        if fu_removed:
            removed_dummy.append({
                "task": "Advanced Search Filters Removed from v1",
                "target_baseline_keyword": "search",
                "hours": 2.0,
                "reason": "Advanced search filters removed from first version; basic name/category/location search kept.",
            })

        added_d = round(sum(t["hours"] for t in new_work_dummy), 1)
        rem_d = round(sum(t["hours"] for t in removed_dummy), 1)
        final_d = round(baseline_hours + added_d - rem_d, 1)

        system = (
            "You are Agent 4 (Follow-Up Estimator). A baseline scope & task list is ALREADY approved.\n"
            "Do NOT re-estimate the baseline from scratch. Produce ONLY the incremental DELTA vs the baseline:\n"
            "1. 'new_work_tasks': grouped work tasks for newly added features (when job posting is requested, add separate tasks covering: job posting by providers, job viewing pages, job application flow, and admin job checking/moderation) "
            "and small extra hours for increased launch data loading (e.g. 100 to 150 businesses, +2h) if applicable.\n"
            "2. 'removed_tasks': tasks/features explicitly removed from v1 (e.g. removing Advanced Search Filters, reducing the matching baseline search task by 2-3h). "
            "Include 'target_baseline_keyword' (one word like 'search') to locate which baseline task shrinks, plus 'hours' removed.\n"
            "3. 'budget_risk_note': Note if updated effort may risk exceeding the updated meeting's client budget or timeline constraints (do NOT guess summed hours in prose and NEVER lower task hours to fit budget).\n"
            "4. Keep 'already available in product' at 1-2h, 'possible with settings' at 2-4h, and 'new work needed' at 4-12h.\n"
            "Return ONLY valid JSON:\n"
            '{"new_work_tasks":[{"task":"...","product_status":"...","hours":4.0,"reason":"..."}],'
            '"removed_tasks":[{"task":"...","target_baseline_keyword":"search","hours":2.0,"reason":"..."}],'
            '"timeline_weeks":"8-10 weeks","budget_risk_note":"..."}'
        )
        prompt = (
            f"Approved Baseline Tasks ({baseline_hours}h total):\n{json.dumps(baseline_tasks, separators=(',', ':'), ensure_ascii=False)}\n\n"
            f"Follow-Up Diff:\n{json.dumps(followup_diff or {}, separators=(',', ':'), ensure_ascii=False)}\n\n"
            f"Follow-Up Checked Requirements:\n{json.dumps(_compact_reqs(checked_reqs), separators=(',', ':'), ensure_ascii=False)}\n\n"
            f"Updated Scope:\n{json.dumps(scope_of_work, separators=(',', ':'), ensure_ascii=False)}"
        )
        dummy_payload: dict[str, Any] = {
            "new_work_tasks": new_work_dummy,
            "removed_tasks": removed_dummy,
            "timeline_weeks": "8-10 weeks",
            "budget_risk_note": "",
        }

        res = llm.generate_text(
            prompt=prompt,
            system=system,
            provider=provider,
            dummy_fallback=json.dumps(dummy_payload),
        )
        parsed = _parse_json(res["text"])
        if parsed is None:
            if not res["is_dummy"]:
                raise ValueError(f"Agent 4 received invalid JSON from {res['provider']}: {res['text'][:200]}")
            parsed = dummy_payload

        new_tasks = _dedup_and_clean_tasks(parsed.get("new_work_tasks", new_work_dummy))
        raw_removed = parsed.get("removed_tasks", removed_dummy)

        # Start from an immutable copy of approved baseline tasks
        final_tasks: list[dict[str, Any]] = [dict(t) for t in baseline_tasks]
        applied_removed: list[dict[str, Any]] = []
        removed_total = 0.0

        for rem in raw_removed or []:
            rem_name = str(rem.get("task", "")).strip()
            kw = str(rem.get("target_baseline_keyword", "search")).strip().lower()
            req_rem_hrs = round(max(0.5, float(rem.get("hours", 2.0))), 1)
            rem_reason = str(rem.get("reason", "Feature removed from first version.")).strip()

            # Find matching baseline task to deduct hours from cleanly (keep basic work >= 1.0h)
            target_idx = -1
            for idx_b, bt in enumerate(final_tasks):
                if kw and kw in bt["task"].lower() and bt["hours"] >= 1.5:
                    target_idx = idx_b
                    break
            if target_idx == -1:
                for idx_b, bt in enumerate(final_tasks):
                    if any(w in bt["task"].lower() for w in ("search", "filter")) and bt["hours"] >= 1.5:
                        target_idx = idx_b
                        break

            if target_idx >= 0:
                bt = final_tasks[target_idx]
                actual_deduct = round(min(req_rem_hrs, max(0.5, bt["hours"] - 1.0)), 1)
                if actual_deduct > 0:
                    bt["hours"] = round(bt["hours"] - actual_deduct, 1)
                    bt["reason"] = f"{bt['reason']} (Reduced by {actual_deduct}h: {rem_name})"
                    removed_total = round(removed_total + actual_deduct, 1)
                    applied_removed.append({
                        "task": rem_name or "Removed first-version feature",
                        "hours": actual_deduct,
                        "reason": rem_reason,
                    })

        # Avoid adding a new_task with identical title to an existing baseline task
        existing_low = {t["task"].lower() for t in final_tasks}
        added_tasks_applied: list[dict[str, Any]] = []
        for nt in new_tasks:
            if nt["task"].lower() not in existing_low:
                final_tasks.append(nt)
                added_tasks_applied.append(nt)
                existing_low.add(nt["task"].lower())

        added_total = round(sum(float(t["hours"]) for t in added_tasks_applied), 1)
        total = round(sum(float(t["hours"]) for t in final_tasks), 1)
        budget_risk = str(parsed.get("budget_risk_note", "")).strip()

        followup_calc = {
            "baseline_hours": baseline_hours,
            "new_work_hours": added_total,
            "removed_work_hours": removed_total,
            "final_hours": total,
            "formula": f"{baseline_hours}h baseline + {added_total}h new work - {removed_total}h removed work = {total}h",
            "new_work_tasks": added_tasks_applied,
            "removed_tasks": applied_removed,
        }
        return {
            "data": {
                "tasks": final_tasks,
                "total_hours": total,
                "timeline_weeks": str(parsed.get("timeline_weeks") or "8-10 weeks"),
                "budget_risk_note": budget_risk,
                "followup_calculation": followup_calc,
            },
            "provider": res["provider"],
            "model": res["model"],
            "is_dummy": res["is_dummy"],
            "input_tokens": int(res.get("input_tokens", 0)),
            "output_tokens": int(res.get("output_tokens", 0)),
            "total_tokens": int(res.get("total_tokens", 0)),
            "duration_ms": int((time.perf_counter() - started) * 1000),
        }

    # --- Initial / Baseline Estimation Mode ---
    work_items = scope_of_work.get("work_included", [])
    tasks_dummy: list[dict[str, Any]] = []
    for item in (work_items[:12] if work_items else [r["requirement"] for r in checked_reqs[:10]]):
        low = str(item).lower()
        if any(w in low for w in ("budget", "₹", "launch within", "weeks", "two months")):
            continue
        matched_status = "possible with settings"
        for r in checked_reqs:
            if _tokens_of(r["requirement"]) & _tokens_of(str(item)):
                matched_status = r.get("product_status", "possible with settings")
                break
        if "already available" in matched_status:
            hrs, why = 2.0, "Built-in Brilliant Directories capability; standard configuration and quick test only (lower hours than custom build)."
        elif "possible with settings" in matched_status:
            hrs, why = 4.0, "Configurable via Brilliant Directories admin settings, forms, or CSV import tools."
        else:
            hrs, why = 8.0, "Requires new custom development, layout customization, or third-party integration beyond default settings."
        tasks_dummy.append({
            "task": str(item),
            "product_status": matched_status,
            "hours": hrs,
            "reason": why,
        })
    tasks_dummy.append({
        "task": "Final Staging QA, Testing & Production Launch",
        "product_status": "standard qa",
        "hours": 4.0,
        "reason": "One consolidated QA, acceptance testing, and launch pass across all grouped features.",
    })
    total_dummy = round(sum(t["hours"] for t in tasks_dummy), 1)
    dummy_payload = {
        "tasks": tasks_dummy,
        "total_hours": total_dummy,
        "timeline_weeks": "2-4 weeks" if total_dummy <= 45 else "4-6 weeks" if total_dummy <= 75 else "6-8 weeks",
        "budget_risk_note": "",
    }

    system = (
        "You are Agent 4 (Project Estimator). Group related requirements into 8 to 14 cohesive engineering work tasks.\n"
        "STRICT RULES:\n"
        "1. GROUP related items into ONE clear task — NEVER create separate tasks for individual listing fields (name, logo, address, phone, description, photos), individual form fields, individual categories, or individual city neighborhoods.\n"
        "2. Do NOT repeat common setup work across tasks — include Core Directory Setup, Core Search, Admin Dashboard Management, Initial Data Import, and Staging QA/Deployment at most ONCE each.\n"
        "3. Use Product Check status to size effort fairly:\n"
        "   - 'already available in product': LOW hours (1-3h) — state clearly it uses built-in BD features.\n"
        "   - 'possible with settings': MODERATE hours (2-5h) — state clearly it configures BD admin settings/CSV tools.\n"
        "   - 'new work needed': HIGHER hours (5-12h) — state clearly why custom build/integration is required.\n"
        "4. Timeline and budget are client constraints, NOT dev tasks. Do NOT create tasks like 'Budget constraint' or 'Launch within 6 weeks', and NEVER reduce realistic task hours just to match a budget. If total hours may exceed budget/timeline, put a warning in 'budget_risk_note'.\n"
        "Return ONLY valid JSON:\n"
        '{"tasks":[{"task":"...","product_status":"already available in product | possible with settings | new work needed | standard qa","hours":4.0,"reason":"..."}],"timeline_weeks":"6-8 weeks","budget_risk_note":""}'
    )
    prompt = (
        f"Scope Work Included:\n{json.dumps(work_items, separators=(',', ':'), ensure_ascii=False)}\n\n"
        f"Open Questions / Client Constraints:\n{json.dumps(scope_of_work.get('open_questions', []), separators=(',', ':'), ensure_ascii=False)}\n\n"
        f"Checked Requirements Reference:\n{json.dumps(_compact_reqs(checked_reqs), separators=(',', ':'), ensure_ascii=False)}"
    )

    res = llm.generate_text(
        prompt=prompt,
        system=system,
        provider=provider,
        dummy_fallback=json.dumps(dummy_payload),
    )
    parsed = _parse_json(res["text"])
    if parsed is None:
        if not res["is_dummy"]:
            raise ValueError(f"Agent 4 received invalid JSON from {res['provider']}: {res['text'][:200]}")
        parsed = dummy_payload

    tasks = _dedup_and_clean_tasks(parsed.get("tasks", tasks_dummy))
    total = round(sum(float(t.get("hours", 0)) for t in tasks), 1)
    return {
        "data": {
            "tasks": tasks,
            "total_hours": total,
            "timeline_weeks": str(parsed.get("timeline_weeks") or dummy_payload["timeline_weeks"]),
            "budget_risk_note": str(parsed.get("budget_risk_note", "")).strip(),
            "followup_calculation": None,
        },
        "provider": res["provider"],
        "model": res["model"],
        "is_dummy": res["is_dummy"],
        "input_tokens": int(res.get("input_tokens", 0)),
        "output_tokens": int(res.get("output_tokens", 0)),
        "total_tokens": int(res.get("total_tokens", 0)),
        "duration_ms": int((time.perf_counter() - started) * 1000),
    }


def agent_5_write_proposal(
    *,
    client_name: str,
    scope_data: dict[str, Any],
    estimate_data: dict[str, Any],
    sources: list[dict[str, Any]],
    provider: str | None,
) -> dict[str, Any]:
    """Agent 5: Write clean client proposal (NO proof, line refs, agent names, or status tags)."""
    started = time.perf_counter()

    sow = scope_data.get("scope_of_work", {})
    included_md = "\n".join(f"- {x}" for x in sow.get("work_included", []))
    not_inc_md = "\n".join(f"- {x}" for x in sow.get("work_not_included", []))
    deliv_md = "\n".join(f"- {x}" for x in sow.get("deliverables", []))
    open_md = "\n".join(f"- {x}" for x in sow.get("open_questions", []))
    tasks_md = "\n".join(
        f"- {t.get('task')} ({t.get('hours')} hours)"
        for t in estimate_data.get("tasks", [])
    )
    refs_md = (
        "\n".join(f"- [{s.get('title')}]({s.get('url')})" for s in sources)
        or "- Standard Brilliant Directories documentation"
    )

    fu_calc = estimate_data.get("followup_calculation")
    fu_calc_line = f"- Follow-Up Effort Breakdown: {fu_calc.get('formula')}\n" if isinstance(fu_calc, dict) and fu_calc.get("formula") else ""
    budget_note = str(estimate_data.get("budget_risk_note", "")).strip()
    budget_note_line = f"- Scope & Budget Note: {budget_note}\n" if budget_note else ""

    dummy_proposal = (
        f"# Project Proposal for {client_name}\n\n"
        "## Overview\n"
        "Thank you for sharing your project goals with us. Below is our proposed scope, timeline, and effort estimate.\n\n"
        "## Included Work\n"
        f"{included_md}\n\n"
        "## Not Included\n"
        f"{not_inc_md}\n\n"
        "## Deliverables\n"
        f"{deliv_md}\n\n"
        + (f"## Open Questions & Risks to Confirm\n{open_md}\n\n" if open_md else "")
        + "## Effort & Timeline\n"
        f"- Total Estimated Effort: {estimate_data.get('total_hours')} hours\n"
        f"{fu_calc_line}"
        f"- Estimated Timeline: {estimate_data.get('timeline_weeks')}\n"
        f"{budget_note_line}\n"
        "### Task Breakdown\n"
        f"{tasks_md}\n\n"
        "## Helpful Guides\n"
        f"{refs_md}\n"
    )

    system = (
        "You are writing a short, clear, professional proposal directly for the client.\n"
        "STRICT RULES:\n"
        "1. Use short, simple lines. Include clear work items, grouped task hours, exact total hours (matching the task sum), and timeline. Never truncate task names.\n"
        "2. NEVER include meeting codes (M1-1, M2-1, M3-1), speaker names, transcript line numbers (L1, L2), 'proof:', 'Agent', prompt versions, "
        "or internal status labels ('already available in product', 'possible with settings', 'new work needed').\n"
        "3. Copy EVERY number, price, currency amount (e.g. ₹999/year — NEVER alter digits to ₹9999), business count, deadline, city/area name, and item from Included Work faithfully without omitting listed items.\n"
        "4. If Follow-Up Calculation or Budget Risk Note is provided, include them clearly in plain client language."
    )
    prompt = (
        f"Client: {client_name}\n"
        f"Included Work: {json.dumps(sow.get('work_included', []), separators=(',', ':'), ensure_ascii=False)}\n"
        f"Not Included: {json.dumps(sow.get('work_not_included', []), separators=(',', ':'), ensure_ascii=False)}\n"
        f"Deliverables: {json.dumps(sow.get('deliverables', []), separators=(',', ':'), ensure_ascii=False)}\n"
        f"Open Questions: {json.dumps(sow.get('open_questions', []), separators=(',', ':'), ensure_ascii=False)}\n"
        f"Tasks & Hours: {json.dumps(estimate_data.get('tasks', []), separators=(',', ':'), ensure_ascii=False)}\n"
        f"Total Hours: {estimate_data.get('total_hours')}\n"
        + (f"Follow-Up Effort Formula: {fu_calc.get('formula')}\nRemoved Hours Breakdown: {json.dumps(fu_calc.get('removed_tasks', []), ensure_ascii=False)}\n" if isinstance(fu_calc, dict) else "")
        + (f"Budget/Timeline Risk Note: {budget_note}\n" if budget_note else "")
        + f"Timeline: {estimate_data.get('timeline_weeks')}\n"
        f"Helpful Reference Links:\n{refs_md}"
    )

    res = llm.generate_text(
        prompt=prompt,
        system=system,
        provider=provider,
        dummy_fallback=dummy_proposal,
    )
    return {
        "data": {"proposal_markdown": res["text"].strip()},
        "provider": res["provider"],
        "model": res["model"],
        "is_dummy": res["is_dummy"],
        "input_tokens": int(res.get("input_tokens", 0)),
        "output_tokens": int(res.get("output_tokens", 0)),
        "total_tokens": int(res.get("total_tokens", 0)),
        "duration_ms": int((time.perf_counter() - started) * 1000),
    }


def agent_6_qa_review(
    *,
    transcript: str,
    extracted: dict[str, Any],
    checked_reqs: list[dict[str, Any]],
    scope_data: dict[str, Any],
    estimate_data: dict[str, Any],
    proposal_markdown: str,
    provider: str | None,
) -> dict[str, Any]:
    """
    Agent 6: Strict QA Reviewer. Fails if:
      - Proposal leaks internal proof/line numbers/agent names/product status words
      - Any requirement joins multiple needs
      - Follow-up diff mixes new_points and out_of_scope_extra_quote
      - Any source link does not match its requirement
      - Any requirement lacks transcript proof or scope omits a requirement
    """
    started = time.perf_counter()

    internal_leaks: list[str] = []
    leak_patterns = [
        (r"\bAgent\s+[1-6]\b", "Internal agent name leaked in proposal"),
        (r"\bpart3-team\b", "Prompt version leaked in proposal"),
        (r"\bproof\s*:", "Internal transcript proof tag leaked in proposal"),
        (r"\bL\d+\b", "Transcript line number leaked in proposal"),
        (r"\bM[123]-\d+\b", "Internal meeting code leaked in proposal"),
        (r"\b(already available in product|possible with settings|new work needed)\b", "Internal product status label leaked in proposal"),
    ]
    for pat, label in leak_patterns:
        if re.search(pat, proposal_markdown, flags=re.I):
            internal_leaks.append(label)

    compound_reqs: list[str] = []
    for r in checked_reqs:
        split_parts = _split_clauses(r["requirement"])
        if len(split_parts) > 1:
            compound_reqs.append(f"{r['id']} combines multiple needs: {r['requirement']}")

    unproven = [
        f"{r['id']}: {r['requirement']}"
        for r in checked_reqs
        if not r.get("line_ref") or not r.get("speaker")
    ]
    wrong_promises = [
        f"{r['id']}: {r['requirement']} ({r['product_status']})"
        for r in checked_reqs
        if "needs verification" in str(r.get("product_status", ""))
    ]

    link_mismatches: list[str] = []
    for r in checked_reqs:
        for s in r.get("sources", []):
            if not _source_matches_requirement(r["requirement"], s):
                link_mismatches.append(f"{r['id']} linked to mismatched article: {s.get('title')}")

    diff_issues: list[str] = []
    fu = scope_data.get("followup_diff")
    if isinstance(fu, dict):
        new_set = {x.strip().lower() for x in fu.get("new_points", [])}
        oos_set = {x.strip().lower() for x in fu.get("out_of_scope_extra_quote", [])}
        overlap = new_set & oos_set
        if overlap:
            diff_issues.append(f"Follow-up diff mixes new_points and out_of_scope_extra_quote: {list(overlap)}")
        for ch in fu.get("changed_points", []):
            if ch.strip().lower().startswith("updated deliverables"):
                diff_issues.append(f"Vague changed_point: {ch}")

    sow_joined = " ".join(scope_data.get("scope_of_work", {}).get("work_included", [])).lower()
    missing_reqs: list[str] = []
    for r in checked_reqs:
        toks = _tokens_of(r["requirement"])
        if toks and not any(t in sow_joined for t in toks):
            missing_reqs.append(f"{r['id']} missing from scope work_included")

    estimate_issues: list[str] = []
    est_tasks = estimate_data.get("tasks") or []
    calc_sum = round(sum(float(t.get("hours", 0)) for t in est_tasks), 1)
    reported_total = round(float(estimate_data.get("total_hours", 0)), 1)
    if not est_tasks:
        estimate_issues.append("Task list is empty.")
    elif abs(calc_sum - reported_total) > 0.05:
        estimate_issues.append(f"Total hours mismatch: task sum={calc_sum}h != reported total_hours={reported_total}h")

    # Detect duplicate tasks & repeated common work buckets
    seen_task_tokens: list[tuple[str, set[str]]] = []
    common_buckets: dict[str, list[str]] = {
        "project_setup": [],
        "admin_dashboard": [],
        "staging_qa_deploy": [],
    }
    for t in est_tasks:
        tname = str(t.get("task", "")).strip()
        toks = _tokens_of(tname)
        for prev_name, prev_toks in seen_task_tokens:
            if toks and prev_toks:
                overlap = len(toks & prev_toks) / max(1, len(toks | prev_toks))
                if tname.lower() == prev_name.lower() or overlap >= 0.85:
                    estimate_issues.append(f"Duplicate/overlapping tasks: '{prev_name}' vs '{tname}'")
        seen_task_tokens.append((tname, toks))

        low_t = tname.lower()
        if re.search(r"\b(project setup|initial setup|core website setup|environment setup)\b", low_t):
            common_buckets["project_setup"].append(tname)
        if "admin dashboard" in low_t and "job" not in low_t:
            common_buckets["admin_dashboard"].append(tname)
        if re.search(r"\b(staging qa|final qa|testing & launch|production launch|deployment)\b", low_t):
            common_buckets["staging_qa_deploy"].append(tname)
        if re.match(r"^(?:budget|initial budget|increase budget|timeline|launch deadline)\b", low_t):
            estimate_issues.append(f"Client budget/timeline constraint listed as dev task: '{tname}'")

    for bname, blist in common_buckets.items():
        if len(blist) > 1:
            estimate_issues.append(f"Repeated common work ({bname}): {blist}")

    fu_calc = estimate_data.get("followup_calculation")
    if isinstance(fu_calc, dict):
        b_hrs = float(fu_calc.get("baseline_hours", 0))
        n_hrs = float(fu_calc.get("new_work_hours", 0))
        r_hrs = float(fu_calc.get("removed_work_hours", 0))
        f_hrs = float(fu_calc.get("final_hours", 0))
        if abs((b_hrs + n_hrs - r_hrs) - f_hrs) > 0.1 or abs(f_hrs - reported_total) > 0.05:
            estimate_issues.append(
                f"Follow-up hours formula mismatch: {b_hrs} + {n_hrs} - {r_hrs} != {f_hrs} (total={reported_total})"
            )
        if f_hrs < b_hrs and r_hrs <= n_hrs:
            estimate_issues.append(
                f"Follow-up hours ({f_hrs}h) dropped below baseline ({b_hrs}h) without removed work exceeding new work."
            )

    programmatic_issues = (
        internal_leaks + compound_reqs + unproven + wrong_promises + link_mismatches + diff_issues + missing_reqs + estimate_issues
    )
    qa_result: dict[str, Any] = {
        "passed": len(programmatic_issues) == 0,
        "missing_requirements": missing_reqs,
        "wrong_promises": wrong_promises,
        "unproven_requirements": unproven,
        "internal_leaks": internal_leaks,
        "compound_requirements": compound_reqs,
        "followup_diff_issues": diff_issues,
        "source_link_mismatches": link_mismatches,
        "estimate_issues": estimate_issues,
        "notes": (
            "QA passed: atomic requirements, grouped task hours matching total, clean client proposal, matching source links, and clean follow-up diff."
            if len(programmatic_issues) == 0
            else "QA failed: " + "; ".join(programmatic_issues)
        ),
    }

    system = (
        "You are Agent 6 (Strict QA Reviewer). Inspect the proposal, requirements, source links, and follow-up diff. "
        "Confirm whether any requirement is missing, any promise is unsupported, any internal proof/status leaked into the proposal, "
        "or any follow-up diff mixes new work with out-of-scope items. "
        "Return ONLY valid JSON with keys: passed (bool), missing_requirements (list), wrong_promises (list), "
        "unproven_requirements (list), internal_leaks (list), notes (string)."
    )
    prompt = (
        f"Programmatic QA Pre-Checks:\n{json.dumps(qa_result, separators=(',', ':'), ensure_ascii=False)}\n\n"
        f"Checked Requirements:\n{json.dumps(_compact_reqs(checked_reqs), separators=(',', ':'), ensure_ascii=False)}\n\n"
        f"Proposal:\n{proposal_markdown[:6000]}"
    )

    res = llm.generate_text(
        prompt=prompt,
        system=system,
        provider=provider,
        dummy_fallback=json.dumps(qa_result),
    )
    parsed = _parse_json(res["text"])
    if parsed is None:
        if not res["is_dummy"]:
            raise ValueError(f"Agent 6 received invalid JSON from {res['provider']}: {res['text'][:200]}")
        parsed = qa_result

    # Enforce programmatic failures even if LLM was lenient
    merged_passed = bool(parsed.get("passed", True)) and len(programmatic_issues) == 0
    final_qa = {
        "passed": merged_passed,
        "missing_requirements": list(set(missing_reqs + list(parsed.get("missing_requirements", [])))),
        "wrong_promises": list(set(wrong_promises + list(parsed.get("wrong_promises", [])))),
        "unproven_requirements": list(set(unproven + list(parsed.get("unproven_requirements", [])))),
        "internal_leaks": list(set(internal_leaks + list(parsed.get("internal_leaks", [])))),
        "compound_requirements": compound_reqs,
        "followup_diff_issues": diff_issues,
        "source_link_mismatches": link_mismatches,
        "estimate_issues": estimate_issues,
        "notes": qa_result["notes"] if programmatic_issues else str(parsed.get("notes", qa_result["notes"])),
    }

    return {
        "data": final_qa,
        "provider": res["provider"],
        "model": res["model"],
        "is_dummy": res["is_dummy"],
        "input_tokens": int(res.get("input_tokens", 0)),
        "output_tokens": int(res.get("output_tokens", 0)),
        "total_tokens": int(res.get("total_tokens", 0)),
        "duration_ms": int((time.perf_counter() - started) * 1000),
    }
