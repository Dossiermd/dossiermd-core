"""Versioned resolved measurement policies in the portable archive.

The offline viewer never resolves a condition or a personal target itself. The exporter
resolves the measurement policy (``resolve_measurement_policy``) once per authorised series,
inside the archive's already-open cipher boundary, in two scopes:

- ``app``: the owner's policy, exactly as the live app resolves it;
- ``report``: the same edges and states with egress-neutralised provenance
  (``policy_for_egress``: sources ``shared``, label ``Shared target``, no owner prompts) —
  what a shared report shows online.

Both scopes follow the policy's eligibility (non-private, ongoing, structured-first conditions; the
person's own MetricRange). Neither carries a condition title, code, record id or any
journal-derived fact. The two keys are optional manifest/boot metadata, outside ``_DATA_KEYS``:
no new dataset, no schema or boot-protocol bump, and the importer never reads them (a
re-export resolves afresh from the imported originals and records).
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.measurement import Measurement, MeasurementChunk, MetricType
from app.models.metric_range import MetricRange
from app.security.envelope import FamilyCipher
from app.services.measurement import sealed_series_names
from app.services.measurement_policy import SUMMARY_POLICY_VERSION, resolve_measurement_policy
from app.services.measurement_summary import load_policy_context, policy_for_egress
from app.services.measurement_units import canonical_unit

MEASUREMENT_POLICY_EXPORT_VERSION = 1

_BOUNDS = ("low", "high", "target", "value2_low", "value2_high")
SeriesKey = tuple[uuid.UUID, MetricType, str | None, str | None]


def _series_unit(metric: MetricType, unit: str | None) -> str | None:
    # A custom series is identified by its exact (trimmed) unit, as the viewer's `seriesKeyOf`
    # reads it; a known one by its canonical unit.
    if metric != MetricType.other:
        return canonical_unit(metric)
    return unit.strip() if unit is not None else None


async def measurement_policy_snapshots(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_ids: list[uuid.UUID],
    cipher: FamilyCipher,
    now: datetime.datetime,
    tz: ZoneInfo,
) -> dict[str, Any]:
    """The two optional archive keys: ``measurement_policy_version`` and
    ``resolved_measurement_ranges`` (``{policy_version, generated_at, app, report}``).

    Series are the members' recorded measurement series (excluded-only ones included) plus any
    series with a saved personal bound; an unrecorded, unbounded metric gets no policy.
    ``now`` is the export instant (``generated_at`` equals the manifest's ``created_at``);
    condition onset dates compare against its date in the exporter's zone ``tz``."""
    as_of = now.astimezone(tz)
    series: set[SeriesKey] = set()
    overrides: dict[tuple[uuid.UUID, MetricType, str | None], MetricRange] = {}
    if member_ids:
        # A tno_v3 family stores an index in place of a custom series' name; the archive's
        # readings carry the name, and the viewer finds a policy by it.
        names: dict[tuple[uuid.UUID, str], str] = {}
        if cipher.strict_versioned:
            for member_id in member_ids:
                found = await sealed_series_names(session, family_id, member_id, cipher)
                names |= {(member_id, token): name for token, name in found.items()}
        # Single rows and exploded chunks (a dense import stores only chunks) are both series.
        for model in (Measurement, MeasurementChunk):
            recorded = await session.execute(
                select(model.member_id, model.metric_type, model.custom_metric, model.unit)
                .where(model.family_id == family_id, model.member_id.in_(member_ids))
                .distinct()
            )
            for member_id, metric, custom, unit in recorded.all():
                name = names.get((member_id, custom), custom) if custom else custom
                series.add((member_id, metric, name, _series_unit(metric, unit)))
        ranges = await session.execute(
            select(MetricRange).where(
                MetricRange.family_id == family_id, MetricRange.member_id.in_(member_ids)
            )
        )
        for row in ranges.scalars():
            overrides[(row.member_id, row.metric_type, row.custom_metric)] = row
            if any(getattr(row, field) is not None for field in _BOUNDS):
                series.add(
                    (
                        row.member_id,
                        row.metric_type,
                        row.custom_metric,
                        _series_unit(row.metric_type, row.unit),
                    )
                )
    contexts = {
        member_id: await load_policy_context(
            session, family_id=family_id, member_id=member_id, cipher=cipher, as_of=as_of
        )
        for member_id in sorted({key[0] for key in series}, key=str)
    }
    app: list[dict[str, Any]] = []
    report: list[dict[str, Any]] = []
    for member_id, metric, custom, unit in sorted(
        series, key=lambda k: (str(k[0]), k[1].value, k[2] or "", k[3] or "")
    ):
        policy = resolve_measurement_policy(
            metric,
            unit,
            overrides.get((member_id, metric, custom)),
            contexts[member_id],
            custom_metric=custom,
        )
        identity = {
            "member_id": str(member_id),
            "metric_type": metric.value,
            "custom_metric": custom,
            "unit": unit,
        }
        # The archive is read-only: a suggestion is for the live app to offer, so it is not
        # archived.
        app.append(
            {
                **identity,
                "policy": policy.model_copy(update={"suggested_range": None}).model_dump(
                    mode="json"
                ),
            }
        )
        report.append({**identity, "policy": policy_for_egress(policy).model_dump(mode="json")})
    return {
        "measurement_policy_version": MEASUREMENT_POLICY_EXPORT_VERSION,
        "resolved_measurement_ranges": {
            "policy_version": SUMMARY_POLICY_VERSION,
            "generated_at": now.isoformat(),
            "app": app,
            "report": report,
        },
    }
