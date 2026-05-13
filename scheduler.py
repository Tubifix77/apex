"""
scheduler.py — picks the right provider for a task.
Phase 2: difficulty-based routing — hard tasks go to the best available model.
"""
from config_loader import ApexConfig
from quota_state import is_available

OPENAI_COMPATIBLE = {
    "gemini_25_flash", "gemini_25_pro",
    "groq", "cerebras", "sambanova", "deepseek",
    "openrouter", "ollama_local", "gpt4o",
}

CUSTOM_ADAPTERS = {
    "claude",  # Anthropic format — stub ready, adapter not yet implemented
}

# Minimum capability score required per difficulty level
# difficulty 1-2 → floor is fine
# difficulty 3   → prefer score >= 6
# difficulty 4   → prefer score >= 8
# difficulty 5   → synthesis, reserved provider
DIFFICULTY_MIN_SCORE = {1: 0, 2: 0, 3: 6, 4: 8, 5: 9}


def get_adapter(provider_config, state: dict):
    key = provider_config.key
    if key in OPENAI_COMPATIBLE:
        from adapters.gemini_flash import GeminiFlashAdapter
        return GeminiFlashAdapter(provider_config, state)
    if key in CUSTOM_ADAPTERS:
        raise NotImplementedError(f"Adapter for '{key}' not yet implemented")
    raise NotImplementedError(f"Unknown provider: {key}")


def _available_providers(cfg: ApexConfig, state: dict,
                         min_score: int = 0, exclude: set = None) -> list:
    """
    Return all enabled, available providers with capability >= min_score,
    sorted by capability descending. Excludes custom adapters without implementations.
    """
    exclude = exclude or set()
    candidates = []
    for p in cfg.providers.values():
        if not p.enabled: continue
        if p.key in CUSTOM_ADAPTERS: continue  # skip unimplemented
        if p.key in exclude: continue
        if not (p.api_key or p.quota.type == "unlimited"): continue
        if not is_available(state, p.key, p.quota.rpd_limit): continue
        if p.capability_score < min_score: continue
        candidates.append(p)
    return sorted(candidates, key=lambda p: p.capability_score, reverse=True)


def find_floor(cfg: ApexConfig, state: dict):
    """
    Dynamically find the best available floor provider.
    Used for: planning, validation, trivial tasks, last-resort fallback.
    Priority: config.floor_provider → best daily → any available.
    """
    preferred = cfg.providers.get(cfg.floor_provider)
    if preferred and preferred.enabled and preferred.key not in CUSTOM_ADAPTERS:
        if preferred.api_key or preferred.quota.type == "unlimited":
            if is_available(state, preferred.key, preferred.quota.rpd_limit):
                return preferred

    # Fall back to best available daily provider
    daily = [p for p in _available_providers(cfg, state)
             if p.quota.type in ("daily", "unlimited")]
    if daily:
        if daily[0].key != cfg.floor_provider:
            print(f"[scheduler] floor '{cfg.floor_provider}' unavailable, "
                  f"using '{daily[0].key}'")
        return daily[0]

    # Last resort: any available provider
    any_avail = _available_providers(cfg, state)
    if any_avail:
        print(f"[scheduler] no daily providers, using '{any_avail[0].key}'")
        return any_avail[0]

    return None


def pick_provider(cfg: ApexConfig, state: dict,
                  difficulty: int = 1, reserved: bool = False):
    """
    Phase 2 routing:
    - reserved=True → synthesis provider (hard reserved)
    - difficulty 4  → best available provider with score >= 8
    - difficulty 3  → best available provider with score >= 6
    - difficulty 1-2 → floor model is fine
    - Falls back down the ladder if preferred tier unavailable
    """
    # Synthesis reservation
    if reserved:
        synth = cfg.providers.get(cfg.synthesis_provider)
        if synth and synth.enabled and synth.api_key and synth.key not in CUSTOM_ADAPTERS:
            if is_available(state, synth.key, synth.quota.rpd_limit):
                print(f"[scheduler] SYNTH → {synth.key} (reserved)")
                return synth, get_adapter(synth, state)
        print(f"[scheduler] synthesis '{cfg.synthesis_provider}' unavailable, "
              f"falling back to difficulty routing")

    # Difficulty-based routing
    min_score = DIFFICULTY_MIN_SCORE.get(difficulty, 0)

    if min_score > 0:
        # Try to find a provider meeting the minimum capability
        candidates = _available_providers(cfg, state, min_score=min_score)
        if candidates:
            chosen = candidates[0]
            print(f"[scheduler] diff={difficulty} → {chosen.key} "
                  f"(score={chosen.capability_score})")
            return chosen, get_adapter(chosen, state)
        # No provider meets min_score — fall through to floor
        print(f"[scheduler] no provider with score>={min_score} for diff={difficulty}, "
              f"using floor")

    # Floor fallback for easy tasks or when no capable provider available
    floor = find_floor(cfg, state)
    if floor:
        return floor, get_adapter(floor, state)

    return None, None
