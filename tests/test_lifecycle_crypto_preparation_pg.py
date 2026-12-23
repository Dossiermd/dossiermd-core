"""Planned lifecycle/adapter KDF races; only real PostgreSQL can execute these proofs."""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass

import pytest
import pytest_asyncio
from fastapi import Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import db
from app.config import get_settings
from app.db import get_session
from app.deps import get_dispatcher, get_redis
from app.main import app
from app.models.email_challenge import EmailChallenge
from app.models.erasure import ErasureRequest
from app.models.family import Family, FamilyMember, Invitation, InvitationStatus, Membership, Role
from app.models.family_key import FamilyKey
from app.models.record import MedicalRecord
from app.models.user import User
from app.security import passwords, recovery
from app.security.boundary import open_family_cipher, reissue_recovery_phrase
from app.security.locks import acquire_family_crypto_lock, acquire_family_crypto_locks
from app.security.principal import Principal
from app.security.rotation import rotate_family_dek
from app.services.units import UnitCreationPurpose, create_unit, detach_login
from app.tasks import InlineDispatcher, assert_followups_owned
from tests.account_acceptance import valid_acceptance
from tests.capability_client import HANDLE
from tests.capability_helpers import open_handle
from tests.crypto_kdf_cases import observations, operation_checkpoint
from tests.crypto_write_cases import CryptoSeed, write_record
from tests.crypto_write_cases import assert_cells_current as _assert_cells_current
from tests.device_transport import provision_family_key
from tests.edition import MODULE_PREFIXES

pytestmark = [pytest.mark.asyncio, pytest.mark.pg, pytest.mark.pg_race]
PASSWORD = "correct horse battery staple"
NEW_PASSWORD = "a different correct battery horse 734"
PRINCIPAL = Principal.worker("crypto-write-test")

# These are the exact reviewed products implemented below, never invalid pairs.
CORE_CASES = tuple(
    (operation, change)
    for operations, changes in (
        (("provision", "unit_create"), ("unchanged", "destination_created")),
        (("reissue", "rotation"), ("unchanged", "rotation", "reissue")),
    )
    for operation in operations
    for change in changes
)
AUTH_CASES = tuple(
    (operation, change)
    for operations, changes in (
        (
            ("graduation_password", "invite_registration_password"),
            ("unchanged", "invitation_spent", "subject_changed"),
        ),
        (("account_recovery_password",), ("unchanged", "reissue", "password_changed")),
        (
            ("reissue_password", "change_email_password"),
            ("unchanged", "password_changed", "membership_revoked"),
        ),
        (("closure_password",), ("unchanged", "password_changed", "membership_set_changed")),
    )
    for operation in operations
    for change in changes
)
SIGNUP_CASES = tuple(
    (operation, change)
    for operation in ("signup_verify", "signup_link")
    for change in ("unchanged", "challenge_consumed", "challenge_payload_changed")
)
DEPARTURE_CASES = tuple(
    (operation, change)
    for operation in ("detach_reprovision", "erasure_reprovision", "move_out")
    for change in ("unchanged", "rotation", "membership_revoked")
)
# The restore pairs are executed through tests.crypto_kdf_cases.run_parked_kdf.
REMAINING_KDF_CASES = ()


@asynccontextmanager
async def lifecycle_client_context(pg_race, monkeypatch, tmp_path):
    """Real router/auth/dispatcher, separate database connections and a unique peer IP."""
    from redis.asyncio import Redis

    from tests.conftest import _INVITATION_PATHS, _client_transport
    from tests.test_auth_step_up import MemoryRedis

    factory = async_sessionmaker(pg_race.engine, expire_on_commit=False)
    redis_url = os.environ.get("DM_TEST_REDIS_URL")
    invitation_store = Redis.from_url(redis_url) if redis_url else MemoryRedis()

    def scoped_invitation_store(request: Request):
        # Links open into handles, so the capability routes share the store the
        # handle-carrying invitation paths read.
        path = request.url.path
        if path in _INVITATION_PATHS or path.startswith("/capabilities/"):
            return invitation_store
        return get_redis(request)

    async def session_dependency():
        async with factory() as session:
            try:
                yield session
                assert_followups_owned(session)
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    previous = dict(app.dependency_overrides)
    app.dependency_overrides[get_session] = session_dependency
    app.dependency_overrides[get_dispatcher] = lambda: InlineDispatcher()
    app.dependency_overrides[get_redis] = scoped_invitation_store
    monkeypatch.setattr(db, "SessionLocal", factory)
    monkeypatch.setattr(get_settings(), "email_verification", False)
    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))
    monkeypatch.setattr(get_settings(), "blob_backend", "db")
    # The ledger directory just moved: pair the shared database with it again, or
    # the restore guard reads an initialised index with no head and fails closed.
    from tests.ledger_index_cases import reindex_shared_history

    await reindex_shared_history(factory)
    peer = uuid.uuid4().int
    transport = _client_transport(client=(f"198.18.{peer % 256}.{peer // 256 % 256}", 1234))
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield client
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)
        if redis_url:
            await invitation_store.aclose()


@pytest_asyncio.fixture
async def lifecycle_client(pg_race, monkeypatch, tmp_path, mail):
    async with lifecycle_client_context(pg_race, monkeypatch, tmp_path) as client:
        yield client


async def assert_cells_current(session, family_id, cells):
    await _assert_cells_current(session, family_id, cells)
    observed = observations.get()
    if observed is not None:
        observed.readable_cells += len(cells)


@dataclass
class Account:
    token: str
    email: str
    user_id: uuid.UUID
    seed: CryptoSeed
    cells: list
    password_hash: str

    @property
    def headers(self):
        return {"Authorization": f"Bearer {self.token}"}


async def _account(client, harness) -> Account:
    email = f"lifecycle-{uuid.uuid4()}@example.com"
    response = await client.post(
        "/auth/register",
        json={
            "email": email,
            "password": PASSWORD,
            "display_name": "Synthetic owner",
            "family_name": "Synthetic lifecycle unit",
            "country": "GB",
            "acceptance": valid_acceptance(),
        },
    )
    assert response.status_code == 201, response.text
    registration = response.json()
    token = registration["access_token"]
    me = (await client.get("/me", headers={"Authorization": f"Bearer {token}"})).json()
    uid, fid = uuid.UUID(me["id"]), uuid.UUID(me["units"][0]["id"])
    async with harness.observer() as session:
        member_id = await session.scalar(
            select(FamilyMember.id).where(
                FamilyMember.family_id == fid,
                FamilyMember.user_id == uid,
            )
        )
        stored_hash = (await session.get(User, uid)).password_hash
        seed = CryptoSeed(fid, member_id, registration["recovery_code"])
        cells = await write_record(session, seed)
        await session.commit()
    return Account(token, email, uid, seed, cells, stored_hash)


class KdfCheckpoint:
    """The checkpoint runs in the same worker thread as the real Argon2 call."""

    def __init__(self, monkeypatch, phase):
        self.phase = phase
        self.entered, self.release = threading.Event(), threading.Event()
        self.materials, self.destinations = [], []
        self.thread_ids = []
        self.finished_thread_ids = []
        self.task = None
        observed = observations.get()
        if observed is not None:
            observed.checkpoints.append(self)
        module, name = (
            (recovery, "_derive_key")
            if phase == "recovery"
            else (passwords, "hash_password" if phase == "hash" else "verify_password")
        )
        original = getattr(module, name)

        def park(*args, **kwargs):
            self.thread_ids.append(threading.get_ident())
            self.entered.set()
            try:
                if not self.release.wait(20):
                    raise RuntimeError("KDF checkpoint was not released")
                return original(*args, **kwargs)
            finally:
                self.finished_thread_ids.append(threading.get_ident())

        # A1 imports the synchronous hash into auth before its admitted thread hop.
        for owner in list(sys.modules.values()):
            if owner is not None and getattr(owner, "__name__", "").startswith(MODULE_PREFIXES):
                for alias, value in list(vars(owner).items()):
                    if value is original:
                        monkeypatch.setattr(owner, alias, park)
        for method in ("prepare_recovery_wrap", "prepare_recovery_unwrap"):
            prepare = getattr(recovery, method)

            async def capture(*args, _prepare=prepare, **kwargs):
                self.destinations.append(args[0])
                material = await _prepare(*args, **kwargs)
                self.materials.append(material)
                return material

            # Departures import preparation directly; observe those aliases too.
            for module in list(sys.modules.values()):
                if module is not None and getattr(module, "__name__", "").startswith(
                    MODULE_PREFIXES
                ):
                    for name, value in list(vars(module).items()):
                        if value is prepare:
                            monkeypatch.setattr(module, name, capture)

    def start(self, operation):
        async def tagged_operation():
            token = operation_checkpoint.set(self)
            try:
                return await operation
            finally:
                operation_checkpoint.reset(token)

        return asyncio.create_task(tagged_operation())

    async def wait(self, task):
        self.task = task
        async with asyncio.timeout(20):
            while not self.entered.is_set():
                if task.done():
                    result = await task
                    pytest.fail(
                        f"operation returned before its real KDF: {getattr(result, 'status_code', type(result).__name__)}"
                    )
                await asyncio.sleep(0)
        assert all(identity != threading.get_ident() for identity in self.thread_ids)

    def assert_closed(self):
        for material in self.materials:
            assert material._closed
            keys = (
                [material.derived_key]
                if hasattr(material, "derived_key")
                else material.derived_keys.values()
            )
            assert all(not any(key) for key in keys)


@asynccontextmanager
async def _parked(task, checkpoint):
    try:
        await checkpoint.wait(task)
        yield
    finally:
        checkpoint.release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _probe(harness, checkpoint, families, rows):
    observed = observations.get()
    async with harness.observer() as session:
        for family_id in sorted(set(families) | set(checkpoint.destinations)):
            acquired = await acquire_family_crypto_lock(session, family_id)
            if observed is not None:
                observed.crypto_probes.append(acquired)
            assert acquired
        for model, row_id in rows:
            available = (
                await session.scalar(
                    select(model.id).where(model.id == row_id).with_for_update(nowait=True)
                )
                is not None
            )
            if observed is not None:
                observed.target_probes.append(available)
            assert available
        await session.rollback()


async def _change_password(session, account, new_hash):
    await acquire_family_crypto_lock(session, account.seed.family_id, blocking=True)
    user = await session.scalar(select(User).where(User.id == account.user_id).with_for_update())
    user.password_hash = new_hash
    user.token_version += 1


async def _secondary_owner(harness, account):
    # Hashes are prepared by the caller before taking its family/User locks.
    async with harness.observer() as session:
        await acquire_family_crypto_lock(session, account.seed.family_id, blocking=True)
        user = User(
            email=f"co-{uuid.uuid4()}@example.com",
            display_name="Synthetic co-owner",
            password_hash=account.password_hash,
        )
        session.add(user)
        await session.flush()
        session.add(Membership(user_id=user.id, family_id=account.seed.family_id, role=Role.owner))
        await session.commit()
        return user.id


async def _run_core(pg_race, lifecycle_client, monkeypatch, operation, change):
    account = await _account(lifecycle_client, pg_race)
    destination = account.seed.family_id if operation in {"rotation", "reissue"} else uuid.uuid4()
    member_id = uuid.uuid4()
    if operation == "provision":
        async with pg_race.observer() as session:
            session.add(Family(id=destination, name="Synthetic unkeyed unit"))
            await session.flush()
            session.add(FamilyMember(id=member_id, family_id=destination, display_name="Synthetic"))
            await session.commit()
    competitor_material = await recovery.prepare_recovery_wrap(
        destination, family_engine=pg_race.engine
    )
    checkpoint = KdfCheckpoint(monkeypatch, "recovery")
    async with AsyncSession(pg_race.engine, expire_on_commit=False) as operation_session:

        async def apply(session, prepared=None):
            if operation == "rotation":
                return await rotate_family_dek(session, destination, PRINCIPAL, prepared=prepared)
            if operation == "reissue":
                return await reissue_recovery_phrase(
                    session, destination, actor_id=str(account.user_id), prepared=prepared
                )
            if operation == "provision":
                await provision_family_key(session, destination, prepared=prepared)
                seed = CryptoSeed(destination, member_id, "")
            else:
                owner = await session.get(User, account.user_id)
                # One login = one family, so a second unit for this login comes only
                # from an internal flow; move_out is the one that provisions a keyed unit.
                family, _ = await create_unit(
                    session,
                    owner=owner,
                    name="Synthetic second unit",
                    is_personal=True,
                    self_member_name=None,
                    family_id=destination,
                    prepared=prepared,
                    purpose=UnitCreationPurpose.move_out,
                )
                new_member = FamilyMember(
                    family_id=family.id, user_id=owner.id, is_self=True, display_name="Synthetic"
                )
                session.add(new_member)
                await session.flush()
                seed = CryptoSeed(family.id, new_member.id, "")
            cells = await write_record(session, seed)
            return cells

        async def run():
            try:
                result = await apply(operation_session)
                await operation_session.commit()
                return result
            except BaseException:
                await operation_session.rollback()
                raise

        task = checkpoint.start(run())
        competitor_cells = None
        try:
            async with _parked(task, checkpoint):
                rows = [
                    (User, account.user_id),
                    (FamilyKey, (await _key_id(pg_race, account.seed.family_id))),
                ]
                if operation == "provision":
                    rows.append((Family, destination))
                await _probe(pg_race, checkpoint, [destination, account.seed.family_id], rows)
                async with pg_race.observer() as session:
                    if change == "destination_created":
                        competitor_cells = await apply(session, competitor_material)
                    elif change == "rotation":
                        await rotate_family_dek(
                            session, destination, PRINCIPAL, prepared=competitor_material
                        )
                    elif change == "reissue":
                        await reissue_recovery_phrase(
                            session,
                            destination,
                            actor_id=str(account.user_id),
                            prepared=competitor_material,
                        )
                    await session.commit()
                checkpoint.release.set()
                if change == "destination_created":
                    with pytest.raises((ValueError, IntegrityError)) as caught:
                        await asyncio.wait_for(task, 20)
                    # The failure must be a deliberate duplicate/key conflict, never a lock timeout.
                    assert type(caught.value).__name__ in {"ValueError", "IntegrityError"}
                else:
                    result = await asyncio.wait_for(task, 20)
        finally:
            competitor_material.close()
    checkpoint.assert_closed()
    async with pg_race.observer() as session:
        await assert_cells_current(session, account.seed.family_id, account.cells)
        if operation in {"rotation", "reissue"}:
            key = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == destination))
            expected_version = 1 + (operation == "rotation") + (change == "rotation")
            assert key.key_version == expected_version
        else:
            await assert_cells_current(
                session,
                destination,
                competitor_cells if change == "destination_created" else result,
            )
    observed = observations.get()
    if observed is not None:
        observed.authority_outcomes.append(
            (change == "destination_created", task.exception() is None)
        )


async def _key_id(harness, family_id):
    async with harness.observer() as session:
        return await session.scalar(select(FamilyKey.id).where(FamilyKey.family_id == family_id))


async def _run_auth(pg_race, lifecycle_client, monkeypatch, operation, change, mail):
    client = lifecycle_client
    account = await _account(client, pg_race)
    new_hash = await passwords.hash_password_async(NEW_PASSWORD)
    extra_destination = uuid.uuid4()
    extra_material = await recovery.prepare_recovery_wrap(
        extra_destination, family_engine=pg_race.engine
    )
    reissue_material = await recovery.prepare_recovery_wrap(
        account.seed.family_id, family_engine=pg_race.engine
    )
    invitation_id = subject_id = None
    offer_headers: dict[str, str] = {}
    target_email = account.email
    next_email = f"changed-{uuid.uuid4()}@example.com"
    if operation in {"graduation_password", "invite_registration_password"}:
        person = await client.post(
            f"/families/{account.seed.family_id}/members",
            headers=account.headers,
            json={"display_name": "Synthetic adult", "birth_year": 1990},
        )
        assert person.status_code == 201, person.text
        subject_id = uuid.UUID(person.json()["id"])
        target_email = f"invited-{uuid.uuid4()}@example.com"
        if operation == "graduation_password":
            invite = await client.post(
                f"/families/{account.seed.family_id}/members/{subject_id}/graduation-invite",
                headers=account.headers,
                json={"email": target_email},
            )
            route = "/auth/register-and-graduate"
        else:
            invite = await client.post(
                f"/units/{account.seed.family_id}/invitations",
                headers=account.headers,
                json={"email": target_email, "role": "member", "member_id": str(subject_id)},
            )
            route = "/auth/register-and-accept"
        assert invite.status_code == 201, invite.text
        # The opened offer travels as a handle header, never a body token.
        offer_headers = {HANDLE: await open_handle(client, "invite", invite.json()["token"])}
        body = {
            "password": PASSWORD,
            "country": "GB",
            "acceptance": valid_acceptance(),
        }
        async with pg_race.observer() as session:
            invitation_id = await session.scalar(
                select(Invitation.id).where(Invitation.email == target_email)
            )
        started = await client.post(route, headers=offer_headers, json=body)
        assert started.status_code == 202, started.text
        await mail.flush()
        route, body = (
            "/auth/invitations/verify",
            {
                "challenge_id": started.json()["challenge_id"],
                "password": PASSWORD,
                "code": mail.last_code(target_email),
            },
        )
        phase, success = "hash", 201
    elif operation == "account_recovery_password":
        route, body, phase, success = (
            "/auth/recover-account",
            {
                "email": account.email,
                "recovery_code": account.seed.phrase,
                "new_password": NEW_PASSWORD,
            },
            "hash",
            204,
        )
    elif operation == "reissue_password":
        route, body, phase, success = (
            f"/units/{account.seed.family_id}/recovery-phrase",
            {"password": PASSWORD},
            "verify",
            200,
        )
    elif operation == "change_email_password":
        route, body, phase, success = (
            "/auth/change-email",
            {"current_password": PASSWORD, "new_email": next_email},
            "verify",
            204,
        )
    else:
        route, body, phase, success = (
            "/auth/close-account",
            {"confirm": True, "password": PASSWORD},
            "verify",
            202,
        )
    if change == "membership_revoked":
        await _secondary_owner(pg_race, account)
    async with pg_race.observer() as session:
        key = await session.scalar(
            select(FamilyKey).where(FamilyKey.family_id == account.seed.family_id)
        )
        initial_wrap = (key.recovery_salt, key.recovery_wrapped_dek)
    checkpoint = KdfCheckpoint(monkeypatch, phase)
    task = checkpoint.start(
        client.post(route, headers={**account.headers, **offer_headers}, json=body)
    )
    try:
        async with _parked(task, checkpoint):
            rows = [
                (User, account.user_id),
                (Family, account.seed.family_id),
                (FamilyMember, account.seed.member_id),
            ]
            if invitation_id is not None:
                rows.extend([(Invitation, invitation_id), (FamilyMember, subject_id)])
            await _probe(pg_race, checkpoint, [account.seed.family_id], rows)
            async with pg_race.observer() as session:
                assert not await session.scalar(select(User.id).where(User.email == next_email))
                if invitation_id is not None:
                    assert not await session.scalar(
                        select(User.id).where(User.email == target_email)
                    )
                if change == "password_changed":
                    await _change_password(session, account, new_hash)
                elif change == "membership_revoked":
                    await detach_login(
                        session,
                        account.seed.family_id,
                        account.user_id,
                        actor_id="lifecycle-probe",
                        reason="orphan",
                    )
                elif change == "membership_set_changed":
                    await acquire_family_crypto_locks(
                        session, [account.seed.family_id, extra_destination]
                    )
                    owner = await session.get(User, account.user_id)
                    await create_unit(
                        session,
                        owner=owner,
                        name="Synthetic concurrently joined unit",
                        is_personal=True,
                        self_member_name=None,
                        family_id=extra_destination,
                        prepared=extra_material,
                        purpose=UnitCreationPurpose.move_out,
                    )
                elif change == "reissue":
                    await reissue_recovery_phrase(
                        session,
                        account.seed.family_id,
                        actor_id=str(account.user_id),
                        prepared=reissue_material,
                    )
                elif change in {"invitation_spent", "subject_changed"}:
                    await acquire_family_crypto_lock(session, account.seed.family_id, blocking=True)
                    if change == "invitation_spent":
                        invitation = await session.scalar(
                            select(Invitation)
                            .where(Invitation.id == invitation_id)
                            .with_for_update()
                        )
                        invitation.status = InvitationStatus.revoked
                    else:
                        subject = await session.scalar(
                            select(FamilyMember)
                            .where(FamilyMember.id == subject_id)
                            .with_for_update()
                        )
                        subject.display_name = "Synthetic renamed adult"
                await session.commit()
            checkpoint.release.set()
            response = await asyncio.wait_for(task, 20)
            if change == "unchanged":
                assert response.status_code == success, response.text
            else:
                assert response.status_code in {400, 401, 403, 404, 409}, response.text
    finally:
        extra_material.close()
        reissue_material.close()
    checkpoint.assert_closed()
    async with pg_race.observer() as session:
        user = await session.get(User, account.user_id)
        if change != "unchanged":
            assert user is not None and user.is_active
            assert user.email == account.email
            assert user.password_hash == (
                new_hash if change == "password_changed" else account.password_hash
            )
            assert not await session.scalar(
                select(ErasureRequest.id).where(ErasureRequest.target_user_id == account.user_id)
            )
            if invitation_id is not None:
                assert not await session.scalar(select(User.id).where(User.email == target_email))
                invitation = await session.get(Invitation, invitation_id)
                assert invitation.status == (
                    InvitationStatus.revoked
                    if change == "invitation_spent"
                    else InvitationStatus.pending
                )
        elif operation == "account_recovery_password":
            assert passwords.verify_password(NEW_PASSWORD, user.password_hash)
        elif operation == "change_email_password":
            assert user.email == next_email
        elif operation == "closure_password":
            assert user is None or not user.is_active
            remaining_key = await session.scalar(
                select(FamilyKey.id).where(FamilyKey.family_id == account.seed.family_id)
            )
            assert remaining_key is None
            observed = observations.get()
            if observed is not None:
                observed.expected_key_removals.append(remaining_key is None)
        else:
            assert user is not None and user.is_active
        if operation == "reissue_password":
            key = await session.scalar(
                select(FamilyKey).where(FamilyKey.family_id == account.seed.family_id)
            )
            current_wrap = (key.recovery_salt, key.recovery_wrapped_dek)
            assert (
                (current_wrap != initial_wrap)
                if change == "unchanged"
                else (current_wrap == initial_wrap)
            )
        if invitation_id is not None and change == "unchanged":
            created = await session.scalar(select(User).where(User.email == target_email))
            assert created is not None and created.is_active
            invitation = await session.get(Invitation, invitation_id)
            assert invitation.status == InvitationStatus.accepted
            destination = await session.scalar(
                select(Membership.family_id).where(Membership.user_id == created.id)
            )
            if operation == "invite_registration_password":
                assert destination == account.seed.family_id
                assert (await session.get(FamilyMember, subject_id)).user_id == created.id
            else:
                assert destination != account.seed.family_id
            async with open_family_cipher(
                session, destination, PRINCIPAL, reason="verify accepted account", for_write=False
            ):
                pass
        if operation != "closure_password" or change != "unchanged":
            await assert_cells_current(session, account.seed.family_id, account.cells)
        observed = observations.get()
        if observed is not None:
            observed.authority_outcomes.append(
                (change != "unchanged", response.status_code == success)
            )


async def _run_signup(pg_race, lifecycle_client, monkeypatch, mail, operation, change, phase):
    client = lifecycle_client
    control = await _account(client, pg_race)
    monkeypatch.setattr(get_settings(), "email_verification", True)
    email = f"signup-{uuid.uuid4()}@example.com"
    started = await client.post(
        "/auth/register",
        json={
            "email": email,
            "password": PASSWORD,
            "display_name": "Synthetic signup",
            "family_name": "Synthetic signup unit",
            "country": "GB",
            "acceptance": valid_acceptance(),
        },
    )
    assert started.status_code == 202, started.text
    await mail.flush()
    link_headers: dict[str, str] = {}
    if operation == "signup_verify":
        route, body = (
            "/auth/register/verify",
            {"email": email, "code": mail.last_code(email), "password": PASSWORD},
        )
    else:
        handle = await open_handle(client, "verify_email", mail.last_link_token(email))
        link_headers = {HANDLE: handle}
        route, body = ("/capabilities/verify_email/confirm", {"password": PASSWORD})
    async with pg_race.observer() as session:
        challenge_id = await session.scalar(
            select(EmailChallenge.id).where(EmailChallenge.email == email)
        )
    checkpoint = KdfCheckpoint(monkeypatch, phase)
    task = checkpoint.start(client.post(route, headers=link_headers, json=body))
    async with _parked(task, checkpoint):
        await _probe(
            pg_race, checkpoint, [control.seed.family_id], [(EmailChallenge, challenge_id)]
        )
        async with pg_race.observer() as session:
            assert not await session.scalar(select(User.id).where(User.email == email))
            assert not await session.scalar(
                select(Family.id).where(Family.id.in_(checkpoint.destinations))
            )
            challenge = await session.scalar(
                select(EmailChallenge).where(EmailChallenge.id == challenge_id).with_for_update()
            )
            if change == "challenge_consumed":
                from app.services import email_verification as ev

                ev.consume(challenge)
            elif change == "challenge_payload_changed":
                challenge.payload = {
                    **challenge.payload,
                    "display_name": "Synthetic replacement signup",
                }
            await session.commit()
        checkpoint.release.set()
        response = await asyncio.wait_for(task, 20)
        success = 201 if operation == "signup_verify" else 200
        assert response.status_code == (success if change == "unchanged" else 400), response.text
    checkpoint.assert_closed()
    async with pg_race.observer() as session:
        user = await session.scalar(select(User).where(User.email == email))
        challenge = await session.get(EmailChallenge, challenge_id)
        assert challenge.attempts == 0
        if change == "unchanged":
            assert user is not None and user.email_verified_at is not None
            assert challenge.consumed_at is not None and challenge.payload is None
            destination = await session.scalar(
                select(Membership.family_id).where(Membership.user_id == user.id)
            )
            assert await session.scalar(
                select(FamilyKey.id).where(FamilyKey.family_id == destination)
            )
        else:
            assert user is None
            assert not await session.scalar(
                select(Family.id).where(Family.id.in_(checkpoint.destinations))
            )
            if change == "challenge_payload_changed":
                assert challenge.consumed_at is None
                assert challenge.payload["display_name"] == "Synthetic replacement signup"
        await assert_cells_current(session, control.seed.family_id, control.cells)
        observed = observations.get()
        if observed is not None:
            observed.authority_outcomes.append((change != "unchanged", user is not None))


async def _run_departure(pg_race, lifecycle_client, monkeypatch, operation, change, mail):
    client = lifecycle_client
    account = await _account(client, pg_race)
    co_id = await _secondary_owner(pg_race, account)
    if operation == "detach_reprovision":
        # A normal co-member with no other memberships needs an empty personal unit.
        email = f"leaving-{uuid.uuid4()}@example.com"
        invite = await client.post(
            f"/units/{account.seed.family_id}/invitations",
            headers=account.headers,
            json={"email": email, "role": "member"},
        )
        assert invite.status_code == 201, invite.text
        from tests.invitation_helpers import complete_invite_signup

        accepted = await complete_invite_signup(
            client,
            mail,
            path="/auth/register-and-accept",
            body={
                "token": invite.json()["token"],
                "password": PASSWORD,
                "display_name": "Synthetic departing member",
                "country": "GB",
                "acceptance": valid_acceptance(),
            },
        )
        assert accepted.status_code == 201, accepted.text
        headers = {"Authorization": f"Bearer {accepted.json()['access_token']}"}
        me = (await client.get("/me", headers=headers)).json()
        actor_id = uuid.UUID(me["id"])
        route, body = (
            f"/families/{account.seed.family_id}/leave",
            {"password": PASSWORD, "stays": "everything"},
        )
    elif operation == "erasure_reprovision":
        actor_id, headers = account.user_id, account.headers
        route, body = (
            f"/families/{account.seed.family_id}/erase",
            {"password": PASSWORD, "confirm": "DELETE"},
        )
    else:
        actor_id, headers = account.user_id, account.headers
        route, body = (
            f"/families/{account.seed.family_id}/members/{account.seed.member_id}/move-out",
            {"create_connection": False, "retention": "full_copy", "password": PASSWORD},
        )
    competitor_material = await recovery.prepare_recovery_wrap(
        account.seed.family_id, family_engine=pg_race.engine
    )
    checkpoint = KdfCheckpoint(monkeypatch, "recovery")
    task = checkpoint.start(client.post(route, headers=headers, json=body))
    try:
        async with _parked(task, checkpoint):
            await _probe(
                pg_race,
                checkpoint,
                [account.seed.family_id],
                [
                    (User, actor_id),
                    (Family, account.seed.family_id),
                    (FamilyMember, account.seed.member_id),
                ],
            )
            async with pg_race.observer() as session:
                assert not await session.scalar(
                    select(ErasureRequest.id).where(
                        ErasureRequest.target_family_id == account.seed.family_id
                    )
                )
                assert not await session.scalar(
                    select(Family.id).where(Family.id.in_(checkpoint.destinations))
                )
                if change == "rotation":
                    await rotate_family_dek(
                        session, account.seed.family_id, PRINCIPAL, prepared=competitor_material
                    )
                elif change == "membership_revoked":
                    await detach_login(
                        session,
                        account.seed.family_id,
                        actor_id,
                        actor_id=str(co_id),
                        reason="orphan",
                    )
                await session.commit()
            checkpoint.release.set()
            response = await asyncio.wait_for(task, 20)
            if change == "membership_revoked":
                assert response.status_code in {401, 403, 404, 409}, response.text
            elif operation == "move_out" and change == "rotation" and response.status_code == 409:
                assert response.json() == {
                    "detail": "This person's history changed. Please try again."
                }
            else:
                assert response.status_code == (200 if operation == "move_out" else 202), (
                    response.text
                )
    finally:
        competitor_material.close()
    checkpoint.assert_closed()
    async with pg_race.observer() as session:
        family_ids = list(
            await session.scalars(
                select(Membership.family_id).where(Membership.user_id == actor_id)
            )
        )
        if change == "membership_revoked":
            assert not family_ids
            assert not await session.scalar(
                select(Family.id).where(Family.id.in_(checkpoint.destinations))
            )
        elif operation == "move_out" and response.status_code == 409:
            assert family_ids == [account.seed.family_id]
            assert not await session.scalar(
                select(Family.id).where(Family.id.in_(checkpoint.destinations))
            )
        else:
            assert len(family_ids) == 1 and family_ids[0] != account.seed.family_id
            async with open_family_cipher(
                session, family_ids[0], PRINCIPAL, reason="verify replacement", for_write=False
            ):
                pass
            if operation == "move_out":
                rows = list(
                    await session.scalars(
                        select(MedicalRecord).where(MedicalRecord.family_id == family_ids[0])
                    )
                )
                async with open_family_cipher(
                    session, family_ids[0], PRINCIPAL, reason="verify moved record", for_write=False
                ) as cipher:
                    assert any(
                        cipher.decrypt_str(
                            row.title_ciphertext, context=row.aad_context("title_ciphertext")
                        )
                        == "Synthetic condition"
                        for row in rows
                    )
        if operation != "erasure_reprovision" or change == "membership_revoked":
            await assert_cells_current(session, account.seed.family_id, account.cells)
        else:
            remaining_key = await session.scalar(
                select(FamilyKey.id).where(FamilyKey.family_id == account.seed.family_id)
            )
            assert remaining_key is None
            observed = observations.get()
            if observed is not None:
                observed.expected_key_removals.append(remaining_key is None)
        observed = observations.get()
        if observed is not None:
            observed.authority_outcomes.append(
                (
                    change == "membership_revoked",
                    response.status_code < 300 or bool(family_ids),
                )
            )


@pytest.mark.parametrize("operation,change", CORE_CASES)
async def test_lifecycle_recovery_kdf_has_no_crypto_or_target_lock(
    pg_race, lifecycle_client, monkeypatch, operation, change
):
    await _run_core(pg_race, lifecycle_client, monkeypatch, operation, change)


@pytest.mark.parametrize("operation,change", AUTH_CASES)
async def test_auth_password_kdf_releases_rows_and_refuses_changed_proofs(
    pg_race, lifecycle_client, monkeypatch, mail, operation, change
):
    await _run_auth(pg_race, lifecycle_client, monkeypatch, operation, change, mail)


@pytest.mark.parametrize("operation,change", SIGNUP_CASES)
@pytest.mark.parametrize("phase", ["verify", "recovery"])
async def test_signup_code_and_link_park_real_password_and_recovery_kdf(
    pg_race, lifecycle_client, monkeypatch, mail, operation, change, phase
):
    await _run_signup(pg_race, lifecycle_client, monkeypatch, mail, operation, change, phase)


@pytest.mark.parametrize("operation,change", DEPARTURE_CASES)
async def test_departure_adapters_prepare_replacements_before_locks_and_revalidate_access(
    pg_race, lifecycle_client, monkeypatch, mail, operation, change
):
    await _run_departure(pg_race, lifecycle_client, monkeypatch, operation, change, mail)
