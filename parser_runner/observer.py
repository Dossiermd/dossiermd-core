"""No-op production hook; test recorders observe actual decision sites only."""

from collections.abc import Callable

recorder: Callable[[str, str], None] | None = None


def record(control_id: str, key: str) -> None:
    if recorder is not None:
        recorder(control_id, key)
