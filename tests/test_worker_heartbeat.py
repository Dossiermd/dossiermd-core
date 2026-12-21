"""The worker's heartbeat: the key the Compose health check reads (compose.selfhost.yml)."""

from __future__ import annotations

import asyncio
import socket
from typing import Any

from app.worker import main as worker

KEY = worker.WORKER_HEARTBEAT_KEY.format(host=socket.gethostname())


class _Redis:
    def __init__(self, fail_first: bool = False) -> None:
        self.writes: list[tuple[str, int]] = []
        self.fail_first = fail_first

    async def set(self, key: str, value: bytes, ex: int) -> None:
        if self.fail_first:
            self.fail_first = False
            raise ConnectionError("redis down")
        self.writes.append((key, ex))


async def _beats(redis: _Redis, monkeypatch: Any, rounds: int) -> None:
    slept = 0

    async def fake_sleep(seconds: float) -> None:
        nonlocal slept
        assert seconds == worker.WORKER_HEARTBEAT_SECONDS
        slept += 1
        if slept >= rounds:
            raise asyncio.CancelledError

    monkeypatch.setattr(worker.asyncio, "sleep", fake_sleep)
    try:
        await worker._worker_heartbeat(redis)
    except asyncio.CancelledError:
        pass


def test_the_heartbeat_writes_an_expiring_key_every_round(monkeypatch: Any) -> None:
    redis = _Redis()
    asyncio.run(_beats(redis, monkeypatch, rounds=3))
    assert redis.writes == [(KEY, worker.WORKER_HEARTBEAT_TTL_SECONDS)] * 3


def test_a_failed_write_does_not_stop_the_heartbeat(monkeypatch: Any) -> None:
    redis = _Redis(fail_first=True)
    asyncio.run(_beats(redis, monkeypatch, rounds=2))
    assert redis.writes == [(KEY, worker.WORKER_HEARTBEAT_TTL_SECONDS)]


def test_a_restart_clears_the_last_beat_before_start_up(monkeypatch: Any) -> None:
    deleted: list[str] = []

    class _Pool:
        async def delete(self, key: str) -> None:
            deleted.append(key)

    class _Stop(Exception):
        pass

    def stop() -> None:
        raise _Stop

    monkeypatch.setattr(worker, "install_private_logging", stop)
    try:
        asyncio.run(worker.on_startup({"redis": _Pool()}))
    except _Stop:
        pass
    assert deleted == [KEY]
