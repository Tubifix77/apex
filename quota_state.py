"""
quota_state.py — persistent quota tracking across runs.
Saved to quota_state.json. Updated after every API call.
"""
import json
import os
from datetime import datetime, timezone
from typing import Optional

STATE_PATH = "quota_state.json"


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_state(path: str = STATE_PATH) -> dict:
    if not os.path.exists(path):
        return {"providers": {}, "last_updated": _now_utc()}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_state(state: dict, path: str = STATE_PATH):
    state["last_updated"] = _now_utc()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def get_provider_state(state: dict, key: str) -> dict:
    if key not in state["providers"]:
        state["providers"][key] = {
            "requests_today": 0,
            "tokens_this_minute": 0,
            "requests_this_minute": 0,
            "last_reset_date": datetime.now(timezone.utc).date().isoformat(),
            "last_minute_ts": _now_utc(),
            "available": True,
            "consecutive_errors": 0,
        }
    return state["providers"][key]


def record_request(state: dict, key: str, tokens_used: int = 0):
    """Call after every successful API request."""
    p = get_provider_state(state, key)
    today = datetime.now(timezone.utc).date().isoformat()

    # Reset daily counter if date changed
    if p.get("last_reset_date") != today:
        p["requests_today"] = 0
        p["last_reset_date"] = today

    p["requests_today"] = p.get("requests_today", 0) + 1
    p["consecutive_errors"] = 0
    p["available"] = True
    save_state(state)


def record_error(state: dict, key: str, is_quota: bool = False):
    """Call on 429 or quota exhaustion."""
    p = get_provider_state(state, key)
    p["consecutive_errors"] = p.get("consecutive_errors", 0) + 1
    if is_quota:
        p["available"] = False
        print(f"[quota] {key} marked unavailable — quota exhausted")
    save_state(state)


def is_available(state: dict, key: str, rpd_limit: Optional[int] = None) -> bool:
    p = get_provider_state(state, key)
    if not p.get("available", True):
        return False
    if rpd_limit and p.get("requests_today", 0) >= rpd_limit:
        p["available"] = False
        save_state(state)
        return False
    return True


def get_summary(state: dict) -> dict:
    """Returns display-ready summary for the dashboard."""
    return {
        k: {
            "requests_today": v.get("requests_today", 0),
            "available": v.get("available", True),
            "consecutive_errors": v.get("consecutive_errors", 0),
        }
        for k, v in state.get("providers", {}).items()
    }


if __name__ == "__main__":
    state = load_state()
    print("Current state:", json.dumps(get_summary(state), indent=2))
