from __future__ import annotations

import asyncio
import json
import logging
import re
import traceback
import uuid
from dataclasses import dataclass, field
from typing import Any

from app.agent.events import EventBus, EventLevel, RunEvent, RunStatus
from app.agent.llm import LLMClient, LLMError
from app.config import settings
from app.sandbox.base import SandboxProvider
from app.sandbox.factory import get_sandbox_provider

logger = logging.getLogger(__name__)


@dataclass
class RunState:
    id: str
    status: RunStatus
    repo_url: str
    issue_text: str
    command: str = "python3 -m pytest -q"
    sandbox_id: str | None = None
    pr_url: str | None = None
    error: str | None = None
    result: dict[str, Any] = field(default_factory=dict)
    bus: EventBus = field(default_factory=EventBus)


class RunManager:
    """Owns runs and executes them in background tasks."""

    def __init__(self, *, max_runs: int = 100) -> None:
        self.runs: dict[str, RunState] = {}
        self.max_runs = max_runs
        # Keep strong references to background tasks so they are not garbage
        # collected mid-run and so failures are observable.
        self._tasks: set[asyncio.Task[Any]] = set()

    def get(self, run_id: str) -> RunState | None:
        return self.runs.get(run_id)

    def list(self) -> list[RunState]:
        return list(self.runs.values())

    async def start_run(self, *, repo_url: str, issue_text: str, command: str = "python3 -m pytest -q") -> RunState:
        self._prune_runs()
        run = RunState(
            id=f"run_{uuid.uuid4().hex[:10]}",
            status=RunStatus.QUEUED,
            repo_url=repo_url,
            issue_text=issue_text,
            command=command,
        )
        self.runs[run.id] = run
        task = asyncio.create_task(self._execute(run))
        self._tasks.add(task)
        task.add_done_callback(self._on_task_done)
        return run

    def _on_task_done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:  # pragma: no cover - _execute already records failures
            logger.exception("Run task crashed", exc_info=exc)

    def _prune_runs(self) -> None:
        """Drop the oldest finished runs once the in-memory limit is exceeded."""
        if len(self.runs) < self.max_runs:
            return
        finished = [
            run_id
            for run_id, run in self.runs.items()
            if run.status in (RunStatus.SUCCEEDED, RunStatus.FAILED)
        ]
        for run_id in finished[: max(0, len(self.runs) - self.max_runs + 1)]:
            self.runs.pop(run_id, None)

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

    def _redact(self, text: str) -> str:
        redacted = text
        for secret in [settings.github_token, settings.api_key, settings.sandcovery_api_key]:
            if secret:
                redacted = redacted.replace(secret, "[REDACTED]")
        return redacted

    async def _run_cmd(
        self,
        run: RunState,
        provider: SandboxProvider,
        sandbox_id: str,
        command: str,
        *,
        step: str,
        timeout: int = 120,
        check: bool = True,
        display_command: str | None = None,
    ) -> tuple[str, int]:
        shown = display_command or command
        await self._emit(run, f"$ {self._redact(shown)}", type="command", level=EventLevel.COMMAND, step=step, data={"command": self._redact(shown)})
        res = await provider.exec(sandbox_id, command, timeout_seconds=timeout)
        output = res.output or "(no output)"
        level = EventLevel.OUTPUT if res.ok else EventLevel.ERROR
        preview = output if len(output) <= 6000 else output[:6000] + "\n... (truncated)"
        preview = self._redact(preview)
        await self._emit(
            run,
            preview,
            type="output",
            level=level,
            step=step,
            data={"exit_code": res.exit_code, "duration_ms": res.duration_ms},
        )
        if check and not res.ok:
            raise RuntimeError(f"Command failed (exit {res.exit_code}): {self._redact(shown)}\n{preview}")
        # Always hand back redacted output: git/API errors can echo credentials.
        return self._redact(output), res.exit_code

    async def _execute(self, run: RunState) -> None:
        run.status = RunStatus.RUNNING
        sandbox_id: str | None = None
        provider: SandboxProvider | None = None
        repo_dir = "/tmp/sbci_repo"
        try:
            await self._emit(run, "Run started. Provisioning sandbox...", step="provision")
            # Provider selection can raise (e.g. unsupported provider); keep it
            # inside the try so the run is marked failed instead of hanging.
            provider = get_sandbox_provider()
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
                "  (sudo yum install -y git || (sudo apt-get update && sudo apt-get install -y git)) >/tmp/sbci_git_install.log 2>&1; "
                "fi; "
                "git --version && python3 --version"
            )
            await self._run_cmd(run, provider, sandbox_id, setup_cmd, step="setup", timeout=180)

            await self._emit(run, "Cloning repository...", step="clone")
            clone_url = run.repo_url
            display_clone: str | None = None
            # If a GitHub token is configured, use it for private/repo-scoped access (redact in logs).
            if settings.github_token and clone_url.startswith("https://github.com/"):
                auth_url = clone_url.replace("https://github.com/", f"https://x-access-token:{settings.github_token}@github.com/", 1)
                clone_cmd = f"rm -rf {repo_dir} && git clone --depth 1 {sh_quote(auth_url)} {repo_dir} && echo CLONED"
                display_clone = f"rm -rf {repo_dir} && git clone --depth 1 {sh_quote(clone_url)} {repo_dir} && echo CLONED"
            else:
                clone_cmd = f"rm -rf {repo_dir} && git clone --depth 1 {sh_quote(clone_url)} {repo_dir} && echo CLONED"
            await self._run_cmd(run, provider, sandbox_id, clone_cmd, step="clone", timeout=180, display_command=display_clone)

            # 2) Install deps (best-effort heuristic) then run tests.
            await self._emit(run, "Detecting project and installing dependencies...", step="deps")
            deps_cmd = (
                f"cd {repo_dir} && "
                "python3 -m pip --version >/dev/null 2>&1 || "
                "(python3 -m ensurepip --upgrade >/tmp/sbci_ensurepip.log 2>&1 || sudo yum install -y python3-pip >/tmp/sbci_yumpip.log 2>&1 || true); "
                "if [ -f requirements.txt ]; then python3 -m pip install -r requirements.txt; "
                "elif [ -f pyproject.toml ]; then python3 -m pip install -e . || python3 -m pip install pytest; "
                "elif [ -f package.json ]; then npm install; "
                "else echo 'No dependency manifest detected; skipping.'; fi"
            )
            try:
                await self._run_cmd(run, provider, sandbox_id, deps_cmd, step="deps", timeout=300)
            except Exception as e:
                await self._emit(run, f"Dependency install warning: {e}", type="warning", level=EventLevel.ERROR, step="deps")

            await self._emit(run, "Running reproduction/test command...", step="reproduce")
            test_cmd = f"cd {repo_dir} && {run.command}"
            repro_output, repro_exit = await self._run_cmd(run, provider, sandbox_id, test_cmd, step="reproduce", timeout=300, check=False)
            if repro_exit != 0 and ("pytest: command not found" in (repro_output or "") or "No module named pytest" in (repro_output or "")):
                await self._emit(run, "pytest missing for reproduction; bootstrapping pip/pytest and retrying once...", step="reproduce", level=EventLevel.INFO)
                bootstrap = (
                    f"cd {repo_dir} && "
                    "(python3 -m pytest --version >/dev/null 2>&1) || "
                    "(python3 -m pip install pytest -q >/tmp/sbci_pip.log 2>&1 || "
                    " (python3 -m ensurepip --upgrade >/tmp/sbci_ensurepip.log 2>&1 && python3 -m pip install pytest -q >/tmp/sbci_pip.log 2>&1) || "
                    " (sudo yum install -y python3-pip >/tmp/sbci_yumpip.log 2>&1 && python3 -m pip install pytest -q >/tmp/sbci_pip.log 2>&1)); "
                    "python3 -m pytest --version"
                )
                await self._run_cmd(run, provider, sandbox_id, bootstrap, step="deps", timeout=300, check=False)
                repro_output, repro_exit = await self._run_cmd(run, provider, sandbox_id, f"cd {repo_dir} && python3 -m pytest -q", step="reproduce", timeout=300, check=False)
            reproduction_failed = repro_exit != 0
            run.result["reproduction"] = {
                "status": "failed" if reproduction_failed else "passed",
                "exit_code": repro_exit,
                "output": repro_output[-4000:],
            }
            if not reproduction_failed:
                await self._emit(run, "Tests passed (no failing reproduction detected).", level=EventLevel.SUCCESS, step="reproduce")
                run.status = RunStatus.SUCCEEDED
                await self._emit(run, "Run completed (nothing to fix).", type="done", level=EventLevel.SUCCESS, step="done", data={"status": run.status.value})
                return

            await self._emit(run, "Failure reproduced. Collecting context for LLM analysis...", level=EventLevel.INFO, step="analyze")
            context = await self._collect_context(run, provider, sandbox_id, repo_dir)

            fix_result = await self._llm_fix_loop(
                run=run,
                provider=provider,
                sandbox_id=sandbox_id,
                repo_dir=repo_dir,
                reproduction_output=repro_output,
                context=context,
            )
            run.result["fix"] = fix_result

            if fix_result.get("status") == "fixed":
                # Optional: publish branch (no PR auto-created; token scope may be limited)
                try:
                    if settings.github_token and run.repo_url.startswith("https://github.com/"):
                        await self._emit(run, "Publishing fix branch to GitHub (best effort)...", step="publish")
                        publish_cmd = (
                            f"cd {repo_dir} && "
                            f"git config user.name 'sandboxed-ci-bot' && "
                            f"git config user.email 'sandboxed-ci-bot@users.noreply.github.com' && "
                            "printf '__pycache__/\n*.pyc\n.pytest_cache/\n' > .gitignore && "
                            f"git checkout -b {sh_quote('sandboxed-ci/fix-' + run.id)} && "
                            "git add -A && git reset -- __pycache__ tests/__pycache__ .pytest_cache >/dev/null 2>&1 || true && "
                            f"git commit -m {sh_quote('fix: automated repair for ' + run.id)} && "
                            f"git push {sh_quote(run.repo_url.replace('https://github.com/', 'https://x-access-token:' + settings.github_token + '@github.com/', 1))} HEAD:{sh_quote('sandboxed-ci/fix-' + run.id)}"
                        )
                        display_publish = publish_cmd.replace(settings.github_token, '[REDACTED]') if settings.github_token else publish_cmd
                        out, code = await self._run_cmd(run, provider, sandbox_id, publish_cmd, step="publish", timeout=180, check=False, display_command=display_publish)
                        if code == 0:
                            run.result['published_branch'] = f"sandboxed-ci/fix-{run.id}"
                            await self._emit(run, f"Pushed branch sandboxed-ci/fix-{run.id}", level=EventLevel.SUCCESS, step="publish")
                        else:
                            await self._emit(run, f"Branch push skipped/failed (non-fatal): {(out or '')[-500:]}", level=EventLevel.ERROR, step="publish")
                except Exception as pub_e:
                    await self._emit(run, f"Publish step error (non-fatal): {self._redact(str(pub_e))}", level=EventLevel.ERROR, step="publish")
                run.status = RunStatus.SUCCEEDED
                await self._emit(run, "Fix verified: tests now pass.", type="done", level=EventLevel.SUCCESS, step="done", data={"status": run.status.value})
            else:
                run.status = RunStatus.FAILED
                run.error = fix_result.get("error") or "Reproduction failed and no verified fix was produced."
                await self._emit(run, run.error, type="done", level=EventLevel.ERROR, step="done", data={"status": run.status.value})
        except Exception as e:
            run.status = RunStatus.FAILED
            run.error = self._redact(str(e))
            tb = traceback.format_exc()
            await self._emit(run, f"Run failed: {run.error}\n{tb[-4000:]}", type="error", level=EventLevel.ERROR, step="error", data={"traceback": tb[-8000:]})
        finally:
            if sandbox_id and provider is not None:
                try:
                    await self._emit(run, f"Cleaning up sandbox {sandbox_id}...", step="cleanup")
                    await provider.destroy(sandbox_id)
                    await self._emit(run, "Sandbox destroyed.", level=EventLevel.SUCCESS, step="cleanup")
                except Exception as e:
                    await self._emit(run, f"Sandbox cleanup warning: {e}", level=EventLevel.ERROR, step="cleanup")
            await self._emit(run, "Event stream closed.", type="stream_end", level=EventLevel.INFO, step="done")

    async def _collect_context(self, run: RunState, provider: SandboxProvider, sandbox_id: str, repo_dir: str) -> str:
        """Gather lightweight repo context for the LLM (using shell commands only)."""
        parts: list[str] = []
        cmds = [
            f"cd {repo_dir} && pwd && ls -la | head -80",
            f"cd {repo_dir} && find . -maxdepth 3 -type f | grep -v '/.git/' | head -120",
            f"cd {repo_dir} && (git status --short || true)",
        ]
        for cmd in cmds:
            out, _ = await self._run_cmd(run, provider, sandbox_id, cmd, step="analyze", timeout=60, check=False)
            parts.append(f"$ {cmd}\n{out}")
        # Include small likely source/test files (best effort).
        out, _ = await self._run_cmd(
            run,
            provider,
            sandbox_id,
            f"cd {repo_dir} && for f in $(find . -maxdepth 3 -type f \\( -name '*.py' -o -name '*.ts' -o -name '*.js' -o -name '*.go' -o -name '*.rs' \\) | grep -v '/.git/' | head -8); do echo '===== FILE:' $f; sed -n '1,160p' \"$f\"; done",
            step="analyze",
            timeout=60,
            check=False,
        )
        parts.append(out)
        context = "\n\n".join(parts)
        return context[-12000:]

    async def _llm_fix_loop(
        self,
        *,
        run: RunState,
        provider: SandboxProvider,
        sandbox_id: str,
        repo_dir: str,
        reproduction_output: str,
        context: str,
    ) -> dict[str, Any]:
        if not settings.api_key:
            await self._emit(
                run,
                "LLM API key is not configured (set API_KEY in .env); skipping fix step. (Reproduction was captured.)",
                level=EventLevel.ERROR,
                step="fix",
            )
            return {"status": "skipped", "reason": "missing_api_key"}

        try:
            client = LLMClient()
        except LLMError as e:
            await self._emit(run, f"LLM unavailable: {e}", level=EventLevel.ERROR, step="fix")
            return {"status": "skipped", "reason": str(e)}

        prompt = _build_fix_prompt(
            repo_url=run.repo_url,
            issue_text=run.issue_text,
            command=run.command,
            reproduction_output=reproduction_output,
            context=context,
        )
        await self._emit(run, f"Requesting fix proposal from the LLM ({client.model})...", step="fix")
        try:
            resp = await client.generate(prompt, temperature=0.1, max_output_tokens=2400)
        except Exception as e:
            await self._emit(run, f"LLM request failed: {e}", level=EventLevel.ERROR, step="fix")
            return {"status": "failed", "error": f"LLM request failed: {e}"}
        if resp.model and resp.model != client.model:
            await self._emit(
                run,
                f"Primary model {client.model} unavailable/out of quota; used fallback {resp.model}.",
                level=EventLevel.INFO,
                step="fix",
            )

        plan = _parse_fix_plan(resp.text)
        analysis = plan.get("analysis") or "(no analysis provided)"
        commands = plan.get("commands") or []
        await self._emit(run, f"LLM analysis:\n{analysis[:3000]}", level=EventLevel.INFO, step="fix", data={"plan": {**plan, "raw_len": len(resp.text)}})

        if not commands:
            # Fallback: ask for shell commands only when JSON was truncated/malformed.
            await self._emit(run, "LLM JSON was incomplete; retrying for shell-only fix commands...", level=EventLevel.ERROR, step="fix")
            retry_prompt = (
                "Return ONLY a JSON object with key 'commands' as an array of 1-3 shell commands. "
                "No analysis text. No markdown. Commands run in repo root on Linux. "
                "Fix the bug with minimal source change.\n\n"
                f"Issue: {run.issue_text[:500]}\nCommand: {run.command}\nFailure:\n{reproduction_output[-2000:]}"
            )
            try:
                resp2 = await client.generate(retry_prompt, temperature=0.0, max_output_tokens=600)
                plan2 = _parse_fix_plan(resp2.text)
                commands = plan2.get("commands") or []
                if commands:
                    plan = plan2
            except Exception as e:
                await self._emit(run, f"LLM retry failed: {e}", level=EventLevel.ERROR, step="fix")

        if not commands:
            await self._emit(run, "LLM did not return executable fix commands.", level=EventLevel.ERROR, step="fix")
            return {"status": "failed", "error": "no_fix_commands", "analysis": analysis, "raw": resp.text[:4000]}

        # Apply proposed commands in sandbox.
        safe_commands = [c for c in commands if isinstance(c, str) and c.strip()]
        if not safe_commands:
            return {"status": "failed", "error": "no_executable_commands", "analysis": analysis, "raw": resp.text[:2000]}
        await self._emit(run, f"Applying {len(safe_commands)} fix command(s) in sandbox...", step="fix")
        for i, cmd in enumerate(safe_commands, start=1):
            # Run in repo dir by default.
            wrapped = f"cd {repo_dir} && {cmd}"
            out, code = await self._run_cmd(run, provider, sandbox_id, wrapped, step="fix", timeout=180, check=False)
            if code != 0:
                return {"status": "failed", "error": f"fix_command_failed:{i}", "analysis": analysis, "failed_command": cmd, "output": (out or '')[-2000:]}

        # Show diff for visibility.
        await self._run_cmd(run, provider, sandbox_id, f"cd {repo_dir} && (git diff --stat && echo '---' && git diff | sed -n '1,240p') || true", step="fix", timeout=60, check=False)

        # Re-run tests.
        await self._emit(run, "Re-running tests after fix...", step="verify")
        verify_cmd = f"cd {repo_dir} && {run.command}"
        out, code = await self._run_cmd(run, provider, sandbox_id, verify_cmd, step="verify", timeout=300, check=False)
        if code != 0 and ("pytest: command not found" in (out or "") or "No module named pytest" in (out or "")):
            await self._emit(run, "pytest not found in sandbox; installing and retrying...", step="verify", level=EventLevel.INFO)
            bootstrap = (
                f"cd {repo_dir} && "
                "python3 -m pip install pytest -q >/tmp/sbci_pip.log 2>&1 || "
                "(python3 -m ensurepip --upgrade >/tmp/sbci_ensurepip.log 2>&1 && python3 -m pip install pytest -q >/tmp/sbci_pip.log 2>&1) || "
                "(sudo yum install -y python3-pip >/tmp/sbci_yumpip.log 2>&1 && python3 -m pip install pytest -q >/tmp/sbci_pip.log 2>&1); "
                "python3 -m pytest --version"
            )
            await self._run_cmd(run, provider, sandbox_id, bootstrap, step="verify", timeout=300, check=False)
            out, code = await self._run_cmd(run, provider, sandbox_id, f"cd {repo_dir} && python3 -m pytest -q", step="verify", timeout=300, check=False)
        if code == 0:
            return {"status": "fixed", "model": resp.model, "analysis": analysis, "commands": commands, "verify_output": (out or '')[-4000:]}
        return {"status": "failed", "error": "tests_still_failing", "model": resp.model, "analysis": analysis, "commands": commands, "verify_output": (out or '')[-4000:]}


def _build_fix_prompt(*, repo_url: str, issue_text: str, command: str, reproduction_output: str, context: str) -> str:
    issue = issue_text.strip() or "(no issue description provided)"
    return f"""You are an autonomous CI repair agent. A repository test/command is failing in a clean sandbox.
Propose a minimal, safe fix.

Return ONLY valid JSON (no markdown fences) with this exact schema:
{{"analysis":"short root cause","commands":["shell command 1"]}}

Rules:
- commands run inside the repository working directory on Linux.
- use standard tools (python, sed, cat, tee, printf, git, apply patches via python -c, etc.).
- do NOT use interactive editors.
- keep the fix minimal and prefer editing source files, not tests.
- max 3 commands. Each command must be short.
- if you need to edit a file, prefer a single python -c one-liner or sed.
- do not reinstall dependencies.

Repository: {repo_url}
Issue/bug report:
{issue}

Failing command:
{command}

Failure output (truncated):
{reproduction_output[-4000:]}

Repository context (truncated):
{context[-5000:]}
"""


def _parse_fix_plan(text: str) -> dict[str, Any]:
    raw = text.strip()
    # Strip markdown fences if model includes them.
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    # Try direct JSON parse first.
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    # Fallback: extract first JSON object.
    m = re.search(r"\{.*\}", raw, re.DOTALL)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return {"analysis": raw[:2000], "commands": []}


def sh_quote(value: str) -> str:
    """Minimal shell quoting for safe single-arg interpolation."""
    return "'" + value.replace("'", "'\"'\"'") + "'"


run_manager = RunManager()
