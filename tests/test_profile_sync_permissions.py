"""Authority belongs to the actual actor, at every mirror entry point."""

from __future__ import annotations

import datetime
import uuid
from contextlib import asynccontextmanager

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

import app.db as db
from app.models.family import FamilyMember, Membership, Role
from app.models.import_run import ImportRun
from app.models.measurement import Measurement
from app.security.principal import Principal
from app.services import measurement as writer
from app.services import profile_sync
from app.services.measurement_import import commit_import
from tests.quota_cases import legacy_create_unit
from tests.test_measurement_import_service import _limits, _samples, _stage
from tests.test_measurements import _auth, _ctx


async def mirror_case(client, role=Role.owner):
    token, fid, mid = await _ctx(client, f"mirror-{uuid.uuid4().hex}@example.com")
    other = await legacy_create_unit(
        client,
        "/units",
        headers=_auth(token),
        json={"name": "Other", "password": "correct horse battery staple"},
    )
    assert other.status_code == 201, other.text
    dst = uuid.UUID(other.json()["id"])
    async with db.SessionLocal() as session:
        membership = await session.scalar(select(Membership).where(Membership.family_id == dst))
        membership.role = role
        uid = membership.user_id
        await session.commit()
    # The device collects the second family's keys, as it does when it first shows that family.
    assert (await client.get(f"/families/{dst}/members", headers=_auth(token))).is_success
    return token, uuid.UUID(fid), uuid.UUID(mid), dst, uid


def track_opens(monkeypatch):
    opened = []
    original = profile_sync.open_family_cipher

    @asynccontextmanager
    async def tracked(session, family_id, *args, **kwargs):
        opened.append(family_id)
        async with original(session, family_id, *args, **kwargs) as cipher:
            yield cipher

    monkeypatch.setattr(profile_sync, "open_family_cipher", tracked)
    monkeypatch.setattr(writer, "open_family_cipher", tracked)
    monkeypatch.setattr("app.security.boundary.open_family_cipher", tracked)
    from app.services import measurement_import

    monkeypatch.setattr(measurement_import, "open_family_cipher", tracked)
    return opened


async def measurement_count(fid):
    async with db.SessionLocal() as session:
        return await session.scalar(
            select(func.count()).select_from(Measurement).where(Measurement.family_id == fid)
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["single", "bulk", "backfill"])
@pytest.mark.parametrize(
    "role,expected", [(Role.viewer, 0), (Role.member, 1), (Role.admin, 1), (Role.owner, 1)]
)
async def test_mirror_requires_destination_write(
    client, monkeypatch, frozen_app_clock, entry, role, expected
):
    token, fid, mid, dst, _ = await mirror_case(client, role)
    row = {
        "member_id": str(mid),
        "metric_type": "heart_rate",
        "unit": "bpm",
        "value": 61,
        "measured_at": "2026-10-25T01:30:00Z",
    }
    if entry == "backfill":
        # Seed before adding the destination's self so this tests historical propagation.
        async with db.SessionLocal() as session:
            target = await session.scalar(select(FamilyMember).where(FamilyMember.family_id == dst))
            target.user_id = None
            await session.commit()
        response = await client.post(
            f"/families/{fid}/measurements", headers=_auth(token), json=row
        )
        assert response.status_code == 201, response.text
        async with db.SessionLocal() as session:
            target = await session.get(FamilyMember, target.id)
            target.user_id = (
                await session.scalar(select(Membership).where(Membership.family_id == dst))
            ).user_id
            await session.commit()
    opened = track_opens(monkeypatch)
    suffix, payload = {
        "single": ("measurements", row),
        "bulk": ("measurements/batch", {"measurements": [row]}),
        "backfill": ("profile-sync", {}),
    }[entry]
    response = await client.post(f"/families/{fid}/{suffix}", headers=_auth(token), json=payload)
    assert response.status_code in (200, 201), response.text
    assert await measurement_count(fid) == 1
    assert await measurement_count(dst) == expected
    if not expected:
        assert dst not in opened


@pytest.mark.asyncio
async def test_backfill_rejects_forged_principal(client, monkeypatch, frozen_app_clock):
    _, fid, _, _, uid = await mirror_case(client)
    opened = track_opens(monkeypatch)
    async with db.SessionLocal() as session:
        with pytest.raises(HTTPException) as error:
            await profile_sync.backfill_user_measurements(
                session, fid, uid, Principal.worker("sync")
            )
    assert error.value.status_code in (404, 409)
    assert opened == []


@pytest.mark.asyncio
async def test_backfill_skips_departed_source_before_decrypt(client, monkeypatch, frozen_app_clock):
    token, fid, mid, dst, uid = await mirror_case(client, Role.viewer)
    response = await client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={"member_id": str(mid), "metric_type": "heart_rate", "unit": "bpm", "value": 61},
    )
    assert response.status_code == 201
    async with db.SessionLocal() as session:
        source = await session.scalar(
            select(Membership).where(Membership.family_id == fid, Membership.user_id == uid)
        )
        await session.delete(source)
        target = await session.scalar(
            select(Membership).where(Membership.family_id == dst, Membership.user_id == uid)
        )
        target.role = Role.owner
        await session.commit()
    opened = track_opens(monkeypatch)
    async with db.SessionLocal() as session:
        assert (
            await profile_sync.backfill_user_measurements(
                session, fid, uid, Principal.user(str(uid))
            )
            == 0
        )
    assert fid not in opened
    assert await measurement_count(dst) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["http", "service"])
@pytest.mark.parametrize(
    "role,expected", [(Role.viewer, 0), (Role.member, 1), (Role.admin, 1), (Role.owner, 1)]
)
async def test_import_commit_requires_destination_write(
    client, monkeypatch, frozen_app_clock, entry, role, expected
):
    token, fid, mid, dst, uid = await mirror_case(client, role)
    async with db.SessionLocal() as session:
        staged = await _stage(
            session,
            fid,
            mid,
            uid,
            _samples(1, start=datetime.datetime(2026, 10, 25, 1, 30, tzinfo=datetime.UTC)),
            [],
            _limits(),
            frozen_app_clock,
        )
        await session.commit()
    opened = track_opens(monkeypatch)
    if entry == "http":
        response = await client.post(
            f"/families/{fid}/measurements/import/{staged.run_id}/commit", headers=_auth(token)
        )
        assert response.status_code == 200, response.text
    else:
        async with db.SessionLocal() as session:
            result = await commit_import(
                session,
                family_id=fid,
                run_id=staged.run_id,
                principal=Principal.user(str(uid)),
                acting_user_id=uid,
                now=frozen_app_clock,
            )
            assert result.created == 1
            assert result.run.id == staged.run_id
            await session.commit()
    async with db.SessionLocal() as session:
        run = await session.get(ImportRun, staged.run_id)
        await session.refresh(run, ["staged_ciphertext"])
        assert run.status == "completed" and run.staged_ciphertext == b""
        assert run.created == 1 and run.duplicates == 0
    assert await measurement_count(fid) == 1
    assert await measurement_count(dst) == expected
    if not expected:
        assert dst not in opened


@pytest.mark.asyncio
async def test_foreign_actor_cannot_mirror_subject(client, monkeypatch, frozen_app_clock):
    token, fid, mid, dst, _ = await mirror_case(client)
    caregiver, _, _ = await _ctx(client, "caregiver@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(caregiver))).json()["id"])
    async with db.SessionLocal() as session:
        session.add(Membership(user_id=uid, family_id=fid, role=Role.member))
        await session.commit()
    opened = track_opens(monkeypatch)
    result = await client.post(
        f"/families/{fid}/measurements",
        headers=_auth(caregiver),
        json={"member_id": str(mid), "metric_type": "heart_rate", "unit": "bpm", "value": 62},
    )
    assert result.status_code == 201, result.text
    assert await measurement_count(fid) == 1
    assert await measurement_count(dst) == 0
    assert dst not in opened


@pytest.mark.asyncio
async def test_stale_destination_self_is_refreshed(client, monkeypatch, frozen_app_clock):
    token, fid, mid, dst, uid = await mirror_case(client, Role.viewer)
    result = await client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={"member_id": str(mid), "metric_type": "heart_rate", "unit": "bpm", "value": 62},
    )
    assert result.status_code == 201
    async with db.SessionLocal() as stale:
        target = await stale.scalar(select(FamilyMember).where(FamilyMember.family_id == dst))
        async with db.SessionLocal() as changed:
            membership = await changed.scalar(select(Membership).where(Membership.family_id == dst))
            membership.role = Role.member
            (await changed.get(FamilyMember, target.id)).user_id = None
            await changed.commit()
        opened = track_opens(monkeypatch)
        assert (
            await profile_sync.backfill_user_measurements(stale, fid, uid, Principal.user(str(uid)))
            == 0
        )
    assert dst not in opened
    assert await measurement_count(dst) == 0


@pytest.mark.asyncio
async def test_bulk_rejects_mixed_family_member_pairs(client, frozen_app_clock):
    token, fid, mid, dst, uid = await mirror_case(client)
    result = await client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={"member_id": str(mid), "metric_type": "heart_rate", "unit": "bpm", "value": 62},
    )
    assert result.status_code == 201
    async with db.SessionLocal() as session:
        primary = await session.get(Measurement, uuid.UUID(result.json()["id"]))
        wrong_member = await session.scalar(
            select(FamilyMember).where(FamilyMember.family_id == dst)
        )
        with pytest.raises(HTTPException) as error:
            await profile_sync.mirror_measurements_bulk(
                session,
                primaries=[(primary, wrong_member, writer.MeasurementValue(62, None, None))],
                principal=Principal.user(str(uid)),
                acting_user_id=uid,
            )
        assert error.value.status_code == 409


@pytest.mark.asyncio
async def test_mirror_is_idempotent_and_never_mirrors_a_mirror(client, frozen_app_clock):
    token, fid, mid, dst, uid = await mirror_case(client)
    result = await client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={"member_id": str(mid), "metric_type": "heart_rate", "unit": "bpm", "value": 62},
    )
    assert result.status_code == 201
    async with db.SessionLocal() as session:
        for row in list(await session.scalars(select(Measurement))):
            member = await session.get(FamilyMember, row.member_id)
            assert (
                await profile_sync.mirror_measurement(
                    session,
                    primary=row,
                    member=member,
                    principal=Principal.user(str(uid)),
                    reading=writer.MeasurementValue(62, None, None),
                    acting_user_id=uid,
                )
                == 0
            )
    assert await measurement_count(fid) == await measurement_count(dst) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["http", "service"])
async def test_import_commit_refuses_revoked_source_without_mutating_run(
    client, monkeypatch, frozen_app_clock, entry
):
    token, fid, mid, dst, uid = await mirror_case(client)
    async with db.SessionLocal() as session:
        staged = await _stage(
            session,
            fid,
            mid,
            uid,
            _samples(1, start=frozen_app_clock - datetime.timedelta(days=1)),
            [],
            _limits(),
            frozen_app_clock,
        )
        await session.commit()
        (
            await session.scalar(select(Membership).where(Membership.family_id == fid))
        ).role = Role.viewer
        await session.commit()
        original = await session.scalar(
            select(ImportRun.staged_ciphertext).where(ImportRun.id == staged.run_id)
        )
    opened = track_opens(monkeypatch)
    if entry == "http":
        result = await client.post(
            f"/families/{fid}/measurements/import/{staged.run_id}/commit", headers=_auth(token)
        )
        assert result.status_code in (404, 409), result.text
    else:
        async with db.SessionLocal() as session:
            with pytest.raises(HTTPException) as error:
                await commit_import(
                    session,
                    family_id=fid,
                    run_id=staged.run_id,
                    principal=Principal.user(str(uid)),
                    acting_user_id=uid,
                    now=frozen_app_clock,
                )
            assert error.value.status_code in (404, 409)
    assert opened == []
    async with db.SessionLocal() as session:
        assert (await session.get(ImportRun, staged.run_id)).status == "pending"
        assert (
            await session.scalar(
                select(ImportRun.staged_ciphertext).where(ImportRun.id == staged.run_id)
            )
            == original
        )
    assert await measurement_count(fid) == await measurement_count(dst) == 0


@pytest.mark.asyncio
async def test_import_family_locks_precede_run_lock_cipher_and_writes(
    client, monkeypatch, frozen_app_clock
):
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    from app.services.inbound_mail import retention

    token, fid, mid, dst, uid = await mirror_case(client)
    async with db.SessionLocal() as session:
        staged = await _stage(
            session,
            fid,
            mid,
            uid,
            _samples(1, start=frozen_app_clock - datetime.timedelta(days=1)),
            [],
            _limits(),
            frozen_app_clock,
        )
        await session.commit()
    order = []
    lock = retention.acquire_family_crypto_lock

    async def tracked_lock(session, family_id, **kwargs):
        result = await lock(session, family_id, **kwargs)
        order.append(("family", family_id))
        return result

    monkeypatch.setattr(retention, "acquire_family_crypto_lock", tracked_lock)

    def sql(state):
        statement = state.statement
        if getattr(statement, "_for_update_arg", None) is not None and "import_runs" in str(
            statement
        ):
            order.append(("run", None))

    from app.services import measurement_import

    original_cipher = measurement_import.open_family_cipher

    @asynccontextmanager
    async def cipher_order(session, family_id, *args, **kwargs):
        order.append(("open", family_id))
        async with original_cipher(session, family_id, *args, **kwargs) as cipher:
            yield cipher

    monkeypatch.setattr(measurement_import, "open_family_cipher", cipher_order)
    monkeypatch.setattr(writer, "open_family_cipher", cipher_order)
    engine = db.SessionLocal.kw["bind"].sync_engine

    def inserts(conn, cursor, statement, parameters, context, many):
        compiled = context.compiled
        if compiled is not None and getattr(compiled.statement, "is_insert", False):
            name = compiled.statement.table.name
            if name in ("health_data_sources", "measurements"):
                order.append((name, None))

    event.listen(Session, "do_orm_execute", sql)
    event.listen(engine, "before_cursor_execute", inserts)
    try:
        response = await client.post(
            f"/families/{fid}/measurements/import/{staged.run_id}/commit", headers=_auth(token)
        )
        assert response.status_code == 200, response.text
    finally:
        event.remove(Session, "do_orm_execute", sql)
        event.remove(engine, "before_cursor_execute", inserts)
    assert order[:2] == [("family", f) for f in sorted((fid, dst))]
    assert order[2][0] == "run"
    assert order.index(("open", fid)) > 2
    assert order.index(("health_data_sources", None)) > order.index(("open", fid))
    writes = [i for i, (kind, _) in enumerate(order) if kind == "measurements"]
    assert len(writes) == 2 and min(writes) > order.index(("health_data_sources", None))
    response = await client.post(
        f"/families/{fid}/measurements/import/{staged.run_id}/commit", headers=_auth(token)
    )
    assert response.status_code == 409
    assert await measurement_count(fid) == await measurement_count(dst) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "instant",
    [
        "2026-03-29T00:30:00Z",
        "2026-03-29T01:30:00Z",
        "2026-10-25T00:30:00Z",
        "2026-10-25T01:30:00Z",
        "2026-10-18T00:15:00+05:45",
    ],
)
async def test_mirror_and_correction_preserve_london_and_kathmandu_instants(
    client, frozen_app_clock, instant
):
    from zoneinfo import ZoneInfo

    token, fid, mid, dst, _ = await mirror_case(client)
    expected = datetime.datetime.fromisoformat(instant.replace("Z", "+00:00")).astimezone(
        datetime.UTC
    )
    assert expected < frozen_app_clock
    row = {
        "member_id": str(mid),
        "metric_type": "heart_rate",
        "unit": "bpm",
        "value": 61,
        # SQLite drops offsets; original offset input is exercised by the PG twin.
        "measured_at": expected.isoformat(),
    }
    for value in (61, 62):
        row.update(value=value, overwrite=value == 62)
        result = await client.post(f"/families/{fid}/measurements", headers=_auth(token), json=row)
        assert result.status_code == 201, result.text
        async with db.SessionLocal() as session:
            readings = list(
                await session.scalars(
                    select(Measurement).where(Measurement.family_id.in_([fid, dst]))
                )
            )
            assert len(readings) == 2
            assert all(
                (
                    m.measured_at.replace(tzinfo=datetime.UTC)
                    if m.measured_at.tzinfo is None
                    else m.measured_at
                ).astimezone(datetime.UTC)
                == expected
                for m in readings
            )
    london = ZoneInfo("Europe/London")
    first = datetime.datetime(2026, 10, 25, 0, 30, tzinfo=datetime.UTC).astimezone(london)
    second = datetime.datetime(2026, 10, 25, 1, 30, tzinfo=datetime.UTC).astimezone(london)
    assert first.hour == second.hour == 1 and (first.fold, second.fold) == (0, 1)
    assert first.astimezone(datetime.UTC) != second.astimezone(datetime.UTC)
    kathmandu = ZoneInfo("Asia/Kathmandu")
    assert expected.astimezone(kathmandu).astimezone(datetime.UTC) == expected


@pytest.mark.asyncio
async def test_backfill_can_read_viewer_source_for_writable_destination(client, frozen_app_clock):
    token, fid, mid, dst, uid = await mirror_case(client, Role.viewer)
    response = await client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={
            "member_id": str(mid),
            "metric_type": "heart_rate",
            "unit": "bpm",
            "value": 61,
            "measured_at": "2026-10-25T01:30:00Z",
        },
    )
    assert response.status_code == 201
    async with db.SessionLocal() as session:
        (
            await session.scalar(select(Membership).where(Membership.family_id == fid))
        ).role = Role.viewer
        (
            await session.scalar(select(Membership).where(Membership.family_id == dst))
        ).role = Role.member
        await session.commit()
    async with db.SessionLocal() as session:
        assert (
            await profile_sync.backfill_user_measurements(
                session, fid, uid, Principal.user(str(uid))
            )
            == 1
        )
        await session.commit()
    assert await measurement_count(fid) == await measurement_count(dst) == 1


@pytest.mark.asyncio
async def test_batch_overwrite_preserves_an_untouched_other_writer_mirror(
    client, monkeypatch, frozen_app_clock
):
    token, fid, mid, dst, uid = await mirror_case(client)
    when = "2026-10-25T01:30:00Z"
    manual = await client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={
            "member_id": str(mid),
            "metric_type": "heart_rate",
            "unit": "bpm",
            "value": 61,
            "measured_at": when,
        },
    )
    assert manual.status_code == 201
    async with db.SessionLocal() as session:
        original = await session.scalar(
            select(Measurement.value_ciphertext).where(Measurement.family_id == dst)
        )
        (
            await session.scalar(select(Membership).where(Membership.family_id == dst))
        ).role = Role.viewer
        await session.commit()
    opened = track_opens(monkeypatch)
    device = await client.post(
        f"/families/{fid}/measurements/batch",
        headers=_auth(token),
        json={
            "source": "device",
            "measurements": [
                {
                    "member_id": str(mid),
                    "metric_type": "heart_rate",
                    "unit": "bpm",
                    "value": 62,
                    "source_app": "Synthetic device",
                    "measured_at": when,
                    "overwrite": True,
                }
            ],
        },
    )
    assert device.status_code == 201, device.text
    assert dst not in opened
    async with db.SessionLocal() as session:
        assert (
            await session.scalar(
                select(Measurement.value_ciphertext).where(Measurement.family_id == dst)
            )
            == original
        )
    assert await measurement_count(fid) == 2 and await measurement_count(dst) == 1


@pytest.mark.asyncio
async def test_missing_actor_refuses_locally_before_decrypt(client, monkeypatch, frozen_app_clock):
    uid = fid = uuid.uuid4()
    opened = track_opens(monkeypatch)
    async with db.SessionLocal() as session:
        with pytest.raises(HTTPException) as error:
            await profile_sync.backfill_user_measurements(
                session, fid, uid, Principal.user(str(uid))
            )
        assert error.value.status_code in (404, 409)
    assert opened == []


@pytest.mark.asyncio
async def test_committed_mirrors_publish_once_even_if_role_changes_after_commit(
    client, monkeypatch, frozen_app_clock
):
    token, fid, mid, viewer, uid = await mirror_case(client, Role.viewer)
    response = await legacy_create_unit(
        client,
        "/units",
        json={"name": "Writable destination", "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert response.status_code == 201
    dst = uuid.UUID(response.json()["id"])
    published = []

    async def publish(redis, family, resource):
        published.append((family, resource))
        if family == fid and resource == "measurements":
            async with db.SessionLocal() as session:
                (
                    await session.scalar(select(Membership).where(Membership.family_id == dst))
                ).role = Role.viewer
                await session.commit()

    monkeypatch.setattr("app.api.measurement.publish_change", publish)
    response = await client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={"member_id": str(mid), "metric_type": "heart_rate", "unit": "bpm", "value": 61},
    )
    assert response.status_code == 201, response.text
    assert await measurement_count(dst) == 1 and await measurement_count(viewer) == 0
    assert published.count((fid, "measurements")) == published.count((dst, "measurements")) == 1
    assert (viewer, "measurements") not in published


@pytest.mark.asyncio
async def test_bulk_checks_source_identity_once_per_subject(client, monkeypatch, frozen_app_clock):
    token, fid, mid, dst, _ = await mirror_case(client)
    source_checks = []
    original = profile_sync.subject_live

    async def tracked(session, **kwargs):
        if kwargs["family_id"] == fid:
            source_checks.append(kwargs["member_id"])
        return await original(session, **kwargs)

    monkeypatch.setattr(profile_sync, "subject_live", tracked)
    start = frozen_app_clock - datetime.timedelta(days=1)
    response = await client.post(
        f"/families/{fid}/measurements/batch",
        headers=_auth(token),
        json={
            "measurements": [
                {
                    "member_id": str(mid),
                    "metric_type": "heart_rate",
                    "unit": "bpm",
                    "value": 61,
                    "measured_at": (start + datetime.timedelta(seconds=i)).isoformat(),
                }
                for i in range(50)
            ]
        },
    )
    assert response.status_code == 201, response.text
    assert await measurement_count(fid) == await measurement_count(dst) == 50
    assert len(source_checks) <= 2


@pytest.mark.asyncio
async def test_backfill_freezes_existing_mirror_families_from_every_source(
    client, monkeypatch, frozen_app_clock
):
    token, fid, mid, dst, uid = await mirror_case(client)
    third_response = await legacy_create_unit(
        client,
        "/units",
        json={"name": "Historical destination", "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    third = uuid.UUID(third_response.json()["id"])
    response = await client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={"member_id": str(mid), "metric_type": "heart_rate", "unit": "bpm", "value": 61},
    )
    assert response.status_code == 201
    async with db.SessionLocal() as session:
        await session.delete(
            await session.scalar(select(Membership).where(Membership.family_id == third))
        )
        (
            await session.scalar(select(FamilyMember).where(FamilyMember.family_id == third))
        ).user_id = None
        await session.commit()
    # The route family contains only mirrors; a different source owns the old child.
    response = await client.post(f"/families/{dst}/profile-sync", headers=_auth(token))
    assert response.status_code == 200, response.text
    assert response.json()["mirrored"] == 0
    assert (
        await measurement_count(fid)
        == await measurement_count(dst)
        == await measurement_count(third)
        == 1
    )


@pytest.mark.asyncio
async def test_completed_backfill_avoids_source_decrypt(client, monkeypatch, frozen_app_clock):
    token, fid, mid, dst, _ = await mirror_case(client)
    response = await client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={"member_id": str(mid), "metric_type": "heart_rate", "unit": "bpm", "value": 61},
    )
    assert response.status_code == 201
    opened = track_opens(monkeypatch)
    response = await client.post(f"/families/{fid}/profile-sync", headers=_auth(token))
    assert response.status_code == 200 and response.json()["mirrored"] == 0, response.text
    assert opened == []


@pytest.mark.asyncio
async def test_family_lock_timeout_is_a_retryable_local_refusal(
    client, monkeypatch, frozen_app_clock
):
    from sqlalchemy.exc import DBAPIError

    _, fid, _, _, uid = await mirror_case(client)

    class LockTimeout(Exception):
        sqlstate = "55P03"

    async def timeout(*args, **kwargs):
        raise DBAPIError("family lock", {}, LockTimeout())

    # This tests error translation only. Actual blocking/timeouts are PG proofs.
    monkeypatch.setattr(profile_sync, "lock_user_inbound_families", timeout)
    async with db.SessionLocal() as session:
        with pytest.raises(HTTPException) as error:
            await profile_sync.lock_profile_families(
                session, source_family_ids={fid}, acting_user_id=uid
            )
        assert error.value.status_code == 409 and error.value.headers["Retry-After"] == "1"
        assert not session.in_transaction()
    assert await measurement_count(fid) == 0
