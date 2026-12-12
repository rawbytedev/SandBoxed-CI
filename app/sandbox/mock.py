from __future__ import annotations

import asyncio
import uuid
from typing import Any

from app.sandbox.base import ExecResult, SandboxInfo


class MockSandboxProvider:
    """In-memory sandbox simulator for local UI development and demos (no external API calls)."""

    def __init__(self) -> None:
        self._sandboxes: dict[str, SandboxInfo] = {}

    async def create(self, *, ttl_seconds: int | None = None) -> SandboxInfo:
        await asyncio.sleep(0.4)
        sid = f"sbx_mock_{uuid.uuid4().hex[:12]}"
        info = SandboxInfo(id=sid, provider="mock", status="running", raw={"ttl_seconds": ttl_seconds})
        self._sandboxes[sid] = info
        return info

    async def exec(self, sandbox_id: str, command: str, *, timeout_seconds: int | None = None) -> ExecResult:
        # Simulate a bit of latency and produce plausible output for common commands.
        await asyncio.sleep(0.35)
        cmd = command.strip()

        if "git clone" in cmd:
            return ExecResult(0, "Cloning into 'repo'...\ndone.\n", "", 900)
        if "yum install" in cmd or "apt-get" in cmd or "pip install" in cmd or "npm install" in cmd:
            return ExecResult(0, "Dependencies installed successfully.\n", "", 2200)
        if "pytest" in cmd or "npm test" in cmd or "go test" in cmd:
            # Default: failing test first time? caller controls via command content; keep deterministic.
            if "after_fix" in cmd:
                return ExecResult(0, "1 passed, 0 failed\n", "", 1400)
            return ExecResult(1, "1 failed, 0 passed\nFAILED tests/test_bug.py::test_add - AssertionError: assert 3 == 4\n", "", 1400)
        if cmd.startswith("cat "):
            return ExecResult(0, "# placeholder file content\n", "", 50)
        if "git diff" in cmd:
            return ExecResult(0, "diff --git a/app.py b/app.py\n-    return a - b\n+    return a + b\n", "", 80)
        if "git push" in cmd:
            return ExecResult(0, "Branch pushed to origin.\n", "", 700)
        if "echo" in cmd:
            # return the echo output naively
            out = cmd.split("echo", 1)[1].strip().strip('"').strip("'")
            return ExecResult(0, out + "\n", "", 20)

        return ExecResult(0, f"(mock) executed: {cmd[:120]}\n", "", 100)

    async def destroy(self, sandbox_id: str) -> None:
        await asyncio.sleep(0.2)
        info = self._sandboxes.get(sandbox_id)
        if info:
            info.status = "destroyed"

    async def get(self, sandbox_id: str) -> SandboxInfo:
        return self._sandboxes.get(sandbox_id) or SandboxInfo(id=sandbox_id, provider="mock", status="unknown")
