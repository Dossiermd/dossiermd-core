"""Single-controller, family-fair admission before any document payload."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from uuid import UUID, uuid4

from parser_runner.contract import ParserCode, ParserFailure
from parser_runner.observer import record


@dataclass(frozen=True)
class Snapshot:
    active: int
    pending: int
    active_by_family: dict[UUID, int]


class Reservation:
    def __init__(self, scheduler: Scheduler, family_id: UUID):
        self.scheduler, self.family_id = scheduler, family_id
        self.job_id = uuid4()
        self.ready = asyncio.Event()
        self.active, self.closed = False, False
        self.activated_at = 0.0

    def activate(self) -> None:
        self.active = True
        self.activated_at = self.scheduler.clock()
        self.ready.set()

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.scheduler._remove(self)


class Scheduler:
    def __init__(self, *, clock=time.monotonic, queue_seconds: float = 120):
        self.clock, self.queue_seconds = clock, queue_seconds
        self.active: dict[UUID, Reservation] = {}
        self.pending: OrderedDict[UUID, deque[Reservation]] = OrderedDict()
        self.available = True

    def snapshot(self) -> Snapshot:
        return Snapshot(
            len(self.active),
            sum(map(len, self.pending.values())),
            {r.family_id: 1 for r in self.active.values()},
        )

    def _can_start(self, family: UUID) -> bool:
        return len(self.active) < 2 and all(r.family_id != family for r in self.active.values())

    async def reserve(self, family_id: UUID, *, wait: bool = True) -> Reservation:
        if not isinstance(family_id, UUID) or family_id.int == 0:
            raise ParserFailure(ParserCode.invalid_request)
        if not self.available:
            raise ParserFailure(ParserCode.parser_unavailable)
        immediate = self._can_start(family_id) and not self.pending
        record("parser.runner", "parser:capacity")
        record("parser.family", "parser:capacity")
        record("parser.pending", "parser:pending")
        record("parser.family_pending", "parser:pending")
        if not immediate and (
            not wait
            or len(self.pending.get(family_id, ())) >= 10
            or sum(map(len, self.pending.values())) >= 100
        ):
            raise ParserFailure(ParserCode.parser_busy)
        r = Reservation(self, family_id)
        if immediate:
            self.active[r.job_id] = r
            r.activate()
            return r
        self.pending.setdefault(family_id, deque()).append(r)
        self._drain()
        try:
            async with asyncio.timeout(self.queue_seconds):
                await r.ready.wait()
        except (TimeoutError, asyncio.CancelledError):
            await r.close()
            raise
        if r.closed or not self.available:
            raise ParserFailure(ParserCode.parser_unavailable)
        return r

    def _remove(self, r: Reservation) -> None:
        self.active.pop(r.job_id, None)
        queue = self.pending.get(r.family_id)
        if queue and r in queue:
            queue.remove(r)
            if not queue:
                del self.pending[r.family_id]
        self._drain()

    def _drain(self) -> None:
        for family in tuple(self.pending):
            if not self._can_start(family):
                continue
            queue = self.pending.pop(family)
            r = queue.popleft()
            if queue:
                self.pending[family] = queue
            self.active[r.job_id] = r
            r.activate()
