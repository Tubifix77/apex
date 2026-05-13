"""
config_loader.py — reads config.yaml and returns validated provider configs.
Always open with utf-8 (config contains unicode characters).
"""
import yaml
from dataclasses import dataclass, field
from typing import Optional

CONFIG_PATH = "config.yaml"


@dataclass
class QuotaConfig:
    type: str  # daily / credits / unlimited
    rpm_limit: Optional[int] = None
    rpd_limit: Optional[int] = None
    tpm_limit: Optional[int] = None
    reset_utc: Optional[str] = None
    credits_remaining: Optional[float] = None


@dataclass
class ProviderConfig:
    key: str
    enabled: bool
    is_floor: bool
    display_name: str
    model_id: str
    endpoint: str
    api_key: str
    capability_score: int
    verified_date: str
    quota: QuotaConfig
    api_key_env: Optional[str] = None
    notes: Optional[str] = None


@dataclass
class ApexConfig:
    synthesis_provider: str
    floor_provider: str
    min_capability_for_synthesis: int
    providers: dict = field(default_factory=dict)


def load_config(path: str = CONFIG_PATH) -> ApexConfig:
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f)

    apex_raw = raw.get("apex", {})
    cfg = ApexConfig(
        synthesis_provider=apex_raw.get("synthesis_provider", "claude"),
        floor_provider=apex_raw.get("floor_provider", "gemini_flash"),
        min_capability_for_synthesis=apex_raw.get("min_capability_for_synthesis", 8),
    )

    for key, p in raw.get("providers", {}).items():
        q_raw = p.get("quota", {})
        quota = QuotaConfig(
            type=q_raw.get("type", "unlimited"),
            rpm_limit=q_raw.get("rpm_limit"),
            rpd_limit=q_raw.get("rpd_limit"),
            tpm_limit=q_raw.get("tpm_limit"),
            reset_utc=q_raw.get("reset_utc"),
            credits_remaining=q_raw.get("credits_remaining"),
        )
        cfg.providers[key] = ProviderConfig(
            key=key,
            enabled=p.get("enabled", False),
            is_floor=p.get("is_floor", False),
            display_name=p.get("display_name", key),
            model_id=p.get("model_id", ""),
            endpoint=p.get("endpoint", ""),
            api_key=p.get("api_key") or "",
            api_key_env=p.get("api_key_env"),
            capability_score=p.get("capability_score", 5),
            verified_date=p.get("verified_date", "unknown"),
            quota=quota,
            notes=p.get("notes"),
        )

    return cfg


def get_active_providers(cfg: ApexConfig) -> list:
    """Return enabled providers that have an API key set, sorted by capability desc."""
    active = [
        p for p in cfg.providers.values()
        if p.enabled and (p.api_key or p.quota.type == "unlimited")
    ]
    return sorted(active, key=lambda p: p.capability_score, reverse=True)


def get_floor(cfg: ApexConfig) -> Optional[ProviderConfig]:
    return cfg.providers.get(cfg.floor_provider)


if __name__ == "__main__":
    cfg = load_config()
    print(f"Floor: {cfg.floor_provider}")
    print(f"Synthesis: {cfg.synthesis_provider}")
    active = get_active_providers(cfg)
    print(f"Active providers: {len(active)}")
    for p in active:
        print(f"  {p.display_name} (score={p.capability_score}, quota={p.quota.type})")
