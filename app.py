"""
app.py — Flask web UI for APEX.
Run: python app.py  (from D:\AI\claude-sandbox\apex\)
Then open: http://localhost:5000
"""
import asyncio
import os
import re
from datetime import datetime, timezone
from flask import Flask, render_template, jsonify, request

from config_loader import load_config, get_floor
from quota_state import load_state, get_summary
from scheduler import pick_provider, get_adapter

app = Flask(__name__)
_cfg = None
_state = None
_history = []


def get_cfg():
    global _cfg
    if _cfg is None:
        _cfg = load_config()
    return _cfg


def get_state():
    global _state
    if _state is None:
        _state = load_state()
    return _state


def provider_status_list():
    cfg = get_cfg()
    state = get_state()
    summary = get_summary(state)
    result = []
    for key, p in cfg.providers.items():
        ps = summary.get(key, {})
        has_key = bool(p.api_key) or p.quota.type == "unlimited"
        if p.quota.type == "daily" and p.quota.rpd_limit:
            used = ps.get("requests_today", 0)
            quota_str = f"{p.quota.rpd_limit - used} / {p.quota.rpd_limit} today"
        elif p.quota.type == "credits":
            quota_str = "trial credits"
        else:
            quota_str = "unlimited"
        tier = "floor" if p.is_floor else ("premium" if p.capability_score >= 8 else ("mid" if p.capability_score >= 6 else "free"))
        result.append({
            "key": key,
            "name": p.display_name,
            "model_id": p.model_id,
            "tier": tier,
            "quota": quota_str,
            "key_set": has_key,
            "no_key_needed": p.quota.type == "unlimited" or p.api_key_env is None,
            "enabled": p.enabled,
            "available": p.enabled and has_key and (ps.get("available", True) if p.quota.type != "unlimited" else True),
            "score": p.capability_score,
            "verified_date": p.verified_date,
        })
    return result


def dashboard_metrics():
    providers = provider_status_list()
    active = sum(1 for p in providers if p["available"])
    cfg = get_cfg()
    state = get_state()
    floor_key = cfg.floor_provider
    floor_p = cfg.providers.get(floor_key)
    floor_used = state.get("providers", {}).get(floor_key, {}).get("requests_today", 0)
    floor_left = (floor_p.quota.rpd_limit - floor_used) if floor_p and floor_p.quota.rpd_limit else "?"
    jobs_today = sum(1 for h in _history if h.get("date") == datetime.now(timezone.utc).date().isoformat())
    return {
        "active_providers": active,
        "total_providers": len(providers),
        "floor_quota_left": floor_left,
        "floor_quota_total": floor_p.quota.rpd_limit if floor_p else 1500,
        "jobs_today": jobs_today,
        "synthesis_provider": cfg.synthesis_provider,
    }


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/dashboard")
def api_dashboard():
    return jsonify({"metrics": dashboard_metrics(), "providers": provider_status_list()})


@app.route("/api/history")
def api_history():
    return jsonify({"history": list(reversed(_history[-50:]))})


@app.route("/api/debug")
def api_debug():
    global _cfg
    _cfg = None
    cfg = get_cfg()
    out = []
    for key, p in cfg.providers.items():
        out.append({
            "key": key,
            "enabled": p.enabled,
            "has_key": bool(p.api_key),
            "key_preview": (p.api_key[:10] + "...") if p.api_key else "EMPTY",
            "endpoint": p.endpoint,
            "model_id": p.model_id,
            "is_floor": p.is_floor,
            "available_check": p.enabled and bool(p.api_key),
        })
    return jsonify({
        "floor": cfg.floor_provider,
        "synthesis": cfg.synthesis_provider,
        "config_path": os.path.abspath("config.yaml"),
        "providers": out,
    })


@app.route("/api/save_key", methods=["POST"])
def api_save_key():
    global _cfg
    data = request.json
    provider_key = data.get("provider_key", "")
    api_key = data.get("api_key", "").strip()
    if not provider_key:
        return jsonify({"ok": False, "error": "Missing provider_key"}), 400
    try:
        with open("config.yaml", encoding="utf-8") as f:
            lines = f.readlines()
        in_block = False
        key_replaced = False
        enabled_replaced = False
        new_lines = []
        for line in lines:
            if re.match(rf"^  {re.escape(provider_key)}:\s*$", line):
                in_block = True
            elif in_block and re.match(r"^  \w[\w_]+:\s*$", line) and not re.match(rf"^  {re.escape(provider_key)}:", line):
                in_block = False
            if in_block:
                if re.match(r"^    api_key:\s", line) and "api_key_env" not in line:
                    line = f"    api_key: '{api_key}'\n"
                    key_replaced = True
                elif api_key and re.match(r"^    enabled:\s", line) and not enabled_replaced:
                    line = f"    enabled: true\n"
                    enabled_replaced = True
            new_lines.append(line)
        if not key_replaced:
            return jsonify({"ok": False, "error": f"api_key field not found for '{provider_key}'"}), 500
        with open("config.yaml", "w", encoding="utf-8") as f:
            f.writelines(new_lines)
        _cfg = None
        cfg = get_cfg()
        p = cfg.providers.get(provider_key)
        print(f"[save_key] {provider_key}: key={'SET('+p.api_key[:6]+')' if p and p.api_key else 'EMPTY'}, enabled={p.enabled if p else '?'}")
        return jsonify({"ok": True})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/toggle_provider", methods=["POST"])
def api_toggle():
    global _cfg
    data = request.json
    provider_key = data.get("provider_key", "")
    enabled = data.get("enabled", True)
    try:
        with open("config.yaml", encoding="utf-8") as f:
            lines = f.readlines()
        in_block = False
        new_lines = []
        for line in lines:
            if re.match(rf"^  {re.escape(provider_key)}:\s*$", line):
                in_block = True
            elif in_block and re.match(r"^  \w[\w_]+:\s*$", line):
                in_block = False
            if in_block and re.match(r"^    enabled:\s", line):
                line = f"    enabled: {'true' if enabled else 'false'}\n"
            new_lines.append(line)
        with open("config.yaml", "w", encoding="utf-8") as f:
            f.writelines(new_lines)
        _cfg = None
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/test_provider", methods=["POST"])
def api_test_provider():
    """Test a specific provider directly — bypasses scheduler routing."""
    data = request.json
    provider_key = data.get("provider_key", "")
    prompt = data.get("prompt", "Say hello in exactly 5 words.").strip()
    if not provider_key:
        return jsonify({"ok": False, "error": "Missing provider_key"}), 400

    cfg = get_cfg()
    state = get_state()
    p = cfg.providers.get(provider_key)
    if not p:
        return jsonify({"ok": False, "error": f"Unknown provider: {provider_key}"}), 404
    if not p.enabled:
        return jsonify({"ok": False, "error": f"{p.display_name} is disabled"}), 400
    if not p.api_key and p.quota.type != "unlimited":
        return jsonify({"ok": False, "error": f"No API key set for {p.display_name}"}), 400

    try:
        adapter = get_adapter(p, state)
    except NotImplementedError as e:
        return jsonify({"ok": False, "error": str(e)}), 400

    async def _run():
        return await adapter.complete(prompt)

    result = asyncio.run(_run())
    return jsonify({
        "ok": result.success,
        "provider": p.display_name,
        "model": p.model_id,
        "output": result.output,
        "tokens": result.tokens_used,
        "error": result.error or "",
    })


@app.route("/api/run_job", methods=["POST"])
def api_run_job():
    data = request.json
    prompt = data.get("prompt", "").strip()
    force_provider = data.get("provider_key", "").strip()  # optional override
    if not prompt:
        return jsonify({"ok": False, "error": "Empty prompt"}), 400

    cfg = get_cfg()
    state = get_state()

    # If a specific provider was requested, use it directly
    if force_provider:
        p = cfg.providers.get(force_provider)
        if not p:
            return jsonify({"ok": False, "error": f"Unknown provider: {force_provider}"}), 404
        try:
            provider_cfg = p
            adapter = get_adapter(p, state)
        except NotImplementedError as e:
            return jsonify({"ok": False, "error": str(e)}), 400
    else:
        floor = cfg.providers.get(cfg.floor_provider)
        print(f"[run_job] floor={cfg.floor_provider}, key={'SET' if floor and floor.api_key else 'EMPTY'}, enabled={floor.enabled if floor else '?'}")
        provider_cfg, adapter = pick_provider(cfg, state, difficulty=1)
        if adapter is None:
            if floor and not floor.api_key:
                msg = f"No API key set for floor provider '{cfg.floor_provider}'. Go to API keys tab."
            elif floor and not floor.enabled:
                msg = f"Floor provider '{cfg.floor_provider}' is disabled."
            else:
                msg = "No provider available. Check API keys tab."
            return jsonify({"ok": False, "error": msg}), 503

    run_id = f"run_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"

    async def _run():
        return await adapter.complete(prompt)

    result = asyncio.run(_run())

    entry = {
        "run_id": run_id,
        "date": datetime.now(timezone.utc).date().isoformat(),
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "goal": prompt[:120],
        "provider": provider_cfg.display_name,
        "model": provider_cfg.model_id,
        "tasks": 1,
        "status": "done" if result.success else "error",
        "output": result.output if result.success else "",
        "error": result.error or "",
        "tokens": result.tokens_used,
    }
    _history.append(entry)

    return jsonify({
        "ok": result.success,
        "run_id": run_id,
        "output": result.output,
        "provider": provider_cfg.display_name,
        "model": provider_cfg.model_id,
        "tokens": result.tokens_used,
        "error": result.error or "",
    })




@app.route("/api/run_job_dag", methods=["POST"])
def api_run_job_dag():
    """Run a job through the full APEX pipeline: plan -> parallel execute -> synthesise."""
    data = request.json
    prompt = data.get("prompt", "").strip()
    if not prompt:
        return jsonify({"ok": False, "error": "Empty prompt"}), 400

    cfg = get_cfg()
    state = get_state()

    # Get floor adapter for planning
    from scheduler import get_adapter as _get_adapter
    from planner import plan
    from executor import execute

    floor_p = cfg.providers.get(cfg.floor_provider)
    if not floor_p or not floor_p.api_key:
        return jsonify({"ok": False, "error": "Floor provider not configured — needed for planning"}), 503

    floor_adapter = _get_adapter(floor_p, state)

    async def _run():
        dag = await plan(prompt, floor_adapter)
        dag = await execute(dag, cfg, state)
        return dag

    dag = asyncio.run(_run())

    # Pull final output from SYNTH task
    synth = dag.get("SYNTH")
    final_output = synth.output if synth and synth.status == "done" else ""
    success = synth.status == "done" if synth else False

    run_id = f"run_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
    total_tokens = sum(t.tokens for t in dag.tasks)

    providers_used = list({t.provider for t in dag.tasks if t.provider})

    entry = {
        "run_id": run_id,
        "date": datetime.now(timezone.utc).date().isoformat(),
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "goal": prompt[:120],
        "provider": ", ".join(providers_used),
        "model": "DAG",
        "tasks": len(dag.tasks),
        "status": "done" if success else "error",
        "output": final_output,
        "error": synth.error if synth and synth.error else "",
        "tokens": total_tokens,
    }
    _history.append(entry)

    return jsonify({
        "ok": success,
        "run_id": run_id,
        "output": final_output,
        "dag": dag.summary(),
        "providers": providers_used,
        "total_tokens": total_tokens,
        "error": synth.error if synth and not success else "",
    })


@app.route("/api/ollama_models")
def api_ollama_models():
    """Fetch installed Ollama models from localhost:11434/api/tags."""
    import urllib.request, json as _json
    try:
        cfg = get_cfg()
        p = cfg.providers.get("ollama_local")
        # derive base from endpoint e.g. http://localhost:11434/v1 -> http://localhost:11434
        base = p.endpoint.rstrip("/v1").rstrip("/") if p else "http://localhost:11434"
        url = f"{base}/api/tags"
        with urllib.request.urlopen(url, timeout=3) as resp:
            data = _json.loads(resp.read())
        models = [m["name"] for m in data.get("models", [])]
        return jsonify({"ok": True, "models": models})
    except Exception as e:
        return jsonify({"ok": False, "models": [], "error": str(e)})


@app.route("/api/set_ollama_model", methods=["POST"])
def api_set_ollama_model():
    """Save chosen Ollama model_id to config.yaml."""
    global _cfg
    import re as _re
    data = request.json
    model = data.get("model", "").strip()
    if not model:
        return jsonify({"ok": False, "error": "No model specified"}), 400
    try:
        with open("config.yaml", encoding="utf-8") as f:
            lines = f.readlines()
        in_block = False
        new_lines = []
        replaced = False
        for line in lines:
            if _re.match(r"^  ollama_local:\s*$", line):
                in_block = True
            elif in_block and _re.match(r"^  \w[\w_]+:\s*$", line):
                in_block = False
            if in_block and _re.match(r"^    model_id:\s", line) and not replaced:
                line = f"    model_id: {model}\n"
                replaced = True
            new_lines.append(line)
        if not replaced:
            return jsonify({"ok": False, "error": "model_id field not found"}), 500
        with open("config.yaml", "w", encoding="utf-8") as f:
            f.writelines(new_lines)
        _cfg = None
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

if __name__ == "__main__":
    print("APEX starting — open http://localhost:5000")
    print(f"Config: {os.path.abspath('config.yaml')}")
    cfg = get_cfg()
    floor = cfg.providers.get(cfg.floor_provider)
    print(f"Floor provider: {cfg.floor_provider} — key={'SET' if floor and floor.api_key else 'NOT SET'}")
    app.run(debug=True, port=5000, use_reloader=False)
