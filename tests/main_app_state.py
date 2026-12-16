"""Undo what a test's run of the real app lifespan leaves on the main app's state.

``app.main.lifespan`` sets ``app.state.dispatcher`` (an ``ArqDispatcher`` over the pool it opened).
A test that boots it on the module-level ``app`` and only monkeypatches ``redis`` leaves the
dispatcher behind, closed pool and all. ``/api/v1`` handlers read it straight
off the main app (``app.api.v1.state.get_v1_dispatcher``; the ``get_dispatcher`` dependency override
never reaches them), so the next test on that xdist worker that uploads through a PAT found a dead
pool, logged "committed follow-up enqueue failed", and left its document unparsed.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

# Only the dispatcher: the tests that boot the lifespan already monkeypatch ``redis`` and
# ``redis_degraded`` (and ``hasattr(state, "redis_degraded")`` means something, so a second restorer
# deleting it would race their own undo). Nothing patches the dispatcher, so nothing restores it.
LEAKABLE = ("dispatcher",)
_ABSENT = object()


def snapshot() -> dict[str, object]:
    from app.main import app

    return {name: getattr(app.state, name, _ABSENT) for name in LEAKABLE}


def restore(before: dict[str, object]) -> None:
    from app.main import app

    for name, value in before.items():
        if value is _ABSENT:
            if hasattr(app.state, name):
                delattr(app.state, name)
        else:
            setattr(app.state, name, value)


@contextmanager
def preserved_main_app_state() -> Iterator[None]:
    before = snapshot()
    try:
        yield
    finally:
        restore(before)
