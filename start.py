"""
ConsultDesk - One-Command Launcher
Starts all 3 parts together:
  - Part 1: Knowledge Brain (Python + FastAPI) on port 8001
  - Part 2: Inbox Agent + UI (TypeScript + Next.js) on port 3000
  - Part 3: Meeting to Scope (Python + FastAPI) on port 8003
"""

import os
import platform
import signal
import subprocess
import sys
import time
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
        print("[ConsultDesk] Installing Part 2 (Next.js) dependencies...")
        subprocess.run([npm_executable(), "install"], cwd=str(part2_dir), check=True)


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
    part1_dir = ROOT / "part1-knowledge-brain"
    part2_dir = ROOT / "part2-inbox-agent"
    part3_dir = ROOT / "part3-meeting-scope"

    ensure_frontend_deps(part2_dir)

    env = os.environ.copy()
    env.setdefault("PART1_URL", f"http://localhost:{PART1_PORT}")
    env.setdefault("PART3_URL", f"http://localhost:{PART3_PORT}")

    print("=" * 60)
    print("Starting ConsultDesk (3-Part Architecture)")
    print(f"  Part 1 (Knowledge Brain - Python/FastAPI) : http://localhost:{PART1_PORT}")
    print(f"  Part 2 (Inbox Agent & UI - TS/Next.js)    : http://localhost:{PART2_PORT}")
    print(f"  Part 3 (Meeting to Scope - Python)        : http://localhost:{PART3_PORT}")
    print("=" * 60)
    print("Press Ctrl+C to stop all services.\n")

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
