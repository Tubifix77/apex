"""
planner.py — decomposes a goal into a task DAG using the floor model.
Returns a list of tasks with difficulty scores and dependency info.
The floor model is cheap and fast enough for this — no need to waste
premium quota on decomposition.
"""
import asyncio
import json
import re
from dataclasses import dataclass, field
from typing import List, Optional

PLANNER_SYSTEM = """You are a task decomposition engine for an AI orchestrator.
Given a goal, break it into 2-6 concrete subtasks.

Rules:
- Each task must be independently executable by an LLM
- Identify which tasks can run in PARALLEL (no dependencies) vs must be SEQUENTIAL
- Score difficulty 1-4 (5 is reserved for final synthesis)
  1=trivial, 2=simple, 3=moderate, 4=hard/complex reasoning
- The last task should ALWAYS be id "SYNTH" — final synthesis of all outputs
- SYNTH always depends on all other tasks and is never parallelizable
- Keep task descriptions clear and self-contained
- ONLY decompose if the goal genuinely benefits from parallel subtasks.
  If the goal is a single question, translation, calculation, or short creative
  task — return just ONE task plus SYNTH.

Respond ONLY with valid JSON, no markdown, no explanation:
{
  "tasks": [
    {
      "id": "T1",
      "description": "...",
      "difficulty": 3,
      "depends_on": [],
      "parallelizable": true
    },
    {
      "id": "SYNTH",
      "description": "Synthesise all findings into a coherent final answer",
      "difficulty": 5,
      "depends_on": ["T1", "T2"],
      "parallelizable": false,
      "reserved": true
    }
  ]
}"""

# Patterns that indicate a trivial single-call query
_TRIVIAL_PATTERNS = [
    r"^what is \d",                    # "what is 2+2", "what is 42"
    r"^what('s| is) the \w+ of \w+",   # "what is the capital of X"
    r"^translate .{1,30} to \w+$",     # "translate hello to French"
    r"^summaris[e|ing] this:",         # "summarise this: ..."
    r"^summarize this:",
    r"^write .{1,20} (haiku|poem|limerick|joke)",  # short creative
    r"^\?+$",                          # just punctuation
    r"^(hi|hello|hey|thanks|thank you)",
]

_TRIVIAL_COMPILED = [re.compile(p, re.IGNORECASE) for p in _TRIVIAL_PATTERNS]


def _is_trivial(goal: str) -> bool:
    """
    Fast local check — no LLM call needed.
    Returns True if the goal is clearly a single-call task.
    Criteria:
      - Very short (under 60 chars) AND single sentence AND no list markers
      - OR matches a known trivial pattern
      - AND does not contain multi-part markers (compare, analyse, cover, vs, and)
    """
    g = goal.strip()

    # Match known trivial patterns first
    for pattern in _TRIVIAL_COMPILED:
        if pattern.search(g):
            print(f"[planner] trivial pattern match — skipping decomposition")
            return True

    # Short single-sentence check
    if len(g) < 80:
        # No multi-part indicators
        multi_part = ["compare", "analyse", "analyze", " vs ", "cover ", "explain and",
                      "describe and", "list and", "pros and cons", "advantages and",
                      "pros and", "and cons", "list 5", "list 10", "give me 5", "give me 10"]
        if not any(mp in g.lower() for mp in multi_part):
            # Single question mark or no question mark — not a compound question
            if g.count("?") <= 1 and "\n" not in g:
                print(f"[planner] short single-question — skipping decomposition")
                return True

    return False


@dataclass
class Task:
    id: str
    description: str
    difficulty: int
    depends_on: List[str] = field(default_factory=list)
    parallelizable: bool = True
    reserved: bool = False
    # runtime state
    status: str = "waiting"
    output: str = ""
    provider: str = ""
    tokens: int = 0
    error: str = ""


@dataclass
class TaskDAG:
    goal: str
    tasks: List[Task]

    def get(self, task_id: str) -> Optional[Task]:
        return next((t for t in self.tasks if t.id == task_id), None)

    def ready_tasks(self) -> List[Task]:
        done_ids = {t.id for t in self.tasks if t.status == "done"}
        return [
            t for t in self.tasks
            if t.status == "waiting"
            and all(dep in done_ids for dep in t.depends_on)
        ]

    def is_complete(self) -> bool:
        return all(t.status in ("done", "error") for t in self.tasks)

    def summary(self) -> dict:
        return {
            "goal": self.goal,
            "tasks": [
                {
                    "id": t.id,
                    "description": t.description,
                    "difficulty": t.difficulty,
                    "status": t.status,
                    "provider": t.provider,
                    "tokens": t.tokens,
                    "output": t.output,
                    "error": t.error,
                    "reserved": t.reserved,
                    "parallelizable": t.parallelizable,
                }
                for t in self.tasks
            ]
        }


async def plan(goal: str, floor_adapter) -> TaskDAG:
    """
    Decompose a goal into a task DAG.
    Trivial queries skip the LLM planner entirely — zero tokens spent on planning.
    """
    # Fast path — no LLM call for trivial queries
    if _is_trivial(goal):
        return _direct_dag(goal)

    # Full LLM decomposition for complex goals
    prompt = f"Decompose this goal into subtasks:\n\n{goal}"
    result = await floor_adapter.complete(prompt, system=PLANNER_SYSTEM)

    if not result.success:
        print(f"[planner] floor model failed: {result.error} — using fallback single task")
        return _fallback_dag(goal)

    raw = result.output.strip()
    raw = re.sub(r"^```json\s*", "", raw)
    raw = re.sub(r"^```\s*", "", raw)
    raw = re.sub(r"```$", "", raw).strip()

    try:
        data = json.loads(raw)
        tasks = []
        for t in data.get("tasks", []):
            tasks.append(Task(
                id=t["id"],
                description=t["description"],
                difficulty=int(t.get("difficulty", 2)),
                depends_on=t.get("depends_on", []),
                parallelizable=t.get("parallelizable", True),
                reserved=t.get("reserved", False),
            ))
        if not tasks:
            return _fallback_dag(goal)
        if not any(t.id == "SYNTH" for t in tasks):
            all_ids = [t.id for t in tasks]
            tasks.append(Task(
                id="SYNTH",
                description="Synthesise all findings into a coherent final answer",
                difficulty=5,
                depends_on=all_ids,
                parallelizable=False,
                reserved=True,
            ))
        print(f"[planner] {len(tasks)} tasks planned for: {goal[:60]}")
        return TaskDAG(goal=goal, tasks=tasks)
    except (json.JSONDecodeError, KeyError) as e:
        print(f"[planner] JSON parse error: {e} — using fallback")
        return _fallback_dag(goal)


def _direct_dag(goal: str) -> TaskDAG:
    """
    Single-task DAG for trivial queries.
    Skips the planner LLM call entirely — zero planning tokens.
    SYNTH still runs so the output path is identical to the full pipeline.
    """
    print(f"[planner] direct DAG (trivial) for: {goal[:60]}")
    return TaskDAG(goal=goal, tasks=[
        Task(id="T1", description=goal, difficulty=1,
             depends_on=[], parallelizable=False),
        Task(id="SYNTH", description="Present the answer clearly and concisely",
             difficulty=5, depends_on=["T1"],
             parallelizable=False, reserved=True),
    ])


def _fallback_dag(goal: str) -> TaskDAG:
    """Single task + synthesis — used when planner LLM fails."""
    return TaskDAG(goal=goal, tasks=[
        Task(id="T1", description=goal, difficulty=3,
             depends_on=[], parallelizable=False),
        Task(id="SYNTH", description="Synthesise the result into a final answer",
             difficulty=5, depends_on=["T1"],
             parallelizable=False, reserved=True),
    ])
