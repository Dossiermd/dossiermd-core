import datetime
import uuid

import pytest
from sqlalchemy import select

import app.db as db
from app.audit.log import activate_key_unwrap_aggregation
from app.models.audit import AuditAction, AuditLog
from app.models.integration import Integration
from app.models.measurement import HealthDataSource, Measurement, MetricType, SourceKind
from app.security.principal import Principal
from app.services.connector_ingest import ensure_pull_source, persist_pulled_samples
from app.services.health_import import ImportedSample
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.device_transport import holding_keys
from tests.measurement_helpers import derived_pair
from tests.quota_cases import legacy_create_unit
from tests.test_oauth_sync import _auth, _creator_user_id, _make_integration, _register

P = Principal.worker("connector-test")


def sample(at, value, metric=MetricType.heart_rate, unit="bpm"):
    return ImportedSample(metric, value, None, unit, at, None, None)


async def put(integration_id, samples):
    async with db.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        counts = await persist_pulled_samples(
            session,
            integration=integration,
            principal=P,
            provider=integration.provider,
            samples=samples,
        )
        await session.commit()
        return counts


async def rows(client, token, unit):
    response = await client.get(
        f"/families/{unit}/measurements",
        headers=_auth(token),
        params={"start": "1900-01-01T00:00:00Z"},
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("provider", ["withings", "oura", "fitbit", "dexcom", "polar"])
async def test_corrections_preserve_manual_source_notes_and_exact_seconds(client, provider):
    token, unit, member = await _register(client, f"correction-{provider}@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        provider,
        connected_by_user_id=await _creator_user_id(unit),
    )
    at = datetime.datetime.now(datetime.UTC).replace(second=5, microsecond=123456)
    manual = await client.post(
        f"/families/{unit}/measurements",
        headers=_auth(token),
        json={
            "member_id": member,
            "metric_type": "heart_rate",
            "unit": "bpm",
            "value": 99,
            "measured_at": at.isoformat(),
            "notes": "manual stays",
        },
    )
    assert manual.status_code == 201, manual.text
    first = await put(
        integration_id, [sample(at, 60), sample(at + datetime.timedelta(seconds=20), 61)]
    )
    assert (first.created, first.updated) == (2, 0)
    imported = next(r for r in await rows(client, token, unit) if r["value"] == 60)
    patch = await client.patch(
        f"/families/{unit}/measurements/{imported['id']}",
        headers=_auth(token),
        json={"notes": "felt dizzy"},
    )
    assert patch.status_code == 200, patch.text
    correction = await put(
        integration_id, [sample(at, 70), sample(at + datetime.timedelta(seconds=20), 61)]
    )
    assert (correction.created, correction.updated, correction.unchanged) == (0, 1, 1)
    saved = await rows(client, token, unit)
    assert sorted(r["value"] for r in saved) == [61, 70, 99]
    assert next(r for r in saved if r["value"] == 70)["notes"] == "felt dizzy"
    assert next(r for r in saved if r["value"] == 99)["notes"] == "manual stays"
    async with db.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        source = await session.scalar(
            select(HealthDataSource).where(
                HealthDataSource.family_id == uuid.UUID(unit),
                HealthDataSource.external_id == f"server_pull:{provider}",
            )
        )
        assert integration.reading_count == source.reading_count == 2
        assert source.kind == SourceKind.device


async def test_polar_reuses_existing_sidecar_source_and_correction_mirrors(client):
    token, unit, member = await _register(client, "continuity@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        "polar",
        connected_by_user_id=await _creator_user_id(unit),
    )
    async with db.SessionLocal() as session:
        old = HealthDataSource(
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(member),
            kind=SourceKind.device,
            label="Polar",
            external_id="server_pull:polar",
            reading_count=0,
        )
        session.add(old)
        await session.commit()
        old_id = old.id
    other = await legacy_create_unit(
        client,
        "/units",
        headers=_auth(token),
        json={"name": "Other unit", "password": "correct horse battery staple"},
    )
    assert other.status_code == 201, other.text
    other_id = other.json()["id"]
    at = datetime.datetime.now(datetime.UTC)
    assert (
        await rows(client, token, other_id) == []
    )  # its device now holds the second family's keys
    with holding_keys(unit):
        await put(integration_id, [sample(at, 60)])
    primary = (await rows(client, token, unit))[0]
    assert primary["source_id"] == str(old_id)
    assert primary["source_app"] == "Polar"
    await client.patch(
        f"/families/{unit}/measurements/{primary['id']}",
        headers=_auth(token),
        json={"notes": "local note"},
    )
    with holding_keys(unit, other_id):
        assert (await put(integration_id, [sample(at, 80)])).updated == 1
    destination = await rows(client, token, other_id)
    assert len(destination) == 1 and destination[0]["value"] == 80
    assert destination[0]["notes"] is None
    async with db.SessionLocal() as session:
        reused = await ensure_pull_source(
            session, family_id=uuid.UUID(unit), member_id=uuid.UUID(member), provider="polar"
        )
        assert reused.id == old_id


async def test_same_batch_last_value_wins_and_invalid_sample_is_counted(client):
    token, unit, member = await _register(client, "batch-values@example.com")
    integration_id = await _make_integration(
        unit, member, {"access_token": "AT"}, connected_by_user_id=await _creator_user_id(unit)
    )
    at = datetime.datetime.now(datetime.UTC)
    counts = await put(integration_id, [sample(at, 60), sample(at, 70), sample(at, float("nan"))])
    assert (counts.created, counts.updated, counts.unchanged, counts.skipped) == (1, 0, 0, 1)
    saved = await rows(client, token, unit)
    assert len(saved) == 1 and saved[0]["value"] == 70


async def test_a_future_dated_pulled_sample_is_skipped(client):
    """A vendor timestamp more than five minutes ahead (a device
    clock read as UTC east of Greenwich) is counted as skipped, never stored as "latest"."""
    token, unit, member = await _register(client, "future-sample@example.com")
    integration_id = await _make_integration(
        unit, member, {"access_token": "AT"}, connected_by_user_id=await _creator_user_id(unit)
    )
    now = datetime.datetime.now(datetime.UTC)
    counts = await put(
        integration_id,
        [
            sample(now - datetime.timedelta(minutes=1), 60),
            sample(now + datetime.timedelta(minutes=2), 61),  # inside the clock-skew grace
            sample(now + datetime.timedelta(hours=10), 62),
        ],
    )
    assert (counts.created, counts.skipped) == (2, 1)
    assert sorted(r["value"] for r in await rows(client, token, unit)) == [60, 61]


async def test_provider_unit_spellings_keep_provenance_and_canonical_values(client):
    token, unit, member = await _register(client, "provider-units@example.com")
    integration_id = await _make_integration(
        unit, member, {"access_token": "AT"}, connected_by_user_id=await _creator_user_id(unit)
    )
    # A day's steps are stored once the day is over.
    at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=2)
    counts = await put(
        integration_id,
        [
            sample(at, 9034, metric=MetricType.steps, unit="count"),
            sample(at, 58, metric=MetricType.resting_heart_rate, unit="count/min"),
        ],
    )
    assert (counts.created, counts.skipped) == (2, 0)
    saved = await rows(client, token, unit)
    assert {(row["metric_type"], row["value"], row["unit"]) for row in saved} == {
        ("steps", 9034, "count"),
        ("resting_heart_rate", 58, "count/min"),
    }

    from app.security.boundary import open_family_cipher

    with holding_keys(unit):
        async with (
            db.SessionLocal() as session,
            open_family_cipher(
                session, uuid.UUID(unit), P, reason="canonical provider test"
            ) as cipher,
        ):
            for row in await session.scalars(
                select(Measurement).where(Measurement.family_id == uuid.UUID(unit))
            ):
                cv = derived_pair(cipher, row)
                assert cv["value"] == (9034 if row.metric_type == MetricType.steps else 58)


async def test_pull_source_reuse_is_deterministic(client):
    _, unit, member = await _register(client, "oldest-source@example.com")
    family_id, member_id = uuid.UUID(unit), uuid.UUID(member)
    base = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    async with db.SessionLocal() as session:
        rows = [
            HealthDataSource(
                family_id=family_id,
                member_id=member_id,
                kind=SourceKind.device,
                label="Polar",
                external_id="server_pull:polar",
                reading_count=0,
                created_at=base + datetime.timedelta(days=offset),
            )
            for offset in (2, 0, 1)
        ]
        session.add_all(rows)
        await session.commit()
        oldest = rows[1].id
    for _ in range(3):
        async with db.SessionLocal() as session:
            chosen = await ensure_pull_source(
                session, family_id=family_id, member_id=member_id, provider="polar"
            )
            assert chosen.id == oldest


async def test_a_refused_batch_rolls_back_alone_and_other_batches_persist(client, monkeypatch):
    from app.services import connector_ingest as ingest

    token, unit, member = await _register(client, "batch-isolation@example.com")
    integration_id = await _make_integration(
        unit, member, {"access_token": "AT"}, connected_by_user_id=await _creator_user_id(unit)
    )
    base = datetime.datetime.now(datetime.UTC).replace(microsecond=0) - datetime.timedelta(hours=1)
    at = [base + datetime.timedelta(minutes=i) for i in range(4)]
    assert (await put(integration_id, [sample(t, 60) for t in at[:3]])).created == 3
    monkeypatch.setattr(ingest, "PERSIST_BATCH", 1)
    mirror = ingest.mirror_measurements_bulk

    async def refuse_the_81_batch(session, *, primaries, **kwargs):
        # Raised AFTER that batch deleted its old row and inserted the correction, so this
        # pins the per-batch savepoint rollback, not just an early guard.
        if any(value.value == 81 for _row, _member, value in primaries):
            raise ingest.MirrorCheckUnavailable
        return await mirror(session, primaries=primaries, **kwargs)

    monkeypatch.setattr(ingest, "mirror_measurements_bulk", refuse_the_81_batch)
    counts = await put(
        integration_id, [sample(at[0], 80), sample(at[1], 81), sample(at[2], 82), sample(at[3], 83)]
    )
    assert (counts.created, counts.updated, counts.unchanged, counts.refused) == (1, 2, 0, 1)
    assert sorted(r["value"] for r in await rows(client, token, unit)) == [60, 80, 82, 83]
    async with db.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        assert integration.reading_count == 4  # 3 earlier creates + the one new batch


async def test_successful_correction_after_a_conflict_keeps_destination_unwrap_audit(
    client, monkeypatch
):
    from app.services import connector_ingest as ingest

    token, unit, member = await _register(client, "batch-audit@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        "polar",
        connected_by_user_id=await _creator_user_id(unit),
    )
    other = await legacy_create_unit(
        client,
        "/units",
        headers=_auth(token),
        json={"name": "Other unit", "password": "correct horse battery staple"},
    )
    assert other.status_code == 201, other.text
    other_id = other.json()["id"]
    at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=1)
    later = at + datetime.timedelta(minutes=1)
    assert (await put(integration_id, [sample(at, 60), sample(later, 61)])).created == 2
    destination = await rows(client, token, other_id)
    edited = next(row for row in destination if row["value"] == 60)
    patch = await client.patch(
        f"/families/{other_id}/measurements/{edited['id']}",
        headers=_auth(token),
        json={"value": 65},
    )
    assert patch.status_code == 200, patch.text

    monkeypatch.setattr(ingest, "PERSIST_BATCH", 1)
    destination_audits = select(AuditLog).where(
        AuditLog.family_id == uuid.UUID(other_id),
        AuditLog.action == AuditAction.key_unwrap,
        AuditLog.actor_type == P.actor_type,
        AuditLog.actor_id == P.actor_id,
    )
    async with db.SessionLocal() as session:
        before = {row.id for row in (await session.scalars(destination_audits)).all()}
        integration = await session.get(Integration, integration_id)
        activate_key_unwrap_aggregation(session)
        counts = await persist_pulled_samples(
            session,
            integration=integration,
            principal=P,
            provider=integration.provider,
            samples=[sample(at, 80), sample(later, 81)],
        )
        await session.commit()
    assert (counts.created, counts.updated, counts.conflicts, counts.refused) == (0, 1, 1, 0)

    async with db.SessionLocal() as session:
        audits = (await session.scalars(destination_audits)).all()
        added = [row for row in audits if row.id not in before]
        assert len(added) == 1
        assert added[0].reason == "4 key unwraps"  # two verifies, mirror write, destination rollup
    assert sorted(row["value"] for row in await rows(client, token, unit)) == [60, 81]
    assert sorted(row["value"] for row in await rows(client, token, other_id)) == [65, 81]


async def test_history_cap_refuses_incomplete_dedup_without_changing_rows(client, monkeypatch):
    from app.services import connector_ingest as ingest

    token, unit, member = await _register(client, "cap@example.com")
    integration_id = await _make_integration(
        unit, member, {"access_token": "AT"}, connected_by_user_id=await _creator_user_id(unit)
    )
    at = datetime.datetime.now(datetime.UTC)
    await put(integration_id, [sample(at, 60)])
    before = await rows(client, token, unit)
    monkeypatch.setattr(ingest, "STRICT_HISTORY_CAP", 0)
    refused = await put(integration_id, [sample(at, 70)])
    assert (refused.created, refused.updated, refused.refused) == (0, 0, 1)
    assert await rows(client, token, unit) == before


async def test_destination_local_edit_keeps_its_reading_and_saves_the_rest(client):
    token, unit, member = await _register(client, "mirror-conflict@example.com")
    integration_id = await _make_integration(
        unit, member, {"access_token": "AT"}, connected_by_user_id=await _creator_user_id(unit)
    )
    other = await legacy_create_unit(
        client,
        "/units",
        headers=_auth(token),
        json={"name": "Other unit", "password": "correct horse battery staple"},
    )
    assert other.status_code == 201, other.text
    other_id = other.json()["id"]
    at = datetime.datetime.now(datetime.UTC)
    await put(integration_id, [sample(at, 60)])
    mirror = (await rows(client, token, other_id))[0]
    patched = await client.patch(
        f"/families/{other_id}/measurements/{mirror['id']}",
        headers=_auth(token),
        json={"notes": "destination note"},
    )
    assert patched.status_code == 200, patched.text
    later = at + datetime.timedelta(seconds=1)
    counts = await put(integration_id, [sample(at, 70), sample(later, 71)])
    assert (counts.created, counts.conflicts, counts.refused) == (1, 1, 0)
    assert sorted(r["value"] for r in await rows(client, token, unit)) == [60, 71]
    kept = next(r for r in await rows(client, token, other_id) if r["value"] == 60)
    assert kept["notes"] == "destination note"


async def test_matching_packed_replay_is_unchanged_and_unit_conflict_refuses(client):
    from tests.test_measurement_compaction import _compact

    token, unit, member = await _register(client, "packed-unit@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        "withings",
        connected_by_user_id=await _creator_user_id(unit),
    )
    at = (datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=112)).replace(
        hour=6, minute=0, second=5, microsecond=123456
    )
    samples = [
        sample(at + datetime.timedelta(minutes=i), 70, MetricType.weight, "kg") for i in range(24)
    ]
    await put(integration_id, samples)
    packed = await _compact(unit)
    assert packed.rows_packed == 24
    replay = await put(integration_id, samples)
    assert (replay.created, replay.updated, replay.unchanged) == (0, 0, 24)
    conflict = await put(integration_id, [sample(at, 70, MetricType.weight, "lb")])
    assert (conflict.conflicts, conflict.refused) == (1, 0)
    assert len(await rows(client, token, unit)) == 24


async def test_readonly_mirror_correction_refuses_without_cascade(
    client, monkeypatch, frozen_app_clock
):
    from app.models.family import Membership, Role
    from app.models.measurement import Measurement
    from tests.test_profile_sync_permissions import mirror_case, track_opens

    _, fid, mid, dst, uid = await mirror_case(client)
    iid = await _make_integration(
        str(fid), str(mid), {"access_token": "AT"}, connected_by_user_id=uid
    )
    at = frozen_app_clock - datetime.timedelta(days=1)
    first = await put(iid, [sample(at, 60)])
    assert first.created == 1
    async with db.SessionLocal() as session:
        original = (
            await session.execute(
                select(Measurement.id, Measurement.value_ciphertext)
                .where(Measurement.family_id.in_([fid, dst]))
                .order_by(Measurement.id)
            )
        ).all()
        assert len(original) == 2
        (
            await session.scalar(select(Membership).where(Membership.family_id == dst))
        ).role = Role.viewer
        await session.commit()
    opened = track_opens(monkeypatch)
    corrected = await put(iid, [sample(at, 65)])
    assert (corrected.conflicts, corrected.refused) == (1, 0)
    assert corrected.created == corrected.updated == 0
    assert dst not in opened
    async with db.SessionLocal() as session:
        assert (
            await session.execute(
                select(Measurement.id, Measurement.value_ciphertext)
                .where(Measurement.family_id.in_([fid, dst]))
                .order_by(Measurement.id)
            )
        ).all() == original


@pytest.mark.parametrize("problem", ["unit", "two_readings"])
async def test_one_conflicting_stored_reading_costs_only_itself(client, caplog, problem):
    """The rest of the batch is saved and the stored reading stays exactly as it is."""
    token, unit, member = await _register(client, f"one-conflict-{problem}@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        "withings",
        connected_by_user_id=await _creator_user_id(unit),
    )
    base = datetime.datetime.now(datetime.UTC).replace(microsecond=0) - datetime.timedelta(hours=1)
    at = [base + datetime.timedelta(minutes=i) for i in range(4)]

    def kg(when, value, unit="kg"):
        return sample(when, value, MetricType.weight, unit)

    await put(integration_id, [kg(at[0], 70), kg(at[1], 71), kg(at[2], 72)])

    async def stored():
        async with db.SessionLocal() as session:
            return {
                row.id: (row.measured_at, row.unit, row.value_ciphertext)
                for row in await session.scalars(select(Measurement))
            }

    async with db.SessionLocal() as session:
        ordered = (
            await session.scalars(select(Measurement).order_by(Measurement.measured_at))
        ).all()
        if problem == "two_readings":  # the person moved another synced reading onto this time
            ordered[0].measured_at = ordered[1].measured_at
        kept = {ordered[1].id} | ({ordered[0].id} if problem == "two_readings" else set())
        await session.commit()
    before = await stored()

    async def unwraps():
        async with db.SessionLocal() as session:
            query = select(AuditLog.id).where(AuditLog.action == AuditAction.key_unwrap)
            return len((await session.scalars(query)).all())

    opened = await unwraps()
    unit_sent = "lb" if problem == "unit" else "kg"
    counts = await put(integration_id, [kg(at[1], 81, unit_sent), kg(at[2], 82), kg(at[3], 83)])
    assert (counts.created, counts.updated, counts.conflicts, counts.refused) == (1, 1, 1, 0)
    assert await unwraps() == opened + 1  # one open for the whole pull
    after = await stored()
    assert {i: after[i] for i in kept} == {i: before[i] for i in kept}
    assert len(after) == 4
    lines = [r.getMessage() for r in caplog.records if "left as stored" in r.getMessage()]
    assert lines == [f"connector readings left as stored (withings, {integration_id}): 1"]


async def test_a_mirror_family_that_cannot_be_opened_holds_the_batch(client, monkeypatch):
    """A busy key service says nothing about the reading: retry, never drop the correction."""
    from contextlib import asynccontextmanager

    from app.security.kms import KMSBusy
    from app.services import connector_ingest as ingest

    token, unit, member = await _register(client, "mirror-busy@example.com")
    integration_id = await _make_integration(
        unit, member, {"access_token": "AT"}, connected_by_user_id=await _creator_user_id(unit)
    )
    other = await legacy_create_unit(
        client,
        "/units",
        headers=_auth(token),
        json={"name": "Other unit", "password": "correct horse battery staple"},
    )
    other_id = uuid.UUID(other.json()["id"])
    at = datetime.datetime.now(datetime.UTC)
    await put(integration_id, [sample(at, 60)])
    real = ingest.open_family_cipher

    @asynccontextmanager
    async def busy(session, family_id, *args, **kwargs):
        if family_id == other_id:
            raise KMSBusy(5)
        async with real(session, family_id, *args, **kwargs) as cipher:
            yield cipher

    monkeypatch.setattr(ingest, "open_family_cipher", busy)
    counts = await put(integration_id, [sample(at, 70)])
    assert (counts.updated, counts.conflicts, counts.refused) == (0, 0, 1)
    assert [r["value"] for r in await rows(client, token, unit)] == [60]
