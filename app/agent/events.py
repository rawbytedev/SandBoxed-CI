from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class RunStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_STATUSES = frozenset({RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED})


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
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    ts: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    level: str = EventLevel.INFO.value
    step: str | None = None
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "message": self.message,
            "ts": self.ts,
            "level": self.level,
            "step": self.step,
            "data": self.data,
        }


class EventBus:
    """Simple per-run pub/sub for SSE clients."""

    def __init__(self, max_history: int = 1000) -> None:
        self._subscribers: list[asyncio.Queue[RunEvent]] = []
        self.history: list[RunEvent] = []
        self.max_history = max_history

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
        # Bound memory for very long runs; drop the oldest events first.
        overflow = len(self.history) - self.max_history
        if overflow > 0:
            del self.history[:overflow]
        for q in list(self._subscribers):
            await q.put(event)
