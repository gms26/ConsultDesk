"""
SQLite Store for Part 3 (Meeting to Scope).
Stores:
  - meeting_runs: every scope/proposal run with status ('draft' | 'approved' | 'edited_and_approved' | 'rejected').
    Old approved scopes are NEVER silently overwritten by follow-up meetings.
  - agent_steps: every Agent 1..6 handoff step with time, model name, prompt version, input summary, and output.
"""

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any

DATA_DIR = Path(__file__).resolve().parent / "data"
DB_PATH = DATA_DIR / "scopes.db"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _get_conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    conn = _get_conn()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS meeting_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                meeting_id TEXT NOT NULL,
                client_name TEXT NOT NULL,
                followup_of TEXT DEFAULT '',
                transcript TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'draft',
                output_json TEXT NOT NULL,
                edited_proposal TEXT DEFAULT '',
                human_notes TEXT DEFAULT '',
                error_message TEXT DEFAULT '',
                provider TEXT NOT NULL,
                model TEXT NOT NULL,
                prompt_version TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                approved_at TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS agent_steps (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id INTEGER NOT NULL,
                meeting_id TEXT NOT NULL,
                step_order INTEGER NOT NULL,
                agent_name TEXT NOT NULL,
                provider TEXT NOT NULL,
                model_name TEXT NOT NULL,
                prompt_version TEXT NOT NULL,
                input_summary TEXT NOT NULL,
                output_json TEXT NOT NULL,
                duration_ms INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'ok',
                created_at TEXT NOT NULL,
                FOREIGN KEY (run_id) REFERENCES meeting_runs(id) ON DELETE CASCADE
            );
            """
        )
        conn.commit()
    finally:
        conn.close()


def create_run(
    *,
    meeting_id: str,
    client_name: str,
    followup_of: str,
    transcript: str,
    provider: str,
    model: str,
    prompt_version: str,
) -> int:
    init_db()
    now = _utc_now()
    conn = _get_conn()
    try:
        cur = conn.execute(
            """
            INSERT INTO meeting_runs (
                meeting_id, client_name, followup_of, transcript, status,
                output_json, provider, model, prompt_version, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'draft', '{}', ?, ?, ?, ?, ?)
            """,
            (meeting_id, client_name, followup_of, transcript, provider, model, prompt_version, now, now),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def update_run_output(
    run_id: int,
    *,
    output: dict[str, Any],
    provider: str,
    model: str,
    error_message: str = "",
) -> None:
    now = _utc_now()
    conn = _get_conn()
    try:
        conn.execute(
            """
            UPDATE meeting_runs
            SET output_json = ?, provider = ?, model = ?, error_message = ?,
                status = 'draft', updated_at = ?
            WHERE id = ?
            """,
            (json.dumps(output), provider, model, error_message, now, run_id),
        )
        conn.commit()
    finally:
        conn.close()


def log_agent_step(
    *,
    run_id: int,
    meeting_id: str,
    step_order: int,
    agent_name: str,
    provider: str,
    model_name: str,
    prompt_version: str,
    input_summary: str,
    output: Any,
    duration_ms: int,
    status: str = "ok",
) -> int:
    init_db()
    conn = _get_conn()
    try:
        cur = conn.execute(
            """
            INSERT INTO agent_steps (
                run_id, meeting_id, step_order, agent_name, provider, model_name,
                prompt_version, input_summary, output_json, duration_ms, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                meeting_id,
                step_order,
                agent_name,
                provider,
                model_name,
                prompt_version,
                input_summary[:500],
                json.dumps(output),
                duration_ms,
                status,
                _utc_now(),
            ),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def get_run(run_id: int) -> dict[str, Any] | None:
    init_db()
    conn = _get_conn()
    try:
        row = conn.execute("SELECT * FROM meeting_runs WHERE id = ?", (run_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["output"] = json.loads(d.pop("output_json", "{}"))
        steps = conn.execute(
            "SELECT * FROM agent_steps WHERE run_id = ? ORDER BY step_order ASC, id ASC",
            (run_id,),
        ).fetchall()
        d["agent_handoffs"] = [
            {
                **{k: v for k, v in dict(s).items() if k != "output_json"},
                "output": json.loads(dict(s).get("output_json", "{}")),
            }
            for s in steps
        ]
        return d
    finally:
        conn.close()


def get_approved_scope_for_meeting(meeting_id: str) -> dict[str, Any] | None:
    """
    Fetch the latest HUMAN-APPROVED scope for a meeting_id.
    Only returns 'approved' or 'edited_and_approved' runs so unapproved drafts
    are never treated as official baseline scope.
    """
    init_db()
    conn = _get_conn()
    try:
        row = conn.execute(
            """
            SELECT * FROM meeting_runs
            WHERE meeting_id = ? AND status IN ('approved', 'edited_and_approved')
            ORDER BY id DESC LIMIT 1
            """,
            (meeting_id,),
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["output"] = json.loads(d.pop("output_json", "{}"))
        return d
    finally:
        conn.close()


def apply_human_action(
    run_id: int,
    *,
    action: str,
    edited_proposal: str = "",
    human_notes: str = "",
) -> dict[str, Any] | None:
    init_db()
    now = _utc_now()
    if action == "approve":
        new_status = "approved"
        approved_at = now
    elif action == "edit":
        new_status = "edited_and_approved"
        approved_at = now
    elif action == "reject":
        new_status = "rejected"
        approved_at = ""
    else:
        raise ValueError(f"Unsupported action '{action}'")

    conn = _get_conn()
    try:
        cur = conn.execute(
            """
            UPDATE meeting_runs
            SET status = ?,
                edited_proposal = CASE WHEN ? != '' THEN ? ELSE edited_proposal END,
                human_notes = ?,
                updated_at = ?,
                approved_at = CASE WHEN ? != '' THEN ? ELSE approved_at END
            WHERE id = ?
            """,
            (new_status, edited_proposal, edited_proposal, human_notes, now, approved_at, approved_at, run_id),
        )
        conn.commit()
        if cur.rowcount == 0:
            return None
    finally:
        conn.close()

    return get_run(run_id)


def list_runs(limit: int = 20) -> list[dict[str, Any]]:
    init_db()
    conn = _get_conn()
    try:
        rows = conn.execute(
            """
            SELECT id, meeting_id, client_name, followup_of, status,
                   provider, model, prompt_version, error_message,
                   created_at, updated_at, approved_at
            FROM meeting_runs
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()
