"""
evals/run_baseline.py — standalone baseline runner.
Run this directly from PowerShell — it manages its own timing.
Uses 20s delay between evals to respect both Gemini (5 RPM) and Groq (12K TPM) limits.

Usage:
  cd D:\AI\claude-sandbox\apex
  python evals/run_baseline.py
"""
import asyncio
import json
import os
import sys
import yaml
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from config_loader import load_config
from quota_state import load_state
from planner import plan
from executor import execute
from scheduler import get_adapter, find_floor

SUITE_PATH = os.path.join(os.path.dirname(__file__), "eval_suite.yaml")
BASELINE_PATH = os.path.join(os.path.dirname(__file__), "baseline.json")
DELAY = 20  # seconds between evals — safe for both Gemini (5 RPM) and Groq TPM


def load_suite():
    with open(SUITE_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)["evals"]


def score_result(eval_case, dag_summary, final_output):
    rubric = eval_case.get("quality_rubric", [])
    hits, misses = [], []
    for criterion in rubric:
        stopwords = {"answer","is","are","the","a","an","at","least","contains",
                     "mentions","covers","gives","lists","has","includes","produces",
                     "describes","explains","or"}
        words = criterion.lower().replace("'","").replace('"',"").split()
        keywords = [w.strip(".,()") for w in words if w not in stopwords]
        keywords.append(criterion.lower())
        for w in criterion.split():
            w = w.strip(".,()").lower()
            if w.replace(".","").isdigit():
                keywords.append(w)
        if any(kw.lower() in final_output.lower() for kw in keywords if kw):
            hits.append(criterion)
        else:
            misses.append(criterion)

    tasks = dag_summary.get("tasks", [])
    n_tasks = len(tasks)
    min_t, max_t = eval_case.get("expected_tasks", [1, 10])
    task_count_ok = min_t <= n_tasks <= max_t
    expected_parallel = eval_case.get("expected_parallel", None)
    actual_parallel = any(t.get("parallelizable", False) for t in tasks if t.get("id") != "SYNTH")
    parallel_ok = (expected_parallel is None) or (actual_parallel == expected_parallel)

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
    }


async def run_one(eval_case, cfg, state):
    start = datetime.now(timezone.utc)
    floor_p = find_floor(cfg, state)
    if not floor_p:
        return {"id": eval_case["id"], "status": "skip", "score": 0,
                "eval_type": eval_case["eval_type"], "input": eval_case["input"]}
    try:
        floor_adapter = get_adapter(floor_p, state)
        dag = await plan(eval_case["input"], floor_adapter)
        dag = await execute(dag, cfg, state)
        synth = dag.get("SYNTH")
        final_output = synth.output if synth and synth.status == "done" else ""
        elapsed = (datetime.now(timezone.utc) - start).total_seconds()
        scoring = score_result(eval_case, dag.summary(), final_output)
        providers = list({t.provider for t in dag.tasks if t.provider})
        return {
            "id": eval_case["id"],
            "eval_type": eval_case["eval_type"],
            "input": eval_case["input"],
            "status": "ok" if final_output else "error",
            "score": scoring["score"],
            "rubric_pct": scoring["rubric_pct"],
            "rubric_hits": scoring["rubric_hits"],
            "rubric_misses": scoring["rubric_misses"],
            "task_count": scoring["task_count"],
            "task_count_ok": scoring["task_count_ok"],
            "parallel_ok": scoring["parallel_ok"],
            "final_output": final_output[:600],
            "providers_used": providers,
            "total_tokens": sum(t.tokens for t in dag.tasks),
            "elapsed_seconds": round(elapsed, 1),
        }
    except Exception as e:
        return {"id": eval_case["id"], "eval_type": eval_case["eval_type"],
                "input": eval_case["input"], "status": "crash", "score": 0, "error": str(e)}


async def main():
    evals = load_suite()
    cfg = load_config()
    state = load_state()
    results = []
    total = len(evals)

    print(f"Running {total} evals with {DELAY}s delay between each...")
    print(f"Estimated time: ~{total * DELAY // 60}m {total * DELAY % 60}s\n")

    for i, ev in enumerate(evals, 1):
        print(f"[{i}/{total}] {ev['id']} ({ev['eval_type']}): {ev['input'][:55]}...")
        result = await run_one(ev, cfg, state)
        results.append(result)

        score = result.get("score", 0)
        bar = "#" * score + "." * (3 - score)
        status = result.get("status", "?")
        tokens = result.get("total_tokens", 0)
        elapsed = result.get("elapsed_seconds", 0)
        misses = result.get("rubric_misses", [])
        print(f"  [{bar}] {score}/3  status={status}  tokens={tokens}  {elapsed}s")
        if misses:
            print(f"  misses: {'; '.join(misses[:2])}")

        # Save progress after every eval so a crash doesn't lose everything
        run_id = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        os.makedirs("evals/results", exist_ok=True)
        with open("evals/results/baseline_partial.json", "w", encoding="utf-8") as f:
            json.dump({"run_id": run_id, "results": results}, f, indent=2)

        if i < total:
            print(f"  waiting {DELAY}s...")
            await asyncio.sleep(DELAY)

    # Final summary
    scored = [r for r in results if r.get("status") != "skip"]
    total_score = sum(r.get("score", 0) for r in scored)
    max_score = len(scored) * 3
    pct = round(total_score / max_score * 100) if max_score else 0

    print(f"\n{'='*50}")
    print(f"BASELINE RESULTS: {total_score}/{max_score} ({pct}%)")

    by_type = {}
    for r in scored:
        t = r.get("eval_type", "?")
        by_type.setdefault(t, {"score": 0, "total": 0})
        by_type[t]["score"] += r.get("score", 0)
        by_type[t]["total"] += 3
    for t, s in sorted(by_type.items()):
        type_pct = round(s["score"] / s["total"] * 100)
        print(f"  {t:<12} {type_pct}%")
    print(f"{'='*50}")

    # Save as official baseline
    run_id = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    with open(BASELINE_PATH, "w", encoding="utf-8") as f:
        json.dump({"run_id": run_id, "score_pct": pct, "results": results}, f, indent=2)
    print(f"\nBaseline saved to evals/baseline.json")


if __name__ == "__main__":
    asyncio.run(main())
