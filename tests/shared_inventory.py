"""One route inventory of the default app per test process, for read-only checks.

Building ``create_app()`` and walking it with ``inventory_app`` parses the source of every
handler's call chain; ``started_inventory`` does that twice around the real lifespans. Read-only
policy tests asked for the same answer dozens of times per process. Each result here is a tuple
of frozen ``RouteObservation`` rows, so sharing it cannot leak a mutation between tests.

A test that changes the app, its settings, its startup or a patched callee builds its own
inventory instead: these helpers describe only the unmodified default app. Call them only from a
test or a function-scoped fixture: call resolution reads live module globals, so the first call
must see the same autouse ``conftest`` patches as every test that reuses the answer.
"""

from __future__ import annotations

import copy
import functools

_started: tuple | None = None


@functools.cache
def registered_inventory() -> tuple:
    """``inventory_app(create_app())``: registration only, no lifespan."""
    from app.main import create_app
    from scripts.generate_route_policy import inventory_app

    return inventory_app(create_app())


@functools.cache
def _registered_openapi() -> dict:
    from app.main import create_app

    return create_app().openapi()


def registered_openapi() -> dict:
    """``create_app().openapi()``, generated once; every caller gets its own deep copy."""
    return copy.deepcopy(_registered_openapi())


def is_shared_started(rows: object) -> bool:
    """True only for the shared started inventory object itself, never a filtered copy."""
    return _started is not None and rows is _started


async def offline_started_inventory() -> tuple:
    """``started_inventory(create_app())`` with external startup I/O replaced, as the generator
    CLI runs it. The real lifespans and the registration-drift check still run, once."""
    global _started
    if _started is None:
        from app.main import create_app
        from scripts.generate_route_policy import offline_inventory_startup, started_inventory

        with offline_inventory_startup():
            _started = await started_inventory(create_app())
    return _started
