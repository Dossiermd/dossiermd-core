"""Access to the MAIN app's shared state (Redis, background dispatcher) from
within the /api/v1 sub-app.

FastAPI/Starlette sets ``request.app`` to whichever app instance is currently
routing the request — when a request reaches a route mounted via ``app.mount(...)``,
that's the SUB-app, not the main one. ``app.deps.get_redis``/``get_dispatcher`` read
``request.app.state``, which would resolve to the sub-app's own (never-populated)
state. These read the main app's singleton directly instead, so /api/v1 handlers
see the SAME Redis pool / dispatcher the main app's lifespan set up.

Lazy import avoids a circular import (app.main imports app.api -> app.api.v1).
"""

from __future__ import annotations

from app.tasks import InlineDispatcher, TaskDispatcher


def get_v1_redis():
    from app.main import app as main_app

    return getattr(main_app.state, "redis", None)


def get_v1_dispatcher() -> TaskDispatcher:
    from app.main import app as main_app

    return getattr(main_app.state, "dispatcher", None) or InlineDispatcher()
