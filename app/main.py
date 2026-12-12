from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.agent.service import run_manager
from app.config import settings
from app.sandbox.factory import get_sandbox_provider

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="SandBoxed-CI", version="0.1.0", description="Autonomous CI bug reproduction & fix agent")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class RunRequest(BaseModel):
    repo_url: str = Field(..., min_length=1, description="Public Git repository URL")
    issue_text: str = Field("", description="Bug report / issue description")
    command: str = Field("pytest -q", description="Test command to reproduce the issue")


class SandboxTestRequest(BaseModel):
    command: str = Field("echo hello && uname -a && git --version || true", description="Command to run in sandbox")


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {
        "ok": True,
        "provider": settings.sandbox_provider,
        "demo_mode": settings.demo_mode or not bool(settings.sandcovery_api_key),
        "model": settings.gemini_model,
    }


@app.get("/api/config")
async def config() -> dict[str, Any]:
    # Never expose secrets.
    return {
        "sandbox_provider": settings.sandbox_provider,
        "sandcovery_configured": bool(settings.sandcovery_api_key),
        "gemini_configured": bool(settings.gemini_api_key),
        "github_configured": bool(settings.github_token),
        "demo_mode": settings.demo_mode or not bool(settings.sandcovery_api_key),
        "default_slug": settings.sandcovery_slug,
        "default_ttl_seconds": settings.sandcovery_ttl_seconds,
    }


@app.post("/api/runs")
async def create_run(req: RunRequest) -> dict[str, Any]:
    run = await run_manager.start_run(repo_url=req.repo_url, issue_text=req.issue_text, command=req.command)
    return {"run_id": run.id, "status": run.status.value}


@app.get("/api/runs")
async def list_runs() -> dict[str, Any]:
    runs = []
    for r in run_manager.list():
        runs.append(
            {
                "id": r.id,
                "status": r.status.value,
                "repo_url": r.repo_url,
                "command": r.command,
                "sandbox_id": r.sandbox_id,
                "error": r.error,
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
        "command": run.command,
        "sandbox_id": run.sandbox_id,
        "pr_url": run.pr_url,
        "error": run.error,
        "result": run.result,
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
            # Initial snapshot status
            yield _sse({"type": "status", "message": f"Connected to run {run.id}", "level": "info", "step": "connect", "data": {"status": run.status.value}})
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    # keepalive comment
                    yield ": keepalive\n\n"
                    # stop if run is terminal and we've drained history
                    if run.status.value in ("succeeded", "failed") and queue.empty():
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
