"""
main.py — APEX CLI entry point.
Run a goal through the full pipeline without needing the Flask server.

Usage:
  python main.py "your goal here"
  python main.py "your goal here" --provider groq
  python main.py "your goal here" --verbose
  python main.py --status
"""
import asyncio
import argparse
import sys
import os

sys.path.insert(0, os.path.dirname(__file__))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from config_loader import load_config, get_active_providers, get_floor
from quota_state import load_state, get_summary
from planner import plan
from executor import execute
from scheduler import get_adapter, find_floor, pick_provider, _available_providers


def print_status():
    """Show current provider status and quota."""
    cfg = load_config()
    state = load_state()
    summary = get_summary(state)

    print(f"\nAPEX provider status")
    print(f"{'='*50}")
    print(f"  Floor:     {cfg.floor_provider}")
    print(f"  Synthesis: {cfg.synthesis_provider}")
    print()

    for key, p in cfg.providers.items():
        if not p.enabled:
            continue
        has_key = bool(p.api_key) or p.quota.type == "unlimited"
        ps = summary.get(key, {})
        used = ps.get("requests_today", 0)
        avail = ps.get("available", True)

        if p.quota.type == "daily" and p.quota.rpd_limit:
            quota_str = f"{p.quota.rpd_limit - used}/{p.quota.rpd_limit} today"
        elif p.quota.type == "credits":
            quota_str = "trial credits"
        else:
            quota_str = "unlimited"

        status = "ready" if (has_key and avail) else ("no key" if not has_key else "exhausted")
        marker = "+" if status == "ready" else "-"
        print(f"  [{marker}] {p.display_name:<30} score={p.capability_score}  {quota_str}  ({status})")

    print()


async def run_goal(goal: str, force_provider: str = None, verbose: bool = False):
    """Run a goal through APEX and print the result."""
    cfg = load_config()
    state = load_state()

    # Check we have at least one provider
    available = _available_providers(cfg, state)
    if not available:
        print("ERROR: No providers available. Check your API keys with: python main.py --status")
        sys.exit(1)

    if verbose:
        print(f"\nGoal: {goal}")
        print(f"Available providers: {[p.key for p in available]}")
        print()

    # If a specific provider is forced, bypass the planner and run direct
    if force_provider:
        p = cfg.providers.get(force_provider)
        if not p:
            print(f"ERROR: Unknown provider '{force_provider}'")
            sys.exit(1)
        if not p.api_key and p.quota.type != "unlimited":
            print(f"ERROR: No API key set for '{force_provider}'")
            sys.exit(1)
        try:
            adapter = get_adapter(p, state)
        except NotImplementedError as e:
            print(f"ERROR: {e}")
            sys.exit(1)

        if verbose:
            print(f"Direct mode: {p.display_name}")
        result = await adapter.complete(goal)
        if result.success:
            print(result.output)
            if verbose:
                print(f"\n[{p.display_name} · {p.model_id} · {result.tokens_used} tokens]")
        else:
            print(f"ERROR: {result.error}")
            sys.exit(1)
        return

    # Full APEX pipeline
    floor = find_floor(cfg, state)
    if not floor:
        print("ERROR: Floor provider unavailable. Check quota status with: python main.py --status")
        sys.exit(1)

    if verbose:
        print(f"Planning with: {floor.display_name}")

    floor_adapter = get_adapter(floor, state)
    dag = await plan(goal, floor_adapter)

    if verbose:
        tasks = [t for t in dag.tasks if t.id != "SYNTH"]
        print(f"Tasks planned: {len(tasks)} + synthesis")
        for t in tasks:
            print(f"  [{t.id}] diff={t.difficulty} parallel={t.parallelizable} — {t.description[:60]}")
        print()

    dag = await execute(dag, cfg, state)

    # Get final output
    synth = dag.get("SYNTH")
    if synth and synth.status == "done" and synth.output:
        print(synth.output)
        if verbose:
            providers_used = list({t.provider for t in dag.tasks if t.provider})
            total_tokens = sum(t.tokens for t in dag.tasks)
            print(f"\n[{' + '.join(providers_used)} · {total_tokens} tokens]")
    else:
        # Check if any task succeeded
        done = [t for t in dag.tasks if t.status == "done" and t.output and t.id != "SYNTH"]
        if done:
            print(done[-1].output)
            if verbose:
                print(f"\n[partial — {done[-1].provider}]")
        else:
            errors = [t.error for t in dag.tasks if t.error]
            print(f"ERROR: All tasks failed.")
            if errors:
                print(f"  Last error: {errors[-1][:200]}")
            sys.exit(1)


def main():
    parser = argparse.ArgumentParser(
        description="APEX — Adaptive Priority Execution Orchestrator",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py "What is the capital of Denmark?"
  python main.py "Compare Python and Go for REST APIs"
  python main.py "Analyse the risks of AI in healthcare" --verbose
  python main.py "Translate hello to French" --provider groq
  python main.py --status
        """
    )
    parser.add_argument("goal", nargs="?", help="Goal or question to process")
    parser.add_argument("--provider", "-p", help="Force a specific provider (bypasses routing)")
    parser.add_argument("--verbose", "-v", action="store_true", help="Show planning and routing details")
    parser.add_argument("--status", "-s", action="store_true", help="Show provider status and quota")

    args = parser.parse_args()

    if args.status:
        print_status()
        return

    if not args.goal:
        parser.print_help()
        sys.exit(0)

    asyncio.run(run_goal(args.goal, args.provider, args.verbose))


if __name__ == "__main__":
    main()
