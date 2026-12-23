"""The ONE clinical fixture through every server output.

`clinical_outputs` seeds the root `clinical_correctness.json` person through the production
writers (readings, an ICD-10 E10 condition, the account zone) and fetches the real summary
endpoint, live report, password-protected public report, hub glucose tile, CSV export and
portable archive at the fixture's fixed as-of. Report/archive clocks are patched for the
duration of the call only (`report_share._now`, the archive builder's `now`); auth/session
clocks stay real. Invalid historical units go through the archive-preserving writer seam, never
interactive validation.
"""

from __future__ import annotations

import datetime as dt
import io
import uuid
import zipfile
from dataclasses import dataclass
from typing import Any
from unittest.mock import patch

from tests.report_review_cases import (
    mint_report_link,
)
from tests.test_clinical_correctness import (
    CLINICAL_BOUNDS,
    FIXTURE,
    pack_clinical_rows,
    seed_clinical_readings,
)
from tests.test_measurement_summary import _auth, _ctx

AS_OF = dt.datetime.fromisoformat(FIXTURE["as_of"]).astimezone(dt.UTC)
HUB_WINDOW = {"start": "2026-10-03", "end": "2026-10-16"}
INVALID_AT = dt.datetime(2026, 10, 16, 8, 5, tzinfo=dt.UTC)  # 09:05 London, between originals


@dataclass
class ClinicalOutputs:
    summary: dict[str, Any]
    report: dict[str, Any]
    public_report: dict[str, Any]
    public_headers: dict[str, str]
    hub: dict[str, Any]
    csv_text: str
    archive: bytes
    member_id: str
    family_id: str


async def _add_invalid_original(family: str, member: str) -> None:
    """A historical reading in a unit glucose cannot be converted from, stored as an archive
    import would store it (canonical status `unconvertible`): kept, counted, never computed."""
    from app import db
    from app.models.measurement import Measurement, MetricType, ObservationSource
    from app.security.principal import Principal
    from app.services.measurement import MeasurementValue, write_measurement_value
    from tests.device_transport import open_family_cipher

    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, uuid.UUID(family), Principal.worker("test"), reason="clinical fixture"
        ) as cipher:
            row = Measurement(
                id=uuid.uuid4(),
                family_id=uuid.UUID(family),
                member_id=uuid.UUID(member),
                metric_type=MetricType.blood_glucose,
                unit="cups",
                measured_at=INVALID_AT,
                source=ObservationSource.manual,
            )
            write_measurement_value(
                cipher, row, reading=MeasurementValue(5.0, None, None), mode="archive"
            )
            session.add(row)
        await session.commit()


async def clinical_outputs(
    client,
    *,
    packed: bool,
    max_points: int,
    legacy_invalid: bool = False,
    private_condition: bool = False,
    accepted_range: tuple[float, float] | None = (3.9, 10.0),
) -> ClinicalOutputs:
    from app.export.portable import build_portable_archive
    from app.security.principal import Principal
    from app.services import report_share, share_link
    from tests.capability_helpers import link_token
    from tests.hub_helpers import enable_flag, hub_data
    from tests.recent_auth_cases import proof_headers
    from tests.test_hub_share import fetch_shared
    from tests.test_measurement_summary_loader import seed_policy_condition

    tag = uuid.uuid4().hex[:10]
    token, family, member = await _ctx(client, f"clinical-{tag}@example.com")
    zone = await client.patch("/me", headers=_auth(token), json={"timezone": FIXTURE["timezone"]})
    assert zone.status_code == 200, zone.text
    await seed_policy_condition(
        client,
        token,
        family,
        member,
        title="Type 1 diabetes",
        code_system="icd10",
        code="E10",
        private=private_condition,
    )
    ids = await seed_clinical_readings(client, token, family, member)
    if accepted_range is not None:
        # User-owned ranges: the fixture's 3.9-10 band (the former condition target) is the
        # person's OWN range; without one no output judges a reading.
        put = await client.put(
            f"/families/{family}/metric-ranges",
            headers=_auth(token),
            json={
                "member_id": member,
                "metric_type": "blood_glucose",
                "unit": "mmol/L",
                "low": accepted_range[0],
                "high": accepted_range[1],
            },
        )
        assert put.status_code == 200, put.text
    if packed:
        await pack_clinical_rows(family, member, ids)
    if legacy_invalid:
        await _add_invalid_original(family, member)

    summary = await client.get(
        f"/families/{family}/measurements/summary",
        headers=_auth(token),
        params={
            "member_id": member,
            "metric_type": "blood_glucose",
            "tz": FIXTURE["timezone"],
            "agp_slots": 48,
            **CLINICAL_BOUNDS,
        },
    )
    assert summary.status_code == 200, summary.text

    downsample = report_share._downsample_per_series
    with (
        patch.object(report_share, "_now", lambda: AS_OF),
        # One clock for the link too: minted at AS_OF + 14 days but checked against the real
        # clock, every link was already expired once that date passed (2026-10-30 09:01 UTC).
        patch.object(share_link, "_now", lambda: AS_OF),
        patch.object(
            report_share, "_downsample_per_series", lambda rows, _cap: downsample(rows, max_points)
        ),
    ):
        report = await client.get(
            f"/families/{family}/members/{member}/report",
            headers=_auth(token),
            params={"sections": "measurements", "window_days": 14, "tz": FIXTURE["timezone"]},
        )
        assert report.status_code == 200, report.text
        minted = await mint_report_link(
            client, family, member, {"sections": ["measurements"], "window_days": 14}, _auth(token)
        )
        assert minted.status_code == 201, minted.text
        link = minted.json()
        public = await fetch_shared(
            client, link_token(link["url"]) if link.get("url") else link["token"], link["password"]
        )
        assert public.status_code == 200, public.text

    await enable_flag("hub_builder")
    hub = await hub_data(
        client,
        token,
        family,
        member,
        [{"id": "g", "kind": "glucose"}],
        window=HUB_WINDOW,
        tz=FIXTURE["timezone"],
    )

    csv = await client.get(
        f"/families/{family}/measurements/export.csv",
        headers=await proof_headers(client, _auth(token), family),
        params={"member_id": member, **CLINICAL_BOUNDS},
    )
    assert csv.status_code == 200, csv.text

    from app import db

    user_id = (await client.get("/me", headers=_auth(token))).json()["id"]
    async with db.SessionLocal() as session:
        spool, _ = await build_portable_archive(
            session, uuid.UUID(family), Principal.user(user_id), now=AS_OF
        )
    with spool:
        archive = spool.read()
    zipfile.ZipFile(io.BytesIO(archive)).testzip()
    return ClinicalOutputs(
        summary=summary.json()[0],
        report=report.json(),
        public_report=public.json(),
        public_headers=dict(public.headers),
        hub=hub,
        csv_text=csv.text,
        archive=archive,
        member_id=member,
        family_id=family,
    )
