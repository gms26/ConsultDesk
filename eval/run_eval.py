"""
ConsultDesk Evaluation Runner (Part 1, Part 2, Part 3)
- Runs tests for Gemini and Groq (never uses dummy Claude numbers in eval summary).
- Supports custom Part 2 emails & separate true_labels files (e.g. your 50 emails).
- Saves full results (without any secrets) to:
    eval/results/eval_results.json
    eval/results/eval_results.csv
- Prints a terminal summary table for Gemini and Groq separately.
"""

import argparse
import csv
import json
import os
from pathlib import Path
import re
import time
from typing import Any
from dotenv import load_dotenv
import httpx

ROOT = Path(__file__).resolve().parent.parent
EVAL_DIR = Path(__file__).resolve().parent
RESULTS_DIR = EVAL_DIR / "results"

load_dotenv(ROOT / ".env")

PART1_URL = os.getenv("PART1_URL", "http://localhost:8001").rstrip("/")
PART2_URL = os.getenv("PART2_URL", "http://localhost:3000").rstrip("/")
PART3_URL = os.getenv("PART3_URL", "http://localhost:8003").rstrip("/")

PROMPT_VERSIONS = {
    "part1": "part1-kb-v2.0",
    "part2": "inbox-v1.0",
    "part3": "part3-team-v2.1",
}

PRICING_PER_1M = {
    "gemini": (0.15, 0.60),
    "groq": (0.59, 0.79),
}


def _has_real_key(env_name: str) -> bool:
    val = os.getenv(env_name, "").strip().lower()
    return val not in {"", "dummy", "mock", "none", "your-key-here"}


def _estimate_cost(provider: str, in_tok: int, out_tok: int) -> float:
    in_rate, out_rate = PRICING_PER_1M.get(provider, (0.0, 0.0))
    return round((in_tok * in_rate + out_tok * out_rate) / 1_000_000, 6)


def _sanitize_error(err: Any) -> str:
    txt = str(err or "")
    return re.sub(r"([?&]key=)[^&\s\"']+", r"\1REDACTED", txt)


def _record(
    *,
    test_id: str,
    part: str,
    expected_result: str,
    actual_result: str,
    passed: bool,
    provider: str,
    model: str,
    prompt_version: str,
    duration_ms: int,
    tokens: int,
    cost_estimate_usd: float,
    error: str = "",
) -> dict[str, Any]:
    return {
        "test_id": test_id,
        "part": part,
        "expected_result": expected_result,
        "actual_result": actual_result,
        "passed": passed,
        "provider": provider,
        "model": model,
        "prompt_version": prompt_version,
        "duration_ms": duration_ms,
        "tokens": tokens,
        "cost_estimate_usd": round(cost_estimate_usd, 6),
        "error": _sanitize_error(error),
    }


def _post_with_rate_limit_retry(client: httpx.Client, url: str, payload: dict[str, Any]) -> httpx.Response:
    for attempt in range(3):
        resp = client.post(url, json=payload)
        msg = resp.text[:400] if resp.status_code >= 400 else ""
        if resp.status_code == 429 or "429" in msg or "rate limit" in msg.lower():
            if attempt < 2:
                time.sleep(8.0 * (attempt + 1))
                continue
        return resp
    return resp


def eval_part1(client: httpx.Client, provider: str) -> list[dict[str, Any]]:
    cases = json.loads((EVAL_DIR / "part1_questions.json").read_text(encoding="utf-8"))
    model_name = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite") if provider == "gemini" else os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
    rows: list[dict[str, Any]] = []

    for c in cases:
        t0 = time.perf_counter()
        try:
            resp = _post_with_rate_limit_retry(
                client,
                f"{PART1_URL}/ask",
                {"question": c["question"], "provider": provider, "limit": 3},
            )
            ms = int((time.perf_counter() - t0) * 1000)
            if resp.status_code != 200:
                detail = resp.json().get("detail", resp.text) if "json" in resp.headers.get("content-type", "") else resp.text
                rows.append(_record(
                    test_id=c["id"],
                    part="part1",
                    expected_result=f"needs_human={c['expected_needs_human']}",
                    actual_result=f"HTTP {resp.status_code}",
                    passed=False,
                    provider=provider,
                    model=model_name,
                    prompt_version=PROMPT_VERSIONS["part1"],
                    duration_ms=ms,
                    tokens=0,
                    cost_estimate_usd=0.0,
                    error=str(detail),
                ))
                continue

            d = resp.json()
            if d.get("is_dummy"):
                rows.append(_record(
                    test_id=c["id"],
                    part="part1",
                    expected_result=f"needs_human={c['expected_needs_human']}",
                    actual_result="Rejected dummy response in eval",
                    passed=False,
                    provider=provider,
                    model=d.get("model", model_name),
                    prompt_version=PROMPT_VERSIONS["part1"],
                    duration_ms=ms,
                    tokens=0,
                    cost_estimate_usd=0.0,
                    error="Dummy numbers are excluded from eval summary.",
                ))
                continue

            metrics = d.get("call_metrics") or {}
            tokens = int(metrics.get("total_tokens", 0))
            cost = float(metrics.get("cost_estimate_usd", 0.0))

            needs_human = bool(d.get("needs_human", False))
            sources = d.get("sources") or []
            urls_joined = " ".join(s.get("url", "") for s in sources).lower()
            ans = str(d.get("answer", ""))

            passed = needs_human == bool(c["expected_needs_human"])
            if passed and c.get("expected_url_contains"):
                passed = c["expected_url_contains"].lower() in urls_joined
            if passed and c.get("expect_images"):
                passed = len(d.get("images") or []) > 0
            if passed and c.get("expected_answer_contains"):
                passed = c["expected_answer_contains"].lower() in ans.lower()

            rows.append(_record(
                test_id=c["id"],
                part="part1",
                expected_result=f"needs_human={c['expected_needs_human']}" + (f", url~{c['expected_url_contains']}" if c.get("expected_url_contains") else ""),
                actual_result=f"needs_human={needs_human}, conf={d.get('confidence')}, imgs={len(d.get('images') or [])}",
                passed=passed,
                provider=d.get("provider", provider),
                model=d.get("model", model_name),
                prompt_version=PROMPT_VERSIONS["part1"],
                duration_ms=int(metrics.get("duration_ms") or ms),
                tokens=tokens,
                cost_estimate_usd=cost,
                error="" if passed else c.get("note", "Assertion mismatch"),
            ))
        except Exception as exc:
            rows.append(_record(
                test_id=c["id"],
                part="part1",
                expected_result=f"needs_human={c['expected_needs_human']}",
                actual_result="Exception",
                passed=False,
                provider=provider,
                model=model_name,
                prompt_version=PROMPT_VERSIONS["part1"],
                duration_ms=int((time.perf_counter() - t0) * 1000),
                tokens=0,
                cost_estimate_usd=0.0,
                error=str(exc),
            ))
    return rows


def eval_part2(
    client: httpx.Client,
    provider: str,
    emails_path: Path,
    labels_path: Path,
) -> list[dict[str, Any]]:
    emails = json.loads(emails_path.read_text(encoding="utf-8"))
    labels_list = json.loads(labels_path.read_text(encoding="utf-8"))
    labels = {x["id"]: x for x in labels_list}
    model_name = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite") if provider == "gemini" else os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
    rows: list[dict[str, Any]] = []

    for em in emails:
        if provider == "groq":
            time.sleep(3.0)
        lbl = labels.get(em["id"], {})
        true_type = str(lbl.get("true_type", "")).lower()
        true_prio = str(lbl.get("true_priority", "")).lower()
        t0 = time.perf_counter()
        try:
            resp = _post_with_rate_limit_retry(
                client,
                f"{PART2_URL}/api/inbox/analyze",
                {**em, "provider": provider},
            )
            ms = int((time.perf_counter() - t0) * 1000)
            d = resp.json()
            if not d.get("ok") or d.get("is_dummy"):
                rows.append(_record(
                    test_id=f"p2-{em['id']}",
                    part="part2",
                    expected_result=f"type={true_type}, prio={true_prio}",
                    actual_result=f"ok={d.get('ok')}, is_dummy={d.get('is_dummy')}",
                    passed=False,
                    provider=provider,
                    model=d.get("model", model_name),
                    prompt_version=d.get("prompt_version", PROMPT_VERSIONS["part2"]),
                    duration_ms=int(d.get("duration_ms") or ms),
                    tokens=int(d.get("total_tokens", 0)),
                    cost_estimate_usd=0.0,
                    error=str(d.get("error_message") or "Dummy output excluded"),
                ))
                continue

            pred_type = str(d.get("email_type", "")).lower()
            pred_prio = str(d.get("priority", "")).lower()
            in_tok = int(d.get("input_tokens", 0))
            out_tok = int(d.get("output_tokens", 0))
            tot_tok = int(d.get("total_tokens", in_tok + out_tok))
            cost = _estimate_cost(provider, in_tok, out_tok)

            passed = (pred_type == true_type) if true_type else bool(pred_type)
            rows.append(_record(
                test_id=f"p2-{em['id']}",
                part="part2",
                expected_result=f"type={true_type}, prio={true_prio}",
                actual_result=f"type={pred_type}, prio={pred_prio}, sources={len(d.get('sources') or [])}",
                passed=passed,
                provider=d.get("provider", provider),
                model=d.get("model", model_name),
                prompt_version=d.get("prompt_version", PROMPT_VERSIONS["part2"]),
                duration_ms=int(d.get("duration_ms") or ms),
                tokens=tot_tok,
                cost_estimate_usd=cost,
                error="" if passed else f"Type mismatch (expected {true_type}, got {pred_type})",
            ))
        except Exception as exc:
            rows.append(_record(
                test_id=f"p2-{em['id']}",
                part="part2",
                expected_result=f"type={true_type}",
                actual_result="Exception",
                passed=False,
                provider=provider,
                model=model_name,
                prompt_version=PROMPT_VERSIONS["part2"],
                duration_ms=int((time.perf_counter() - t0) * 1000),
                tokens=0,
                cost_estimate_usd=0.0,
                error=str(exc),
            ))
    return rows


def eval_part3(client: httpx.Client, provider: str) -> list[dict[str, Any]]:
    checks = json.loads((EVAL_DIR / "part3_checks.json").read_text(encoding="utf-8"))
    model_name = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite") if provider == "gemini" else os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
    rows: list[dict[str, Any]] = []

    base_check = next(c for c in checks if c["scenario"] == "baseline")
    fu_check = next(c for c in checks if c["scenario"] == "followup")

    # 1. Baseline Meeting 1 run
    t0 = time.perf_counter()
    base_res: dict[str, Any] = {}
    base_err = ""
    try:
        r1 = client.post(
            f"{PART3_URL}/generate",
            json={
                "meeting_id": f"eval-{provider}-m1",
                "client_name": "Eval Client",
                "transcript": base_check["transcript"],
                "provider": provider,
            },
        )
        base_ms = int((time.perf_counter() - t0) * 1000)
        base_res = r1.json()
        if not base_res.get("ok") or base_res.get("is_dummy"):
            base_err = str(base_res.get("error_message") or "Dummy output excluded from eval")
    except Exception as exc:
        base_ms = int((time.perf_counter() - t0) * 1000)
        base_err = str(exc)

    # Approve Meeting 1 if ok, then run Follow-Up Meeting 3
    fu_res: dict[str, Any] = {}
    fu_err = base_err
    fu_ms = 0
    if not base_err and base_res.get("run_id"):
        if provider == "groq":
            time.sleep(20.0)
        client.post(f"{PART3_URL}/runs/{base_res['run_id']}/action", json={"action": "approve"})
        t1 = time.perf_counter()
        try:
            r3 = _post_with_rate_limit_retry(
                client,
                f"{PART3_URL}/generate",
                {
                    "meeting_id": f"eval-{provider}-m3",
                    "client_name": "Eval Client",
                    "followup_of": f"eval-{provider}-m1",
                    "transcript": fu_check["transcript"],
                    "provider": provider,
                },
            )
            fu_ms = int((time.perf_counter() - t1) * 1000)
            fu_res = r3.json()
            if not fu_res.get("ok") or fu_res.get("is_dummy"):
                fu_err = str(fu_res.get("error_message") or "Dummy output excluded from eval")
        except Exception as exc:
            fu_ms = int((time.perf_counter() - t1) * 1000)
            fu_err = str(exc)

    # Long transcript check
    long_filler = "\n".join(f"Priya: General background note {i}." for i in range(1, 35))
    long_tr = f"Priya: Intro.\n{long_filler}\nAlex: Final need is custom Stripe webhook integration built from scratch."
    t2 = time.perf_counter()
    long_res: dict[str, Any] = {}
    long_err = base_err
    long_ms = 0
    if not base_err:
        if provider == "groq":
            time.sleep(20.0)
        try:
            rl = _post_with_rate_limit_retry(
                client,
                f"{PART3_URL}/generate",
                {
                    "meeting_id": f"eval-{provider}-long",
                    "client_name": "Eval Client",
                    "transcript": long_tr,
                    "provider": provider,
                },
            )
            long_ms = int((time.perf_counter() - t2) * 1000)
            long_res = rl.json()
            if not long_res.get("ok") or long_res.get("is_dummy"):
                long_err = str(long_res.get("error_message") or "Dummy output excluded")
        except Exception as exc:
            long_ms = int((time.perf_counter() - t2) * 1000)
            long_err = str(exc)

    # Evaluate each of the 20 assertions cleanly
    reqs = base_res.get("requirements") or []
    sow = base_res.get("scope_of_work") or {}
    tasks = base_res.get("tasks") or []
    prop = str(base_res.get("proposal_markdown", ""))
    fu_diff = fu_res.get("followup_diff") or {}

    base_cost = _estimate_cost(provider, int(base_res.get("input_tokens", 0)), int(base_res.get("output_tokens", 0)))
    fu_cost = _estimate_cost(provider, int(fu_res.get("input_tokens", 0)), int(fu_res.get("output_tokens", 0)))
    long_cost = _estimate_cost(provider, int(long_res.get("input_tokens", 0)), int(long_res.get("output_tokens", 0)))

    for c in checks:
        cid = c["id"]
        chk = c["check"]
        scen = c["scenario"]

        if scen == "baseline" and base_err:
            rows.append(_record(
                test_id=cid, part="part3", expected_result=str(c.get("expected") or chk),
                actual_result="Error", passed=False, provider=provider, model=model_name,
                prompt_version=PROMPT_VERSIONS["part3"], duration_ms=base_ms if cid == "p3-c01" else 0,
                tokens=0, cost_estimate_usd=0.0, error=base_err,
            ))
            continue
        if scen == "followup" and fu_err:
            rows.append(_record(
                test_id=cid, part="part3", expected_result=str(c.get("expected") or chk),
                actual_result="Error", passed=False, provider=provider, model=model_name,
                prompt_version=PROMPT_VERSIONS["part3"], duration_ms=fu_ms if cid == "p3-c15" else 0,
                tokens=0, cost_estimate_usd=0.0, error=fu_err,
            ))
            continue
        if scen == "long_transcript" and long_err:
            rows.append(_record(
                test_id=cid, part="part3", expected_result=str(c.get("expected") or chk),
                actual_result="Error", passed=False, provider=provider, model=model_name,
                prompt_version=PROMPT_VERSIONS["part3"], duration_ms=long_ms,
                tokens=0, cost_estimate_usd=0.0, error=long_err,
            ))
            continue

        passed = False
        actual = ""
        if chk == "requirements_found":
            passed = len(reqs) >= int(c["min_requirements"])
            actual = f"{len(reqs)} requirements"
        elif chk == "atomic_splitting_newsletter_vs_csv":
            has_news = any("newsletter" in r["requirement"].lower() for r in reqs)
            has_csv = any("csv" in r["requirement"].lower() for r in reqs)
            same_line = any("newsletter" in r["requirement"].lower() and "csv" in r["requirement"].lower() for r in reqs)
            passed = has_news and has_csv and not same_line
            actual = f"has_news={has_news}, has_csv={has_csv}, combined={same_line}"
        elif chk == "transcript_proof_present":
            passed = bool(reqs) and all(r.get("speaker") and r.get("line_ref") for r in reqs)
            actual = "all have speaker+line_ref" if passed else "missing proof"
        elif chk.startswith("product_status_"):
            kw = c["keyword"].lower()
            match = next((r for r in reqs if kw in r["requirement"].lower()), None)
            actual = match["product_status"] if match else "not found"
            passed = bool(match and match["product_status"] == c["expected_status"])
        elif chk == "part1_source_links_attached":
            built = [r for r in reqs if r["product_status"] in {"already available in product", "possible with settings"}]
            passed = bool(built) and all(len(r.get("sources") or []) > 0 for r in built)
            actual = f"{sum(len(r.get('sources') or []) for r in built)} links"
        elif chk == "scope_sections_present":
            keys = ["work_included", "work_not_included", "deliverables", "assumptions", "open_questions", "acceptance_points"]
            passed = all(len(sow.get(k) or []) > 0 for k in keys)
            actual = "all 6 sections present" if passed else "missing section"
        elif chk == "hours_present_and_scaled":
            tot = float(base_res.get("time_estimate", {}).get("total_hours", 0))
            built_h = [float(t["hours"]) for t in tasks if "already available" in str(t.get("product_status", ""))]
            new_h = [float(t["hours"]) for t in tasks if "new work" in str(t.get("product_status", ""))]
            passed = tot > 0 and bool(built_h) and bool(new_h) and max(new_h) > min(built_h)
            actual = f"total={tot}h"
        elif chk == "proposal_clean_no_leaks":
            leaks = re.search(r"\b(Agent\s+[1-6]|part3-team|proof\s*:|L\d+|already available in product|possible with settings|new work needed)\b", prop, re.I)
            passed = bool(prop) and not bool(leaks)
            actual = "clean" if passed else f"leak: {leaks.group(0) if leaks else 'empty'}"
        elif chk == "qa_passed_on_clean_run":
            passed = bool((base_res.get("qa_review") or {}).get("passed"))
            actual = str(passed)
        elif chk == "status_starts_as_draft":
            passed = base_res.get("status") == "draft"
            actual = str(base_res.get("status"))
        elif chk == "handoff_history_saved_6_steps":
            n_steps = len(base_res.get("agent_handoffs") or [])
            passed = n_steps == 6
            actual = f"{n_steps} steps"
        elif chk == "followup_changed_points":
            joined = " ".join(fu_diff.get("changed_points") or []).lower()
            passed = c["expected_contains"] in joined
            actual = str(fu_diff.get("changed_points"))
        elif chk == "followup_new_points":
            joined = " ".join(fu_diff.get("new_points") or []).lower()
            passed = c["expected_contains"] in joined
            actual = str(fu_diff.get("new_points"))
        elif chk == "followup_removed_points":
            joined = " ".join(fu_diff.get("removed_points") or []).lower()
            passed = c["expected_contains"] in joined
            actual = str(fu_diff.get("removed_points"))
        elif chk == "followup_out_of_scope_separate":
            new_s = {x.lower() for x in (fu_diff.get("new_points") or [])}
            oos_s = {x.lower() for x in (fu_diff.get("out_of_scope_extra_quote") or [])}
            passed = bool(oos_s) and not (new_s & oos_s)
            actual = str(fu_diff.get("out_of_scope_extra_quote"))
        elif chk == "old_approved_scope_preserved":
            m1_run = client.get(f"{PART3_URL}/runs/{base_res['run_id']}").json()
            passed = m1_run.get("status") == "approved"
            actual = str(m1_run.get("status"))
        elif chk == "last_line_preserved_across_split":
            l_reqs = long_res.get("requirements") or []
            passed = any("webhook" in r["requirement"].lower() or "stripe" in r["requirement"].lower() for r in l_reqs)
            actual = f"parts={long_res.get('parts_count')}, reqs={len(l_reqs)}"

        # Charge run time/tokens once per scenario so totals aren't double-counted
        row_ms, row_tok, row_cost = 0, 0, 0.0
        if cid == "p3-c01":
            row_ms, row_tok, row_cost = base_ms, int(base_res.get("total_tokens", 0)), base_cost
        elif cid == "p3-c15":
            row_ms, row_tok, row_cost = fu_ms, int(fu_res.get("total_tokens", 0)), fu_cost
        elif cid == "p3-c20":
            row_ms, row_tok, row_cost = long_ms, int(long_res.get("total_tokens", 0)), long_cost

        rows.append(_record(
            test_id=cid,
            part="part3",
            expected_result=str(c.get("expected") or c.get("expected_status") or c.get("expected_contains") or chk),
            actual_result=actual,
            passed=passed,
            provider=provider,
            model=str((fu_res if scen == "followup" else long_res if scen == "long_transcript" else base_res).get("model", model_name)),
            prompt_version=PROMPT_VERSIONS["part3"],
            duration_ms=row_ms,
            tokens=row_tok,
            cost_estimate_usd=row_cost,
            error="" if passed else f"Check {chk} failed: {actual}",
        ))
    return rows


def print_summary_table(results: list[dict[str, Any]]) -> None:
    print("\n" + "=" * 92)
    print(f"{'Provider':<10} | {'Key':<8} | {'Total':>5} | {'Pass':>5} | {'Fail':>5} | {'Avg ms':>8} | {'Tokens':>9} | {'Est Cost ($)':>12}")
    print("-" * 92)
    for prov in ["gemini", "groq"]:
        key_ok = _has_real_key("GEMINI_API_KEY" if prov == "gemini" else "GROQ_API_KEY")
        sub = [r for r in results if r["provider"] == prov]
        total = len(sub)
        passed = sum(1 for r in sub if r["passed"])
        failed = total - passed
        timed = [r["duration_ms"] for r in sub if r["duration_ms"] > 0]
        avg_ms = round(sum(timed) / len(timed), 1) if timed else 0.0
        tot_tok = sum(r["tokens"] for r in sub)
        tot_cost = sum(r["cost_estimate_usd"] for r in sub)
        print(f"{prov:<10} | {('present' if key_ok else 'MISSING'):<8} | {total:>5} | {passed:>5} | {failed:>5} | {avg_ms:>8.1f} | {tot_tok:>9} | ${tot_cost:>11.6f}")
    print("=" * 92)


def main() -> None:
    parser = argparse.ArgumentParser(description="ConsultDesk Eval Runner")
    parser.add_argument("--part2-emails", default=str(EVAL_DIR / "part2_emails_eval.json"))
    parser.add_argument("--part2-labels", default=str(EVAL_DIR / "part2_true_labels.json"))
    args = parser.parse_args()

    all_results: list[dict[str, Any]] = []
    with httpx.Client(timeout=120.0) as client:
        for prov in ["gemini", "groq"]:
            all_results.extend(eval_part1(client, prov))
            all_results.extend(eval_part2(client, prov, Path(args.part2_emails), Path(args.part2_labels)))
            all_results.extend(eval_part3(client, prov))

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    json_path = RESULTS_DIR / "eval_results.json"
    csv_path = RESULTS_DIR / "eval_results.csv"

    json_path.write_text(json.dumps(all_results, indent=2), encoding="utf-8")
    fieldnames = [
        "test_id", "part", "expected_result", "actual_result", "passed",
        "provider", "model", "prompt_version", "duration_ms", "tokens",
        "cost_estimate_usd", "error",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(all_results)

    print_summary_table(all_results)
    print(f"\nSaved JSON: {json_path}")
    print(f"Saved CSV : {csv_path}")

    failures = [r for r in all_results if not r["passed"]]
    print(f"\nFailed cases ({len(failures)}):")
    for f_row in failures[:10]:
        print(f"  - [{f_row['provider']}] {f_row['test_id']} ({f_row['part']}): {f_row['error']}")


if __name__ == "__main__":
    main()
