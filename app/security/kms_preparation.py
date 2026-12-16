"""Paced operator KMS work.

Ordinary request and job paths are one-shot: a :class:`~app.security.kms.KMSBusy` propagates
to a 503, a worker retry or a CLI diagnostic. Only operator bulk commands (master rewrap, DEK
rotation, restore) may WAIT for the key service, because their inventory can exceed one
rolling minute's budget (600 per family, 540 identity operations).

The binding rule: **never wait while holding a database transaction, a crypto lock or a row
lock.** A caller rolls back (or never opened its transaction) BEFORE calling :meth:`wait`;
completed work is kept (a committed family, a prepared envelope), and only the refused
operation is retried. One preparation request is in flight at a time, and the whole command
has one monotonic deadline (3,600 s by default) after which the last refusal propagates as
the terminal ``KMSBusy`` the CLI reports.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import TypeVar

from app.security.kms import KMSBusy

PREPARATION_DEADLINE_SECONDS = 3600.0

T = TypeVar("T")


class OperatorPacer:
    def __init__(
        self,
        *,
        deadline_seconds: float = PREPARATION_DEADLINE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    ) -> None:
        self._clock = clock
        self._sleep = sleep
        self._deadline = clock() + deadline_seconds
        self.busy_count = 0
        self.waited_seconds = 0.0

    async def wait(self, busy: KMSBusy) -> None:
        """Sleep the refusal's wait, or re-raise it once the deadline cannot be met. Call it
        only with no transaction or lock held."""
        if self._clock() + busy.retry_after_seconds > self._deadline:
            raise busy
        self.busy_count += 1
        self.waited_seconds += busy.retry_after_seconds
        await self._sleep(busy.retry_after_seconds)

    async def call(self, operation: Callable[[], Awaitable[T]]) -> T:
        """Run ONE remote KMS operation outside any transaction, waiting on refusal."""
        while True:
            try:
                return await operation()
            except KMSBusy as busy:
                await self.wait(busy)
