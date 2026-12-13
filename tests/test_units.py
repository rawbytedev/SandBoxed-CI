from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.agent.events import EventBus, RunEvent, RunStatus
from app.agent.llm import DEFAULT_MODEL, LLMClient, LLMError, _diagnostic, resolve_model
from app.agent.service import RunManager, _branch_from_output, _parse_fix_plan, sh_quote
from app.agent.store import RunStore
from app.config import settings
from app.github_api import build_fix_branch, extract_issue_number, parse_github_repo
from app.main import RunRequest, _rate_hits, _rate_limited, app
from app.sandbox.base import ExecResult, SandboxInfo
from app.sandbox.mock import MockSandboxProvider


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
    for bad in ["", "file:///etc/passwd", "javascript:alert(1)", "not a url"]:
        with pytest.raises(ValidationError):
            RunRequest(repo_url=bad)


def test_default_repo_url_preloaded_in_request_and_config(monkeypatch):
    monkeypatch.setattr(settings, "default_repo_url", "https://github.com/example/default.git")
    # Omitting repo_url falls back to the configured default.
    assert RunRequest().repo_url == "https://github.com/example/default.git"
    cfg = TestClient(app).get("/api/config").json()
    assert cfg["default_repo_url"] == "https://github.com/example/default.git"


def test_redaction_hides_configured_secrets(monkeypatch):
    monkeypatch.setattr(settings, "api_key", "secret-llm")
    monkeypatch.setattr(settings, "github_token", "secret-gh")
    monkeypatch.setattr(settings, "sandcovery_api_key", "secret-sbx")
    manager = RunManager()
    redacted = manager._redact("a secret-llm b secret-gh c secret-sbx")
    assert "secret-" not in redacted
    assert redacted.count("[REDACTED]") == 3


def test_parse_github_repo_variants():
    assert parse_github_repo("https://github.com/owner/repo.git") == ("owner", "repo")
    assert parse_github_repo("https://github.com/owner/repo") == ("owner", "repo")
    assert parse_github_repo("git@github.com:owner/repo.git") == ("owner", "repo")
    assert parse_github_repo("ssh://git@github.com/owner/repo.git") == ("owner", "repo")
    assert parse_github_repo("https://gitlab.com/owner/repo.git") is None
    assert parse_github_repo("not a url") is None


def test_extract_issue_number():
    repo = "https://github.com/owner/repo.git"
    assert extract_issue_number("see https://github.com/owner/repo/issues/42", repo) == 42
    assert extract_issue_number("fixes #7", repo) == 7
    assert extract_issue_number("unrelated #9", "https://github.com/other/repo.git") == 9
    assert extract_issue_number("no number here", repo) is None


def test_build_fix_branch_is_base_aware_and_safe():
    assert build_fix_branch("main", "run_abc") == "sandboxed-fix/main-run_abc"
    assert build_fix_branch("bug/off-by-one", "run_abc") == "sandboxed-fix/bug-off-by-one-run_abc"
    assert build_fix_branch("", "run_abc") == "sandboxed-fix/base-run_abc"


def test_branch_output_validation():
    assert _branch_from_output("main\n") == "main"
    assert _branch_from_output("bug/off-by-one") == "bug/off-by-one"
    assert _branch_from_output("HEAD") == ""
    assert _branch_from_output("(mock) executed: cd /tmp/repo && git rev-parse") == ""
    assert _branch_from_output("two words") == ""


def test_base_branch_validation():
    assert RunRequest(repo_url="https://github.com/a/b.git", base_branch="bug/off-by-one").base_branch == "bug/off-by-one"
    assert RunRequest(repo_url="https://github.com/a/b.git", base_branch="").base_branch == ""
    for bad in ["bad branch", "-leading", "a..b", "trailing/", "weird~name"]:
        with pytest.raises(ValidationError):
            RunRequest(repo_url="https://github.com/a/b.git", base_branch=bad)


def test_store_round_trip_and_interrupted_recovery(tmp_path):
    store = RunStore(str(tmp_path / "runs.db"))
    payload = {
        "id": "run_test",
        "status": "running",
        "repo_url": "https://github.com/a/b.git",
        "issue_text": "broken",
        "issue_title": "Broken",
        "issue_number": 3,
        "issue_url": "https://github.com/a/b/issues/3",
        "base_branch": "main",
        "command": "python3 -m pytest -q",
        "sandbox_id": "sbx_1",
        "pr_url": None,
        "error": None,
        "result": {"reproduction": {"status": "failed"}},
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    store.save_run(payload)
    event = RunEvent(type="log", message="hello")
    store.save_event("run_test", event.to_dict())

    manager = RunManager(store=store)
    run = manager.get("run_test")
    assert run is not None
    assert run.status is RunStatus.FAILED
    assert "restart" in (run.error or "")
    assert run.base_branch == "main"
    assert run.issue_number == 3
    assert [e.message for e in run.bus.history][0] == "hello"
    store.close()


class _SlowProvider:
    """Provider whose exec hangs until the run is cancelled or times out."""

    def __init__(self, delay: float = 10.0) -> None:
        self.delay = delay
        self.destroyed: list[str] = []

    async def create(self, *, ttl_seconds: int | None = None) -> SandboxInfo:
        return SandboxInfo(id="sbx_slow", provider="test", status="running")

    async def exec(self, sandbox_id: str, command: str, *, timeout_seconds: int | None = None) -> ExecResult:
        await asyncio.sleep(self.delay)
        return ExecResult(0, "done", "")

    async def destroy(self, sandbox_id: str) -> None:
        self.destroyed.append(sandbox_id)

    async def get(self, sandbox_id: str) -> SandboxInfo:
        return SandboxInfo(id=sandbox_id, provider="test", status="running")


def test_cancel_marks_run_cancelled(monkeypatch):
    provider = _SlowProvider()

    async def scenario() -> None:
        monkeypatch.setattr("app.agent.service.get_sandbox_provider", lambda: provider)
        manager = RunManager()
        run = await manager.start_run(repo_url="https://github.com/a/b.git", issue_text="x")
        await asyncio.sleep(0.2)
        assert manager.cancel(run.id) is True
        await asyncio.sleep(0.3)
        assert run.status is RunStatus.CANCELLED
        assert provider.destroyed == ["sbx_slow"]

    asyncio.run(scenario())


def test_overall_timeout_marks_run_failed(monkeypatch):
    provider = _SlowProvider()

    async def scenario() -> None:
        monkeypatch.setattr("app.agent.service.get_sandbox_provider", lambda: provider)
        manager = RunManager(run_timeout_seconds=1)
        manager.run_timeout_seconds = 0.2  # read when the wrapper starts
        run = await manager.start_run(repo_url="https://github.com/a/b.git", issue_text="x")
        await asyncio.sleep(0.6)
        assert run.status is RunStatus.FAILED
        assert "timed out" in (run.error or "")
        assert provider.destroyed == ["sbx_slow"]

    asyncio.run(scenario())


class _FakeLLM:
    """LLM stub that always proposes the same verified one-line fix."""

    model = "fake-model"

    async def generate(self, prompt, *, temperature=0.0, max_output_tokens=1024):
        text = (
            '{"analysis":"add() subtracts instead of adding",'
            '"commands":["sed -i \'s/return a - b/return a + b/\' calculator.py"]}'
        )
        return SimpleNamespace(text=text, model=self.model)


async def _wait_for_terminal(run, timeout: float = 10.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while run.status not in (RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED):
        if loop.time() > deadline:
            raise AssertionError(f"run did not finish in {timeout}s (status={run.status})")
        await asyncio.sleep(0.02)


def test_mock_provider_pipeline_succeeds_with_fake_llm(monkeypatch):
    provider = MockSandboxProvider(delay=0.0)
    monkeypatch.setattr("app.agent.service.get_sandbox_provider", lambda: provider)
    monkeypatch.setattr("app.agent.service.LLMClient", _FakeLLM)
    monkeypatch.setattr(settings, "github_token", "")

    async def scenario() -> None:
        manager = RunManager(store=None)
        run = await manager.start_run(
            repo_url="https://github.com/example/repo.git",
            issue_text="add(2, 3) returns 1 instead of 5",
            command="python3 -m pytest -q",
            base_branch="main",
            issue_number=7,
            issue_title="Bug: add subtracts",
        )
        await _wait_for_terminal(run)

        assert run.status is RunStatus.SUCCEEDED, run.error
        assert run.base_branch == "main"
        assert run.result["reproduction"]["status"] == "failed"
        assert run.result["fix"]["status"] == "fixed"
        assert run.result["fix"]["commands"]
        assert run.result.get("sandbox_destroyed") is True
        steps = [event.step for event in run.bus.history]
        for expected in ("provision", "clone", "reproduce", "fix", "verify", "cleanup"):
            assert expected in steps, expected

    asyncio.run(scenario())


def test_api_token_protects_endpoints(monkeypatch):
    monkeypatch.setattr(settings, "api_token", "top-secret")
    client = TestClient(app)
    assert client.get("/api/runs").status_code == 401
    assert client.get("/api/runs", headers={"X-API-Token": "wrong"}).status_code == 401
    ok = client.get("/api/runs", headers={"X-API-Token": "top-secret"})
    assert ok.status_code == 200
    bearer = client.get("/api/runs", headers={"Authorization": "Bearer top-secret"})
    assert bearer.status_code == 200
    # Health/config stay public.
    assert client.get("/api/config").status_code == 200


def test_rate_limiter(monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_per_minute", 2)
    _rate_hits.clear()
    assert _rate_limited("1.2.3.4") is False
    assert _rate_limited("1.2.3.4") is False
    assert _rate_limited("1.2.3.4") is True
    assert _rate_limited("5.6.7.8") is False
    monkeypatch.setattr(settings, "rate_limit_per_minute", 0)
    assert _rate_limited("1.2.3.4") is False
