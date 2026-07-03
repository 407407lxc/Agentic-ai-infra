from __future__ import annotations

from collections import defaultdict
from typing import Iterable

from .models import ExecutionEvent, ExecutionEventKind, utc_now_iso


class EventBus:
    """In-memory event bus with replayable run streams."""

    def __init__(self) -> None:
        self._events: dict[str, list[ExecutionEvent]] = defaultdict(list)

    def publish(
        self,
        run_id: str,
        stage_id: str,
        stage: str,
        kind: ExecutionEventKind,
        attempt: int,
        message: str,
        detail: str,
        *,
        loop_id: str | None = None,
        diff: str | None = None,
        metrics: dict[str, str | int | float] | None = None,
        trace: dict | None = None,
    ) -> ExecutionEvent:
        index = len(self._events[run_id])
        event = ExecutionEvent(
            id=f"{run_id}-{index:03d}-{stage_id}-{kind}",
            runId=run_id,
            stageId=stage_id,
            stage=stage,
            kind=kind,
            attempt=attempt,
            message=message,
            detail=detail,
            loopId=loop_id,
            diff=diff,
            metrics=metrics,
            trace=trace,
            timestamp=utc_now_iso(),
        )
        self._events[run_id].append(event)
        return event

    def append(self, event: ExecutionEvent) -> ExecutionEvent:
        self._events[event.runId].append(event)
        return event

    def list(self, run_id: str) -> list[ExecutionEvent]:
        return list(self._events.get(run_id, []))

    def replay(self, run_id: str) -> Iterable[ExecutionEvent]:
        yield from self._events.get(run_id, [])

    def clear(self) -> None:
        self._events.clear()
