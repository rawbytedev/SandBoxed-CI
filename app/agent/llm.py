from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from app.config import settings


class LLMError(RuntimeError):
    pass


@dataclass
class LLMResponse:
    text: str
    raw: dict[str, Any]


class GeminiClient:
    """Minimal Gemini generateContent client (REST, no extra SDK dependency)."""

    def __init__(self, *, api_key: str | None = None, model: str | None = None, timeout: float = 60.0) -> None:
        self.api_key = (api_key or settings.gemini_api_key).strip()
        self.model = model or settings.gemini_model
        self.timeout = timeout
        if not self.api_key:
            raise LLMError("GEMINI_API_KEY is not configured")

    async def generate(self, prompt: str, *, temperature: float = 0.2, max_output_tokens: int = 1200) -> LLMResponse:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        params = {"key": self.api_key}
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max_output_tokens,
                "responseMimeType": "application/json",
            },
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(url, params=params, json=payload)
        if resp.status_code >= 400:
            # Do not include the URL (contains key) in errors.
            detail = resp.text[:1200]
            raise LLMError(f"Gemini API error {resp.status_code}: {detail}")

        data = resp.json()
        text = _extract_text(data)
        if not text:
            raise LLMError("Gemini API returned no text output")
        return LLMResponse(text=text, raw=data)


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
