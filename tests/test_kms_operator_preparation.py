"""Operator bulk work beyond one KMS window succeeds, paced with nothing held.

The OLD key service is the real kms/main.py app over an ASGI transport; its budgets run on a
clock the pacer's sleep advances, so a "minute" passes without real waiting. The pools are
scaled down (patient 1, identity 2 per minute) so a handful of rows is already several
windows — the full 5,401-family / 541-identity rehearsal on real sockets is the owner's
capacity gate.
"""

from __future__ import annotations

import base64
import secrets
import uuid

import httpx
import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.family_key import FamilyKey
from app.models.inbound_mail import InboundAddress
from app.models.integration import Integration
from app.models.user import User
from app.security import rotation
from app.security.kms import KMSBusy, LocalKMS, ServiceKMS, VaultKMS
from app.security.kms_preparation import OperatorPacer
from app.security.rotation import _family_aad, rewrap_all
from app.services.oauth_health import join_kms_credential, kms_credential_aad
from kms.budgets import Budgets
from tests.kms_cases import SERVICE_TOKEN, load_service


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def scaled_service(monkeypatch):
    clock = _Clock()
    service = load_service(monkeypatch)
    budgets = Budgets(clock=clock)
    budgets._limits["patient"] = 1
    budgets._limits["identity"] = 2
    service._BUDGETS = budgets
    master = base64.b64decode(__import__("os").environ["DM_MASTER_KEY"])
    old = ServiceKMS(url="http://kms", token=SERVICE_TOKEN)
    calls: list[str] = []

    class _Counting(httpx.ASGITransport):
        async def handle_async_request(self, request):
            calls.append(request.url.path)
            return await super().handle_async_request(request)

    transport = _Counting(app=service.app)
    monkeypatch.setattr(old, "_async_client", lambda: httpx.AsyncClient(transport=transport))
    return clock, old, LocalKMS(master), calls


async def _engine():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync: User.metadata.create_all(
                sync,
                tables=[
                    User.__table__,
                    FamilyKey.__table__,
                    InboundAddress.__table__,
                    Integration.__table__,
                ],
            )
        )
    return engine


async def _seed(session, local: LocalKMS, *, families: int, users: int):
    deks = {}
    for n in range(families):
        fid = uuid.UUID(int=n + 1)
        deks[fid] = secrets.token_bytes(32)
        session.add(
            FamilyKey(family_id=fid, wrapped_dek=local.wrap(deks[fid], aad=_family_aad(fid)))
        )
    secrets_by_user = {}
    tokens = {}
    for n in range(users):
        uid = uuid.UUID(int=1000 + n)
        secrets_by_user[uid] = b"T" * 32
        session.add(
            User(
                id=uid,
                email=f"op{n}@example.com",
                password_hash="synthetic-unused-hash",
                display_name="Synthetic",
                totp_secret=base64.b64encode(
                    local.wrap(secrets_by_user[uid], aad=f"totp:{uid}".encode())
                ).decode(),
            )
        )
        aid = uuid.UUID(int=5000 + n)
        frame = b"abcdefghjkmn".ljust(32, b"\x00")
        tokens[aid] = frame
        session.add(
            InboundAddress(
                id=aid,
                user_id=uid,
                family_id=uuid.UUID(int=1),
                token_hash=f"{n:064d}",
                token_wrapped=base64.b64encode(
                    local.wrap(frame, aad=f"inbound_address:{aid}".encode())
                ).decode(),
                slug="synthetic",
                enabled=True,
            )
        )
    await session.commit()
    return deks, secrets_by_user, tokens


@pytest.mark.asyncio
async def test_master_rewrap_can_run_again_after_it_finished(scaled_service):
    """The key service answers 400 for a wrap that is not under the old key. That never stops
    the command: what an earlier run moved is left alone, and what opens under neither key is
    counted as skipped, so a second run with a different new key is not mistaken for success."""
    clock, old, local_old, _ = scaled_service
    new = LocalKMS(secrets.token_bytes(32))
    engine = await _engine()

    async def sleep(seconds: float) -> None:
        clock.now += seconds

    async def stored(session):
        return (
            list(await session.scalars(select(FamilyKey.wrapped_dek))),
            list(await session.scalars(select(User.totp_secret))),
            list(await session.scalars(select(InboundAddress.token_wrapped))),
            list(await session.scalars(select(Integration.credentials_ciphertext))),
        )

    try:
        async with async_sessionmaker(engine)() as session:
            await _seed(session, local_old, families=1, users=2)
            connector = uuid.uuid4()
            session.add(
                Integration(
                    id=connector,
                    family_id=uuid.UUID(int=1),
                    member_id=uuid.uuid4(),
                    provider="synthetic",
                    credentials_ciphertext=join_kms_credential(
                        local_old.wrap(b"K" * 32, aad=kms_credential_aad(connector)), b"s" * 40
                    ),
                )
            )
            await session.commit()
            first = await rewrap_all(
                session, old, new, pacer=OperatorPacer(clock=clock, sleep=sleep)
            )
            await session.commit()
            assert (first["inbound_rewrapped"], first["integrations_rewrapped"]) == (2, 1)
            moved = await stored(session)

            for key, skipped in ((new, (0, 0, 0)), (LocalKMS(secrets.token_bytes(32)), (2, 2, 1))):
                # A family's own key still stops a wrong new key; these have none to stop it.
                if key is not new:
                    await session.execute(delete(FamilyKey))
                again = await rewrap_all(
                    session, old, key, pacer=OperatorPacer(clock=clock, sleep=sleep)
                )
                await session.commit()
                assert again == {
                    "families": 0,
                    "totp_rewrapped": 0,
                    "totp_skipped": skipped[0],
                    "inbound_rewrapped": 0,
                    "inbound_skipped": skipped[1],
                    "integrations_rewrapped": 0,
                    "integrations_skipped": skipped[2],
                }
                assert (await stored(session))[1:] == moved[1:]

            # A credential too short to be a wrap is skipped without asking the key service.
            row = await session.get(Integration, connector)
            row.credentials_ciphertext = join_kms_credential(b"", b"s" * 40)
            await session.commit()
            _, values, skipped_rows = await rotation._prepare_integrations(session, old, new, None)
            assert (values, skipped_rows) == ({}, 1)
            row.credentials_ciphertext = join_kms_credential(
                local_old.wrap(b"K" * 32, aad=kms_credential_aad(connector)), b"s" * 40
            )
            await session.commit()

            # Vault's own wraps are ASCII: a binary one is not its, and asking would crash.
            vault = VaultKMS(addr="https://kms.invalid", key_name="test", token="synthetic")
            assert not await rotation.opens_wrap(vault, b"\xff" * 40, aad=b"totp:x")

            # An answer that is no verdict on the wrap still stops the command.
            async def unreadable(*_args, **_kwargs):
                raise ValueError("unreadable answer")

            old.unwrap_async = unreadable
            with pytest.raises(ValueError, match="unreadable answer"):
                await rotation._prepare_integrations(session, old, new, None)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_master_rewrap_succeeds_beyond_one_window_with_nothing_held(scaled_service):
    clock, old, local_old, calls = scaled_service
    new = LocalKMS(secrets.token_bytes(32))
    engine = await _engine()
    try:
        async with async_sessionmaker(engine)() as session:
            deks, totps, tokens = await _seed(session, local_old, families=4, users=3)
            waits: list[tuple[bool, dict]] = []

            async def sleep(seconds: float) -> None:
                # Witnessed at every wait: no transaction open, no crypto lock retained.
                waits.append(
                    (session.in_transaction(), dict(session.info.get("family_crypto_locks", {})))
                )
                clock.now += seconds

            pacer = OperatorPacer(clock=clock, sleep=sleep)
            counts = await rewrap_all(session, old, new, pacer=pacer)
            apply_calls_before_commit = len(calls)
            await session.commit()
            assert len(calls) == apply_calls_before_commit  # the commit makes no KMS call
            assert counts == {
                "families": 4,
                "totp_rewrapped": 3,
                "totp_skipped": 0,
                "inbound_rewrapped": 3,
                "inbound_skipped": 0,
                "integrations_rewrapped": 0,
                "integrations_skipped": 0,
            }
            assert pacer.busy_count > 0 and pacer.waited_seconds >= 60
            assert waits and all(not open_tx and not locks for open_tx, locks in waits)
            # Exactly the operations needed plus the refused attempts: nothing replayed.
            admitted = 4 + 3 + 3
            assert len(calls) == admitted + pacer.busy_count
            for row in await session.scalars(select(FamilyKey)):
                assert (
                    new.unwrap(row.wrapped_dek, aad=_family_aad(row.family_id))
                    == deks[row.family_id]
                )
                with pytest.raises(InvalidTag):
                    local_old.unwrap(row.wrapped_dek, aad=_family_aad(row.family_id))
            for user in await session.scalars(select(User)):
                raw = base64.b64decode(user.totp_secret)
                assert new.unwrap(raw, aad=f"totp:{user.id}".encode()) == totps[user.id]
            for address in await session.scalars(select(InboundAddress)):
                raw = base64.b64decode(address.token_wrapped)
                assert (
                    new.unwrap(raw, aad=f"inbound_address:{address.id}".encode())
                    == tokens[address.id]
                )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_a_terminal_refusal_after_the_deadline_leaves_every_credential_old(scaled_service):
    clock, old, local_old, _ = scaled_service
    engine = await _engine()
    try:
        async with async_sessionmaker(engine)() as session:
            _, totps, _ = await _seed(session, local_old, families=1, users=3)
            before = {u.id: u.totp_secret for u in await session.scalars(select(User))}

            async def sleep(seconds: float) -> None:
                clock.now += seconds

            # Room for one wait at most: the third identity operation can never be admitted.
            pacer = OperatorPacer(deadline_seconds=30, clock=clock, sleep=sleep)
            with pytest.raises(KMSBusy):
                await rewrap_all(session, old, LocalKMS(secrets.token_bytes(32)), pacer=pacer)
            await session.rollback()
            after = {u.id: u.totp_secret for u in await session.scalars(select(User))}
            assert after == before
            for uid, stored in after.items():
                assert (
                    local_old.unwrap(base64.b64decode(stored), aad=f"totp:{uid}".encode())
                    == totps[uid]
                )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_a_credential_changed_after_preparation_aborts_the_whole_apply(scaled_service):
    _, old, local_old, _ = scaled_service
    engine = await _engine()
    try:
        async with async_sessionmaker(engine)() as session:
            await _seed(session, local_old, families=0, users=2)
            from app.security import rotation

            real_apply = rotation._apply_totp

            async def racing_apply(s, prepared):
                # A new enrolment lands between preparation and apply.
                user = (await s.scalars(select(User).order_by(User.id))).first()
                user.totp_pending_secret = base64.b64encode(
                    local_old.wrap(b"N" * 32, aad=f"totp:{user.id}".encode())
                ).decode()
                await s.flush()
                await real_apply(s, prepared)

            rotation._apply_totp = racing_apply
            try:
                with pytest.raises(RuntimeError, match="credential set changed"):
                    await rotation.rewrap_all_totp_secrets(
                        session, local_old, LocalKMS(secrets.token_bytes(32))
                    )
            finally:
                rotation._apply_totp = real_apply
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_the_pacer_reraises_once_the_deadline_cannot_be_met():
    now = [0.0]
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    pacer = OperatorPacer(deadline_seconds=100, clock=lambda: now[0], sleep=sleep)
    await pacer.wait(KMSBusy(60))
    with pytest.raises(KMSBusy):
        await pacer.wait(KMSBusy(60))
    assert slept == [60]


def test_cli_terminal_busy_is_one_fixed_line_and_exit_1(monkeypatch, capsys):
    from app import cli

    def busy(_args):
        raise KMSBusy(7)

    monkeypatch.setattr(cli, "_dispatch", busy)
    with pytest.raises(SystemExit) as exit_:
        cli.main(["gen-key"])
    assert exit_.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "error: key service is busy. Try again in 7 seconds.\n"
    assert cli.kms_busy_diagnostic(1) == "error: key service is busy. Try again in 1 second."


def test_rotation_wraps_the_new_key_before_touching_any_row():
    """A refusal on the new master wrap leaves nothing staged (no new blobs to orphan)."""
    import inspect

    from app.security import rotation

    source = inspect.getsource(rotation.rotate_family_dek)
    assert source.index("new_wrapped_dek = await get_kms().wrap_async") < source.index(
        "_reencrypt_model("
    )
    assert "key_row.wrapped_dek = await" not in source
