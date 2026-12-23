"""Opposite-direction writers must agree on family order before real FK row locks."""

import dataclasses
import sys

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.exc import DBAPIError

from app.models.family import FamilyMember
from app.models.measurement import Measurement, MetricType
from app.models.record import MedicalRecord
from app.models.share import SharedRecord
from app.security import locks
from app.services.measurement import MeasurementValue, create_measurement
from app.services.profile_sync import (
    acquire_member_mirror_crypto_locks,
    mirror_measurement,
    mirror_measurements_bulk,
)
from app.services.sharing import read_shared, share_record
from tests.crypto_measurement_cases import prepare_share_connection, prepare_two_families
from tests.crypto_write_cases import (
    PRINCIPAL,
    TAKEN_AT,
    CryptoSeed,
    EncryptedCell,
    assert_cells_current,
    seed_crypto_family,
    write_record,
    writer_ordering_observer,
)
from tests.device_transport import open_family_cipher

pytestmark = [pytest.mark.asyncio, pytest.mark.pg, pytest.mark.pg_race]


async def seed_opposite_pair(session):
    left = await seed_crypto_family(session)
    await prepare_two_families(session, left)
    await prepare_share_connection(session, left)
    right = CryptoSeed(
        left.rows["other_family"],
        left.rows["other_member"],
        "",
        rows={
            "other_family": left.family_id,
            "other_member": left.member_id,
            "actor": left.rows["actor"],
        },
    )
    controls = []
    for seed in (left, right):
        cells = await write_record(session, seed)
        seed.rows["record"] = cells[0].row_id
        controls.extend(dataclasses.replace(cell, family_id=seed.family_id) for cell in cells)
        primary = await create_measurement(
            session,
            family_id=seed.family_id,
            member_id=seed.member_id,
            metric_type=MetricType.weight,
            unit="kg",
            measured_at=TAKEN_AT,
            reading=MeasurementValue(70.0, None, "Synthetic opposite mirror"),
            principal=PRINCIPAL,
        )
        seed.rows["primary"] = primary.id
        controls.extend(_measurement_cells(primary))
    await session.commit()
    lower, higher = sorted((left, right), key=lambda seed: str(seed.family_id))
    return {"left": lower, "right": higher}, controls


def _measurement_cells(row):
    return [
        EncryptedCell(Measurement, row.id, column, row.aad_context(column), expected, row.family_id)
        for column, expected in (
            ("value_ciphertext", b'{"value": 70.0, "value2": null}'),
            ("notes_ciphertext", b"Synthetic opposite mirror"),
        )
    ]


async def apply_opposite_writer(session, seed, operation):
    if operation == "share":
        record = await session.get(MedicalRecord, seed.rows["record"])
        shared = await share_record(
            session,
            record=record,
            recipient_family_id=seed.rows["other_family"],
            principal=PRINCIPAL,
            shared_by_user_id=seed.rows["actor"],
        )
        return shared.id, []
    await acquire_member_mirror_crypto_locks(session, seed.family_id, seed.member_id)
    primary = await session.get(Measurement, seed.rows["primary"], populate_existing=True)
    member = await session.get(FamilyMember, seed.member_id, populate_existing=True)
    reading = MeasurementValue(70.0, None, "Synthetic opposite mirror")
    if operation == "mirror_bulk":
        made = await mirror_measurements_bulk(
            session,
            primaries=[(primary, member, reading)],
            principal=PRINCIPAL,
            acting_user_id=seed.rows["actor"],
        )
    else:
        made = await mirror_measurement(
            session,
            primary=primary,
            member=member,
            reading=reading,
            principal=PRINCIPAL,
            acting_user_id=seed.rows["actor"],
        )
    assert made == 1
    mirror = await session.scalar(
        select(Measurement).where(
            Measurement.family_id == seed.rows["other_family"],
            Measurement.origin_id == primary.id,
        )
    )
    assert mirror is not None and mirror.member_id == seed.rows["other_member"]
    return mirror.id, _measurement_cells(mirror)


async def assert_opposite_results(session, seeds, controls, results, operation):
    cells = [*controls, *(cell for _row_id, additions in results.values() for cell in additions)]
    await assert_cells_current(session, seeds["left"].family_id, cells)
    # That check's read leases hold SHARED family locks to commit; reading a share freezes
    # its families exclusively, which may not upgrade them in the same transaction.
    await session.rollback()
    if operation != "share":
        return
    for side, (row_id, _cells) in results.items():
        seed = seeds[side]
        shared = await session.get(SharedRecord, row_id, populate_existing=True)
        assert shared.owner_family_id == seed.family_id
        assert shared.recipient_family_id == seed.rows["other_family"]
        payload = await read_shared(
            session, shared, PRINCIPAL, recipient_user_id=seed.rows["actor"]
        )
        assert payload["title"] == "Synthetic condition"
        assert payload["body"] == "Synthetic record body"
        async with open_family_cipher(
            session,
            shared.owner_family_id,
            PRINCIPAL,
            reason="verify opposite owner wrap",
            for_write=False,
        ) as owner:
            owner_cek = owner.decrypt(
                shared.cek_wrapped_owner, context=shared.cek_context("cek_wrapped_owner")
            )
        async with open_family_cipher(
            session,
            shared.recipient_family_id,
            PRINCIPAL,
            reason="verify opposite recipient wrap",
            for_write=False,
        ) as recipient:
            assert (
                recipient.decrypt(
                    shared.cek_wrapped_recipient,
                    context=shared.cek_context("cek_wrapped_recipient"),
                )
                == owner_cek
            )


@pytest.mark.parametrize("operation", ["mirror", "mirror_bulk", "share"])
@pytest.mark.parametrize("first", ["left", "right"])
async def test_opposite_direction_writers_lock_complete_sorted_set_before_targets(
    pg_race, monkeypatch, operation, first
):
    async with pg_race.observer() as session:
        seeds, controls = await seed_opposite_pair(session)
    ordered = sorted((seed.family_id for seed in seeds.values()), key=str)
    complete = set(ordered)
    held, waiting = pg_race.checkpoint("holder"), pg_race.checkpoint("waiter")
    held.start.set()
    waiting.start.set()
    results, receipts, mutations = {}, {}, set()
    other = "right" if first == "left" else "left"
    async with pg_race.participant(first) as holder, pg_race.participant(other) as waiter:
        participants = {first: holder, other: waiter}
        receipts = {id(participant.session): [] for participant in (holder, waiter)}
        real_lock = locks.acquire_family_crypto_lock

        async def gate(session, family_id, **kwargs):
            receipt = receipts.get(id(session))
            if session is waiter.session and family_id not in receipt:
                waiting.arrived.set()
            got = await real_lock(session, family_id, **kwargs)
            if got and receipt is not None and family_id not in receipt:
                receipt.append(family_id)
                assert receipt == ordered[: len(receipt)]
            return got

        for module in list(sys.modules.values()):
            if module is not None and getattr(module, "__name__", "").startswith("app."):
                for name, value in list(vars(module).items()):
                    if value is real_lock:
                        monkeypatch.setattr(module, name, gate)

        async def run(side):
            participant = participants[side]
            if side != first:
                await held.arrived.wait()

            def observe_flush(sync_session, _context, _instances):
                if any(
                    isinstance(row, (Measurement, SharedRecord))
                    for row in sync_session.new | sync_session.dirty
                ):
                    assert complete <= set(sync_session.info.get("family_crypto_locks", {}))
                    mutations.add(side)

            event.listen(participant.session.sync_session, "before_flush", observe_flush)
            try:
                with writer_ordering_observer(participant.session, seeds[side]):
                    results[side] = await apply_opposite_writer(
                        participant.session, seeds[side], operation
                    )
                    assert receipts[id(participant.session)] == ordered
                    if side == first:
                        await held.pause()
                    await participant.session.commit()
            finally:
                event.remove(participant.session.sync_session, "before_flush", observe_flush)

        async def witness():
            await held.arrived.wait()
            await waiting.arrived.wait()
            await pg_race.assert_blocked(waiter.pid, holder.pid)
            # The real INSERT takes a PostgreSQL FK KEY SHARE row lock. Full
            # FOR UPDATE NOWAIT must conflict, independently of advisory locks.
            async with pg_race.observer() as observer:
                observer_pid = await observer.scalar(text("SELECT pg_backend_pid()"))
                assert len({holder.pid, waiter.pid, observer_pid}) == 3
                model, target = (
                    (MedicalRecord, seeds[first].rows["record"])
                    if operation == "share"
                    else (FamilyMember, seeds[first].rows["other_member"])
                )
                with pytest.raises(DBAPIError) as blocked:
                    await observer.scalar(
                        select(model.id).where(model.id == target).with_for_update(nowait=True)
                    )
                assert getattr(blocked.value.orig, "sqlstate", None) == "55P03"
                await observer.rollback()
            held.release.set()

        await pg_race.run(lambda: run(first), lambda: run(other), witness)
    assert mutations == {"left", "right"}
    async with pg_race.observer() as observer:
        await assert_opposite_results(observer, seeds, controls, results, operation)
