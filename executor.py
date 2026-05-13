"""
executor.py — executes a TaskDAG, dispatching parallel branches with asyncio.

Phase 2 changes:
  1. Skip SYNTH on trivial DAGs (T1+SYNTH only, is_trivial=True) — saves ~40% tokens
  2. Validator pass before SYNTH on multi-task DAGs — catches content gaps
  3. Difficulty routing — routes hard tasks to best available model
"""
import asyncio
from planner import TaskDAG, Task
from scheduler import pick_provider, find_floor, get_adapter
from search import web_search, format_for_prompt
from quota_state import save_state


# ── helpers ──────────────────────────────────────────────────────────────────

def _is_trivial_dag(dag: TaskDAG) -> bool:
    """True if this is a direct/fallback DAG with only T1 + SYNTH."""
    non_synth = [t for t in dag.tasks if t.id != "SYNTH"]
    return len(non_synth) == 1 and non_synth[0].id == "T1"


async def _run_task(task: Task, adapter, state: dict, goal: str = "") -> Task:
    """Run a single task and update its state in place."""
    task.status = "running"
    print(f"[executor] running {task.id} (diff={task.difficulty}) via {adapter.config.display_name}")

    if goal and goal.strip() not in task.description:
        prompt = f"Original goal: {goal}\n\nYour specific subtask: {task.description}"
    else:
        prompt = task.description

    # Inject web search results for:
    #   - research tasks (difficulty >= 3), OR
    #   - any task asking about current/recent information
    _recency_words = ("2025", "2026", "2027", "latest", "current", "recent",
                      "now", "today", "this year", "trending", "popular now")
    _needs_search = (
        (task.difficulty >= 3 or any(w in task.description.lower() for w in _recency_words))
        and task.id != "SYNTH"
        and not task.reserved
    )
    if _needs_search:
        search_query = task.description[:120]
        results = await web_search(search_query, n=4)
        if results:
            search_context = format_for_prompt(results)
            prompt = f"{prompt}\n\n{search_context}\nUse the search results above to provide current, accurate information."

    result = await adapter.complete(prompt)
    if result.success:
        task.status = "done"
        task.output = result.output
        task.provider = result.provider_key
        task.tokens = result.tokens_used
        print(f"[executor] {task.id} done — {result.tokens_used} tokens")
    else:
        task.status = "error"
        task.error = result.error or "Unknown error"
        task.output = ""
        print(f"[executor] {task.id} error — {result.error}")
    return task


async def _run_with_fallback(task: Task, cfg, state: dict, goal: str = "") -> Task:
    """Try task on best provider for its difficulty, fall back on failure."""
    from scheduler import _available_providers
    tried = set()

    # Build ordered list of candidates upfront so we don't re-pick the same failed provider
    candidates = _available_providers(cfg, state)
    if not candidates:
        task.status = "error"
        task.error = "No providers available"
        return task

    for provider_cfg in candidates:
        if provider_cfg.key in tried:
            continue
        try:
            adapter = get_adapter(provider_cfg, state)
        except NotImplementedError:
            continue
        tried.add(provider_cfg.key)
        await _run_task(task, adapter, state, goal=goal)
        if task.status == "done":
            return task
        print(f"[executor] {task.id} failed on {provider_cfg.key}, trying next...")
        task.status = "waiting"
        task.output = ""
        task.error = ""

    task.status = "error"
    task.error = f"All providers failed: {list(tried)}"
    return task


async def _run_validator(dag: TaskDAG, cfg, state: dict) -> str:
    """
    Change 2: Validator pass — floor model reads all task outputs and produces
    a structured brief for SYNTH: what's covered, what's missing, what conflicts.
    Returns the brief as a string. Falls back gracefully if it fails.
    """
    done_tasks = [t for t in dag.tasks if t.status == "done" and t.id != "SYNTH" and t.output]
    if not done_tasks:
        return ""

    summaries = "\n\n".join(
        f"Task {t.id} ({t.description[:60]}):\n{t.output[:400]}"
        for t in done_tasks
    )

    prompt = f"""You are a quality checker for an AI orchestration system.

Original goal: {dag.goal}

Below are outputs from parallel research tasks:

{summaries}

Produce a brief structured validation report:
1. COVERED: what topics/aspects are well addressed across the outputs
2. GAPS: what the original goal asked for that is missing or thin
3. CONFLICTS: any contradictions between outputs (if none, say "none")
4. INSTRUCTION FOR SYNTHESIS: one sentence telling the synthesiser what to focus on

Be concise — this brief will be given to the final synthesis step."""

    floor = find_floor(cfg, state)
    if not floor:
        return ""

    try:
        adapter = get_adapter(floor, state)
        result = await adapter.complete(prompt)
        if result.success:
            print(f"[validator] brief generated — {result.tokens_used} tokens")
            return result.output
        else:
            print(f"[validator] failed: {result.error} — proceeding without brief")
            return ""
    except Exception as e:
        print(f"[validator] exception: {e} — proceeding without brief")
        return ""


async def execute(dag: TaskDAG, cfg, state: dict) -> TaskDAG:
    """
    Execute all tasks in the DAG respecting dependencies.
    Independent tasks are dispatched in parallel.

    Phase 2 behaviour:
    - Trivial DAGs (T1+SYNTH only): skip SYNTH, promote T1 output directly
    - Multi-task DAGs: run validator pass before SYNTH
    - Difficulty routing: hard tasks go to best available provider
    """
    max_rounds = 20
    trivial = _is_trivial_dag(dag)

    for round_num in range(max_rounds):
        ready = dag.ready_tasks()
        if not ready:
            if dag.is_complete():
                break
            # Resolve stuck tasks with broken dependencies
            for t in dag.tasks:
                if t.status == "waiting":
                    broken = [d for d in t.depends_on
                              if dag.get(d) and dag.get(d).status == "error"]
                    if broken:
                        t.status = "error"
                        t.error = f"Dependency failed: {broken}"
                        print(f"[executor] {t.id} skipped — dependency failed: {broken}")
            ready = dag.ready_tasks()
            if not ready:
                break

        synth_tasks = [t for t in ready if t.reserved or t.id == "SYNTH"]
        regular_tasks = [t for t in ready if not t.reserved and t.id != "SYNTH"]

        # Dispatch regular tasks in parallel
        if regular_tasks:
            await asyncio.gather(*[
                _run_with_fallback(task, cfg, state, goal=dag.goal)
                for task in regular_tasks
            ])

        # Handle synthesis
        for task in synth_tasks:

            # Change 1: trivial DAG — skip SYNTH, promote T1 output directly
            if trivial:
                t1 = dag.get("T1")
                if t1 and t1.status == "done":
                    task.status = "done"
                    task.output = t1.output
                    task.provider = t1.provider
                    task.tokens = 0
                    print(f"[executor] SYNTH skipped (trivial) — promoting T1 output directly")
                    continue
                # T1 failed — fall through to normal synthesis

            # Change 2: validator pass on multi-task DAGs
            validator_brief = ""
            if not trivial:
                validator_brief = await _run_validator(dag, cfg, state)

            # Build synthesis prompt
            prior_outputs = _build_synthesis_prompt(dag, task, validator_brief)

            # Change 3: difficulty routing — SYNTH routes to best available
            provider_cfg, adapter = pick_provider(cfg, state, difficulty=5, reserved=True)
            if adapter is None:
                provider_cfg, adapter = pick_provider(cfg, state, difficulty=4)
            if adapter is None:
                provider_cfg, adapter = pick_provider(cfg, state, difficulty=1)
            if adapter is None:
                floor = find_floor(cfg, state)
                if floor:
                    provider_cfg = floor
                    adapter = get_adapter(floor, state)

            if adapter is None:
                task.status = "error"
                task.error = "No provider available for synthesis"
                continue

            original_desc = task.description
            task.description = prior_outputs
            await _run_task(task, adapter, state)
            task.description = original_desc

        save_state(state)

    return dag


def _build_synthesis_prompt(dag: TaskDAG, synth_task: Task,
                             validator_brief: str = "") -> str:
    """
    Build synthesis prompt from task outputs + optional validator brief.
    The brief guides SYNTH on gaps and conflicts to address.
    """
    lines = [
        f"Original goal: {dag.goal}\n",
        "You are the final synthesis step. Produce one coherent, complete answer.\n",
    ]

    if validator_brief:
        lines.append("=== QUALITY BRIEF FROM VALIDATOR ===")
        lines.append(validator_brief)
        lines.append("=== END BRIEF ===\n")
        lines.append("Use the brief above to ensure your synthesis addresses all gaps "
                     "and resolves any conflicts.\n")

    lines.append("--- Task outputs ---\n")
    for t in dag.tasks:
        if t.id == synth_task.id:
            continue
        if t.status == "done" and t.output:
            lines.append(f"[{t.id}] {t.description[:80]}")
            lines.append(t.output)
            lines.append("")
        elif t.status == "error":
            lines.append(f"[{t.id}] {t.description[:80]} — FAILED (gap)")
            lines.append("")

    lines.append("Now produce the final synthesised answer:")
    return "\n".join(lines)
