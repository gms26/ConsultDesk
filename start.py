"""
ConsultDesk - One-Command Launcher
Starts all 3 parts together:
  - Part 1: Knowledge Brain (Python + FastAPI) on port 8001
  - Part 2: Inbox Agent + UI (TypeScript + Next.js) on port 3000
  - Part 3: Meeting to Scope (Python + FastAPI) on port 8003

Usage:
  python start.py            # Normal start (auto-starts/resumes full crawl if KB is empty)
  python start.py --sample   # Quick offline demo with 5 sample BD articles (SAMPLE MODE)
  python start.py --full     # Switch from sample mode to full 1,560-article crawl
"""

import argparse
import os
import platform
import signal
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

PART1_PORT = os.getenv("PART1_PORT", "8001")
PART2_PORT = os.getenv("PART2_PORT", "3000")
PART3_PORT = os.getenv("PART3_PORT", "8003")


def npm_executable() -> str:
    return "npm.cmd" if platform.system() == "Windows" else "npm"


def ensure_frontend_deps(part2_dir: Path) -> None:
    if not (part2_dir / "node_modules").exists():
        print("[ConsultDesk First Run] Installing Part 2 (Next.js) dependencies (first time ~1-2 min)...")
        subprocess.run([npm_executable(), "install"], cwd=str(part2_dir), check=True)


def inspect_kb_state(part1_dir: Path) -> tuple[int, str]:
    db_path = part1_dir / "data" / "consultdesk_kb.db"
    if not db_path.exists():
        return 0, "empty"
    try:
        conn = sqlite3.connect(str(db_path))
        count = conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
        row = None
        try:
            row = conn.execute("SELECT value FROM kb_meta WHERE key = 'kb_mode'").fetchone()
        except sqlite3.OperationalError:
            pass
        conn.close()
        mode = str(row[0]) if row else ("empty" if count == 0 else ("full_crawl" if count > 20 else "sample"))
        return int(count), mode
    except Exception:
        return 0, "empty"


def trigger_part1_endpoint(path: str, payload: bytes | None = None) -> None:
    url = f"http://localhost:{PART1_PORT}{path}"
    for _ in range(25):
        try:
            req = urllib.request.Request(
                url,
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(1)


def stop_processes(procs: list[tuple[str, subprocess.Popen]]) -> None:
    print("\n[ConsultDesk] Shutting down all services...")
    for name, proc in procs:
        if proc.poll() is None:
            print(f"  Stopping {name} (PID {proc.pid})...")
            if platform.system() == "Windows":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            else:
                proc.terminate()


def main() -> None:
    parser = argparse.ArgumentParser(description="ConsultDesk One-Command Launcher")
    parser.add_argument("--sample", action="store_true", help="Load 5 sample BD articles (SAMPLE MODE) for fast demo.")
    parser.add_argument("--full", action="store_true", help="Switch to full 1,560-article crawl (clears sample mode).")
    parser.add_argument("--no-auto-crawl", action="store_true", help="Do not auto-start crawl when KB is empty.")
    args = parser.parse_args()

    part1_dir = ROOT / "part1-knowledge-brain"
    part2_dir = ROOT / "part2-inbox-agent"
    part3_dir = ROOT / "part3-meeting-scope"

    ensure_frontend_deps(part2_dir)
    kb_count, kb_mode = inspect_kb_state(part1_dir)

    env = os.environ.copy()
    env.setdefault("PART1_URL", f"http://localhost:{PART1_PORT}")
    env.setdefault("PART3_URL", f"http://localhost:{PART3_PORT}")

    print("=" * 68)
    print("Starting ConsultDesk (3-Part Architecture)")
    print(f"  Part 1 (Knowledge Brain - Python/FastAPI) : http://localhost:{PART1_PORT}/chat")
    print(f"  Part 2 (Inbox Review & UI - TS/Next.js)   : http://localhost:{PART2_PORT}/inbox")
    print(f"  Part 3 (Meeting to Scope - Python)        : http://localhost:{PART3_PORT}")
    print(f"  Knowledge Base State: {kb_mode.upper()} ({kb_count} articles indexed)")
    print("=" * 68)

    procs: list[tuple[str, subprocess.Popen]] = []
    try:
        p1 = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", str(PART1_PORT)],
            cwd=str(part1_dir),
            env=env,
        )
        procs.append(("Part 1 (Knowledge Brain)", p1))

        p3 = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", str(PART3_PORT)],
            cwd=str(part3_dir),
            env=env,
        )
        procs.append(("Part 3 (Meeting to Scope)", p3))

        p2 = subprocess.Popen(
            [npm_executable(), "run", "dev", "--", "--turbopack", "-p", str(PART2_PORT)],
            cwd=str(part2_dir),
            env=env,
        )
        procs.append(("Part 2 (Inbox Agent UI)", p2))

        if args.sample:
            print("[ConsultDesk] Activating SAMPLE MODE (5 demo articles)...")
            trigger_part1_endpoint("/sync/sample", b"")
            print("[ConsultDesk] SAMPLE MODE active (5 articles). For full 1,560-article crawl later, run: python start.py --full")
        elif args.full or (kb_mode == "empty" and not args.no_auto_crawl):
            print("[ConsultDesk First Run] Empty/Sample KB -> starting polite background full crawl (~32 min for 1,560 articles).")
            print(f"[ConsultDesk] Track crawl progress at: http://localhost:{PART1_PORT}/sync/status")
            print("[ConsultDesk] Tip: For an instant 5-article demo without waiting, restart with: python start.py --sample")
            trigger_part1_endpoint("/sync/start", b'{"mode":"resume"}')
        elif kb_mode == "sample":
            print("[ConsultDesk] Running in SAMPLE MODE (5 demo articles). To switch to full crawl, run: python start.py --full")

        print("\nPress Ctrl+C to stop all services.\n")
        announced_exit: set[str] = set()
        while True:
            for name, proc in procs:
                code = proc.poll()
                if code is not None and name not in announced_exit:
                    announced_exit.add(name)
                    print(f"[ConsultDesk] {name} stopped with code {code}. Other services stay running.")
            time.sleep(1)
    except KeyboardInterrupt:
        stop_processes(procs)
        print("[ConsultDesk] Stopped.")


if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal.default_int_handler)
    main()
