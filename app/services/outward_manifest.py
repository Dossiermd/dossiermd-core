"""The source manifest of a device-sealed copy (ADR-0061), collected while it is built.

``assemble_report`` notes every Tier-0 ``SourceRef`` it rendered and every measurement series
it charted into the collector active in this task, if any. A prepare route opens one around
the one assembly whose output the device will seal, so the manifest is exactly that build's.
No collector is active on any other path, so ordinary reads pay nothing.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from app.services.private_egress import SourceRef

#: ``outward_sources.kind`` of a measurement series entry (one per series, never per reading).
SERIES_KIND = "measurement_series"
#: ``outward_sources.kind`` of the one marker row a report copy carries when its assembly ran
#: under the collector and rendered nothing: the view-time check serves an otherwise empty
#: manifest only with it, so a build path that never noted its sources fails closed.
EMPTY_KIND = "empty_manifest"


@dataclass
class Manifest:
    refs: set[SourceRef] = field(default_factory=set)
    # (member_id, metric_type, custom_metric)
    series: set[tuple[uuid.UUID, str, str | None]] = field(default_factory=set)
    # True once the report assembler noted this build's sources (even if it found none).
    assembled: bool = False

    def __len__(self) -> int:
        return len(self.refs) + len(self.series)


_active: ContextVar[Manifest | None] = ContextVar("outward_manifest", default=None)


@contextmanager
def collect_manifest() -> Iterator[Manifest]:
    manifest = Manifest()
    token = _active.set(manifest)
    try:
        yield manifest
    finally:
        _active.reset(token)


def collecting() -> bool:
    return _active.get() is not None


def note_refs(refs: Iterable[SourceRef]) -> None:
    """Record rendered rows. Only the report assembler calls this, after its source locks,
    so it also marks the build as one whose sources were noted."""
    manifest = _active.get()
    if manifest is not None:
        manifest.refs.update(refs)
        manifest.assembled = True


def note_series(series: Iterable[tuple[uuid.UUID, str, str | None]]) -> None:
    manifest = _active.get()
    if manifest is not None:
        manifest.series.update(series)
