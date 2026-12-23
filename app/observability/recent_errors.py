"""The server errors of the last week, for the operator console's list and its bug report.

Each entry holds only what the log lines already hold (`private_logging`): the route template,
the status, class names and source locations. Never a URL, an id from one, an exception
message or anything about the person. They are kept in Redis, so the list covers every API
process and survives a restart. Repeats of one error share one entry with a count.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import importlib
import importlib.metadata
import json
import logging
import traceback
from pathlib import Path
from typing import Any, NamedTuple

from pydantic import BaseModel

from app.observability.private_logging import exception_class

logger = logging.getLogger("dossiermd.errors")

_ENTRIES, _COUNTS = "errors:recent", "errors:recent:counts"
_KEPT = datetime.timedelta(days=7)
_SHOWN = 50
_FRAMES = 8
_REDIS_TIMEOUT_S = 1
_ROOT = Path(__file__).parents[2]


class RecentError(BaseModel):
    last_at: datetime.datetime
    count: int = 1  # how often this same error happened
    version: str
    method: str
    route: str
    status: int
    request_id: str  # of the latest one: its log line and X-Request-ID header carry it
    error: str | None = None  # class names; None when a handler answered without an exception
    frames: list[str] = []  # "app/services/x.py:12 in save", the innermost last
    extension: bool = False  # an installed extension's code, so not the core's to fix


def server_version() -> str:
    return importlib.metadata.version("dossiermd")


def _extension_modules() -> list[str]:
    from app.extensions import loaded_extensions

    return [name for name, _ in loaded_extensions()]


class Failure(NamedTuple):
    error: str
    frames: list[str]
    extension: bool


def describe(exc: BaseException) -> Failure:
    """What an entry says of an exception. Call it while the exception is being handled:
    Starlette drops the traceback once the handler has answered."""
    cause = exc.__cause__
    name = exception_class(exc) + (f" from {exception_class(cause)}" if cause else "")
    return Failure(name, *_frames(exc))


def _frames(exc: BaseException) -> tuple[list[str], bool]:
    """The frames below the route handler, with paths relative to the source tree."""
    stack = traceback.extract_tb(exc.__traceback__)
    called = max(
        (i + 1 for i, f in enumerate(stack) if f.filename.endswith("/fastapi/routing.py")),
        default=0,
    )
    roots = [
        Path(str(importlib.import_module(name).__file__)).parent for name in _extension_modules()
    ]
    extension = False
    shown = []
    for frame in stack[called:] or stack:
        path = Path(frame.filename)
        if any(path.is_relative_to(root) for root in roots):
            extension = True
        if "site-packages" in path.parts:
            path = Path(*path.parts[path.parts.index("site-packages") + 1 :])
        elif path.is_relative_to(_ROOT):
            path = path.relative_to(_ROOT)
        else:
            path = Path(path.name)
        shown.append(f"{path}:{frame.lineno} in {frame.name}")
    return shown[-_FRAMES:], extension


async def note_error(
    redis: Any,
    *,
    method: str,
    route: str,
    status: int,
    request_id: str,
    endpoint: Any = None,
    failure: Failure | None = None,
) -> None:
    """Keep one server error. Best-effort: the answer has already gone out."""
    if redis is None:
        return
    try:
        owner = str(getattr(endpoint, "__module__", "")).partition(".")[0]
        entry = RecentError(
            last_at=datetime.datetime.now(datetime.UTC),
            version=server_version(),
            method=method,
            route=route,
            status=status,
            request_id=request_id,
            error=failure.error if failure else None,
            frames=failure.frames if failure else [],
            extension=(failure is not None and failure.extension) or owner in _extension_modules(),
        )
        same = json.dumps([method, route, status, entry.error, entry.frames[-1:]])
        key = hashlib.sha256(same.encode()).hexdigest()
        async with asyncio.timeout(_REDIS_TIMEOUT_S):
            pipe = redis.pipeline(transaction=True)
            pipe.hset(_ENTRIES, key, entry.model_dump_json(exclude={"count"}))
            pipe.hincrby(_COUNTS, key, 1)
            pipe.expire(_ENTRIES, _KEPT)
            pipe.expire(_COUNTS, _KEPT)
            await pipe.execute()
    except Exception as exc:  # noqa: BLE001 - the log line above it has the error
        logger.warning("could not keep a recent error: %s", exception_class(exc))


def _text(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


async def recent_errors(redis: Any) -> list[RecentError] | None:
    """Newest first; None when they could not be read, which is not the same as none."""
    if redis is None:
        return None
    try:
        async with asyncio.timeout(_REDIS_TIMEOUT_S):
            stored = await redis.hgetall(_ENTRIES)
            counts = {_text(k): int(v) for k, v in (await redis.hgetall(_COUNTS)).items()}
            entries = {_text(k): RecentError.model_validate_json(v) for k, v in stored.items()}
            since = datetime.datetime.now(datetime.UTC) - _KEPT
            old = [key for key, entry in entries.items() if entry.last_at < since]
            if old:
                await redis.hdel(_ENTRIES, *old)
                await redis.hdel(_COUNTS, *old)
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not read the recent errors: %s", exception_class(exc))
        return None
    kept = [
        entry.model_copy(update={"count": counts.get(key, 1)})
        for key, entry in entries.items()
        if key not in old
    ]
    return sorted(kept, key=lambda entry: entry.last_at, reverse=True)[:_SHOWN]
