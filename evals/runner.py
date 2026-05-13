"""
evals/runner.py — APEX eval harness.
Runs all test cases from eval_suite.yaml through the APEX pipeline
and scores results automatically where possible.

Usage:
  python evals/runner.py                    # run all evals
  python evals/runner.py --id M01           # run one eval
  python evals/runner.py --type routing     # run by category
  python evals/runner.py --baseline         # save results as baseline
  python evals/runner.py --compare          # compare against baseline

Output:
  evals/results/run_YYYYMMDD_HHMMSS.json   # full results
  evals/baseline.json                       # baseline (saved with --baseline)
"""
import asyncio
import json
import os
import sys
import argparse
import yaml
from datetime import datetime, timezone

# Add parent dir to path so we can import apex modules
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from config_loader import load_config
from quota_state import load_state
from planner import plan
from executor import execute
from scheduler import get_adapter, find_floor

SUITE_PATH = os.path.join(os.path.dirname(__file__), "eval_suite.yaml")
RESULTS_DIR = os.path.join(os.path.dirname(__file__), "results")
BASELINE_PATH = os.path.join(os.path.dirname(__file__), "baseline.json")


def load_suite(eval_id=None, eval_type=None):
    with open(SUITE_PATH, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    evals = data["evals"]
    if eval_id:
        evals = [e for e in evals if e["id"] == eval_id]
    if eval_type:
        evals = [e for e in evals if e["eval_type"] == eval_type]
    return evals


def score_result(eval_case: dict, dag_summary: dict, final_output: str) -> dict:
    """
    Auto-score a result against the rubric.
    Returns: {score: 0-3, rubric_hits: [...], rubric_misses: [...], notes: str}
    """
    rubric = eval_case.get("quality_rubric", [])
    hits = []
    misses = []

    for criterion in rubric:
        # Simple substring check — case insensitive
        # Each criterion is a plain English statement of what the output must contain
        keywords = _extract_keywords(criterion)
        if any(kw.lower() in final_output.lower() for kw in keywords):
            hits.append(criterion)
        else:
            misses.append(criterion)

    # Task count check
    tasks = dag_summary.get("tasks", [])
    n_tasks = len(tasks)
    min_t, max_t = eval_case.get("expected_tasks", [1, 10])
    task_count_ok = min_t <= n_tasks <= max_t

    # Parallel check
    expected_parallel = eval_case.get("expected_parallel", None)
    actual_parallel = any(
        t.get("parallelizable", False)
        for t in tasks
        if t.get("id") != "SYNTH"
    )
    parallel_ok = (expected_parallel is None) or (actual_parallel == expected_parallel)

    # Score calculation
    rubric_score = len(hits) / len(rubric) if rubric else 1.0
    structure_ok = task_count_ok and parallel_ok

    if rubric_score == 1.0 and structure_ok:
        score = 3
    elif rubric_score >= 0.7 and structure_ok:
        score = 2
    elif rubric_score >= 0.4 or structure_ok:
        score = 1
    else:
        score = 0

    return {
        "score": score,
        "rubric_hits": hits,
        "rubric_misses": misses,
        "task_count": n_tasks,
        "task_count_ok": task_count_ok,
        "parallel_ok": parallel_ok,
        "rubric_pct": round(rubric_score * 100),
        "needs_human_review": len(misses) > 0,
    }


def _extract_keywords(criterion: str) -> list:
    """Extract searchable keywords from a rubric criterion string."""
    # Remove common filler words, keep meaningful terms
    stopwords = {"answer", "is", "are", "the", "a", "an", "at", "least",
                 "contains", "mentions", "covers", "gives", "lists", "has",
                 "includes", "produces", "describes", "explains", "or"}
    words = criterion.lower().replace("'", "").replace('"', "").split()
    keywords = [w.strip(".,()") for w in words if w not in stopwords and len(w) >= 1]
    # Always include the full criterion and individual words as fallback
    keywords.append(criterion.lower())
    # Include numeric strings directly
    for w in criterion.split():
        w = w.strip(".,()").lower()
        if w.replace(".","").isdigit():
            keywords.append(w)
    return keywords


async def run_eval(eval_case: dict, cfg, state: dict) -> dict:
    """Run a single eval case through APEX and return scored result."""
    start_time = datetime.now(timezone.utc)

    floor_p = find_floor(cfg, state)
    if not floor_p:
        return {
            "id": eval_case["id"],
            "status": "skip",
            "reason": "No floor provider available",
            "score": 0,
        }

    floor_adapter = get_adapter(floor_p, state)

    try:
        dag = await plan(eval_case["input"], floor_adapter)
        dag = await execute(dag, cfg, state)

        synth = dag.get("SYNTH")
        final_output = synth.output if synth and synth.status == "done" else ""
        success = bool(final_output)

        elapsed = (datetime.now(timezone.utc) - start_time).total_seconds()
        total_tokens = sum(t.tokens for t in dag.tasks)

        scoring = score_result(eval_case, dag.summary(), final_output)

        providers_used = list({t.provider for t in dag.tasks if t.provider})

        result = {
            "id": eval_case["id"],
            "eval_type": eval_case["eval_type"],
            "input": eval_case["input"],
            "status": "ok" if success else "error",
            "score": scoring["score"],
            "rubric_pct": scoring["rubric_pct"],
            "rubric_hits": scoring["rubric_hits"],
            "rubric_misses": scoring["rubric_misses"],
            "task_count": scoring["task_count"],
            "task_count_ok": scoring["task_count_ok"],
            "parallel_ok": scoring["parallel_ok"],
            "needs_human_review": scoring["needs_human_review"],
            "final_output": final_output[:500],  # truncate for storage
            "providers_used": providers_used,
            "total_tokens": total_tokens,
            "elapsed_seconds": round(elapsed, 1),
            "dag": dag.summary(),
        }

    except Exception as e:
        result = {
            "id": eval_case["id"],
            "eval_type": eval_case["eval_type"],
            "input": eval_case["input"],
            "status": "crash",
            "score": 0,
            "error": str(e),
            "elapsed_seconds": (datetime.now(timezone.utc) - start_time).total_seconds(),
        }

    return result

def print_result(result: dict, idx: int, total: int):
    """Print a single result to terminal."""
    status_icon = {"ok": "[ok]", "error": "[fail]", "crash": "[!]", "skip": "[-]"}.get(result["status"], "[?]")
    score = result.get("score", 0)
    score_bar = "#" * score + "." * (3 - score)

    print(f"\n[{idx}/{total}] {result['id']} ({result.get('eval_type','?')}) {status_icon}")
    print(f"  Score: {score_bar} {score}/3  |  Rubric: {result.get('rubric_pct','?')}%  |  Tasks: {result.get('task_count','?')}  |  Tokens: {result.get('total_tokens','?')}  |  {result.get('elapsed_seconds','?')}s")

    if result.get("rubric_misses"):
        print(f"  Misses: {', '.join(result['rubric_misses'][:2])}")
    if result.get("status") == "crash":
        print(f"  Error: {result.get('error','?')}")
    if result.get("needs_human_review"):
        print(f"  [!] Needs human review")


def print_summary(results: list, elapsed: float):
    """Print aggregate summary."""
    total = len(results)
    scored = [r for r in results if "score" in r and r["status"] != "skip"]
    total_score = sum(r["score"] for r in scored)
    max_score = len(scored) * 3
    pct = round(total_score / max_score * 100) if max_score else 0

    crashes = sum(1 for r in results if r["status"] == "crash")
    errors = sum(1 for r in results if r["status"] == "error")
    reviews = sum(1 for r in results if r.get("needs_human_review"))

    by_type = {}
    for r in scored:
        t = r.get("eval_type", "[?]")
        if t not in by_type:
            by_type[t] = {"total": 0, "score": 0}
        by_type[t]["total"] += 3
        by_type[t]["score"] += r["score"]

    print("\n" + "=" * 50)
    print(f"APEX EVAL RESULTS")
    print(f"  Total score: {total_score}/{max_score}  ({pct}%)")
    print(f"  Ran {total} evals in {round(elapsed)}s")
    print(f"  Crashes: {crashes}  Errors: {errors}  Need review: {reviews}")
    print("\n  By type:")
    for t, s in sorted(by_type.items()):
        type_pct = round(s["score"] / s["total"] * 100) if s["total"] else 0
        bar = "#" * (type_pct // 20) + "." * (5 - type_pct // 20)
        print(f"    {t:<12} {bar} {type_pct}%")
    print("=" * 50)


def save_results(results: list, run_id: str):
    os.makedirs(RESULTS_DIR, exist_ok=True)
    path = os.path.join(RESULTS_DIR, f"run_{run_id}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"run_id": run_id, "results": results}, f, indent=2)
    return path


def compare_to_baseline(results: list):
    if not os.path.exists(BASELINE_PATH):
        print("No baseline found. Run with --baseline to save one.")
        return
    with open(BASELINE_PATH, encoding="utf-8") as f:
        baseline = json.load(f)

    b_by_id = {r["id"]: r for r in baseline["results"]}
    print("\n── COMPARISON VS BASELINE ──")
    for r in results:
        b = b_by_id.get(r["id"])
        if not b:
            continue
        delta = r.get("score", 0) - b.get("score", 0)
        arrow = "(+)" if delta > 0 else ("(-)" if delta < 0 else "(=)")
        print(f"  {r['id']}: {b.get('score',0)} → {r.get('score',0)} {arrow}")


async def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="APEX eval runner")
    parser.add_argument("--id", help="Run single eval by ID")
    parser.add_argument("--type", help="Run evals of a specific type")
    parser.add_argument("--baseline", action="store_true", help="Save results as baseline")
    parser.add_argument("--compare", action="store_true", help="Compare against baseline")
    parser.add_argument("--delay", type=float, default=3.0,
                        help="Seconds to wait between evals (avoid RPM limits, default 3)")
    args = parser.parse_args()

    evals = load_suite(eval_id=args.id, eval_type=args.type)
    if not evals:
        print("No matching evals found.")
        return

    print(f"Running {len(evals)} eval(s)...")
    cfg = load_config()
    state = load_state()

    run_id = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    start_time = datetime.now(timezone.utc)
    results = []

    for i, eval_case in enumerate(evals, 1):
        print(f"\nRunning {eval_case['id']}: {eval_case['input'][:60]}...")
        result = await run_eval(eval_case, cfg, state)
        results.append(result)
        print_result(result, i, len(evals))

        # Delay between evals to avoid RPM limits
        if i < len(evals):
            await asyncio.sleep(args.delay)

    elapsed = (datetime.now(timezone.utc) - start_time).total_seconds()
    print_summary(results, elapsed)

    path = save_results(results, run_id)
    print(f"\nResults saved to: {path}")

    if args.baseline:
        with open(BASELINE_PATH, "w", encoding="utf-8") as f:
            json.dump({"run_id": run_id, "results": results}, f, indent=2)
        print(f"Baseline saved to: {BASELINE_PATH}")

    if args.compare:
        compare_to_baseline(results)


if __name__ == "__main__":
    asyncio.run(main())
