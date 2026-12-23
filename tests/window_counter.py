"""The rate limiter's counting script for a fake Redis that has ``incr`` and ``expire``."""

from app.services.ratelimit import _COUNT_IN_WINDOW


class CountsInWindow:
    async def eval(self, script, numkeys, key, window_seconds):  # type: ignore[no-untyped-def]
        assert script == _COUNT_IN_WINDOW and numkeys == 1
        count = await self.incr(key)  # type: ignore[attr-defined]
        if count == 1:
            await self.expire(key, window_seconds)  # type: ignore[attr-defined]
        return count
