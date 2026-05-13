"""adapters/base.py — abstract base class for all provider adapters."""
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional


@dataclass
class TaskResult:
    success: bool
    output: str
    provider_key: str
    model_id: str
    tokens_used: int = 0
    error: Optional[str] = None
    is_quota_error: bool = False
    is_partial: bool = False


class ProviderAdapter(ABC):

    def __init__(self, config, state: dict):
        self.config = config   # ProviderConfig
        self.state = state     # shared quota_state dict

    @abstractmethod
    async def complete(self, prompt: str, system: str = "") -> TaskResult:
        """Send a prompt, return a TaskResult."""
        pass

    def is_available(self) -> bool:
        from quota_state import is_available
        return is_available(
            self.state,
            self.config.key,
            self.config.quota.rpd_limit
        )

    def capability_score(self) -> int:
        return self.config.capability_score

    def _make_result(self, output, tokens=0) -> TaskResult:
        return TaskResult(
            success=True,
            output=output,
            provider_key=self.config.key,
            model_id=self.config.model_id,
            tokens_used=tokens,
        )

    def _make_error(self, msg, is_quota=False) -> TaskResult:
        return TaskResult(
            success=False,
            output="",
            provider_key=self.config.key,
            model_id=self.config.model_id,
            error=msg,
            is_quota_error=is_quota,
        )
