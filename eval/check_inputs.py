"""
Import Check for User Data Files (Part 2 50 Emails + True Labels & Part 3 3 Transcripts).
Validates file paths, JSON format, required fields, IDs, and valid types/follow-ups.
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

EMAILS_FILE = ROOT / "part2-inbox-agent" / "data" / "emails.json"
LABELS_FILE = ROOT / "part2-inbox-agent" / "data" / "true_labels.json"
TRANSCRIPTS_FILE = ROOT / "part3-meeting-scope" / "data" / "transcripts.json"

ALLOWED_EMAIL_TYPES = {
    "how to question",
    "bug or problem",
    "billing",
    "account",
    "pricing",
    "feature request",
    "complaint",
    "spam",
    "other",
}
ALLOWED_PRIORITIES = {"low", "medium", "high"}


def check_part2_emails() -> bool:
    print(f"\n[1] Checking Part 2 Emails: {EMAILS_FILE}")
    print(f"    Checking Part 2 Labels: {LABELS_FILE}")
    ok = True

    if not EMAILS_FILE.exists():
        print("    ERROR: emails.json is missing.")
        return False
    if not LABELS_FILE.exists():
        print("    ERROR: true_labels.json is missing.")
        return False

    emails = json.loads(EMAILS_FILE.read_text(encoding="utf-8"))
    labels = json.loads(LABELS_FILE.read_text(encoding="utf-8"))

    if not isinstance(emails, list) or not isinstance(labels, list):
        print("    ERROR: Both files must be JSON arrays [].")
        return False

    seen_ids: set[str] = set()
    for idx, em in enumerate(emails, start=1):
        for field in ("id", "from", "subject", "body"):
            if not isinstance(em.get(field), str) or not em[field].strip():
                print(f"    ERROR: Email #{idx} missing/empty field '{field}'.")
                ok = False
        eid = str(em.get("id", ""))
        if eid in seen_ids:
            print(f"    ERROR: Duplicate email id '{eid}'.")
            ok = False
        seen_ids.add(eid)

    label_map: dict[str, dict] = {}
    for idx, lbl in enumerate(labels, start=1):
        lid = str(lbl.get("id", ""))
        ttype = str(lbl.get("true_type", "")).lower()
        tprio = str(lbl.get("true_priority", "")).lower()
        if ttype not in ALLOWED_EMAIL_TYPES:
            print(f"    ERROR: Label #{idx} ({lid}) invalid true_type '{ttype}'.")
            ok = False
        if tprio not in ALLOWED_PRIORITIES:
            print(f"    ERROR: Label #{idx} ({lid}) invalid true_priority '{tprio}'.")
            ok = False
        label_map[lid] = lbl

    missing_labels = [eid for eid in seen_ids if eid not in label_map]
    if missing_labels:
        print(f"    ERROR: Emails missing matching label in true_labels.json: {missing_labels[:5]}")
        ok = False

    print(f"    Found {len(emails)} email(s) and {len(labels)} label(s). Target for full test: 50.")
    if len(emails) < 50:
        print("    NOTE: Currently below 50 emails (sample mode). Add your 50 emails before final Part 2 eval.")
    return ok


def check_part3_transcripts() -> bool:
    print(f"\n[2] Checking Part 3 Transcripts: {TRANSCRIPTS_FILE}")
    ok = True
    if not TRANSCRIPTS_FILE.exists():
        print("    ERROR: transcripts.json is missing.")
        return False

    items = json.loads(TRANSCRIPTS_FILE.read_text(encoding="utf-8"))
    if not isinstance(items, list):
        print("    ERROR: transcripts.json must be a JSON array [].")
        return False

    seen_ids: set[str] = set()
    for idx, tr in enumerate(items, start=1):
        for field in ("id", "title", "client_name", "transcript"):
            if not isinstance(tr.get(field), str) or not tr[field].strip():
                print(f"    ERROR: Transcript #{idx} missing/empty field '{field}'.")
                ok = False
        tid = str(tr.get("id", ""))
        if tid in seen_ids:
            print(f"    ERROR: Duplicate meeting id '{tid}'.")
            ok = False
        seen_ids.add(tid)

    for tr in items:
        fu = tr.get("followup_of")
        if fu and fu not in seen_ids:
            print(f"    ERROR: Meeting '{tr.get('id')}' has followup_of='{fu}' which does not exist.")
            ok = False

    print(f"    Found {len(items)} transcript(s). Target for full test: 3 (with Meeting 3 followup_of Meeting 1).")
    if len(items) < 3:
        print("    NOTE: Currently below 3 transcripts (sample mode). Add your 3 real transcripts before final Part 3 eval.")
    return ok


if __name__ == "__main__":
    p2_ok = check_part2_emails()
    p3_ok = check_part3_transcripts()
    print("\nImport Check Result:", "PASS (valid format)" if (p2_ok and p3_ok) else "FAIL (fix errors above)")
    raise SystemExit(0 if (p2_ok and p3_ok) else 1)
