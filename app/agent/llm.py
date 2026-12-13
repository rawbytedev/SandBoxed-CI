from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import settings

# The concrete model is defined here, not in the environment. Set MODEL in .env
# only when you want to override this default.
DEFAULT_MODEL = "gemini-3.8-flash"
API_BASE = "https://generativelanguage.googleapis.com/v1beta"

# Tried in order when the primary model is retired (404) or out of daily
# quota (429). Lite models have separate, more forgiving free-tier quotas.
FALLBACK_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3.1-flash-lite",
)

# Status codes that are usually transient and safe to retry on the same model.
RETRYABLE_STATUS = frozenset({500, 502, 503, 504})
MAX_ATTEMPTS = 3


class LLMError(RuntimeError):
    pass


@dataclass
class LLMResponse:
    text: str
    raw: dict[str, Any]
    model: str = ""


def resolve_model(explicit: str | None = None) -> str:
    """Resolve the model name: explicit argument -> env override -> client default."""
    model = (explicit or settings.model or DEFAULT_MODEL).strip()
    # Model IDs never contain whitespace. A display name pasted into MODEL
    # (e.g. "Gemini 3.8 Flash") would build an invalid URL, so fall back.
    if not model or any(ch.isspace() for ch in model):
        return DEFAULT_MODEL
    return model


class LLMClient:
    """Minimal LLM generateContent client with quota/unavailable fallbacks."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        fallback_models: tuple[str, ...] | None = None,
        timeout: float = 60.0,
    ) -> None:
        self.api_key = (api_key or settings.api_key).strip()
        self.model = resolve_model(model)
        self.fallback_models = FALLBACK_MODELS if fallback_models is None else fallback_models
        self.timeout = timeout
        if not self.api_key:
            raise LLMError("LLM API key is not configured (set API_KEY in .env)")

    def candidates(self) -> list[str]:
        """Primary model first, then fallbacks, without duplicates."""
        ordered: list[str] = []
        for name in (self.model, *self.fallback_models):
            name = (name or "").strip()
            if name and name not in ordered:
                ordered.append(name)
        return ordered

    async def generate(self, prompt: str, *, temperature: float = 0.2, max_output_tokens: int = 1200) -> LLMResponse:
        params = {"key": self.api_key}
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max_output_tokens,
                "responseMimeType": "application/json",
            },
        }

        failures: list[str] = []
        for model in self.candidates():
            url = f"{API_BASE}/models/{model}:generateContent"
            for attempt in range(MAX_ATTEMPTS):
                try:
                    async with httpx.AsyncClient(timeout=self.timeout) as client:
                        resp = await client.post(url, params=params, json=payload)

                    if resp.status_code in (404, 429):
                        # Retired model or exhausted daily quota: retrying the
                        # same model will not help, move to the next candidate.
                        failures.append(f"{model}: {resp.status_code} {resp.text[:200]}")
                        break
                    if resp.status_code in RETRYABLE_STATUS:
                        failures.append(f"{model}: {resp.status_code} {resp.text[:200]}")
                        if attempt < MAX_ATTEMPTS - 1:
                            await asyncio.sleep(2 * (attempt + 1))
                        continue
                    if resp.status_code >= 400:
                        raise LLMError(f"LLM API error {resp.status_code} ({model}): {resp.text[:1200]}")

                    try:
                        data = resp.json()
                    except ValueError as e:
                        raise LLMError(f"LLM API returned invalid JSON ({model}): {e}") from e

                    text = _extract_text(data)
                    if not text:
                        # Empty candidates can be transient (safety filter,
                        # MAX_TOKENS on a tiny budget). Retry, then fall back.
                        failures.append(f"{model}: empty ({_diagnostic(data)})")
                        if attempt < MAX_ATTEMPTS - 1:
                            await asyncio.sleep(2 * (attempt + 1))
                        continue
                    return LLMResponse(text=text, raw=data, model=model)
                except httpx.HTTPError as e:
                    failures.append(f"{model}: {e}")
                    if attempt < MAX_ATTEMPTS - 1:
                        await asyncio.sleep(2 * (attempt + 1))

        detail = "; ".join(failures[-6:]) or "no models configured"
        raise LLMError(f"All LLM models failed: {detail}")


def _diagnostic(data: dict[str, Any]) -> str:
    """Short, secret-free summary of why a response had no usable text."""
    bits: list[str] = []
    feedback = data.get("promptFeedback") or {}
    if isinstance(feedback, dict):
        block = feedback.get("blockReason")
        if block:
            bits.append(f"blockReason={block}")
    for cand in (data.get("candidates") or [])[:3]:
        if not isinstance(cand, dict):
            continue
        finish = cand.get("finishReason")
        if finish:
            bits.append(f"finishReason={finish}")
    return ", ".join(bits) or "no candidates"


def _extract_text(data: dict[str, Any]) -> str:
    candidates = data.get("candidates") or []
    for cand in candidates:
        content = (cand or {}).get("content") or {}
        parts = content.get("parts") or []
        texts: list[str] = []
        for part in parts:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                texts.append(part["text"])
        if texts:
            return "\n".join(texts).strip()
    return ""
