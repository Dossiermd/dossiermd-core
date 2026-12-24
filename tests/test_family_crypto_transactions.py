"""A cipher is a lease on one family's key in one database transaction."""

import uuid

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models import Base
from app.models.audit import AuditAction, AuditLog
from app.security import recovery
from app.security.boundary import family_cipher_scope, open_family_cipher
from app.security.envelope import FamilyCipher, generate_dek
from app.security.principal import Principal
from tests.crypto_write_cases import seed_crypto_family

PRINCIPAL = Principal.worker("crypto-write-test")


pytestmark = pytest.mark.security_foundation


@pytest.mark.parametrize(
    "principal",
    [Principal.user("measurement-compaction"), PRINCIPAL],
)
async def test_separate_unwrap_audit_rejects_other_principals_before_key_access(
    db_session, principal, monkeypatch
):
    from app.security import boundary

    def unexpected_kms():
        pytest.fail("invalid audit owner reached KMS")

    monkeypatch.setattr(boundary, "get_kms", unexpected_kms)
    async with AsyncSession(db_session.bind) as audit_session:
        with pytest.raises(PermissionError, match="restricted to compaction"):
            async with open_family_cipher(
                db_session,
                uuid.uuid4(),
                principal,
                reason="invalid separate audit",
                audit_session=audit_session,
            ):
                pytest.fail("invalid audit owner opened a cipher")
        assert not db_session.in_transaction()
        assert not audit_session.in_transaction()


@pytest_asyncio.fixture
async def db_session():
    # The lease contract needs no domain tables; keep this matrix inexpensive.
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    tables = [
        Base.metadata.tables[name]
        for name in (
            "users",
            "families",
            "memberships",
            "family_members",
            "family_keys",
            "family_key_changes",
            "audit_logs",
        )
    ]
    async with engine.begin() as connection:
        await connection.run_sync(lambda sync: Base.metadata.create_all(sync, tables=tables))
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    await engine.dispose()


@pytest.mark.parametrize("finish", ["commit", "rollback", "close"])
async def test_cipher_cannot_cross_root_transaction(db_session, finish):
    seed = await seed_crypto_family(db_session)
    await db_session.commit()
    async with open_family_cipher(
        db_session, seed.family_id, PRINCIPAL, reason="lease test"
    ) as cipher:
        await getattr(db_session, finish)()
        with pytest.raises(RuntimeError, match="cipher is no longer active"):
            cipher.encrypt_str("synthetic", context=b"record:test")
        with pytest.raises(RuntimeError, match="cipher is no longer active"):
            cipher.decrypt(b"synthetic")
        assert not any(cipher._dek)


async def test_read_only_cipher_cannot_be_promoted(db_session):
    seed = await seed_crypto_family(db_session)
    async with open_family_cipher(
        db_session, seed.family_id, PRINCIPAL, reason="read only", for_write=False
    ) as cipher:
        with pytest.raises(PermissionError, match="read-only cipher"):
            cipher.encrypt_str("synthetic")
        with pytest.raises(PermissionError, match="read-only cipher"):
            async with family_cipher_scope(
                db_session, seed.family_id, PRINCIPAL, reason="reuse", cipher=cipher
            ):
                pytest.fail("read lease accepted for writing")


def test_closed_cipher_never_encrypts_with_zeroed_key():
    cipher = FamilyCipher(family_id="synthetic", _dek=bytearray(generate_dek()))
    cipher.close()
    cipher.close()
    with pytest.raises(RuntimeError, match="cipher is no longer active"):
        cipher.encrypt_str("synthetic")


@pytest.mark.parametrize("foreign", ["family", "session"])
async def test_injected_cipher_checks_owner(db_session, foreign):
    seed = await seed_crypto_family(db_session)
    async with AsyncSession(bind=db_session.bind) as other:
        async with open_family_cipher(
            db_session, seed.family_id, PRINCIPAL, reason="lease"
        ) as cipher:
            with pytest.raises(PermissionError):
                async with family_cipher_scope(
                    other if foreign == "session" else db_session,
                    uuid.uuid4() if foreign == "family" else seed.family_id,
                    PRINCIPAL,
                    reason="foreign reuse",
                    cipher=cipher,
                ):
                    pytest.fail("foreign lease accepted")


@pytest.mark.parametrize("rollback", [False, True])
async def test_nested_transaction_only_invalidates_its_own_rolled_back_leases(db_session, rollback):
    seed = await seed_crypto_family(db_session)
    async with open_family_cipher(db_session, seed.family_id, PRINCIPAL, reason="outer") as outer:
        nested = await db_session.begin_nested()
        async with open_family_cipher(
            db_session, seed.family_id, PRINCIPAL, reason="inner"
        ) as inner:
            await (nested.rollback() if rollback else nested.commit())
            assert outer.decrypt_str(outer.encrypt_str("outer")) == "outer"
            if rollback:
                with pytest.raises(RuntimeError, match="cipher is no longer active"):
                    inner.encrypt_str("inner")
            else:
                assert inner.decrypt_str(inner.encrypt_str("inner")) == "inner"


async def test_valid_reuse_opens_once_including_savepoint(db_session):
    seed = await seed_crypto_family(db_session)
    async with open_family_cipher(db_session, seed.family_id, PRINCIPAL, reason="outer") as cipher:
        async with db_session.begin_nested():
            async with family_cipher_scope(
                db_session, seed.family_id, PRINCIPAL, reason="reuse", cipher=cipher
            ) as reused:
                assert reused is cipher
                assert reused.decrypt_str(reused.encrypt_str("synthetic")) == "synthetic"
    count = await db_session.scalar(
        select(func.count()).select_from(AuditLog).where(AuditLog.action == AuditAction.key_unwrap)
    )
    assert count == 1


async def test_provision_requires_preparation_before_mutation(db_session):
    from app.models.family import Family
    from tests.device_transport import provision_family_key

    family_id = uuid.uuid4()
    db_session.add(Family(id=family_id, name="Synthetic"))
    with pytest.raises(RuntimeError, match="prepare recovery material before"):
        await provision_family_key(db_session, family_id)


@pytest.mark.parametrize("finish", ["commit", "rollback", "savepoint_rollback"])
async def test_recovery_preparation_refuses_an_executed_target_lock(db_session, finish):
    from app.models.family import Family
    from app.security.boundary import require_recovery_preparation_phase

    seed = await seed_crypto_family(db_session)
    await db_session.commit()
    nested = await db_session.begin_nested() if finish == "savepoint_rollback" else None
    await db_session.scalar(select(Family).where(Family.id == seed.family_id).with_for_update())
    with pytest.raises(RuntimeError, match="prepare recovery material before"):
        require_recovery_preparation_phase(db_session)
    if nested is not None:
        await nested.rollback()
    else:
        await getattr(db_session, finish)()
    require_recovery_preparation_phase(db_session)


async def test_master_rewrap_refuses_a_family_discovered_after_lock_selection(
    db_session, monkeypatch
):
    from app.security import rotation
    from app.security.kms import LocalKMS, get_kms

    await seed_crypto_family(db_session)
    await db_session.commit()
    acquire = rotation.acquire_family_crypto_locks
    introduced = []

    async def family_added_while_waiting(session, family_ids):
        async with AsyncSession(session.bind, expire_on_commit=False) as provision:
            introduced.append(await seed_crypto_family(provision))
            await provision.commit()
        await acquire(session, family_ids)

    monkeypatch.setattr(rotation, "acquire_family_crypto_locks", family_added_while_waiting)
    with pytest.raises(RuntimeError, match="family set changed"):
        await rotation.rewrap_all_families(db_session, get_kms(), LocalKMS(b"\x02" * 32))
    await db_session.rollback()
    assert introduced


async def test_rotation_invalidates_retired_lease(db_session):
    from app.security.boundary import invalidate_family_ciphers

    seed = await seed_crypto_family(db_session)
    async with open_family_cipher(
        db_session, seed.family_id, PRINCIPAL, reason="retired"
    ) as cipher:
        invalidate_family_ciphers(db_session, seed.family_id)
        with pytest.raises(RuntimeError, match="cipher is no longer active"):
            cipher.encrypt_str("synthetic")


async def assert_rotation_reopen_survives_commit(session, *, for_write):
    from app.models.family_key import FamilyKey
    from app.models.record import MedicalRecord, RecordType
    from app.services.records import create_record
    from tests.key_change_helpers import change_family_keys

    seed = await seed_crypto_family(session)
    for private in (False, True):
        await create_record(
            session,
            family_id=seed.family_id,
            member_id=seed.member_id,
            record_type=RecordType.condition,
            title="Synthetic title",
            body="Synthetic body",
            details={"note": "Synthetic details"},
            exclude_from_processing=private,
            principal=PRINCIPAL,
        )
    await session.commit()
    # Keep the identity-map row alive: refreshing it must not erase a pending rotation.
    key = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == seed.family_id))
    await session.commit()
    phrase = await change_family_keys(session, seed.family_id, PRINCIPAL)
    assert key.key_version == 2
    async with open_family_cipher(
        session, seed.family_id, PRINCIPAL, reason="reopen before commit", for_write=for_write
    ) as cipher:
        assert cipher.key_version == 2
    assert session.in_transaction()
    await session.commit()
    session.expire_all()
    rows = list(
        await session.scalars(
            select(MedicalRecord).where(MedicalRecord.family_id == seed.family_id)
        )
    )
    assert len(rows) == 2
    async with open_family_cipher(
        session, seed.family_id, PRINCIPAL, reason="read committed rotation", for_write=False
    ) as cipher:
        assert cipher.key_version == 2
        for row in rows:
            for column, expected in (
                ("title_ciphertext", "Synthetic title"),
                ("body_ciphertext", "Synthetic body"),
                ("details_ciphertext", '{"note": "Synthetic details"}'),
            ):
                assert (
                    cipher.decrypt_str(getattr(row, column), context=row.aad_context(column))
                    == expected
                )
    key = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == seed.family_id))
    assert key.key_version == 2
    await session.commit()
    # The replacement recovery envelope must also survive the refresh and commit.
    recovered = await recovery.unwrap_dek_async(
        key.recovery_wrapped_dek, phrase, key.recovery_salt, seed.family_id
    )
    from app.security.kms import get_kms

    assert recovered == await get_kms().unwrap_async(
        key.wrapped_dek, aad=f"family:{seed.family_id}".encode()
    )


@pytest.mark.parametrize("for_write", [False, True])
async def test_rotation_reopen_before_commit_preserves_new_key(client, for_write):
    from app import db

    async with db.SessionLocal() as session:
        await assert_rotation_reopen_survives_commit(session, for_write=for_write)


async def test_prepared_provision_closes_material_after_use(db_session):
    from app.models.family import Family
    from tests.device_transport import provision_family_key

    family_id = uuid.uuid4()
    prepared = await recovery.prepare_recovery_wrap(family_id)
    db_session.add(Family(id=family_id, name="Synthetic"))
    await provision_family_key(db_session, family_id, prepared=prepared)
    assert not any(prepared.derived_key)


async def test_reissue_prepares_before_crypto_lock(db_session, monkeypatch):
    from app.security.boundary import reissue_recovery_phrase

    seed = await seed_crypto_family(db_session)
    await db_session.commit()
    real_prepare = recovery._prepare_async

    async def observed_prepare(*args, **kwargs):
        assert not db_session.info.get("family_crypto_locks")
        assert not db_session.new and not db_session.dirty
        return await real_prepare(*args, **kwargs)

    monkeypatch.setattr(recovery, "_prepare_async", observed_prepare)
    phrase = await reissue_recovery_phrase(db_session, seed.family_id, actor_id=str(uuid.uuid4()))
    assert recovery.is_valid_recovery_code(phrase)


async def test_recovery_existence_check_preserves_pending_key_changes(db_session):
    from app.models.family_key import FamilyKey
    from app.security.boundary import rewrap_from_recovery

    seed = await seed_crypto_family(db_session)
    await db_session.commit()
    key = await db_session.scalar(select(FamilyKey).where(FamilyKey.family_id == seed.family_id))
    salt, wrapped = key.recovery_salt, key.recovery_wrapped_dek
    await db_session.commit()
    prepared = await recovery.prepare_recovery_unwrap(seed.family_id, seed.phrase, salt, wrapped)
    key.recovery_phrase_disclosed = True
    with pytest.raises(ValueError, match="already exists"):
        await rewrap_from_recovery(
            db_session,
            seed.family_id,
            seed.phrase,
            wrapped_recovery_dek=wrapped,
            recovery_salt=salt,
            prepared=prepared,
        )
    assert key.recovery_phrase_disclosed is True
    assert key in db_session.dirty


async def test_record_writer_locks_before_its_first_insert(client, monkeypatch):
    from sqlalchemy import event

    from app import db
    from app.models.record import RecordType
    from app.services import records

    async with db.SessionLocal() as session:
        seed = await seed_crypto_family(session)
        await session.commit()
        events = []
        from app.security.locks import acquire_family_crypto_lock

        async def observed_lock(*args, **kwargs):
            result = await acquire_family_crypto_lock(*args, **kwargs)
            events.append("lock")
            return result

        monkeypatch.setattr(records, "acquire_family_crypto_lock", observed_lock, raising=False)

        def inserted(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith("INSERT INTO MEDICAL_RECORDS"):
                events.append("insert")

        event.listen(session.bind.sync_engine, "before_cursor_execute", inserted)
        try:
            await records.create_record(
                session,
                family_id=seed.family_id,
                member_id=seed.member_id,
                record_type=RecordType.condition,
                title="Synthetic",
                principal=PRINCIPAL,
            )
            await session.commit()
        finally:
            event.remove(session.bind.sync_engine, "before_cursor_execute", inserted)
        assert events[0] == "lock", events


async def test_bulk_writer_rejects_a_foreign_session_lease_before_lock(client, monkeypatch):
    import datetime

    import app.services.measurement as measurements
    from app import db
    from app.models.measurement import MetricType
    from app.services.measurement import (
        MeasurementDraft,
        MeasurementValue,
        create_measurements_bulk,
    )

    async def forbidden_lock(*args, **kwargs):
        pytest.fail("foreign-session lease waited for its owner's transaction")

    monkeypatch.setattr(measurements, "acquire_family_crypto_lock", forbidden_lock)

    async with db.SessionLocal() as owner, db.SessionLocal() as other:
        seed = await seed_crypto_family(owner)
        await owner.commit()
        async with open_family_cipher(owner, seed.family_id, PRINCIPAL, reason="owner") as cipher:
            with pytest.raises(PermissionError, match="another session"):
                await create_measurements_bulk(
                    other,
                    family_id=seed.family_id,
                    principal=PRINCIPAL,
                    reason="foreign",
                    cipher=cipher,
                    drafts=[
                        MeasurementDraft(
                            member_id=seed.member_id,
                            metric_type=MetricType.weight,
                            unit="kg",
                            measured_at=datetime.datetime(2026, 1, 15, 12, tzinfo=datetime.UTC),
                            reading=MeasurementValue(70, None, None),
                        )
                    ],
                )


@pytest.mark.parametrize("sink", ["workout", "sleep", "explanations"])
async def test_cipher_receiving_sinks_reject_before_mutating(client, monkeypatch, sink):
    import datetime

    from app import db
    from app.export.record_explanations import import_explanations
    from app.services.exercise import create_workout_session
    from app.services.sleep import create_sleep_entry

    async with db.SessionLocal() as owner, db.SessionLocal() as foreign:
        seed = await seed_crypto_family(owner)
        await owner.commit()
        async with open_family_cipher(owner, seed.family_id, PRINCIPAL, reason="owner") as cipher:
            with pytest.raises(PermissionError, match="another session"):
                if sink == "workout":
                    await create_workout_session(
                        foreign,
                        family_id=seed.family_id,
                        data={},
                        principal=PRINCIPAL,
                        cipher=cipher,
                    )
                elif sink == "sleep":
                    await create_sleep_entry(
                        foreign,
                        family_id=seed.family_id,
                        member_id=seed.member_id,
                        night_of=datetime.date(2026, 1, 15),
                        payload={},
                        principal=PRINCIPAL,
                        cipher=cipher,
                    )
                else:
                    await import_explanations(foreign, [], seed.family_id, {}, cipher)
            assert not foreign.new and not foreign.dirty and not foreign.deleted
            assert not foreign.info.get("family_crypto_locks")


async def test_record_partial_edit_refreshes_a_cached_target_after_rotation(client):
    from app import db
    from app.api.records import update_record
    from app.deps import CurrentUser
    from app.models.family import Membership
    from app.models.record import MedicalRecord, RecordType
    from app.models.user import User
    from app.schemas import RecordUpdate
    from app.services.records import create_record
    from app.tasks import InlineDispatcher
    from tests.key_change_helpers import change_family_keys
    from tests.test_assistant import _ctx

    _, family, member = await _ctx(client, "cached-record-edit@example.com")
    family, member = uuid.UUID(family), uuid.UUID(member)
    async with db.SessionLocal() as editing:
        user_id = await editing.scalar(
            select(Membership.user_id).where(Membership.family_id == family)
        )
        user = await editing.get(User, user_id)
        row = await create_record(
            editing,
            family_id=family,
            member_id=member,
            record_type=RecordType.condition,
            title="Preserved title",
            body="Original note",
            principal=PRINCIPAL,
        )
        await editing.commit()
        assert await editing.get(MedicalRecord, row.id) is row
        await editing.commit()
        async with db.SessionLocal() as rotating:
            await change_family_keys(rotating, family, PRINCIPAL)
            await rotating.commit()
        result = await update_record(
            family,
            row.id,
            RecordUpdate(body="Changed note"),
            current=CurrentUser(user, Principal.user(str(user_id))),
            session=editing,
            redis=None,
            dispatcher=InlineDispatcher(),  # The PATCH stages a share refresh
        )
        assert result.title == "Preserved title"
        assert result.body == "Changed note"


# --- Read leases take the SHARED family crypto lock (perf/read-locks, 2026-11-12) ----------
# A read-only cipher used to take NO lock while every default (write) cipher took the
# EXCLUSIVE one, so a GET serialized behind every other GET of the same family. A read now
# takes the shared mode of the same advisory key: readers coexist, writers still exclude them.


async def test_read_cipher_records_the_shared_lock(db_session):
    from app.security.locks import _HELD, _READ_HELD

    seed = await seed_crypto_family(db_session)
    await db_session.commit()
    async with open_family_cipher(
        db_session, seed.family_id, PRINCIPAL, reason="read", for_write=False
    ):
        assert seed.family_id in db_session.info.get(_READ_HELD, {})
        assert seed.family_id not in db_session.info.get(_HELD, {})
    # The lock lives to the end of the transaction, like the writer's.
    assert seed.family_id in db_session.info[_READ_HELD]
    await db_session.commit()
    assert not db_session.info.get(_READ_HELD)


async def test_read_cipher_then_writer_refuses_the_upgrade(db_session):
    seed = await seed_crypto_family(db_session)
    await db_session.commit()
    async with open_family_cipher(
        db_session, seed.family_id, PRINCIPAL, reason="read", for_write=False
    ):
        pass
    # A read-then-write transaction must take the writer lock up front: upgrading a shared
    # advisory lock deadlocks two such readers on PostgreSQL.
    with pytest.raises(RuntimeError, match="cannot be upgraded"):
        async with open_family_cipher(db_session, seed.family_id, PRINCIPAL, reason="write"):
            pytest.fail("a read lease was upgraded to a write lease")
    await db_session.rollback()
    # A fresh transaction may write.
    async with open_family_cipher(db_session, seed.family_id, PRINCIPAL, reason="write"):
        pass


async def test_writer_then_read_cipher_reuses_the_exclusive_lock(db_session):
    from app.security.locks import _HELD, _READ_HELD

    seed = await seed_crypto_family(db_session)
    await db_session.commit()
    async with open_family_cipher(db_session, seed.family_id, PRINCIPAL, reason="write"):
        pass
    async with open_family_cipher(
        db_session, seed.family_id, PRINCIPAL, reason="read back", for_write=False
    ) as cipher:
        with pytest.raises(PermissionError, match="read-only cipher"):
            cipher.encrypt_str("synthetic")
    assert seed.family_id in db_session.info[_HELD]
    assert seed.family_id not in db_session.info.get(_READ_HELD, {})


async def test_a_read_lease_counts_as_a_held_domain_lock_for_preparation_guards(db_session):
    # KDF / Redis / provider preparation must never run under ANY family crypto lock: a
    # shared read lock held across a seconds-long wait still blocks writers, rotation and
    # cuts, and queues new readers behind them.
    from app.security.boundary import require_recovery_preparation_phase
    from app.services.share_link import refuse_locked_preparation

    seed = await seed_crypto_family(db_session)
    await db_session.commit()
    async with open_family_cipher(
        db_session, seed.family_id, PRINCIPAL, reason="read", for_write=False
    ):
        pass
    with pytest.raises(RuntimeError, match="before taking domain locks"):
        refuse_locked_preparation(db_session)
    with pytest.raises(RuntimeError, match="before locks or mutations"):
        require_recovery_preparation_phase(db_session)
    await db_session.rollback()
    refuse_locked_preparation(db_session)
    require_recovery_preparation_phase(db_session)
