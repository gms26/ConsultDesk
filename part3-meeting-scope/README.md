# ConsultDesk — Part 3: Meeting to Scope (6-Agent Team)

Python (with type hints) + FastAPI service that turns meeting transcripts into an approved Scope of Work, Task Hour Estimate, and Clean Client Proposal.

## 6-Agent Team (`agents.py`)

1. **Transcript Splitter + Agent 1**: Splits long transcripts while carrying speaker names and overlapping lines (preserving the end of the meeting), and extracts requirements (with `speaker` + `[L#]` line proof), open questions, assumptions, and out-of-scope points.
2. **Agent 2 (Product Checker)**: Checks each requirement against **Part 1 `/ask`** (no duplicate search code) and marks it `already available in product`, `possible with settings`, or `new work needed`, with Part 1 source links.
3. **Agent 3 (Scope Architect)**: Writes Scope of Work (`work_included`, `work_not_included`, `deliverables`, `assumptions`, `open_questions`, `acceptance_points`) and compares follow-up meetings against the **old approved scope** without silently changing the old scope.
4. **Agent 4 (Estimator)**: Produces a task list with hours and reasons (low hours for built-in features, higher hours for new work).
5. **Agent 5 (Client Proposal Writer)**: Writes a clean client-facing Markdown proposal without internal agent or prompt details.
6. **Agent 6 (QA Reviewer)**: Checks for missing requirements, wrong promises, or unproven requirements.

## Human Approval & SQLite Tracking (`db.py`)

- Every generated scope & proposal starts in **`draft`** status in `data/scopes.db`.
- Humans must **`approve`**, **`edit`** (`edited_and_approved`), or **`reject`** (`POST /runs/{run_id}/action`).
- Every Agent 1–6 handoff step (`agent_steps` table) is saved with timestamp, provider, model name, prompt version, input summary, duration, and output.

## Transcript File Format (`data/transcripts.json`)

Stores written role-play meeting transcripts (`meeting-001` to `meeting-003`; no audio recording done), setting `"followup_of": "meeting-001"` on Meeting 3:

```json
[
  {
    "id": "meeting-001",
    "title": "Meeting 1 - Discovery",
    "client_name": "Client A",
    "followup_of": null,
    "transcript": "..."
  }
]
```

## Run Steps (Part 3)

1. Start Part 1 on `http://localhost:8001` (or run everything with `python start.py` from the root folder).
2. Or run Part 3 standalone:
   ```bash
   cd part3-meeting-scope
   uvicorn main:app --host 0.0.0.0 --port 8003
   ```
3. Open **http://localhost:8003**.
