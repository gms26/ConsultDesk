"""
Part 3: Meeting to Scope (Python + FastAPI)
6-Agent Pipeline:
  Agent 1: Extract requirements (speaker + line proof), open questions, assumptions, out of scope
  Agent 2: Check each requirement via Part 1 /ask API (no search code in Part 3)
  Agent 3: Write Scope of Work (+ Follow-Up diff vs old approved scope)
  Agent 4: Task list & hours (low hours for built-in BD, higher for new work)
  Agent 5: Clean client proposal (no internal agent/prompt text)
  Agent 6: QA review (missing requirements, wrong promises, unproven items)
All runs stay in DRAFT until human approves, edits, or rejects.
"""

from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
from typing import Any
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from dotenv import load_dotenv

import agents
import db
import llm

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

PART1_URL: str = os.getenv("PART1_URL", "http://localhost:8001").rstrip("/")
BASE_DIR: Path = Path(__file__).resolve().parent
TRANSCRIPTS_PATH: Path = BASE_DIR / "data" / "transcripts.json"
PAGE_HTML_PATH: Path = BASE_DIR / "page.html"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    yield


app = FastAPI(
    title="ConsultDesk Part 3 - Meeting to Scope",
    description="6-Agent Meeting to Scope pipeline with Part 1 /ask verification, SQLite handoffs, and human approval.",
    version="3.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class ScopeRequest(BaseModel):
    transcript: str
    client_name: str = "Client"
    provider: str | None = None
    meeting_id: str | None = None
    followup_of: str | None = None


class HumanActionRequest(BaseModel):
    action: str  # "approve" | "edit" | "reject"
    edited_proposal: str = ""
    human_notes: str = ""


def _load_transcripts_file() -> list[dict[str, Any]]:
    if not TRANSCRIPTS_PATH.exists():
        return []
    try:
        data = json.loads(TRANSCRIPTS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


@app.get("/", response_class=HTMLResponse)
@app.get("/ui", response_class=HTMLResponse)
def meeting_to_scope_page() -> str:
    return PAGE_HTML_PATH.read_text(encoding="utf-8")


@app.get("/health")
def health() -> dict[str, Any]:
    db.init_db()
    return {
        "status": "ok",
        "part": "Part 3 - Meeting to Scope",
        "tech": "Python / FastAPI",
        "part1_url": PART1_URL,
        "providers": llm.get_provider_status(),
    }


@app.get("/transcripts")
def get_transcripts() -> dict[str, Any]:
    return {
        "transcripts": _load_transcripts_file(),
        "runs": db.list_runs(limit=25),
    }


@app.get("/runs")
def list_runs() -> dict[str, Any]:
    return {"runs": db.list_runs(limit=30)}


@app.get("/runs/{run_id}")
def get_run_detail(run_id: int) -> dict[str, Any]:
    run = db.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    return run


@app.post("/runs/{run_id}/action")
def human_action(run_id: int, req: HumanActionRequest) -> dict[str, Any]:
    action = req.action.strip().lower()
    if action not in {"approve", "edit", "reject"}:
        raise HTTPException(status_code=400, detail="action must be 'approve', 'edit', or 'reject'.")
    if action == "edit" and not req.edited_proposal.strip():
        raise HTTPException(status_code=400, detail="edited_proposal cannot be empty when action is 'edit'.")

    updated = db.apply_human_action(
        run_id,
        action=action,
        edited_proposal=req.edited_proposal.strip(),
        human_notes=req.human_notes.strip(),
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Run not found")
    return updated


@app.post("/generate")
def generate_scope(req: ScopeRequest) -> dict[str, Any]:
    transcript: str = req.transcript.strip()
    if not transcript:
        raise HTTPException(status_code=400, detail="Meeting transcript cannot be empty.")

    meeting_id: str = (req.meeting_id or f"meeting-{int(__import__('time').time())}").strip()
    followup_id: str = (req.followup_of or "").strip()
    chosen_provider: str = (req.provider or llm.get_provider_status()["default_provider"]).strip().lower()

    run_id: int = db.create_run(
        meeting_id=meeting_id,
        client_name=req.client_name,
        followup_of=followup_id,
        transcript=transcript,
        provider=chosen_provider,
        model="pending",
        prompt_version=agents.PROMPT_VERSION,
    )

    parts: list[str] = agents.split_transcript(transcript)

    def _fail_run(step_num: int, agent_name: str, err_msg: str, partial_output: dict[str, Any]) -> dict[str, Any]:
        db.log_agent_step(
            run_id=run_id,
            meeting_id=meeting_id,
            step_order=step_num,
            agent_name=agent_name,
            provider=chosen_provider,
            model_name="error",
            prompt_version=agents.PROMPT_VERSION,
            input_summary=f"Failed during {agent_name}",
            output={"error": err_msg},
            duration_ms=0,
            status="error",
        )
        db.update_run_output(
            run_id,
            output=partial_output,
            provider=chosen_provider,
            model="error",
            error_message=err_msg,
        )
        run_data = db.get_run(run_id) or {}
        return {
            "ok": False,
            "error_message": err_msg,
            "run_id": run_id,
            "meeting_id": meeting_id,
            "status": "draft",
            "client_name": req.client_name,
            "is_followup": bool(followup_id),
            "followup_of": followup_id or None,
            "parts_count": len(parts),
            "summary": partial_output.get("summary", ""),
            "scope_items": [],
            "time_estimate": {"total_hours": 0, "timeline_weeks": "Pending", "breakdown": []},
            "proposal_markdown": "",
            "sources": partial_output.get("sources", []),
            "requirements": partial_output.get("requirements", []),
            "scope_of_work": partial_output.get("scope_of_work", {}),
            "tasks": [],
            "qa_review": None,
            "followup_diff": None,
            "agent_handoffs": run_data.get("agent_handoffs", []),
            "provider": chosen_provider,
            "model": "error",
            "is_dummy": False,
        }

    # --- Agent 1: Extract Requirements ---
    try:
        res1 = agents.agent_1_extract_requirements(parts=parts, provider=req.provider)
    except Exception as exc:
        return _fail_run(1, "Agent 1: Extract Requirements", str(exc), {})

    extracted: dict[str, Any] = res1["data"]
    db.log_agent_step(
        run_id=run_id,
        meeting_id=meeting_id,
        step_order=1,
        agent_name="Agent 1: Extract Requirements",
        provider=res1["provider"],
        model_name=res1["model"],
        prompt_version=agents.PROMPT_VERSION,
        input_summary=f"Split transcript into {len(parts)} part(s), {len(transcript)} chars",
        output=extracted,
        duration_ms=res1["duration_ms"],
    )

    # --- Agent 2: Check each requirement with Part 1 /ask API ---
    res2 = agents.agent_2_check_part1(
        requirements=extracted["requirements"],
        part1_url=PART1_URL,
        provider=req.provider,
    )
    checked_data: dict[str, Any] = res2["data"]
    checked_reqs: list[dict[str, Any]] = checked_data["checked_requirements"]
    sources: list[dict[str, Any]] = checked_data["sources"]

    db.log_agent_step(
        run_id=run_id,
        meeting_id=meeting_id,
        step_order=2,
        agent_name="Agent 2: Check Part 1 API",
        provider=res2["provider"],
        model_name=res2["model"],
        prompt_version=agents.PROMPT_VERSION,
        input_summary=f"Checked {len(checked_reqs)} requirements against {PART1_URL}/ask",
        output={"part1_reachable": checked_data["part1_reachable"], "checked": checked_reqs},
        duration_ms=res2["duration_ms"],
        status="ok" if checked_data["part1_reachable"] else "error",
    )

    # Rule 12: If Part 1 is down/errored, stop cleanly, save draft, show clear error, never invent facts!
    if not checked_data["part1_reachable"]:
        err_msg = f"{checked_data['part1_error']}. Saved as DRAFT without inventing product facts."
        db.update_run_output(
            run_id,
            output={"requirements": checked_reqs, "sources": sources},
            provider=res1["provider"],
            model=res1["model"],
            error_message=err_msg,
        )
        run_data = db.get_run(run_id) or {}
        return {
            "ok": False,
            "error_message": err_msg,
            "run_id": run_id,
            "meeting_id": meeting_id,
            "status": "draft",
            "client_name": req.client_name,
            "is_followup": bool(followup_id),
            "followup_of": followup_id or None,
            "parts_count": len(parts),
            "part1_reachable": False,
            "summary": "Part 1 Knowledge Brain unavailable — saved extracted requirements as draft.",
            "scope_items": [],
            "time_estimate": {"total_hours": 0, "timeline_weeks": "Pending", "breakdown": []},
            "proposal_markdown": "",
            "sources": [],
            "requirements": checked_reqs,
            "scope_of_work": {},
            "tasks": [],
            "qa_review": None,
            "followup_diff": None,
            "agent_handoffs": run_data.get("agent_handoffs", []),
            "provider": res1["provider"],
            "model": res1["model"],
            "is_dummy": res1["is_dummy"],
        }

    # --- Load old APPROVED scope if follow-up meeting (never silently mutate old scope!) ---
    previous_approved: dict[str, Any] | None = None
    followup_warning: str = ""
    if followup_id:
        previous_approved = db.get_approved_scope_for_meeting(followup_id)
        if not previous_approved:
            followup_warning = (
                f"Note: No human-approved scope found yet for '{followup_id}'. "
                "Approve Meeting 1 first for an official baseline comparison."
            )

    # --- Agent 3: Write Scope of Work (+ Follow-up diff) ---
    try:
        res3 = agents.agent_3_write_scope(
            client_name=req.client_name,
            extracted=extracted,
            checked_reqs=checked_reqs,
            previous_approved=previous_approved,
            followup_of=followup_id or None,
            provider=req.provider,
        )
    except Exception as exc:
        return _fail_run(3, "Agent 3: Write Scope", str(exc), {"requirements": checked_reqs, "sources": sources})

    scope_data: dict[str, Any] = res3["data"]
    db.log_agent_step(
        run_id=run_id,
        meeting_id=meeting_id,
        step_order=3,
        agent_name="Agent 3: Write Scope of Work",
        provider=res3["provider"],
        model_name=res3["model"],
        prompt_version=agents.PROMPT_VERSION,
        input_summary=f"{len(checked_reqs)} checked requirements; follow-up={followup_id or 'None'}",
        output=scope_data,
        duration_ms=res3["duration_ms"],
    )

    # --- Agent 4: Task List & Hours ---
    try:
        res4 = agents.agent_4_estimate_tasks(
            checked_reqs=checked_reqs,
            scope_of_work=scope_data.get("scope_of_work", {}),
            provider=req.provider,
            previous_approved=previous_approved,
            followup_of=followup_id or None,
            followup_diff=scope_data.get("followup_diff"),
        )
    except Exception as exc:
        return _fail_run(4, "Agent 4: Estimate Tasks", str(exc), {"requirements": checked_reqs, "scope_of_work": scope_data.get("scope_of_work", {}), "sources": sources})

    estimate_data: dict[str, Any] = res4["data"]
    budget_risk_note = str(estimate_data.get("budget_risk_note", "")).strip()
    if budget_risk_note:
        sow_open = scope_data.setdefault("scope_of_work", {}).setdefault("open_questions", [])
        if budget_risk_note not in sow_open:
            sow_open.append(f"Budget / Timeline Risk: {budget_risk_note}")
    db.log_agent_step(
        run_id=run_id,
        meeting_id=meeting_id,
        step_order=4,
        agent_name="Agent 4: Estimate Tasks & Hours",
        provider=res4["provider"],
        model_name=res4["model"],
        prompt_version=agents.PROMPT_VERSION,
        input_summary=f"Estimated {len(checked_reqs)} verified requirements",
        output=estimate_data,
        duration_ms=res4["duration_ms"],
    )

    # --- Agent 5: Clean Client Proposal ---
    try:
        res5 = agents.agent_5_write_proposal(
            client_name=req.client_name,
            scope_data=scope_data,
            estimate_data=estimate_data,
            sources=sources,
            provider=req.provider,
        )
    except Exception as exc:
        return _fail_run(5, "Agent 5: Write Proposal", str(exc), {"requirements": checked_reqs, "scope_of_work": scope_data.get("scope_of_work", {}), "tasks": estimate_data.get("tasks", []), "sources": sources})

    proposal_markdown: str = str(res5["data"].get("proposal_markdown", ""))
    db.log_agent_step(
        run_id=run_id,
        meeting_id=meeting_id,
        step_order=5,
        agent_name="Agent 5: Write Client Proposal",
        provider=res5["provider"],
        model_name=res5["model"],
        prompt_version=agents.PROMPT_VERSION,
        input_summary=f"Total hours={estimate_data.get('total_hours')}h",
        output={"proposal_length": len(proposal_markdown)},
        duration_ms=res5["duration_ms"],
    )

    # --- Agent 6: QA Check ---
    try:
        res6 = agents.agent_6_qa_review(
            transcript=transcript,
            extracted=extracted,
            checked_reqs=checked_reqs,
            scope_data=scope_data,
            estimate_data=estimate_data,
            proposal_markdown=proposal_markdown,
            provider=req.provider,
        )
    except Exception as exc:
        return _fail_run(6, "Agent 6: QA Review", str(exc), {"requirements": checked_reqs, "scope_of_work": scope_data.get("scope_of_work", {}), "tasks": estimate_data.get("tasks", []), "proposal_markdown": proposal_markdown, "sources": sources})

    qa_data: dict[str, Any] = res6["data"]
    db.log_agent_step(
        run_id=run_id,
        meeting_id=meeting_id,
        step_order=6,
        agent_name="Agent 6: QA Check",
        provider=res6["provider"],
        model_name=res6["model"],
        prompt_version=agents.PROMPT_VERSION,
        input_summary="Checked transcript proof, Part 1 alignment, and proposal",
        output=qa_data,
        duration_ms=res6["duration_ms"],
    )

    # Build final DRAFT output (must wait for human approval!)
    sow: dict[str, Any] = scope_data.get("scope_of_work", {})
    tasks: list[dict[str, Any]] = estimate_data.get("tasks", [])
    total_hours: float = float(estimate_data.get("total_hours", 0))

    final_output: dict[str, Any] = {
        "summary": scope_data.get("summary", ""),
        "requirements": checked_reqs,
        "scope_of_work": sow,
        "tasks": tasks,
        "time_estimate": {
            "total_hours": total_hours,
            "timeline_weeks": estimate_data.get("timeline_weeks", "TBD"),
            "budget_risk_note": budget_risk_note,
            "followup_calculation": estimate_data.get("followup_calculation"),
            "breakdown": [
                {"phase": t.get("task", ""), "hours": t.get("hours", 0), "notes": t.get("reason", "")}
                for t in tasks
            ],
        },
        "proposal_markdown": proposal_markdown,
        "qa_review": qa_data,
        "followup_diff": scope_data.get("followup_diff"),
        "sources": sources,
    }

    db.update_run_output(
        run_id,
        output=final_output,
        provider=res5["provider"],
        model=res5["model"],
        error_message=followup_warning,
    )
    saved_run = db.get_run(run_id) or {}

    total_duration_ms: int = sum(
        int(r.get("duration_ms", 0)) for r in (res1, res2, res3, res4, res5, res6)
    )
    total_input_tokens: int = sum(
        int(r.get("input_tokens", 0)) for r in (res1, res2, res3, res4, res5, res6)
    )
    total_output_tokens: int = sum(
        int(r.get("output_tokens", 0)) for r in (res1, res2, res3, res4, res5, res6)
    )

    return {
        "ok": True,
        "error_message": followup_warning,
        "run_id": run_id,
        "meeting_id": meeting_id,
        "status": "draft",
        "client_name": req.client_name,
        "is_followup": bool(followup_id),
        "followup_of": followup_id or None,
        "followup_baseline_approved": bool(previous_approved),
        "parts_count": len(parts),
        "part1_reachable": True,
        "search_query_sent_to_part1": f"Checked {len(checked_reqs)} requirements via /ask",
        "summary": final_output["summary"],
        "requirements": checked_reqs,
        "scope_of_work": sow,
        "scope_items": [{"title": item, "details": "Included in Scope of Work"} for item in sow.get("work_included", [])],
        "tasks": tasks,
        "time_estimate": final_output["time_estimate"],
        "proposal_markdown": proposal_markdown,
        "qa_review": qa_data,
        "followup_diff": final_output["followup_diff"],
        "sources": sources,
        "agent_handoffs": saved_run.get("agent_handoffs", []),
        "provider": res5["provider"],
        "model": res5["model"],
        "prompt_version": agents.PROMPT_VERSION,
        "is_dummy": res5["is_dummy"],
        "duration_ms": total_duration_ms,
        "input_tokens": total_input_tokens,
        "output_tokens": total_output_tokens,
        "total_tokens": total_input_tokens + total_output_tokens,
    }
