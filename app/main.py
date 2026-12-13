from __future__ import annotations

import asyncio
import hmac
import json
import re
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.agent.llm import resolve_model
from app.agent.service import DEFAULT_COMMAND, run_manager, store
from app.config import settings
from app.github_api import fetch_repo_info
from app.sandbox.factory import get_sandbox_provider

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

BRANCH_PATTERN = re.compile(r"^[A-Za-z0-9._/-]+$")


def validate_branch_name(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    if (
        not BRANCH_PATTERN.match(value)
        or ".." in value
        or value.startswith(("-", "/", "."))
        or value.endswith(("/", ".", ".lock"))
    ):
        raise ValueError("base_branch contains invalid characters")
    return value


def validate_repo_url(value: str) -> str:
    value = (value or "").strip()
    # Only allow git transports the sandbox can actually clone. This also
    # rejects odd schemes (file://, etc.) before they reach a shell.
    if value.startswith(("https://", "http://", "ssh://", "git://")):
        return value
    if re.match(r"^[^@\s]+@[^:\s]+:.+$", value):  # git@host:owner/repo.git
        return value
    raise ValueError("repo_url must be an http(s), ssh, or git URL")


app = FastAPI(title="SandBoxed-CI", version="0.1.0", description="Autonomous CI bug reproduction & fix agent")

# No cookie/auth state is used, so credentials are not needed. Combining a
# wildcard origin with allow_credentials=True is invalid per the CORS spec.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Optional token protection + simple per-IP rate limiting for expensive calls.
PUBLIC_API_PATHS = {"/health", "/api/health", "/api/config"}
_rate_hits: dict[str, deque[float]] = defaultdict(deque)


def _rate_limited(ip: str) -> bool:
    limit = settings.rate_limit_per_minute
    if limit <= 0:
        return False
    now = time.monotonic()
    hits = _rate_hits[ip]
    while hits and now - hits[0] > 60:
        hits.popleft()
    if len(hits) >= limit:
        return True
    hits.append(now)
    return False


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api") and path not in PUBLIC_API_PATHS:
        if settings.api_token:
            provided = request.headers.get("x-api-token", "")
            if not provided:
                # EventSource cannot send custom headers, so SSE clients may
                # pass the token as a query parameter instead.
                provided = request.query_params.get("token", "")
            if not provided:
                auth = request.headers.get("authorization", "")
                if auth.lower().startswith("bearer "):
                    provided = auth[7:].strip()
            if not hmac.compare_digest(provided, settings.api_token):
                return JSONResponse({"detail": "Unauthorized"}, status_code=401)
        if request.method == "POST" and path in ("/api/runs", "/api/sandbox/test"):
            ip = request.client.host if request.client else "unknown"
            if _rate_limited(ip):
                return JSONResponse(
                    {"detail": "Rate limit exceeded. Try again in a minute."},
                    status_code=429,
                    headers={"Retry-After": "60"},
                )
    return await call_next(request)



def _demo_mode() -> bool:
    return (
        settings.demo_mode
        or (settings.sandbox_provider or "").lower() == "mock"
        or not bool(settings.sandcovery_api_key)
    )


class RunRequest(BaseModel):
    # Validate the default too, so an invalid DEFAULT_REPO_URL fails loudly
    # instead of silently bypassing the URL checks.
    model_config = ConfigDict(validate_default=True)

    repo_url: str = Field(
        default_factory=lambda: settings.default_repo_url,
        min_length=1,
        description="Git repository URL. Defaults to the configured demo repository.",
    )
    issue_text: str = Field("", description="Bug report / issue description")
    command: str = Field(DEFAULT_COMMAND, min_length=1, description="Test command to reproduce the issue")
    base_branch: str = Field("", description="Branch to fix. Empty means the repository default branch.")
    issue_number: int | None = Field(None, ge=1, description="GitHub issue number to link in the PR")
    issue_url: str | None = Field(None, description="GitHub issue URL")
    issue_title: str = Field("", description="GitHub issue title")

    @field_validator("repo_url")
    @classmethod
    def _validate_repo_url(cls, value: str) -> str:
        return validate_repo_url(value)

    @field_validator("base_branch")
    @classmethod
    def _validate_base_branch(cls, value: str) -> str:
        return validate_branch_name(value)


class SandboxTestRequest(BaseModel):
    command: str = Field("echo hello && uname -a && git --version || true", description="Command to run in sandbox")


@app.get("/health")
@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {
        "ok": True,
        "provider": settings.sandbox_provider,
        "demo_mode": _demo_mode(),
        "model": resolve_model(),
        "auth_required": bool(settings.api_token),
    }


@app.get("/api/config")
async def config() -> dict[str, Any]:
    # Never expose secrets.
    return {
        "sandbox_provider": settings.sandbox_provider,
        "sandcovery_configured": bool(settings.sandcovery_api_key),
        "llm_configured": bool(settings.api_key),
        "github_configured": bool(settings.github_token),
        "demo_mode": _demo_mode(),
        "model": resolve_model(),
        "default_slug": settings.sandcovery_slug,
        "default_ttl_seconds": settings.sandcovery_ttl_seconds,
        "default_command": DEFAULT_COMMAND,
        "default_repo_url": settings.default_repo_url,
        "run_timeout_seconds": settings.run_timeout_seconds,
        "persistence": store is not None,
        "auth_required": bool(settings.api_token),
        "rate_limit_per_minute": settings.rate_limit_per_minute,
    }


_repo_cache: dict[str, tuple[float, dict[str, Any]]] = {}


@app.get("/api/repos/info")
async def repo_info(repo_url: str) -> dict[str, Any]:
    """Discover branches, the default branch, and open GitHub issues."""
    try:
        repo_url = validate_repo_url(repo_url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    now = time.time()
    cached = _repo_cache.get(repo_url)
    if cached and now - cached[0] < 60:
        return cached[1]
    try:
        info = await fetch_repo_info(repo_url, settings.github_token or None)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Could not inspect repository: {exc}") from exc
    if len(_repo_cache) > 100:
        _repo_cache.clear()
    _repo_cache[repo_url] = (now, info)
    return info


@app.post("/api/runs")
async def create_run(req: RunRequest) -> dict[str, Any]:
    run = await run_manager.start_run(
        repo_url=req.repo_url,
        issue_text=req.issue_text,
        command=req.command,
        base_branch=req.base_branch,
        issue_number=req.issue_number,
        issue_url=req.issue_url,
        issue_title=req.issue_title,
    )
    return {"run_id": run.id, "status": run.status.value, "base_branch": run.base_branch}


@app.post("/api/runs/{run_id}/cancel")
async def cancel_run(run_id: str) -> dict[str, Any]:
    run = run_manager.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    if not run_manager.cancel(run_id):
        raise HTTPException(status_code=409, detail="Run already finished")
    return {"run_id": run_id, "cancelled": True}


@app.get("/api/runs")
async def list_runs() -> dict[str, Any]:
    runs = []
    for r in run_manager.list():
        runs.append(
            {
                "id": r.id,
                "status": r.status.value,
                "repo_url": r.repo_url,
                "base_branch": r.base_branch,
                "command": r.command,
                "sandbox_id": r.sandbox_id,
                "pr_url": r.pr_url,
                "issue_number": r.issue_number,
                "error": r.error,
                "created_at": r.created_at,
            }
        )
    return {"runs": runs}


@app.get("/api/runs/{run_id}")
async def get_run(run_id: str) -> dict[str, Any]:
    run = run_manager.get(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    return {
        "id": run.id,
        "status": run.status.value,
        "repo_url": run.repo_url,
        "issue_text": run.issue_text,
        "issue_title": run.issue_title,
        "issue_number": run.issue_number,
        "issue_url": run.issue_url,
        "base_branch": run.base_branch,
        "command": run.command,
        "sandbox_id": run.sandbox_id,
        "pr_url": run.pr_url,
        "error": run.error,
        "result": run.result,
        "created_at": run.created_at,
        "updated_at": run.updated_at,
        "events": [e.to_dict() for e in run.bus.history],
    }


@app.get("/api/runs/{run_id}/events")
async def stream_run_events(run_id: str, request: Request) -> StreamingResponse:
    run = run_manager.get(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")

    queue = run.bus.subscribe()

    async def event_gen():
        try:
            # Initial snapshot status. Stable id so client-side dedupe keeps a
            # reconnect from appending a new "Connected..." line every time.
            yield _sse({
                "id": f"connect-{run.id}",
                "type": "status",
                "message": f"Connected to run {run.id}",
                "level": "info",
                "step": "connect",
                "data": {"status": run.status.value},
            })
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    # keepalive comment
                    yield ": keepalive\n\n"
                    # stop if run is terminal and we've drained history
                    if run.status.value in ("succeeded", "failed", "cancelled") and queue.empty():
                        break
                    continue
                yield _sse(event.to_dict())
                if event.type == "stream_end":
                    break
        finally:
            run.bus.unsubscribe(queue)

    return StreamingResponse(event_gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _sse(data: dict[str, Any]) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.post("/api/sandbox/test")
async def test_sandbox(req: SandboxTestRequest) -> dict[str, Any]:
    """Quick connectivity test: create sandbox, run a command, destroy sandbox."""
    provider = get_sandbox_provider()
    sandbox = await provider.create()
    try:
        res = await provider.exec(sandbox.id, req.command, timeout_seconds=120)
        return {
            "ok": res.ok,
            "sandbox_id": sandbox.id,
            "provider": sandbox.provider,
            "exit_code": res.exit_code,
            "stdout": res.stdout,
            "stderr": res.stderr,
            "duration_ms": res.duration_ms,
        }
    finally:
        try:
            await provider.destroy(sandbox.id)
        except Exception:
            pass


# Static UI
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))
