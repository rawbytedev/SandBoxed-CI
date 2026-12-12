from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class SandboxInfo:
    id: str
    provider: str
    status: str
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class ExecResult:
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.exit_code == 0

    @property
    def output(self) -> str:
        parts = []
        if self.stdout:
            parts.append(self.stdout)
        if self.stderr:
            parts.append(f"[stderr]\n{self.stderr}")
        return "\n".join(parts).strip()


class SandboxProvider(Protocol):
    """Abstract sandbox interface. Swap implementations without changing agent logic."""

    async def create(self, *, ttl_seconds: int | None = None) -> SandboxInfo:
        ...

    async def exec(self, sandbox_id: str, command: str, *, timeout_seconds: int | None = None) -> ExecResult:
        ...

    async def destroy(self, sandbox_id: str) -> None:
        ...

    async def get(self, sandbox_id: str) -> SandboxInfo:
        ...
