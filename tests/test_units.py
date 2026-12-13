from __future__ import annotations

import asyncio

import pytest
from pydantic import ValidationError

from app.agent.events import EventBus, RunEvent
from app.agent.llm import DEFAULT_MODEL, LLMClient, LLMError, _diagnostic, resolve_model
from app.agent.service import RunManager, _parse_fix_plan, sh_quote
from app.config import settings
from app.main import RunRequest


def test_resolve_model_default_and_override(monkeypatch):
    monkeypatch.setattr(settings, "model", "")
    assert resolve_model() == DEFAULT_MODEL
    monkeypatch.setattr(settings, "model", "custom-model")
    assert resolve_model() == "custom-model"
    assert resolve_model("explicit-model") == "explicit-model"


def test_resolve_model_ignores_display_names(monkeypatch):
    monkeypatch.setattr(settings, "model", "Gemini 3.8 Flash")
    assert resolve_model() == DEFAULT_MODEL
    monkeypatch.setattr(settings, "model", "  ")
    assert resolve_model() == DEFAULT_MODEL


def test_llm_client_requires_api_key(monkeypatch):
    monkeypatch.setattr(settings, "api_key", "")
    with pytest.raises(LLMError):
        LLMClient()


def test_llm_candidates_order_and_dedupe(monkeypatch):
    monkeypatch.setattr(settings, "api_key", "test-key")
    client = LLMClient(model="primary", fallback_models=("fallback", "primary", "other"))
    assert client.candidates() == ["primary", "fallback", "other"]


def test_empty_response_diagnostic():
    assert _diagnostic({}) == "no candidates"
    data = {
        "promptFeedback": {"blockReason": "SAFETY"},
        "candidates": [{"finishReason": "MAX_TOKENS"}],
    }
    diag = _diagnostic(data)
    assert "blockReason=SAFETY" in diag
    assert "finishReason=MAX_TOKENS" in diag


def test_parse_fix_plan_variants():
    assert _parse_fix_plan('{"analysis":"x","commands":["a"]}')["commands"] == ["a"]
    assert _parse_fix_plan('```json\n{"commands":["b"]}\n```')["commands"] == ["b"]
    assert _parse_fix_plan('reasoning... {"commands":["c"]} trailing')["commands"] == ["c"]
    assert _parse_fix_plan("not json at all")["commands"] == []


def test_sh_quote_escapes_single_quotes():
    assert sh_quote("it's") == "'it'\"'\"'s'"


def test_event_ids_unique_and_history_capped():
    async def scenario() -> None:
        bus = EventBus(max_history=5)
        first = bus.subscribe()
        for i in range(8):
            await bus.publish(RunEvent(type="log", message=str(i)))
        assert [e.message for e in bus.history] == ["3", "4", "5", "6", "7"]
        ids = [e.id for e in bus.history]
        assert len(ids) == len(set(ids))
        # A late subscriber gets the retained history replayed.
        late = bus.subscribe()
        assert late.qsize() == 5
        bus.unsubscribe(first)
        bus.unsubscribe(late)

    asyncio.run(scenario())


def test_repo_url_validation():
    assert RunRequest(repo_url="https://github.com/a/b.git").repo_url == "https://github.com/a/b.git"
    assert RunRequest(repo_url="git@github.com:a/b.git").repo_url == "git@github.com:a/b.git"
    for bad in ["file:///etc/passwd", "javascript:alert(1)", "not a url"]:
        with pytest.raises(ValidationError):
            RunRequest(repo_url=bad)


def test_redaction_hides_configured_secrets(monkeypatch):
    monkeypatch.setattr(settings, "api_key", "secret-llm")
    monkeypatch.setattr(settings, "github_token", "secret-gh")
    monkeypatch.setattr(settings, "sandcovery_api_key", "secret-sbx")
    manager = RunManager()
    redacted = manager._redact("a secret-llm b secret-gh c secret-sbx")
    assert "secret-" not in redacted
    assert redacted.count("[REDACTED]") == 3
