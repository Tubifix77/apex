"""
adapters/gemini_flash.py — universal OpenAI-compatible adapter.
Handles Gemini, Groq, Cerebras, Ollama and any other OpenAI-compatible endpoint.
Ollama gets special treatment: warm-up ping + extended timeout.
"""
import asyncio
import aiohttp
import json
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from adapters.base import ProviderAdapter, TaskResult
from quota_state import record_request, record_error

TIMEOUT_CLOUD = aiohttp.ClientTimeout(total=120)
TIMEOUT_OLLAMA = aiohttp.ClientTimeout(total=300)   # 5 min — model may need to load
OLLAMA_WARMUP_TIMEOUT = aiohttp.ClientTimeout(total=180)  # 3 min for warm-up ping


async def _ollama_warmup(endpoint: str, model: str):
    """
    Send a minimal request to Ollama to wake the model up.
    Ollama loads the model on first request which can take 10-60s.
    Prints a warming-up message so the user knows to wait.
    """
    url = f"{endpoint}/chat/completions"
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "hi"}],
        "max_tokens": 1,
    }
    headers = {"Content-Type": "application/json"}

    print(f"[ollama] Warming up {model}... (may take 30-60s on first use)")
    try:
        async with aiohttp.ClientSession(timeout=OLLAMA_WARMUP_TIMEOUT) as session:
            async with session.post(url, json=payload, headers=headers) as resp:
                await resp.read()  # consume response
                if resp.status == 200:
                    print(f"[ollama] Model ready")
                else:
                    print(f"[ollama] Warm-up returned {resp.status} — proceeding anyway")
    except asyncio.TimeoutError:
        print(f"[ollama] Warm-up timed out — model may still be loading, trying anyway")
    except Exception as e:
        print(f"[ollama] Warm-up error: {e} — proceeding anyway")


class GeminiFlashAdapter(ProviderAdapter):

    def _is_ollama(self) -> bool:
        return self.config.quota.type == "unlimited" or "localhost" in self.config.endpoint

    async def complete(self, prompt: str, system: str = "") -> TaskResult:
        if not self.is_available():
            return self._make_error("Quota exhausted", is_quota=True)
        if not self.config.api_key and not self._is_ollama():
            return self._make_error("No API key set")

        # Ollama warm-up — ping before the real request
        if self._is_ollama():
            await _ollama_warmup(self.config.endpoint, self.config.model_id)

        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        payload = {"model": self.config.model_id, "messages": messages, "max_tokens": 4096}
        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"

        url = f"{self.config.endpoint}/chat/completions"
        timeout = TIMEOUT_OLLAMA if self._is_ollama() else TIMEOUT_CLOUD
        print(f"[{self.config.key}] POST {url} model={self.config.model_id}")

        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(url, json=payload, headers=headers) as resp:
                    raw = await resp.text()
                    print(f"[{self.config.key}] status={resp.status} preview={raw[:120]}")
                    try:
                        body = json.loads(raw)
                    except Exception:
                        body = {}

                    if resp.status == 429:
                        if isinstance(body, list):
                            err_msg = str(body)
                        else:
                            err_msg = body.get("error", {}).get("message", raw[:200]) if isinstance(body, dict) else raw[:200]
                        is_daily = "limit: 0" in err_msg or "GenerateRequestsPerDayPerProject" in err_msg
                        record_error(self.state, self.config.key, is_quota=is_daily)
                        label = "Daily quota exhausted" if is_daily else "Rate limited (RPM) — wait 60s"
                        return self._make_error(f"{label}: {err_msg}", is_quota=is_daily)

                    if resp.status != 200:
                        err = body.get("error", {}).get("message", raw[:300]) if isinstance(body, dict) else raw[:300]
                        record_error(self.state, self.config.key)
                        return self._make_error(f"API error {resp.status}: {err}")

                    content = body["choices"][0]["message"]["content"]
                    tokens = body.get("usage", {}).get("total_tokens", 0)
                    print(f"[{self.config.key}] success tokens={tokens}")
                    record_request(self.state, self.config.key, tokens)
                    return self._make_result(content, tokens)

        except asyncio.TimeoutError:
            record_error(self.state, self.config.key)
            timeout_secs = 300 if self._is_ollama() else 120
            return self._make_error(f"Timed out after {timeout_secs}s")
        except Exception as e:
            record_error(self.state, self.config.key)
            return self._make_error(f"{type(e).__name__}: {e}")


async def _test(api_key: str, model: str = "gemini-2.5-flash"):
    from config_loader import ProviderConfig, QuotaConfig
    cfg = ProviderConfig(
        key="gemini_25_flash", enabled=True, is_floor=True,
        display_name=f"Gemini ({model})", model_id=model,
        endpoint="https://generativelanguage.googleapis.com/v1beta",
        api_key=api_key, capability_score=7, verified_date="2026-05-03",
        quota=QuotaConfig(type="daily", rpd_limit=1500),
    )
    state = {"providers": {}}
    result = await GeminiFlashAdapter(cfg, state).complete("Say hello in exactly 5 words.")
    print(f"Success: {result.success}")
    print(f"Output:  {result.output}")
    print(f"Tokens:  {result.tokens_used}")
    if result.error:
        print(f"Error:   {result.error}")

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python adapters/gemini_flash.py YOUR_KEY [model_id]")
    else:
        model = sys.argv[2] if len(sys.argv) > 2 else "gemini-2.5-flash"
        asyncio.run(_test(sys.argv[1], model))
