"""A Redis for tests that watch what a request publishes, and in which order."""

from __future__ import annotations

import json
from typing import Any

from tests.capability_helpers import HandleStore


class RecordingBus(HandleStore):
    """Keeps ceremonies and handles like the store it replaces, records every realtime publish
    (and, through a test's own patch, every commit), and never limits a caller."""

    def __init__(self) -> None:
        super().__init__()
        self.events: list[tuple[str, str]] = []
        self.log: list[tuple[str, ...]] = []

    async def publish(self, channel: str, payload: str) -> None:
        sent = json.loads(payload)
        self.events.append((sent["family_id"], sent["resource"]))
        self.log.append(("publish", sent["family_id"], sent["resource"]))

    async def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> int:
        return 1

    def __getattr__(self, _name: str) -> Any:
        async def _noop(*_a: Any, **_k: Any) -> None:
            return None

        return _noop
