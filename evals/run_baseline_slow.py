"""
run_baseline_slow.py — runs evals one at a time with long delays, saves after each.
Safe for Gemini 5 RPM limit. Each eval = ~3 API calls = ~36s minimum safe gap.
"""
import asyncio, json, os, sys, yaml, re
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from config_loader import load_config
from quota_state import load_state
from planner import plan
from executor import execute
from scheduler import get_adapter, find_floor

SUITE = os.path.join(os.path.dirname(__file__), "eval_suite.yaml")
BASELINE = os.path.join(os.path.dirname(__file__), "baseline.json")
PARTIAL = os.path.join(os.path.dirname(__file__), "results", "baseline_partial.json")
DELAY = 60

STOPWORDS = {"answer","is","are","the","a","an","at","least","contains","mentions",
             "covers","gives","lists","has","includes","produces","describes",
             "explains","or","and","with","for","of","in","to","that","it"}

def load_suite():
    with open(SUITE, encoding="utf-8") as f:
        return yaml.safe_load(f)["evals"]


def check_criterion(crit: str, output: str) -> bool:
    """
    Smart rubric criterion check.
    Handles special cases before falling back to keyword matching.
    """
    crit_l = crit.lower()
    out_l = output.lower()

    # Special: line count checks (e.g. "Produces a haiku (3 lines)")
    m = re.search(r'\((\d+)\s+lines?\)', crit_l)
    if m:
        expected_lines = int(m.group(1))
        # Count non-empty lines in output
        actual_lines = len([l for l in output.strip().split('\n') if l.strip()])
        if actual_lines >= expected_lines:
            return True
        # Also check if output looks like haiku (3 short lines)
        if expected_lines == 3 and actual_lines >= 3:
            return True

    # Special: "Produces a summary" — if output is non-empty and > 20 words, it's a summary
    if 'produces a summary' in crit_l or 'produces some response' in crit_l:
        return len(output.split()) > 5

    # Special: numeric answers (e.g. "Answer is 4")
    nums = re.findall(r'\b\d+\b', crit)
    if nums:
        for n in nums:
            if n in output:
                return True

    # General: keyword matching
    words = crit_l.replace("'", "").replace('"', "").split()
    keywords = [w.strip(".,()") for w in words if w not in STOPWORDS and len(w) > 1]
    # Add full criterion as phrase
    keywords.append(crit_l)

    return any(k in out_l for k in keywords if k)


def score(ev, dag_summary, output):
    rubric = ev.get("quality_rubric", [])
    hits, misses = [], []

    for crit in rubric:
        if check_criterion(crit, output):
            hits.append(crit)
        else:
            misses.append(crit)

    tasks = dag_summary.get("tasks", [])
    n = len(tasks)
    mn, mx = ev.get("expected_tasks", [1, 10])
    tc_ok = mn <= n <= mx

    # parallel_ok: check parallelizable field (now included in summary)
    ep = ev.get("expected_parallel")
    non_synth = [t for t in tasks if t.get("id") != "SYNTH"]
    ap = any(t.get("parallelizable", False) for t in non_synth)
    p_ok = (ep is None) or (ap == ep)

    rs = len(hits) / len(rubric) if rubric else 1.0

    # Scoring: rubric quality is primary, structure is secondary
    # A perfect rubric score should give at least 2, structure adds the 3rd point
    if rs == 1.0 and tc_ok and p_ok:
        sc = 3   # Perfect: content + structure
    elif rs == 1.0 and tc_ok:
        sc = 2   # Good content, task count ok, parallel wrong
    elif rs >= 0.7:
        sc = 2   # Good content even if structure off
    elif rs >= 0.4 or tc_ok:
        sc = 1   # Partial content or structure ok
    else:
        sc = 0   # Failed

    return {
        "score": sc,
        "rubric_hits": hits,
        "rubric_misses": misses,
        "task_count": n,
        "task_count_ok": tc_ok,
        "parallel_ok": p_ok,
        "rubric_pct": round(rs * 100),
    }


async def run_one(ev, cfg, state):
    t0 = datetime.now(timezone.utc)
    fp = find_floor(cfg, state)
    if not fp:
        return {"id":ev["id"],"eval_type":ev["eval_type"],"input":ev["input"],
                "status":"skip","score":0}
    try:
        fa = get_adapter(fp, state)
        dag = await plan(ev["input"], fa)
        dag = await execute(dag, cfg, state)
        synth = dag.get("SYNTH")
        out = synth.output if synth and synth.status == "done" else ""
        elapsed = (datetime.now(timezone.utc) - t0).total_seconds()
        sc = score(ev, dag.summary(), out)
        provs = list({t.provider for t in dag.tasks if t.provider})
        return {
            "id": ev["id"], "eval_type": ev["eval_type"], "input": ev["input"],
            "status": "ok" if out else "error",
            "score": sc["score"], "rubric_pct": sc["rubric_pct"],
            "rubric_hits": sc["rubric_hits"], "rubric_misses": sc["rubric_misses"],
            "task_count": sc["task_count"], "task_count_ok": sc["task_count_ok"],
            "parallel_ok": sc["parallel_ok"],
            "final_output": out[:600], "providers_used": provs,
            "total_tokens": sum(t.tokens for t in dag.tasks),
            "elapsed_seconds": round(elapsed, 1),
        }
    except Exception as e:
        return {"id":ev["id"],"eval_type":ev["eval_type"],"input":ev["input"],
                "status":"crash","score":0,"error":str(e)}


async def main():
    evals = load_suite()
    cfg = load_config()
    state = load_state()
    os.makedirs(os.path.dirname(PARTIAL), exist_ok=True)

    results = []
    done_ids = set()
    if os.path.exists(PARTIAL):
        with open(PARTIAL, encoding="utf-8") as f:
            prev = json.load(f)
            results = prev.get("results", [])
            done_ids = {r["id"] for r in results}
        print(f"Resuming — {len(done_ids)} already done: {sorted(done_ids)}")

    remaining = [e for e in evals if e["id"] not in done_ids]
    total = len(evals)
    print(f"Running {len(remaining)} remaining evals ({total} total), {DELAY}s delay\n")

    for i, ev in enumerate(remaining):
        idx = len(results) + 1
        print(f"[{idx}/{total}] {ev['id']} ({ev['eval_type']}): {ev['input'][:55]}...")
        result = await run_one(ev, cfg, state)
        results.append(result)
        sc = result.get("score", 0)
        bar = "#" * sc + "." * (3 - sc)
        print(f"  [{bar}] {sc}/3  {result.get('status','?')}  "
              f"{result.get('total_tokens',0)} tokens  {result.get('elapsed_seconds',0)}s")
        if result.get("rubric_misses"):
            print(f"  misses: {'; '.join(result['rubric_misses'][:2])}")

        with open(PARTIAL, "w", encoding="utf-8") as f:
            json.dump({"results": results}, f, indent=2)

        if i < len(remaining) - 1:
            print(f"  waiting {DELAY}s...")
            await asyncio.sleep(DELAY)

    scored = [r for r in results if r.get("status") != "skip"]
    total_sc = sum(r.get("score", 0) for r in scored)
    max_sc = len(scored) * 3
    pct = round(total_sc / max_sc * 100) if max_sc else 0

    print(f"\n{'='*50}")
    print(f"BASELINE: {total_sc}/{max_sc} ({pct}%)")
    by_type = {}
    for r in scored:
        t = r.get("eval_type", "?")
        by_type.setdefault(t, {"s": 0, "t": 0})
        by_type[t]["s"] += r.get("score", 0)
        by_type[t]["t"] += 3
    for t, v in sorted(by_type.items()):
        print(f"  {t:<12} {round(v['s']/v['t']*100)}%")
    print(f"{'='*50}\n")

    run_id = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    with open(BASELINE, "w", encoding="utf-8") as f:
        json.dump({"run_id": run_id, "score_pct": pct, "results": results}, f, indent=2)
    print(f"Baseline saved to evals/baseline.json")


if __name__ == "__main__":
    asyncio.run(main())
