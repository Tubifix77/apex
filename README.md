# APEX — Adaptive Priority Execution Orchestrator

> Free-ride AI orchestration. Zero cost. Multiple providers. Parallel execution.

APEX decomposes a goal into a task DAG, routes subtasks to the best available free-tier API, dispatches independent branches in parallel, and synthesises a coherent final answer — all without spending a penny.

## How it works

```
Goal → Planner → Task DAG → Parallel Execution → Validator → Synthesis
```

- **Trivial queries** skip the planner entirely — single call, zero overhead
- **Complex goals** are decomposed into parallel subtasks routed by difficulty
- **Web search** is auto-injected for research tasks and recency queries
- **Failover** walks the provider ladder automatically when quotas hit
- **Validator pass** before synthesis catches gaps and contradictions

## Quick start

```bash
pip install flask aiohttp pyyaml
```

1. Add your API keys to `config.yaml` (or paste them in the web UI)
2. Run the web UI: `python app.py` → open http://localhost:5000
3. Or use the CLI: `python main.py "your question here"`

## CLI

```bash
# Ask anything
python main.py "Compare Python and Go for REST APIs"

# Force a specific provider
python main.py "What is 2+2?" --provider ollama_local

# Show routing and token details
python main.py "Analyse AI risks in healthcare" --verbose

# Check provider status and quota
python main.py --status
```

## Providers

All free. No credit card required for the permanently-free ones.

| Provider | Model | Free tier | Notes |
|---|---|---|---|
| **Gemini 2.5 Flash** | gemini-2.5-flash | 1500 req/day | Default floor |
| **Groq** | llama-3.3-70b-versatile | 100K tokens/day | Fast |
| **Cerebras** | llama3.1-8b | Free tier | |
| **Ollama** | any local model | Unlimited | Requires Ollama running |

Premium synthesis (Claude, GPT-4o) supported in config — bring your own key.

## Web UI

```bash
python app.py
```

Dashboard shows live provider status, quota remaining, and job history.
API keys tab — paste keys, hit Save. No restart needed.
New job tab — Auto (floor model), Auto (APEX routing), or direct provider.

## Architecture

```
planner.py      — LLM task decomposition + trivial detection
executor.py     — async parallel dispatch, validator pass, web search
scheduler.py    — difficulty routing, dynamic floor detection
search.py       — DuckDuckGo web search, no API key needed
adapters/       — universal OpenAI-compatible adapter (cloud + Ollama)
config.yaml     — all providers pre-filled, paste key to activate
```

## Design principles

- `config.yaml` is the single source of truth — no hardcoded provider data
- Trivial queries: 0 planning tokens, 0 synthesis tokens
- Fallback never retries the same failed provider
- Web search auto-injected for difficulty≥3 or recency keywords
- Validator brief guides synthesis on gaps and contradictions

## License

MIT
