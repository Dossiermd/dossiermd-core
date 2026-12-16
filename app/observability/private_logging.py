"""Process-wide private diagnostics for the API and the worker.

Request lines, dependency URLs, SQL parameters and exception text can carry bearer
capabilities, passwords or PHI. Access events are emitted only by
``AccessLogMiddleware`` (registered templates, never URLs). Everything else that reaches
an output handler is rewritten here *before formatting*: an exception becomes its class
names and source frame locations, request-bearing arguments become their type name, and
``exc_info``/``exc_text``/``stack_info`` are cleared so no formatter can render a
traceback or ``str(exc)``. Nothing is regex-redacted after rendering.
"""

from __future__ import annotations

import functools
import logging
import traceback
from collections.abc import Mapping
from typing import Any

ACCESS_LOGGER = "dossiermd.access"
# Their records embed raw request lines, URLs or headers; access events replace them.
_URL_LOGGERS = ("uvicorn.access", "httpx", "httpcore")
# SQL text and bound parameters (ciphertext, password hashes, PHI). DM_SQL_ECHO is a
# development switch refused in production (Settings.validate_for_production).
_SQL_LOGGERS = ("sqlalchemy.engine", "sqlalchemy.engine.Engine", "sqlalchemy.pool")
# Only plain output handlers. Test capture handlers (subclasses) keep their records.
_OUTPUT_HANDLERS = (logging.StreamHandler, logging.FileHandler)
_GROUP_DEPTH = 4


@functools.cache
def _request_types() -> tuple[type, ...]:
    import httpx
    from starlette.datastructures import URL, Headers, QueryParams
    from starlette.requests import HTTPConnection

    return (
        HTTPConnection,
        URL,
        Headers,
        QueryParams,
        httpx.Request,
        httpx.Response,
        httpx.URL,
        httpx.Headers,
    )


def exception_class(exc: BaseException, _depth: int = 0) -> str:
    """Class names only, including nested exception groups; never the message."""
    name = type(exc).__name__
    if isinstance(exc, BaseExceptionGroup) and _depth < _GROUP_DEPTH:
        inner = ", ".join(exception_class(child, _depth + 1) for child in exc.exceptions)
        return f"{name}[{inner}]"
    return name


def exception_frames(exc: BaseException) -> str:
    """Source frame locations (file:line in function); no locals or source lines."""
    return "; ".join(
        f"{frame.filename}:{frame.lineno} in {frame.name}"
        for frame in traceback.extract_tb(exc.__traceback__)
    )


def exception_summary(exc: BaseException) -> str:
    frames = exception_frames(exc)
    return exception_class(exc) + (f" frames={frames}" if frames else "")


def _safe_arg(value: Any, request_types: tuple[type, ...]) -> Any:
    if isinstance(value, BaseException):
        return exception_class(value)
    if isinstance(value, request_types):
        return f"<{type(value).__name__}>"
    return value


def _unsafe(value: Any, request_types: tuple[type, ...]) -> bool:
    return isinstance(value, (BaseException, *request_types))


class PrivateDiagnosticsFilter(logging.Filter):
    """Return a sanitized copy; other handlers keep the original record."""

    def filter(self, record: logging.LogRecord) -> bool | logging.LogRecord:
        request_types = _request_types()
        args = record.args
        values = (
            tuple(args.values())
            if isinstance(args, Mapping)
            else args
            if isinstance(args, tuple)
            else ()
        )
        if (
            record.exc_info is None
            and record.exc_text is None
            and record.stack_info is None
            and not _unsafe(record.msg, request_types)
            and not any(_unsafe(value, request_types) for value in values)
        ):
            return True
        clean = logging.makeLogRecord(record.__dict__)
        if isinstance(args, Mapping):
            safe_args: Any = {key: _safe_arg(value, request_types) for key, value in args.items()}
        elif isinstance(args, tuple):
            safe_args = tuple(_safe_arg(value, request_types) for value in args)
        else:
            safe_args = args
        template = _safe_arg(record.msg, request_types)
        try:
            message = str(template) % safe_args if safe_args else str(template)
        except (TypeError, ValueError, KeyError):
            message = str(template)
        exc = record.exc_info[1] if isinstance(record.exc_info, tuple) else None
        if exc is not None:
            message += f" error={exception_summary(exc)}"
        clean.msg, clean.args = message, None
        clean.exc_info = clean.exc_text = clean.stack_info = None
        return clean


_FILTER = PrivateDiagnosticsFilter()


def _attach(handler: logging.Handler, *, output: bool = False) -> None:
    # Any standard-library output handler, the rotating and watched file handlers included;
    # a third party's subclass (a test capture handler) is left alone.
    stdlib_output = isinstance(handler, _OUTPUT_HANDLERS) and type(handler).__module__.startswith(
        "logging"
    )
    if (output or stdlib_output) and not any(
        isinstance(existing, PrivateDiagnosticsFilter) for existing in handler.filters
    ):
        handler.addFilter(_FILTER)


def install_private_logging() -> None:
    """Idempotent. Call before dependency start-up, and again after a later logging
    configuration (ARQ's CLI runs ``dictConfig`` after importing the worker settings)."""
    from app.config import get_settings

    access = logging.getLogger(ACCESS_LOGGER)
    access.setLevel(logging.INFO)
    access.propagate = False
    if not access.handlers:
        access.addHandler(logging.StreamHandler())
    for name in _URL_LOGGERS:
        logging.getLogger(name).disabled = True
    if not get_settings().sql_echo:
        for name in _SQL_LOGGERS:
            logging.getLogger(name).setLevel(logging.WARNING)
    loggers = [logging.getLogger()] + [
        logger
        for logger in list(logging.root.manager.loggerDict.values())
        if isinstance(logger, logging.Logger)
    ]
    for logger in loggers:
        for handler in list(logger.handlers):
            _attach(handler)
    # A record with no handler anywhere in its logger's hierarchy (an ``app.*`` logger
    # under uvicorn, whose configuration leaves the root bare) is written to stderr by
    # ``logging.lastResort``. It is a private ``_StderrHandler`` that no exact-type check
    # above matches, and it would otherwise print full tracebacks and exception text.
    if logging.lastResort is not None:
        _attach(logging.lastResort, output=True)
