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
    # Split on ';', ', and ', ' and also ', ', also ', ', plus ', or ' plus '
    raw_clauses = re.split(r"\s*;\s*|\s*,\s*and\s+|\s+and\s+also\s+|\s*,\s*also\s+|\s*,\s*plus\s+|\s+plus\s+", cleaned, flags=re.I)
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
        "2. Every item MUST include speaker and exact line_ref (e.g. L3).\n"
        "3. Put out-of-scope / separate-quote items ONLY in out_of_scope, NOT in requirements.\n"
        "4. Put dropped/cancelled items in removed_items.\n"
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

    with httpx.Client(timeout=35.0) as client:
        for req in requirements:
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
        "out_of_scope_extra_quote": out_of_scope_extra,
    }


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
        "   - changed_points: exact items modified (state both old and new behavior, NEVER vague 'updated deliverables')\n"
        "   - new_points: ONLY newly added in-scope items\n"
        "   - removed_points: items dropped from old approved scope\n"
        "   - out_of_scope_extra_quote: ONLY out-of-scope / phase-2 items needing a separate quote (never duplicate items from new_points)\n"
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
        '    "out_of_scope_extra_quote": ["..."]\n'
        "  }\n"
        "}"
    )

    prompt = (
        f"Client: {client_name}\n"
        f"Follow-Up Of: {followup_of or 'None'}\n"
        f"Checked Requirements:\n{json.dumps(checked_reqs, indent=2)}\n\n"
        f"Open Questions / Assumptions / Out-of-Scope / Removed:\n{json.dumps(extracted, indent=2)}\n\n"
        + (
            f"Old Approved Requirements ({followup_of}):\n{json.dumps(prev_reqs, indent=2)}\n"
            f"Old Approved Scope ({followup_of}):\n{json.dumps(prev_scope, indent=2)}"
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


def agent_4_estimate_tasks(
    *,
    checked_reqs: list[dict[str, Any]],
    scope_of_work: dict[str, Any],
    provider: str | None,
) -> dict[str, Any]:
    """Agent 4: Build complete, non-truncated task list with hours & clear reasons."""
    started = time.perf_counter()

    tasks_dummy: list[dict[str, Any]] = []
    for r in checked_reqs:
        st = r.get("product_status", "")
        if "already available" in st:
            hrs = 1.5
            why = "Built-in Brilliant Directories feature; activation and quick test only."
        elif "possible with settings" in st:
            hrs = 3.0
            why = "Configured via Brilliant Directories admin settings or built-in CSV import tool."
        else:
            hrs = 8.0
            why = "New custom development or external API/webhook integration required."
        tasks_dummy.append({
            "task": r["requirement"],
            "product_status": st,
            "hours": hrs,
            "reason": why,
        })
    tasks_dummy.append({
        "task": "Staging QA & Client Walkthrough",
        "product_status": "standard qa",
        "hours": 2.0,
        "reason": "Verify all acceptance points with the client before launch.",
    })
    total_dummy = round(sum(t["hours"] for t in tasks_dummy), 1)

    dummy_payload = {
        "tasks": tasks_dummy,
        "total_hours": total_dummy,
        "timeline_weeks": "1 week" if total_dummy <= 10 else "1-2 weeks" if total_dummy <= 20 else "2-4 weeks",
    }

    system = (
        "You are Agent 4 (Estimator). Create one clear task per scope requirement (full task name, NEVER truncate). "
        "RULE: Keep 'already available in product' at LOW hours (1-2h), 'possible with settings' at 2-4h, "
        "and 'new work needed' at HIGHER hours (6-16h). "
        "Return ONLY valid JSON:\n"
        '{"tasks": [{"task": "...", "product_status": "...", "hours": 2.0, "reason": "..."}], "total_hours": 10.0, "timeline_weeks": "1-2 weeks"}'
    )
    prompt = f"Checked Requirements:\n{json.dumps(checked_reqs, indent=2)}\n\nScope:\n{json.dumps(scope_of_work, indent=2)}"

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

    tasks = parsed.get("tasks", tasks_dummy)
    total = round(sum(float(t.get("hours", 0)) for t in tasks), 1)
    return {
        "data": {
            "tasks": tasks,
            "total_hours": total,
            "timeline_weeks": parsed.get("timeline_weeks", dummy_payload["timeline_weeks"]),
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
        + (f"## Open Questions to Confirm\n{open_md}\n\n" if open_md else "")
        + "## Effort & Timeline\n"
        f"- Total Estimated Effort: {estimate_data.get('total_hours')} hours\n"
        f"- Estimated Timeline: {estimate_data.get('timeline_weeks')}\n\n"
        "### Task Breakdown\n"
        f"{tasks_md}\n\n"
        "## Helpful Guides\n"
        f"{refs_md}\n"
    )

    system = (
        "You are writing a short, clear, professional proposal directly for the client.\n"
        "STRICT RULES:\n"
        "1. Use short, simple lines. Include clear work items, total hours, and timeline. Never truncate task names.\n"
        "2. NEVER include speaker names, transcript line numbers (L1, L2), 'proof:', 'Agent', prompt versions, "
        "or internal status labels ('already available in product', 'possible with settings', 'new work needed')."
    )
    prompt = (
        f"Client: {client_name}\n"
        f"Included Work: {json.dumps(sow.get('work_included', []))}\n"
        f"Not Included: {json.dumps(sow.get('work_not_included', []))}\n"
        f"Deliverables: {json.dumps(sow.get('deliverables', []))}\n"
        f"Open Questions: {json.dumps(sow.get('open_questions', []))}\n"
        f"Tasks & Hours: {json.dumps(estimate_data.get('tasks', []))}\n"
        f"Total Hours: {estimate_data.get('total_hours')}\n"
        f"Timeline: {estimate_data.get('timeline_weeks')}\n"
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

    programmatic_issues = (
        internal_leaks + compound_reqs + unproven + wrong_promises + link_mismatches + diff_issues + missing_reqs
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
        "notes": (
            "QA passed: atomic requirements, clean client proposal, matching source links, and clean follow-up diff."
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
        f"Programmatic QA Pre-Checks:\n{json.dumps(qa_result, indent=2)}\n\n"
        f"Checked Requirements:\n{json.dumps(checked_reqs, indent=2)}\n\n"
        f"Proposal:\n{proposal_markdown[:2500]}"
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
