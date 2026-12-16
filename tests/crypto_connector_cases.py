"""Real connector writers with fixed synthetic plaintext for the crypto race matrix."""

import datetime
import json
from uuid import uuid4

from sqlalchemy import select

from app.models.exercise import WorkoutSession
from app.models.integration import Integration
from app.models.measurement import Measurement, MetricType
from app.models.sleep import SleepEntry
from app.services import libreview, oauth_health
from app.services.connector_activity import (
    PulledNight,
    PulledWorkout,
    upsert_pulled_night,
    upsert_pulled_workout,
)
from app.services.connector_ingest import persist_pulled_samples
from app.services.health_import import ImportedSample


def _cell(row, payload, column="payload_ciphertext"):
    from tests.crypto_write_cases import CREATED_AT, EncryptedCell

    row.created_at = CREATED_AT
    return EncryptedCell(
        type(row), row.id, column, row.aad_context(column), json.dumps(payload).encode()
    )


async def _prepare_grant(session, seed, provider="oura"):
    from tests.crypto_route_cases import _actor
    from tests.crypto_write_cases import CREATED_AT, PRINCIPAL

    await _actor(session, seed)
    row = Integration(
        id=uuid4(),
        family_id=seed.family_id,
        member_id=seed.member_id,
        connected_by_user_id=seed.rows["actor"],
        provider=provider,
        status="active",
        credentials_ciphertext=b"",
        created_at=CREATED_AT,
    )
    session.add(row)
    await oauth_health.store_bundle(session, row, {"access_token": "old"}, PRINCIPAL)
    await session.flush()
    seed.rows["connector_grant"] = row.id
    seed.controls.append(_cell(row, {"access_token": "old"}, "credentials_ciphertext"))
    await session.flush()


async def prepare_grant(session, seed):
    await _prepare_grant(session, seed)


async def prepare_libreview_grant(session, seed):
    await _prepare_grant(session, seed, "libreview")


async def prepare_retirement_grant(session, seed):
    await _prepare_grant(session, seed, "strava")


async def write_retirement(session, seed):
    from app.worker.main import _retire_switched_off_integration

    assert await _retire_switched_off_integration(
        session, seed.rows["connector_grant"], seed.family_id, {"strava"}
    )
    row = await session.get(Integration, seed.rows["connector_grant"])
    assert row.status == "discontinued"
    assert row.last_error == oauth_health.SWITCHED_OFF_MESSAGES["strava"]
    return [_cell(row, {}, "credentials_ciphertext")]


TOKEN_BUNDLE = {"access_token": "replacement", "refresh_token": "replacement-refresh"}


async def write_oauth_store(session, seed):
    from tests.crypto_write_cases import PRINCIPAL

    row = await session.get(Integration, seed.rows["connector_grant"])
    await oauth_health.store_bundle(session, row, TOKEN_BUNDLE, PRINCIPAL)
    return [_cell(row, TOKEN_BUNDLE, "credentials_ciphertext")]


async def write_oauth_seal(session, seed):
    from tests.crypto_write_cases import PRINCIPAL

    row = await session.get(Integration, seed.rows["connector_grant"])
    row.credentials_ciphertext = await oauth_health.seal_bundle(
        session, row, TOKEN_BUNDLE, PRINCIPAL
    )
    return [_cell(row, TOKEN_BUNDLE, "credentials_ciphertext")]


async def write_libreview_credentials(session, seed):
    from tests.crypto_write_cases import PRINCIPAL

    row = await session.get(Integration, seed.rows["connector_grant"])
    credentials = {"email": "synthetic@example.com", "password": "synthetic-secret"}
    await libreview.encrypt_credentials(session, row, credentials, PRINCIPAL)
    return [_cell(row, credentials, "credentials_ciphertext")]


async def _write_samples(session, seed, *, corrected=False):
    from app.services.profile_sync import lock_profile_families
    from tests.crypto_write_cases import PRINCIPAL, TAKEN_AT

    # This adapter enters the persistence phase with synthetic prepared samples.
    # Like lock_sync_grant in the vendor orchestrator, freeze authority then load
    # the current grant; a pre-rotation identity-map ciphertext is not a reconnect.
    await lock_profile_families(
        session, source_family_ids={seed.family_id}, acting_user_id=seed.rows["actor"]
    )
    row = await session.get(Integration, seed.rows["connector_grant"], populate_existing=True)
    counts = await persist_pulled_samples(
        session,
        integration=row,
        principal=PRINCIPAL,
        provider="oura",
        samples=[
            ImportedSample(
                MetricType.heart_rate, 67 if corrected else 66, None, "bpm", TAKEN_AT, None, None
            )
        ],
    )
    assert (counts.created, counts.updated, counts.refused) == (
        (0, 1, 0) if corrected else (1, 0, 0)
    )
    reading = await session.scalar(
        select(Measurement).where(Measurement.family_id == seed.family_id)
    )
    return [_cell(reading, {"value": 67 if corrected else 66, "value2": None}, "value_ciphertext")]


async def write_samples(session, seed):
    return await _write_samples(session, seed)


async def prepare_samples(session, seed):
    await prepare_grant(session, seed)
    seed.controls.extend(await write_samples(session, seed))


async def write_samples_correction(session, seed):
    return await _write_samples(session, seed, corrected=True)


async def _write_night(session, seed, *, corrected=False):
    from tests.crypto_write_cases import DAY, PRINCIPAL, TAKEN_AT

    duration = 59 if corrected else 60
    outcome = await upsert_pulled_night(
        session,
        family_id=seed.family_id,
        member_id=seed.member_id,
        provider="oura",
        night=PulledNight(TAKEN_AT, TAKEN_AT + datetime.timedelta(hours=1), 0, duration, []),
        principal=PRINCIPAL,
    )
    assert outcome == ("updated" if corrected else "created")
    row = await session.scalar(
        select(SleepEntry).where(SleepEntry.family_id == seed.family_id, SleepEntry.night_of == DAY)
    )
    return [
        _cell(
            row,
            {
                "sleep_start": "2026-01-15T12:00:00+00:00",
                "sleep_end": "2026-01-15T13:00:00+00:00",
                "duration_min": 59.0 if corrected else 60.0,
                # A vendor night records its asleep total as device-measured.
                "duration_basis": "device",
                "legacy_duration_min": None,
                "quality": None,
                "awakenings": None,
                "nocturia": None,
                "latency_min": None,
                "journal": None,
                "tz_offset_min": 0,
                "stages": [],
                "vendor_sha256": (
                    "8e68f6317be322147a56f9b16031b1be9127344a013d980a360206bffa55d3bc"
                    if corrected
                    else "6d1da0661566ea01fb85f5695a942a7e69a09c13f911cb365b674bdb2b38e5b2"
                ),
            },
        )
    ]


async def write_night(session, seed):
    return await _write_night(session, seed)


async def prepare_night(session, seed):
    seed.controls.extend(await write_night(session, seed))


async def write_night_correction(session, seed):
    return await _write_night(session, seed, corrected=True)


async def _write_workout(session, seed, *, corrected=False):
    from tests.crypto_write_cases import PRINCIPAL, TAKEN_AT

    title = "Corrected cloud run" if corrected else "Synthetic cloud run"
    outcome = await upsert_pulled_workout(
        session,
        family_id=seed.family_id,
        member_id=seed.member_id,
        provider="oura",
        workout=PulledWorkout(
            "oura:synthetic",
            "running",
            title,
            TAKEN_AT,
            TAKEN_AT + datetime.timedelta(hours=1),
            0,
            None,
            3600,
            6000.0 if corrected else 5000.0,
            120,
            150,
            20.0,
            250.0,
            None,
        ),
        principal=PRINCIPAL,
    )
    assert outcome == ("updated" if corrected else "created")
    row = await session.scalar(
        select(WorkoutSession).where(WorkoutSession.family_id == seed.family_id)
    )
    return [
        _cell(
            row,
            {
                "title": title,
                "notes": None,
                "class_name": None,
                "studio": None,
                "instructor": None,
                "duration_min": 60.0,
                "elapsed_seconds": 3600,
                "avg_hr": 120,
                "max_hr": 150,
                "calories": 250.0,
                "tz_offset_min": 0,
                "vendor_sha256": (
                    "d8141a4b3262c796efa1c8e77ccd735d7d7f5673760dd93e79d69f9aa21b7de5"
                    if corrected
                    else "d0ec16aea5c02d5abb5160acfc03c26707b2a6ec1dcf6581c4af27e568d1f60e"
                ),
            },
        )
    ]


async def write_workout(session, seed):
    return await _write_workout(session, seed)


async def prepare_workout(session, seed):
    seed.controls.extend(await write_workout(session, seed))


async def write_workout_correction(session, seed):
    return await _write_workout(session, seed, corrected=True)


def connector_write_cases(WriteCase):
    return (
        WriteCase(
            "connector-oauth-store",
            ("app.services.oauth_health.store_bundle", "app.services.oauth_health.seal_bundle"),
            write_oauth_store,
            prepare_grant,
        ),
        WriteCase(
            "connector-oauth-seal",
            ("app.services.oauth_health.seal_bundle",),
            write_oauth_seal,
            prepare_grant,
        ),
        WriteCase(
            "connector-libreview-credentials",
            ("app.services.libreview.encrypt_credentials",),
            write_libreview_credentials,
            prepare_libreview_grant,
        ),
        WriteCase(
            "connector-samples",
            (
                "app.services.connector_ingest.persist_pulled_samples",
                "app.services.connector_ingest._persist_batch",
                "app.services.connector_ingest._strict_existing",
                "app.services.connector_ingest._replaceable_mirror_keys",
            ),
            write_samples,
            prepare_grant,
        ),
        WriteCase(
            "connector-samples-correction",
            (
                "app.services.connector_ingest.persist_pulled_samples",
                "app.services.connector_ingest._persist_batch",
                "app.services.connector_ingest._strict_existing",
                "app.services.connector_ingest._replaceable_mirror_keys",
            ),
            write_samples_correction,
            prepare_samples,
            replaced_models=("Measurement",),
        ),
        WriteCase(
            "connector-night", ("app.services.connector_activity.upsert_pulled_night",), write_night
        ),
        WriteCase(
            "connector-night-correction",
            ("app.services.connector_activity.upsert_pulled_night",),
            write_night_correction,
            prepare_night,
        ),
        WriteCase(
            "connector-workout",
            ("app.services.connector_activity.upsert_pulled_workout",),
            write_workout,
        ),
        WriteCase(
            "connector-workout-correction",
            ("app.services.connector_activity.upsert_pulled_workout",),
            write_workout_correction,
            prepare_workout,
        ),
        WriteCase(
            "connector-retirement",
            ("app.worker.main._retire_switched_off_integration",),
            write_retirement,
            prepare_retirement_grant,
        ),
    )
