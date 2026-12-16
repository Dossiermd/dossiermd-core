"""Optional test observer. Production never imports the route-policy machinery."""

from collections.abc import Callable

# Only the pytest harness installs this callback. Raw bucket keys are never retained.
recorder: Callable[[str, str | None], None] | None = None


def record(limiter_id: str, key: str | None = None) -> None:
    if recorder is not None:
        recorder(limiter_id, key)
