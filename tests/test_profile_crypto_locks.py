"""A source write prelocks every current mirror destination."""

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app import db
from app.models.family import FamilyMember, Membership, Role
from app.models.import_run import ImportRun
from app.models.measurement import Measurement
from app.security.locks import acquire_family_crypto_locks
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.quota_cases import legacy_create_unit
from tests.test_assistant import _auth, _ctx

pytestmark = pytest.mark.security_foundation


async def test_measurement_mirrors_into_two_lower_sorted_families(client):
    token, initial, _ = await _ctx(client, "mirror-lock-order@example.com")
    families = [initial]
    for index in range(2):
        response = await legacy_create_unit(
            client,
            "/units",
            json={"name": f"Mirror unit {index}", "password": "correct horse battery staple"},
            headers=_auth(token),
        )
        assert response.status_code == 201, response.text
        families.append(response.json()["id"])
    source = max(families)
    members = (await client.get(f"/families/{source}/members", headers=_auth(token))).json()
    member = next(row["id"] for row in members if row["is_self"])
    response = await client.post(
        f"/families/{source}/measurements",
        headers=_auth(token),
        json={
            "member_id": member,
            "metric_type": "weight",
            "unit": "kg",
            "value": 70,
            "measured_at": "2026-01-15T12:00:00Z",
        },
    )
    assert response.status_code == 201, response.text
    for family in families:
        rows = (
            await client.get(
                f"/families/{family}/measurements",
                headers=_auth(token),
                params={"start": "2026-01-01T00:00:00Z", "end": "2026-02-01T00:00:00Z"},
            )
        ).json()
        assert len(rows) == 1, rows


@pytest.mark.parametrize("revoke_write", [False, True])
@pytest.mark.parametrize("adapter", ["single", "batch", "file_commit"])
async def test_profile_destination_added_before_first_lock_retries_complete_set(
    client, monkeypatch, revoke_write, adapter
):
    import uuid

    from tests.crypto_write_cases import CryptoSeed, assert_cells_current, write_record

    token, source_raw, _source_member = await _ctx(client, "mirror-drift@example.com")
    me = (await client.get("/me", headers=_auth(token))).json()
    _other_token, destination_raw, _other_me = await _ctx(client, "mirror-new-target@example.com")
    source, destination, actor = (
        uuid.UUID(source_raw),
        uuid.UUID(destination_raw),
        uuid.UUID(me["id"]),
    )
    source_member = next(
        row["id"]
        for row in (await client.get(f"/families/{source}/members", headers=_auth(token))).json()
        if row["is_self"]
    )
    run_id, staged_before = None, None
    if adapter == "file_commit":
        preview = await client.post(
            f"/families/{source}/measurements/import/preview",
            headers=_auth(token),
            data={"member_id": source_member, "format": "csv"},
            files={"file": ("synthetic.csv", b"metric,value,unit,date\nweight,70,kg,2026-01-15\n")},
        )
        assert preview.status_code == 201, preview.text
        assert preview.json()["staged"] == 1
        run_id = uuid.UUID(preview.json()["run_id"])
        async with db.SessionLocal() as session:
            staged_before = await session.scalar(
                select(ImportRun.staged_ciphertext).where(ImportRun.id == run_id)
            )
    async with db.SessionLocal() as session:
        target_member = await session.scalar(
            select(FamilyMember.id).where(FamilyMember.family_id == destination)
        )
        control = CryptoSeed(destination, target_member, "")
        cells = await write_record(session, control)
        await session.commit()
        before = [
            (
                cell.column,
                await session.scalar(
                    select(getattr(cell.model, cell.column)).where(cell.model.id == cell.row_id)
                ),
            )
            for cell in cells
        ]
    from app.services.inbound_mail import retention

    real_families = retention._user_family_ids
    attempts, mutations = [], []
    discoveries = 0

    async def add_real_destination(session, user_id):
        nonlocal discoveries
        families = await real_families(session, user_id)
        if user_id != actor:
            return families
        discoveries += 1
        # The shared profile freezer discovers, locks, rechecks, then retries the
        # whole transaction on growth. Inject after discovery, before its first lock.
        if discoveries % 2 == 1:
            attempts.append(set(families))
        if discoveries == 1:
            assert families == {source}
            async with db.SessionLocal() as change:
                await acquire_family_crypto_locks(change, (source, destination))
                if revoke_write:
                    membership = await change.scalar(
                        select(Membership).where(
                            Membership.family_id == source, Membership.user_id == actor
                        )
                    )
                    membership.role = Role.viewer
                change.add(Membership(family_id=destination, user_id=actor, role=Role.member))
                change.add(
                    FamilyMember(
                        family_id=destination,
                        user_id=actor,
                        display_name="Synthetic newly linked self",
                        is_self=True,
                    )
                )
                await change.commit()
        return families

    def observe_flush(session, _context, _instances):
        for row in session.new:
            if isinstance(row, Measurement):
                held = set(session.info.get("family_crypto_locks", {}))
                assert {source, destination} <= held
                assert len(attempts) >= 2
                mutations.append(row.family_id)

    monkeypatch.setattr(retention, "_user_family_ids", add_real_destination)
    event.listen(Session, "before_flush", observe_flush)
    reading = {
        "member_id": source_member,
        "metric_type": "weight",
        "unit": "kg",
        "value": 70,
        "measured_at": "2026-01-15T12:00:00Z",
    }
    path = f"/families/{source}/measurements" + ("/batch" if adapter == "batch" else "")
    if adapter == "file_commit":
        path += f"/import/{run_id}/commit"
    request_body = (
        {}
        if adapter == "file_commit"
        else {"json": {"measurements": [reading]} if adapter == "batch" else reading}
    )
    try:
        response = await client.post(
            path,
            headers=_auth(token),
            **request_body,
        )
    finally:
        event.remove(Session, "before_flush", observe_flush)
    expected = 404 if revoke_write else (200 if adapter == "file_commit" else 201)
    assert response.status_code == expected, response.text
    if revoke_write:
        assert response.json() == {"detail": "family not found"}
    assert discoveries == 4, "one full discovery/lock/recheck rollback and retry"
    assert attempts == [{source}, {source, destination}]
    assert set(mutations) == (set() if revoke_write else {source, destination})
    async with db.SessionLocal() as session:
        rows = list(
            await session.scalars(
                select(Measurement).where(Measurement.family_id.in_([source, destination]))
            )
        )
        assert len(rows) == (0 if revoke_write else 2)
        if not revoke_write:
            primary = next(row for row in rows if row.family_id == source)
            mirror = next(row for row in rows if row.family_id == destination)
            assert primary.origin_id is None and mirror.origin_id == primary.id
        await assert_cells_current(session, destination, cells)
        after = [
            (
                cell.column,
                await session.scalar(
                    select(getattr(cell.model, cell.column)).where(cell.model.id == cell.row_id)
                ),
            )
            for cell in cells
        ]
        assert after == before
        if run_id is not None:
            run = await session.get(ImportRun, run_id)
            assert run.status == ("pending" if revoke_write else "completed")
            if revoke_write:
                staged_after = await session.scalar(
                    select(ImportRun.staged_ciphertext).where(ImportRun.id == run_id)
                )
                assert staged_after == staged_before


async def test_connector_bulk_does_not_expand_to_an_unrelated_persons_mirror(
    db_session, monkeypatch
):
    import uuid

    from app.models.integration import Integration
    from app.models.user import User
    from app.security import boundary
    from app.services import connector_ingest, measurement
    from app.services.connector_ingest import persist_pulled_samples
    from tests.crypto_write_cases import PRINCIPAL, TAKEN_AT, seed_crypto_family
    from tests.test_connector_ingest import sample
    from tests.test_profile_sync_permissions import track_opens

    seeds = []
    for _ in range(3):
        seeds.append(await seed_crypto_family(db_session))
        await db_session.commit()
    source, destination, unrelated = seeds
    await acquire_family_crypto_locks(db_session, [s.family_id for s in seeds])
    users = [
        User(
            id=uuid.uuid4(),
            email=f"{uuid.uuid4()}@example.com",
            password_hash="unused",
            display_name="Synthetic",
        )
        for _ in range(2)
    ]
    db_session.add_all(users)
    await db_session.flush()
    for seed, user in [(source, users[0]), (destination, users[0]), (unrelated, users[1])]:
        member = await db_session.get(FamilyMember, seed.member_id)
        member.user_id, member.is_self = user.id, True
        db_session.add(Membership(family_id=seed.family_id, user_id=user.id, role=Role.owner))
    db_session.add(
        FamilyMember(
            family_id=source.family_id,
            user_id=users[1].id,
            display_name="Other person",
            is_self=True,
        )
    )
    db_session.add(Membership(family_id=source.family_id, user_id=users[1].id, role=Role.member))
    await db_session.commit()
    integration = Integration(
        id=uuid.uuid4(),
        family_id=source.family_id,
        member_id=source.member_id,
        connected_by_user_id=users[0].id,
        provider="withings",
        credentials_ciphertext=b"unused",
        reading_count=0,
    )
    db_session.add(integration)
    await db_session.commit()

    async def ledger_key(*_args, **_kwargs):
        return b"k" * 32

    monkeypatch.setattr(connector_ingest, "_ledger_key", ledger_key)
    opened = track_opens(monkeypatch)
    monkeypatch.setattr(boundary, "open_family_cipher", measurement.open_family_cipher)
    monkeypatch.setattr(connector_ingest, "open_family_cipher", measurement.open_family_cipher)
    counts = await persist_pulled_samples(
        db_session,
        integration=integration,
        principal=PRINCIPAL,
        provider="withings",
        samples=[sample(TAKEN_AT, 61)],
    )
    assert counts.created == 1
    # A3 freezes every potential destination before the grant row; only the
    # connector actor's own destinations may be opened or receive a reading.
    assert list(db_session.info["family_crypto_locks"]) == sorted(s.family_id for s in seeds)
    assert set(opened) == {source.family_id, destination.family_id}
    await db_session.commit()
    rows = list(await db_session.scalars(select(Measurement)))
    assert {row.family_id for row in rows} == {source.family_id, destination.family_id}
