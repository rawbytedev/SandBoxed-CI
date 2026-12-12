from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class RunStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class EventLevel(str, Enum):
    INFO = "info"
    SUCCESS = "success"
    ERROR = "error"
    COMMAND = "command"
    OUTPUT = "output"


@dataclass
class RunEvent:
    type: str
    message: str
    ts: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    level: str = EventLevel.INFO.value
    step: str | None = None
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "message": self.message,
            "ts": self.ts,
            "level": self.level,
            "step": self.step,
            "data": self.data,
        }


class EventBus:
    """Simple per-run pub/sub for SSE clients."""

    def __init__(self) -> None:
        self._subscribers: list[asyncio.Queue[RunEvent]] = []
        self.history: list[RunEvent] = []

    def subscribe(self) -> asyncio.Queue[RunEvent]:
        q: asyncio.Queue[RunEvent] = asyncio.Queue()
        # Replay history so late subscribers see full progress.
        for event in self.history:
            q.put_nowait(event)
        self._subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[RunEvent]) -> None:
        try:
            self._subscribers.remove(q)
        except ValueError:
            pass

    async def publish(self, event: RunEvent) -> None:
        self.history.append(event)
        for q in list(self._subscribers):
            await q.put(event)
