"""Test-only fixture CLI for the clinical browser gate (synthetic stack only).

The browser journey writes the five fixture readings and the E10 condition through the real
API. This CLI then does only what no public API may do, through the same production writers the
backend tests use (`tests/test_clinical_correctness.py::pack_clinical_rows`,
`tests/clinical_output_cases.py::_add_invalid_original`):

    python clinical_seed.py --family-id F --member-id M [--packed] [--legacy-invalid]
                            [--enable-hub-builder] < grant.json

- `--packed` moves the five originals into archive-mode measurement chunks.
- `--legacy-invalid` adds one historical 09:05 London reading in a unit glucose cannot be
  converted from ("cups"), stored as an archive import stores it.
- `--enable-hub-builder` turns on the `hub_builder` flag (seeded off by the baseline migration).

The family is device-custody (`tno_v3`): the server holds no key for it. `--packed` and
`--legacy-invalid` therefore read ONE vault grant from stdin, as JSON
`{"authorization": "Bearer …", "x-vault-grant": "…", "method": "GET", "path": "/families/F/…"}`,
sealed by the person's own device for that request (the e2e process's `grantHeaders`), and open
it exactly as the API's grant middleware would. The grant is good for minutes and for that family
only; nothing is kept. `DM_CLINICAL_AS_OF` moves the fixture by whole days (`run_as_of`), as it
does for `clinical_server.py`.

It refuses to run without `DM_CLINICAL_TEST_STACK=1`. Before any write it verifies that the
requested person has exactly the five fixture glucose observations and that the person's own
login uses the fixture's account zone, so it can never touch an unrelated account. Arguments
are ids and switches only: no token, password or reading value is ever passed on a command line.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import sys
import uuid
from pathlib import Path

FIXTURE_PATH = Path(os.environ.get("DM_CLINICAL_FIXTURE", "/srv/clinical_correctness.json"))
# 09:05 London on the fixture's own as-of day, between the originals; moved with them.
FIXTURE_INVALID_AT = dt.datetime(2026, 10, 16, 8, 5, tzinfo=dt.UTC)


def run_as_of(fixture_as_of: dt.datetime, override: str | None) -> dt.datetime:
    """The as-of this run pins: the fixture's own, or ``DM_CLINICAL_AS_OF``.

    A device-custody browser cannot run on a frozen clock (its vault grants carry the real time,
    which the server checks within minutes), so the gate moves the whole fixture to the latest
    as-of before now by WHOLE days: every reading keeps its UTC time of day and its spacing, so
    every expected figure is unchanged. Anything else is refused.
    """
    fixture_as_of = fixture_as_of.astimezone(dt.UTC)
    if not override:
        return fixture_as_of
    moved = dt.datetime.fromisoformat(override).astimezone(dt.UTC)
    if (moved - fixture_as_of).total_seconds() % 86400 or moved > dt.datetime.now(dt.UTC):
        raise RuntimeError(
            "DM_CLINICAL_AS_OF must be the fixture as-of moved by whole days, not later than now"
        )
    return moved


def _shift(fixture: dict) -> dt.timedelta:
    fixture_as_of = dt.datetime.fromisoformat(fixture["as_of"])
    return run_as_of(fixture_as_of, os.environ.get("DM_CLINICAL_AS_OF")) - fixture_as_of


class SeedRefused(RuntimeError):
    """The requested family/person is not the synthetic five-reading fixture."""


async def _verify(session, family: uuid.UUID, member: uuid.UUID, fixture: dict) -> list:
    from sqlalchemy import func, select

    from app.models.family import FamilyMember
    from app.models.measurement import Measurement, MeasurementChunk, MetricType
    from app.models.user import User

    person = await session.scalar(
        select(FamilyMember).where(FamilyMember.id == member, FamilyMember.family_id == family)
    )
    if person is None or person.user_id is None:
        raise SeedRefused("the person is not a login's own person in this family")
    zone = await session.scalar(select(User.timezone).where(User.id == person.user_id))
    if zone != fixture["timezone"]:
        raise SeedRefused("the person's account zone is not the fixture zone")
    rows = list(
        (
            await session.execute(
                select(Measurement)
                .where(
                    Measurement.family_id == family,
                    Measurement.member_id == member,
                    Measurement.metric_type == MetricType.blood_glucose,
                )
                .order_by(Measurement.measured_at)
            )
        ).scalars()
    )
    chunks = await session.scalar(
        select(func.count())
        .select_from(MeasurementChunk)
        .where(MeasurementChunk.family_id == family, MeasurementChunk.member_id == member)
    )
    shift = _shift(fixture)
    expected = [
        dt.datetime.fromisoformat(r["measured_at"]).astimezone(dt.UTC) + shift
        for r in fixture["readings"]
    ]
    seen = [
        (r.measured_at if r.measured_at.tzinfo else r.measured_at.replace(tzinfo=dt.UTC))
        for r in rows
    ]
    if chunks or seen != expected:
        raise SeedRefused("the person does not hold exactly the five fixture observations")
    return rows


async def _pack(session, cipher, rows: list) -> None:
    from app.models.measurement import MeasurementChunk
    from app.services.measurement import decrypt_measurement, write_measurement_value
    from app.services.measurement_codec import ChunkSample

    for row in rows:
        value = decrypt_measurement(cipher, row)
        at = row.measured_at if row.measured_at.tzinfo else row.measured_at.replace(tzinfo=dt.UTC)
        chunk = MeasurementChunk(
            id=uuid.uuid4(),
            family_id=row.family_id,
            member_id=row.member_id,
            metric_type=row.metric_type,
            unit=row.unit,
            source=row.source,
            source_id=row.source_id,
            source_app=row.source_app,
            day=at.date(),
            start_at=at,
            end_at=at,
            count=1,
            payload_ciphertext=b"",
        )
        write_measurement_value(
            cipher,
            chunk,
            samples=[ChunkSample(at, value.value, value.value2, original_unit=row.original_unit)],
            mode="archive",
        )
        session.add(chunk)
        await session.delete(row)


def _invalid_original(cipher, family: uuid.UUID, member: uuid.UUID, at: dt.datetime):
    from app.models.measurement import Measurement, MetricType, ObservationSource
    from app.services.measurement import MeasurementValue, write_measurement_value

    row = Measurement(
        id=uuid.uuid4(),
        family_id=family,
        member_id=member,
        metric_type=MetricType.blood_glucose,
        unit="cups",
        measured_at=at,
        source=ObservationSource.manual,
    )
    write_measurement_value(cipher, row, reading=MeasurementValue(5.0, None, None), mode="archive")
    return row


async def _enable_hub_builder(session) -> None:
    from sqlalchemy import select

    from app.models.feature_flag import FeatureFlag

    flag = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == "hub_builder"))
    if flag is None:
        flag = FeatureFlag(key="hub_builder", description="hub_builder")
        session.add(flag)
    flag.default_enabled, flag.rules = True, {}


async def _open_grant(grant: dict, family: uuid.UUID):
    """The family's key bundle from one device-sealed grant, opened as the grant middleware does."""
    import time

    from app.security.grant_context import EPOCH_STORE, _normalize_grant_path
    from app.security.vault_grant import open_vault_grant

    scheme, _, bearer = str(grant.get("authorization", "")).partition(" ")
    header = str(grant.get("x-vault-grant", "")).strip()
    method, path = str(grant.get("method", "")), _normalize_grant_path(str(grant.get("path", "")))
    if scheme.lower() != "bearer" or not bearer or not header or not method:
        raise SeedRefused("stdin carries no usable vault grant")
    if not path.startswith(f"/families/{family}/"):
        raise SeedRefused("the vault grant is not for this family")
    now = int(time.time())
    await EPOCH_STORE.sync_from_khs_if_needed(grant_header=header, now=now)
    bundle = open_vault_grant(
        header,
        epoch_keyring=EPOCH_STORE.keyring(now=now),
        bearer_token=bearer.strip(),
        method=method,
        path=path,
        received_at=now,
    )
    if bundle.family_id != family:
        bundle.zeroize()
        raise SeedRefused("the vault grant is not for this family")
    return bundle


async def seed(args: argparse.Namespace, grant: dict | None) -> None:
    from app import db
    from app.security.boundary import open_family_cipher
    from app.security.grant_context import with_vault_bundle
    from app.security.principal import Principal

    fixture = json.loads(FIXTURE_PATH.read_text())
    family, member = uuid.UUID(args.family_id), uuid.UUID(args.member_id)
    async with db.SessionLocal() as session:
        rows = await _verify(session, family, member, fixture)
        if args.packed or args.legacy_invalid:
            if grant is None:
                raise SeedRefused("--packed and --legacy-invalid need the person's vault grant")
            with with_vault_bundle(await _open_grant(grant, family)):
                async with open_family_cipher(
                    session, family, Principal.worker("clinical-fixture"), reason="clinical fixture"
                ) as cipher:
                    if args.packed:
                        await _pack(session, cipher, rows)
                    if args.legacy_invalid:
                        at = FIXTURE_INVALID_AT + _shift(fixture)
                        session.add(_invalid_original(cipher, family, member, at))
        if args.enable_hub_builder:
            await _enable_hub_builder(session)
        await session.commit()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--family-id", required=True)
    parser.add_argument("--member-id", required=True)
    parser.add_argument("--packed", action="store_true")
    parser.add_argument("--legacy-invalid", action="store_true")
    parser.add_argument("--enable-hub-builder", action="store_true")
    args = parser.parse_args(argv)
    if os.environ.get("DM_CLINICAL_TEST_STACK") != "1":
        print("clinical_seed is test-only: set DM_CLINICAL_TEST_STACK=1", file=sys.stderr)
        return 2
    grant = json.loads(sys.stdin.read() or "null") if (args.packed or args.legacy_invalid) else None
    try:
        asyncio.run(seed(args, grant))
    except SeedRefused as refused:
        print(f"clinical_seed refused: {refused}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
