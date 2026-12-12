from __future__ import annotations

import asyncio
import traceback
import uuid
from dataclasses import dataclass, field
from typing import Any

from app.agent.events import EventBus, EventLevel, RunEvent, RunStatus
from app.sandbox.base import SandboxProvider
from app.sandbox.factory import get_sandbox_provider


@dataclass
class RunState:
    id: str
    status: RunStatus
    repo_url: str
    issue_text: str
    command: str = "pytest -q"
    sandbox_id: str | None = None
    pr_url: str | None = None
    error: str | None = None
    result: dict[str, Any] = field(default_factory=dict)
    bus: EventBus = field(default_factory=EventBus)


class RunManager:
    """Owns runs and executes them in background tasks."""

    def __init__(self) -> None:
        self.runs: dict[str, RunState] = {}

    def get(self, run_id: str) -> RunState | None:
        return self.runs.get(run_id)

    def list(self) -> list[RunState]:
        return list(self.runs.values())

    async def start_run(self, *, repo_url: str, issue_text: str, command: str = "pytest -q") -> RunState:
        run = RunState(
            id=f"run_{uuid.uuid4().hex[:10]}",
            status=RunStatus.QUEUED,
            repo_url=repo_url,
            issue_text=issue_text,
            command=command,
        )
        self.runs[run.id] = run
        asyncio.create_task(self._execute(run))
        return run

    async def _emit(
        self,
        run: RunState,
        message: str,
        *,
        type: str = "log",
        level: EventLevel = EventLevel.INFO,
        step: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        await run.bus.publish(
            RunEvent(type=type, message=message, level=level.value, step=step, data=data or {})
        )

    async def _run_cmd(self, run: RunState, provider: SandboxProvider, sandbox_id: str, command: str, *, step: str, timeout: int = 120) -> str:
        await self._emit(run, f"$ {command}", type="command", level=EventLevel.COMMAND, step=step, data={"command": command})
        res = await provider.exec(sandbox_id, command, timeout_seconds=timeout)
        output = res.output or "(no output)"
        level = EventLevel.OUTPUT if res.ok else EventLevel.ERROR
        # Truncate very long output for the event stream.
        preview = output if len(output) <= 6000 else output[:6000] + "\n... (truncated)"
        await self._emit(
            run,
            preview,
            type="output",
            level=level,
            step=step,
            data={"exit_code": res.exit_code, "duration_ms": res.duration_ms},
        )
        if not res.ok:
            raise RuntimeError(f"Command failed (exit {res.exit_code}): {command}\n{preview}")
        return output

    async def _execute(self, run: RunState) -> None:
        run.status = RunStatus.RUNNING
        provider = get_sandbox_provider()
        sandbox_id: str | None = None
        try:
            await self._emit(run, "Run started. Provisioning sandbox...", step="provision")
            sandbox = await provider.create()
            sandbox_id = sandbox.id
            run.sandbox_id = sandbox_id
            await self._emit(
                run,
                f"Sandbox ready: {sandbox.id} (provider={sandbox.provider}, status={sandbox.status})",
                type="status",
                level=EventLevel.SUCCESS,
                step="provision",
                data={"sandbox_id": sandbox.id, "provider": sandbox.provider},
            )

            # 1) Prepare environment (install git if missing) and clone.
            await self._emit(run, "Preparing environment (git, tooling)...", step="setup")
            setup_cmd = (
                "set -e; "
                "if ! command -v git >/dev/null 2>&1; then "
                "  (sudo yum install -y git || sudo apt-get update && sudo apt-get install -y git) >/tmp/sbci_git_install.log 2>&1; "
                "fi; "
                "git --version"
            )
            await self._run_cmd(run, provider, sandbox_id, setup_cmd, step="setup", timeout=180)

            await self._emit(run, "Cloning repository...", step="clone")
            repo_dir = "/tmp/sbci_repo"
            clone_cmd = f"rm -rf {repo_dir} && git clone --depth 1 {sh_quote(run.repo_url)} {repo_dir} && echo CLONED"
            await self._run_cmd(run, provider, sandbox_id, clone_cmd, step="clone", timeout=180)

            # 2) Install deps (best-effort heuristic) then run tests.
            await self._emit(run, "Detecting project and installing dependencies...", step="deps")
            deps_cmd = (
                f"cd {repo_dir} && "
                "if [ -f requirements.txt ]; then python3 -m pip install -r requirements.txt; "
                "elif [ -f pyproject.toml ]; then python3 -m pip install -e . || true; "
                "elif [ -f package.json ]; then npm install; "
                "else echo 'No dependency manifest detected; skipping.'; fi"
            )
            # Deps may fail in constrained envs; treat as non-fatal but report.
            try:
                await self._run_cmd(run, provider, sandbox_id, deps_cmd, step="deps", timeout=300)
            except Exception as e:
                await self._emit(run, f"Dependency install warning: {e}", type="warning", level=EventLevel.ERROR, step="deps")

            await self._emit(run, "Running reproduction/test command...", step="reproduce")
            test_cmd = f"cd {repo_dir} && {run.command}"
            # Reproduction may fail (that's the point) - capture but don't abort the whole run.
            try:
                output = await self._run_cmd(run, provider, sandbox_id, test_cmd, step="reproduce", timeout=300)
                run.result["reproduction"] = {"status": "passed", "output": output[-4000:]}
                await self._emit(run, "Tests passed (no failing reproduction detected).", level=EventLevel.SUCCESS, step="reproduce")
            except Exception as e:
                run.result["reproduction"] = {"status": "failed", "output": str(e)[-4000:]}
                await self._emit(run, "Failure reproduced (tests failing as expected). Agent would propose a fix next.", level=EventLevel.INFO, step="reproduce")

            # 3) Placeholder for LLM fix loop (next phase). For now we record a planned action.
            await self._emit(run, "Planning fix (LLM patch step will be wired next)...", step="fix")
            await self._emit(run, "No automated patch applied in this milestone. Skipping PR creation.", step="fix")

            run.status = RunStatus.SUCCEEDED
            await self._emit(run, "Run completed.", type="done", level=EventLevel.SUCCESS, step="done", data={"status": run.status.value})
        except Exception as e:
            run.status = RunStatus.FAILED
            run.error = str(e)
            tb = traceback.format_exc(limit=5)
            await self._emit(run, f"Run failed: {e}", type="error", level=EventLevel.ERROR, step="error", data={"traceback": tb})
        finally:
            if sandbox_id:
                try:
                    await self._emit(run, f"Cleaning up sandbox {sandbox_id}...", step="cleanup")
                    await provider.destroy(sandbox_id)
                    await self._emit(run, "Sandbox destroyed.", level=EventLevel.SUCCESS, step="cleanup")
                except Exception as e:
                    await self._emit(run, f"Sandbox cleanup warning: {e}", level=EventLevel.ERROR, step="cleanup")
            await self._emit(run, "Event stream closed.", type="stream_end", level=EventLevel.INFO, step="done")


def sh_quote(value: str) -> str:
    """Minimal shell quoting for safe single-arg interpolation."""
    return "'" + value.replace("'", "'\"'\"'") + "'"


run_manager = RunManager()
