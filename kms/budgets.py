"""Bounded, fair admission for the key service.

One rolling 60-second window, several pools, all checked and charged under ONE thread lock
(the sync FastAPI handlers run on a thread pool, so neither the GIL nor an asyncio lock is a
fence). An operation is admitted only if every bucket it touches has room; a refused attempt
charges nothing.

Pools (the 600 reserved operations are 540 non-patient + 60 probe; no borrowing):

* ``global``   — every admitted operation, ``global_limit`` (default 6,000).
* ``patient``  — MACs over families' published vault keys, ``global_limit - 600`` (5,400), and
  600 per family.
* ``identity`` — user TOTP, inbound-address tokens and the secops sensor, 540 in all, 60 per
  user TOTP owner, 60 per inbound login owner AND 60 per inbound address, 60 for the sensor.
* ``probe``    — the readiness probe credential's synthetic wrap, 60.

Memory is bounded by the active admitted operations: each admission appends at most five
timestamps (global, class, owner, optional inbound address) and an expired event removes its
own keyed entries, so an owner who never returns disappears too. Nothing is allocated for a
refused or invalid request.

This module is independent of FastAPI on purpose: the budget core is a pure function of
(key, clock) and is tested without the service.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

WINDOW_SECONDS = 60.0
FAMILY_LIMIT = 600
RESERVED = 600  # 540 identity + 60 probe; never available to patient work
IDENTITY_LIMIT = 540
OPRF_LIMIT = 1800
OWNER_LIMIT = 60  # per TOTP user, per OPRF user, per inbound owner/address, the sensor
PROBE_LIMIT = 60
MIN_GLOBAL = RESERVED + 1
MAX_GLOBAL = 6000

Kind = Literal["family", "totp", "inbound", "oprf", "sensor", "probe"]


class BudgetBusy(Exception):
    """Refused: retry after ``retry_after_seconds`` (1..60)."""

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("kms_busy")
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True, slots=True)
class BudgetKey:
    kind: Kind
    owner: UUID | None
    address: UUID | None = None


def retry_after(now: float, saturated: list[deque[float]]) -> int:
    return max(1, math.ceil(max(bucket[0] + WINDOW_SECONDS - now for bucket in saturated)))


def validate_global_limit(raw: str | None) -> int:
    """``DM_KMS_RATE_LIMIT_PER_MIN``: an integer 601..6000 (default 6000).

    Raising the hard maximum needs reviewed capacity evidence and a code change, never an env
    override; below 601 the 600 reserve would leave no patient capacity at all.
    """
    text = (raw or "").strip() or str(MAX_GLOBAL)
    if not text.isascii() or not text.isdigit():
        raise RuntimeError("DM_KMS_RATE_LIMIT_PER_MIN must be an integer 601..6000")
    value = int(text)
    if not MIN_GLOBAL <= value <= MAX_GLOBAL:
        raise RuntimeError("DM_KMS_RATE_LIMIT_PER_MIN must be an integer 601..6000")
    return value


_Bucket = tuple[str, UUID | None]


class Budgets:
    def __init__(
        self, *, global_limit: int = MAX_GLOBAL, clock: Callable[[], float] = time.monotonic
    ) -> None:
        if not MIN_GLOBAL <= global_limit <= MAX_GLOBAL:
            raise ValueError("global_limit must be 601..6000")
        self._clock = clock
        self._lock = threading.Lock()
        self._limits: dict[str, int] = {
            "global": global_limit,
            "patient": global_limit - RESERVED,
            "identity": IDENTITY_LIMIT,
            "oprf_pool": OPRF_LIMIT,
            "probe": PROBE_LIMIT,
            "family": FAMILY_LIMIT,
            "totp": OWNER_LIMIT,
            "oprf": OWNER_LIMIT,
            "inbound_owner": OWNER_LIMIT,
            "inbound_address": OWNER_LIMIT,
            "sensor": OWNER_LIMIT,
        }
        # Chronological admitted events and, per bucket, the timestamps still in the window.
        self._events: deque[tuple[float, tuple[_Bucket, ...]]] = deque()
        self._buckets: dict[_Bucket, deque[float]] = {}

    @staticmethod
    def _buckets_for(key: BudgetKey) -> tuple[_Bucket, ...]:
        if key.kind == "family":
            return (("global", None), ("patient", None), ("family", key.owner))
        if key.kind == "totp":
            return (("global", None), ("identity", None), ("totp", key.owner))
        if key.kind == "oprf":
            return (("oprf_pool", None), ("oprf", key.owner))
        if key.kind == "inbound":
            return (
                ("global", None),
                ("identity", None),
                ("inbound_owner", key.owner),
                ("inbound_address", key.address),
            )
        if key.kind == "sensor":
            return (("global", None), ("identity", None), ("sensor", None))
        return (("global", None), ("probe", None))

    def _prune(self, now: float) -> None:
        cutoff = now - WINDOW_SECONDS
        while self._events and self._events[0][0] <= cutoff:
            _, touched = self._events.popleft()
            for bucket in touched:
                entries = self._buckets[bucket]
                entries.popleft()
                if not entries:
                    del self._buckets[bucket]

    def admit(self, key: BudgetKey) -> None:
        touched = self._buckets_for(key)
        with self._lock:
            now = self._clock()
            self._prune(now)
            saturated = [
                entries
                for bucket in touched
                if (entries := self._buckets.get(bucket)) is not None
                and len(entries) >= self._limits[bucket[0]]
            ]
            if saturated:
                raise BudgetBusy(retry_after(now, saturated))
            for bucket in touched:
                self._buckets.setdefault(bucket, deque()).append(now)
            self._events.append((now, touched))

    def state_size(self) -> int:
        """Keyed timestamps held (tests inspect real state, not a diagnostic endpoint)."""
        with self._lock:
            return sum(len(v) for k, v in self._buckets.items() if k[1] is not None)
