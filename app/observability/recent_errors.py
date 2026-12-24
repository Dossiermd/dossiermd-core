"""The server errors of the last week, for the operator console's list and its bug report.

Each entry holds only what the log lines already hold (`private_logging`): the route template,
the status, class names and source locations. Never a URL, an id from one, an exception
message or anything about the person. They are kept in Redis, so the list covers every API
process and survives a restart. Repeats of one error share one entry with a count. Each day
has its own pair of hashes, which Redis drops when the day leaves the week.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import importlib
import importlib.metadata
import json
import logging
import os
import traceback
from pathlib import Path
from typing import Any, NamedTuple

from pydantic import BaseModel

from app.observability.private_logging import exception_class

logger = logging.getLogger("dossiermd.errors")

_DAYS = 7
_SHOWN = 50
_OWN_FRAMES, _LIBRARY_FRAMES = 6, 2
_REDIS_TIMEOUT_S = 1
_APP = Path(__file__).parents[1]
_ROOT = _APP.parent


def _keys(day: datetime.date) -> tuple[str, str]:
    return f"errors:{day}:entries", f"errors:{day}:counts"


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
    """The version, with the build (a published image names its commit) that line numbers need."""
    version = importlib.metadata.version("dossiermd")
    build = os.environ.get("DOSSIERMD_BUILD")
    return f"{version} (build {build})" if build else version


def _extension_modules() -> list[str]:
    from app.extensions import loaded_extensions

    return [name for name, _ in loaded_extensions()]


class Failure(NamedTuple):
    error: str
    place: str  # the way through our own code, which tells one error from another
    frames: list[str]
    extension: bool


def describe(exc: BaseException) -> Failure:
    """What an entry says of an exception. Call it while the exception is being handled:
    Starlette drops the traceback once the handler has answered."""
    cause = _first_cause(exc)
    name = exception_class(exc) + (f" from {exception_class(cause)}" if cause else "")
    stack = _below_the_route(exc) + (_below_the_route(cause) if cause else [])
    roots = [_source(module) for module in _extension_modules()]
    # A database driver alone puts more than a screen of its frames below ours, so ours come
    # first and only the innermost of what follows them are kept.
    own = [i for i, frame in enumerate(stack) if _is_own(Path(frame.filename), roots)]
    library = stack[own[-1] + 1 :] if own else stack
    shown = [stack[i] for i in own[-_OWN_FRAMES:]] + library[-_LIBRARY_FRAMES:]
    frames = [_frame(frame) for frame in shown]
    return Failure(
        error=name,
        place="; ".join(_frame(stack[i]) for i in own) or "".join(frames[-1:]),
        frames=frames,
        extension=any(
            Path(frame.filename).is_relative_to(root) for frame in stack for root in roots
        ),
    )


def _source(module: str) -> Path:
    """An extension's own files: its folder, or the one file it is."""
    loaded = importlib.import_module(module)
    file = Path(str(loaded.__file__))
    return file.parent if hasattr(loaded, "__path__") else file


def _first_cause(exc: BaseException) -> BaseException | None:
    """What went wrong first: a database error reaches us wrapped twice."""
    # ``raise … from None`` hides the cause from a printed traceback, not from here.
    cause = exc.__cause__ or exc.__context__
    if isinstance(cause, BaseExceptionGroup) and exc in cause.exceptions:
        return None  # Starlette's middleware wrapped the error itself and took it out again
    while cause is not None and cause.__cause__ is not None:
        cause = cause.__cause__
    return cause


def _below_the_route(exc: BaseException) -> list[traceback.FrameSummary]:
    stack = traceback.extract_tb(exc.__traceback__)
    called = max(
        (i + 1 for i, f in enumerate(stack) if f.filename.endswith("/fastapi/routing.py")),
        default=0,
    )
    # Nothing is below it when FastAPI itself refused, such as an answer that broke its model.
    return stack[called:] or stack[-1:]


def _is_own(path: Path, extensions: list[Path]) -> bool:
    if any(path.is_relative_to(root) for root in (_APP, *extensions)):
        return True
    return path.is_relative_to(_ROOT) and "site-packages" not in path.parts


def _frame(frame: traceback.FrameSummary) -> str:
    """Relative to the source tree, so it says nothing about the machine it runs on."""
    path = Path(frame.filename)
    if "site-packages" in path.parts:
        path = Path(*path.parts[path.parts.index("site-packages") + 1 :])
    elif path.is_relative_to(_ROOT):
        path = path.relative_to(_ROOT)
    else:
        path = Path(path.name)
    return f"{path}:{frame.lineno} in {frame.name}"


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
        owner = f"{getattr(endpoint, '__module__', '')}."
        entry = RecentError(
            last_at=datetime.datetime.now(datetime.UTC),
            version=server_version(),
            method=method,
            route=route,
            status=status,
            request_id=request_id,
            error=failure.error if failure else None,
            frames=failure.frames if failure else [],
            extension=(failure is not None and failure.extension)
            or any(owner.startswith(f"{module}.") for module in _extension_modules()),
        )
        same = json.dumps([method, route, status, entry.error, failure and failure.place])
        key = hashlib.sha256(same.encode()).hexdigest()
        async with asyncio.timeout(_REDIS_TIMEOUT_S):
            pipe = redis.pipeline(transaction=True)
            entries, counts = _keys(entry.last_at.date())
            pipe.hset(entries, key, entry.model_dump_json(exclude={"count"}))
            pipe.hincrby(counts, key, 1)
            for name in (entries, counts):
                pipe.expire(name, datetime.timedelta(days=_DAYS))
            await pipe.execute()
    except Exception as exc:  # noqa: BLE001 - the log line above it has the error
        logger.warning("could not keep a recent error: %s", exception_class(exc))


def _text(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


async def recent_errors(redis: Any) -> list[RecentError] | None:
    """Newest first; None when they could not be read, which is not the same as none."""
    if redis is None:
        return None
    today = datetime.datetime.now(datetime.UTC).date()
    found: dict[str, RecentError] = {}
    try:
        async with asyncio.timeout(_REDIS_TIMEOUT_S):
            pipe = redis.pipeline(transaction=False)
            for ago in range(_DAYS):
                for name in _keys(today - datetime.timedelta(days=ago)):
                    pipe.hgetall(name)
            answers = await pipe.execute()
        # The newest day comes first, so its entry stands and the earlier days add their counts.
        for stored, counted in zip(answers[::2], answers[1::2], strict=True):
            counts = {_text(key): int(count) for key, count in counted.items()}
            for raw_key, raw in stored.items():
                key = _text(raw_key)
                if key not in found:
                    found[key] = RecentError.model_validate_json(raw).model_copy(
                        update={"count": 0}
                    )
                found[key].count += counts.get(key, 1)
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not read the recent errors: %s", exception_class(exc))
        return None
    newest = sorted(found.values(), key=lambda entry: entry.last_at, reverse=True)
    # An outage makes one entry for each route it refuses: those never push out a crash.
    kept = sorted(newest, key=lambda entry: entry.status > 500)[:_SHOWN]
    return sorted(kept, key=lambda entry: entry.last_at, reverse=True)
