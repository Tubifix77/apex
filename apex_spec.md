# APEX — Adaptive Priority Execution Orchestrator

> **Status:** Spec only — not yet implemented
> **Lineage:** Spawned from MinionAI (local swarm) — APEX is the cloud-tier counterpart
> **Core insight:** Free API tiers are compute. Treat them like a job scheduler treats heterogeneous machines.

---

## What it is

A Python orchestrator that:
1. **Decomposes** a goal into a task DAG (directed acyclic graph), scored by difficulty
2. **Dispatches** tasks in parallel where dependency allows, hardest tasks to best available models
3. **Routes down** the capability ladder as free quotas deplete
4. **Reserves** one premium shot for final synthesis + error repair
5. **Falls back** to a permanent free floor (Gemini 2.0 Flash) if everything else is exhausted

---

## The Key Design Constraints (non-negotiable)

| Constraint | Rationale |
|---|---|
| **Reserve best model for synthesis, not execution** | Final coherence + error repair is harder than any individual subtask. Burning a premium model on a subtask and leaving synthesis to Flash is the worst possible trade. |
| **Synthesis slot is a hard reservation** | Not "use what's left." Protected from the moment the job starts. If premium quota is gone before synthesis, the run fails gracefully rather than producing incoherent output. |
| **Validator pass before synthesis** | Floor model scores/flags mid-tier outputs before handing to premium model. Premium model gets a brief, not garbage. |
| **Planner runs on floor model** | Decomposition and scoring doesn't need intelligence — it needs reliability. Save premium quota for execution and synthesis. |
| **Parallel dispatch where DAG allows** | Don't wait for every reply. Independent branches run concurrently. |
| **Provider list is fully configurable** | Free tiers change constantly. config.yaml is the single source of truth. Providers can be toggled off, updated, or new ones added without touching code. |

---
## Architecture

```
Goal (user input)
    │
    ▼
┌─────────────────────────────────────────┐
│  PLANNER  (floor model — Gemini Flash)  │
│  - Decomposes goal into tasks           │
│  - Assigns difficulty score 1-5         │
│  - Maps dependencies → DAG             │
│  - Classifies: sequential / parallel    │
└────────────────┬────────────────────────┘
                 │  Task DAG
                 ▼
┌─────────────────────────────────────────┐
│  SCHEDULER  (pure Python, no LLM)       │
│  - Reads quota state from state.json    │
│  - Matches tasks to available models    │
│  - Hardest task → best available model  │
│  - Dispatches parallel branches         │
│  - Re-routes on quota hit / error       │
│  - HOLDS synthesis slot in reserve      │
└────────────────┬────────────────────────┘
                 │  Dispatched tasks
                 ▼
┌─────────────────────────────────────────┐
│  EXECUTOR POOL  (async, parallel)       │
│  - Thin adapter per provider            │
│  - Returns: output + tokens used        │
│  - Updates quota state on each call     │
│  - Partial outputs preserved for        │
│    handoff if quota hits mid-task       │
└────────────────┬────────────────────────┘
                 │  Raw outputs
                 ▼
┌─────────────────────────────────────────┐
│  VALIDATOR  (floor model — Gemini Flash)│
│  - Flags errors, contradictions, gaps   │
│  - Produces synthesis brief             │
└────────────────┬────────────────────────┘
                 │  Brief + outputs
                 ▼
┌─────────────────────────────────────────┐
│  SYNTHESISER  (reserved premium model)  │
│  ONE SHOT — hard reserved from start    │
│  - Reconciles all outputs               │
│  - Fixes errors flagged by validator    │
│  - Produces final coherent result       │
└─────────────────────────────────────────┘
```

---
## Provider Landscape (verified May 2026)

**Permanently free (daily reset):**

| Provider | Model ID | RPM | RPD | Notes |
|---|---|---|---|---|
| Google AI Studio | `gemini-2.0-flash` | 15 | 1,500 | **Best floor — most generous** |
| Google AI Studio | `gemini-2.5-flash` | 10 | 1,500 | Newer, slightly smarter, lower RPM |
| Google AI Studio | `gemini-2.5-pro` | 5 | **50** | Too low for execution, ok for synthesis |
| Groq | `llama-3.3-70b-versatile` | unlimited | ~1,000 | TPM-capped at 6K/min |
| Cerebras | `llama-3.3-70b` | 30 | ~1,700 | 60K TPM — highest free throughput |
| SambaNova | `Meta-Llama-3.3-70B-Instruct` | varies | varies | 294 TPS, DeepSeek R1 also available |
| OpenRouter | `*:free` suffix models | 20 | 200 | 11+ models, rotate — not guaranteed |
| Cloudflare Workers AI | `@cf/meta/llama-3.3-70b` | varies | ~300 | Low limits, useful as last resort |

**Trial credits (one-time, then paid):**

| Provider | Model ID | Free Credits | Notes |
|---|---|---|---|
| Anthropic | `claude-sonnet-4-5` | Limited trial | **Best synthesis model** |
| OpenAI | `gpt-4o` | $5 trial (3 months) | Strong reasoning |
| DeepSeek | `deepseek-reasoner` | 10M tokens | R1, OpenAI-compatible |
| Mistral | `mistral-small-latest` | ~86K req/day theoretical | 1 req/sec max, often slow |

**Removed from original spec (wrong):**
- ~~Gemini 2.0 Pro~~ — 50 req/day free, effectively useless for execution
- ~~Grok free tier~~ — no confirmed permanently free API tier as of May 2026
- ~~DeepSeek "free tier"~~ — trial credits only, not recurring

> The floor model is `gemini-2.0-flash` — 15 RPM, 1500 RPD, 1M context, permanently free, no credit card.
> `gemini-2.5-flash` is the upgrade path when it becomes more generous.

---
## Config System Design

`config.yaml` is the single source of truth for all provider definitions.
**No provider data is hardcoded in Python.** Adding or disabling a provider = edit the YAML, restart.

Each provider entry has:
- `enabled` — toggle off without deleting the config
- `model_id` — exact string sent to the API (the field most likely to break as providers update)
- `verified_date` — when this config was last confirmed working
- `quota.type` — `daily` / `credits` / `unlimited` — drives different tracking logic
- `capability_score` — 1-10, used by scheduler for task-to-model matching
- `is_floor` — exactly one provider marked true; always used for planning/validation

On first run, APEX reads config.yaml, checks which providers have API keys set,
and marks the rest as inactive. User only needs to paste keys — everything else is pre-filled.

---

## Difficulty Scale (1–5)

| Score | Meaning | Example |
|---|---|---|
| 1 | Trivial — lookup, reformat, summarise | "Summarise this paragraph" |
| 2 | Simple — single-domain reasoning | "List pros and cons of X" |
| 3 | Moderate — multi-source, structured output | "Research X, produce structured findings" |
| 4 | Hard — cross-domain reasoning, judgement | "Analyse trends across 3 datasets" |
| 5 | Synthesis only — hard reserved | Final coherence + repair pass |

---

## Task DAG Format

```json
{
  "goal": "Write a market analysis report on EV adoption in Scandinavia",
  "tasks": [
    {"id":"T1","description":"Research Norwegian EV stats","difficulty":3,"depends_on":[],"parallelizable":true},
    {"id":"T2","description":"Research Swedish EV stats","difficulty":3,"depends_on":[],"parallelizable":true},
    {"id":"T3","description":"Research Danish EV stats","difficulty":3,"depends_on":[],"parallelizable":true},
    {"id":"T4","description":"Analyse cross-country trends","difficulty":4,"depends_on":["T1","T2","T3"],"parallelizable":false},
    {"id":"SYNTH","description":"Final synthesis","difficulty":5,"depends_on":["T4"],"parallelizable":false,"reserved":true}
  ]
}
```

---
## Provider Adapter Interface

```python
class ProviderAdapter(ABC):
    @abstractmethod
    async def complete(self, task: Task, context: str) -> TaskResult:
        """Send task, return result + token usage."""
        pass

    @abstractmethod
    def is_available(self) -> bool:
        """Check quota state — not a live API call."""
        pass

    @abstractmethod
    def capability_score(self) -> int:
        """1-10 capability rank. Used for routing."""
        pass
```

Adapters: `GeminiFlashAdapter` (floor), `GeminiProAdapter`, `ClaudeAdapter`,
`GPT4oAdapter`, `GroqAdapter`, `CerebrasAdapter`, `SambanovaAdapter`,
`DeepSeekAdapter`, `OpenRouterAdapter`, `OllamaAdapter` (local fallback).

---

## Partial Handoff

If quota hits mid-task (429 or credit exhaustion):

```json
{
  "task_id": "T1",
  "status": "partial",
  "partial_output": "Norwegian EV market reached 82% new car share in 2024...",
  "completed_fraction": 0.6,
  "handoff_to": "groq_llama"
}
```

Next provider receives: original task + partial output + "continue from here".

---

## Validation Brief Format

```
VALIDATION BRIEF — Run run_20260503_142201

GOOD:
- T1: complete, factually consistent, well-structured
- T2: complete, minor formatting inconsistency

NEEDS FIXING:
- T3: missing 2023 data, references unverifiable source
- T4: conclusion contradicts T1 finding on charging infrastructure

GAPS:
- No mention of Denmark government incentive structure

SYNTHESISER INSTRUCTION:
Fix T3 gap, resolve T1/T4 contradiction, add incentive context. Unified report.
```

---

## Build Phases

- **Phase 0** — Skeleton: config.yaml loader, quota_state.json, GeminiFlash adapter, single task, verify quota updates
- **Phase 1** — DAG + Parallel: planner produces DAG, asyncio dispatch, dependency resolution
- **Phase 2** — Multi-provider + routing: 3+ adapters, difficulty matching, quota re-routing simulation
- **Phase 3** — Synthesis reservation + validator: hard reserve, validation brief, synthesis pass
- **Phase 4** — Partial handoff: 429 handling, continuation prompt, resume from partial

---
## File Structure

```
apex/
├── main.py              # CLI entry point
├── app.py               # Flask web UI server
├── config.yaml          # Provider definitions — edit this to add/remove providers
├── quota_state.json     # Runtime quota tracking (gitignored)
├── planner.py           # LLM task decomposition → DAG JSON
├── scheduler.py         # Pure Python routing logic
├── executor.py          # Async dispatch + result collection
├── validator.py         # Floor model validation pass
├── synthesiser.py       # Reserved premium synthesis call
├── ui_mockup.html       # Static UI reference
├── adapters/
│   ├── base.py          # ProviderAdapter abstract class
│   ├── gemini_flash.py  # Floor provider (gemini-2.0-flash)
│   ├── gemini_pro.py    # gemini-2.5-pro (synthesis candidate)
│   ├── claude.py        # claude-sonnet-4-5
│   ├── gpt4o.py         # gpt-4o
│   ├── groq.py          # llama-3.3-70b-versatile
│   ├── cerebras.py      # llama-3.3-70b (Cerebras)
│   ├── sambanova.py     # Llama + DeepSeek R1
│   ├── deepseek.py      # deepseek-reasoner
│   ├── openrouter.py    # *:free models
│   └── ollama.py        # local fallback (optional)
└── requirements.txt
```

---

## Relationship to MinionAI

| | MinionAI | APEX |
|---|---|---|
| Compute | Local Ollama (RTX 3080) | Cloud free tiers |
| Model size | 0.6B–8B | 7B–frontier |
| Cost | Electricity | Free within limits |
| Parallelism | Sequential (one GPU) | True parallel |
| Synthesis | N/A | Reserved premium shot |

MinionAI's OllamaAdapter can plug into APEX as a local tier below Gemini Flash.
Free, no rate limits, no internet required. Complementary, not competing.
