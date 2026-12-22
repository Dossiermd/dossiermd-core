"""What only real PostgreSQL can prove about a key-service refusal.

1. A refusal raised while a request holds its family crypto lock rolls back and RELEASES the
   lock: a same-family contender (witnessed blocked by the holder's backend PID through
   ``pg_blocking_pids``) commits afterwards, another family commits meanwhile, nothing of the
   refused unit persists, and a retry succeeds — in both lock orderings.
2. Operator pacing (master rewrap) waits with NO transaction and NO advisory lock on the
   operator's backend, witnessed from an independent connection at every wait; a terminal
   refusal leaves every not-yet-committed wrap under the old key.

Only the remote refusal is injected (``tests.kms_cases.ArmedKMS`` / a refusing LocalKMS);
every lock, transaction and row is real.
"""

from __future__ import annotations

import asyncio
import base64
import secrets
import sys
import uuid

import pytest
from sqlalchemy import select, text, update

from app.models.family import Family
from app.models.family_key import FamilyKey
from app.models.user import User
from app.security import locks
from app.security.boundary import CUSTODY_TNO_V3, open_family_cipher
from app.security.kms import KMSBusy, LocalKMS, get_kms
from app.security.kms_preparation import OperatorPacer
from app.security.rotation import _family_aad, rewrap_all
from tests.crypto_write_cases import PRINCIPAL, seed_crypto_family
from tests.edition import MODULE_PREFIXES

pytestmark = [pytest.mark.pg, pytest.mark.pg_race]


async def _name(pg_race, family_id) -> str:
    async with pg_race.observer() as session:
        return await session.scalar(select(Family.name).where(Family.id == family_id))


async def _advisory_locks(pg_race, pid: int) -> int:
    async with pg_race.observer() as session:
        return await session.scalar(
            text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = :pid"),
            {"pid": pid},
        )


@pytest.mark.parametrize("first", ["refused", "contender"])
async def test_a_refusal_under_the_family_lock_releases_it_for_a_contender(
    pg_race, armed_kms, monkeypatch, first
):
    async with pg_race.observer() as setup:
        seed = await seed_crypto_family(setup)
        await setup.commit()  # one family per transaction (sorted lock order)
        other = await seed_crypto_family(setup)
        await setup.commit()
    held = pg_race.checkpoint("holder-has-lock")
    held.start.set()
    edge_seen = asyncio.Event()

    async with (
        pg_race.participant("refused") as refused,
        pg_race.participant("contender") as contender,
        pg_race.participant("other-family") as unrelated,
    ):
        holder, waiter = (refused, contender) if first == "refused" else (contender, refused)
        real_lock = locks.acquire_family_crypto_lock

        async def gate(session, family_id, **kwargs):
            got = await real_lock(session, family_id, **kwargs)
            if got and family_id == seed.family_id and session is holder.session:
                await held.pause()  # hold the lock until the test has seen the edge
            return got

        for module in list(sys.modules.values()):
            if module is not None and getattr(module, "__name__", "").startswith(MODULE_PREFIXES):
                for name, value in list(vars(module).items()):
                    if value is real_lock:
                        monkeypatch.setattr(module, name, gate)

        async def refused_unit():
            session = refused.session
            if refused is waiter:
                await held.arrived.wait()  # the holder takes the lock first
            await locks.acquire_family_crypto_lock(session, seed.family_id, blocking=True)
            await session.execute(
                update(Family).where(Family.id == seed.family_id).values(name="refused write")
            )
            armed_kms.armed = True
            try:
                async with open_family_cipher(session, seed.family_id, PRINCIPAL, reason="t"):
                    raise AssertionError("the refusal never reached the caller")
            except KMSBusy as busy:
                assert busy.retry_after_seconds == 7
                await session.rollback()  # the request's transaction owner rolls back
            finally:
                armed_kms.armed = False
            return "refused"

        async def contender_unit():
            session = contender.session
            if contender is waiter:
                await held.arrived.wait()  # the holder takes the lock first
            await locks.acquire_family_crypto_lock(session, seed.family_id, blocking=True)
            await session.execute(
                update(Family).where(Family.id == seed.family_id).values(name="contender write")
            )
            await session.commit()
            return "committed"

        async def unrelated_unit():
            # While the holder still has family A's lock, family B is unaffected.
            await edge_seen.wait()
            session = unrelated.session
            await locks.acquire_family_crypto_lock(session, other.family_id, blocking=True)
            async with open_family_cipher(session, other.family_id, PRINCIPAL, reason="t"):
                pass
            await session.execute(
                update(Family).where(Family.id == other.family_id).values(name="other write")
            )
            await session.commit()
            return "other"

        async def witness():
            await held.arrived.wait()
            await pg_race.assert_blocked(waiter.pid, holder.pid)
            edge_seen.set()
            # Family B commits while family A's holder still waits at the checkpoint.
            while await _name(pg_race, other.family_id) != "other write":
                await asyncio.sleep(0)
            held.release.set()
            return "witnessed"

        results = await pg_race.run(refused_unit, contender_unit, unrelated_unit, witness)
        assert results == ("refused", "committed", "other", "witnessed")
        assert await _advisory_locks(pg_race, refused.pid) == 0
        assert await _advisory_locks(pg_race, contender.pid) == 0

    # Only the contender's write survives; the refused unit left nothing behind.
    assert await _name(pg_race, seed.family_id) == "contender write"
    # A retry after the wait succeeds on the same family.
    async with pg_race.observer() as retry:
        await locks.acquire_family_crypto_lock(retry, seed.family_id, blocking=True)
        async with open_family_cipher(retry, seed.family_id, PRINCIPAL, reason="t"):
            pass
        await retry.execute(
            update(Family).where(Family.id == seed.family_id).values(name="retried write")
        )
        await retry.commit()
    assert await _name(pg_race, seed.family_id) == "retried write"


class _Refusing:
    """The configured LocalKMS, refusing (KMSBusy 60) every ``every``-th call, or every
    family-key call after ``permanent_after`` of them — the only thing injected. Credentials
    left by other tests on the shared lane are opened first and don't count towards it."""

    def __init__(self, inner, *, every: int = 3, max_refusals: int = 3) -> None:
        self._inner, self.every, self.calls, self.refusals = inner, every, 0, 0
        self.family_calls = 0
        self.max_refusals = max_refusals  # bounded, so a busy shared lane meets the deadline
        self.permanent_after: int | None = None

    def _gate(self, aad: bytes) -> None:
        self.calls += 1
        self.family_calls += aad.startswith(b"family:")
        if (self.permanent_after is not None and self.family_calls > self.permanent_after) or (
            self.calls % self.every == 0 and self.refusals < self.max_refusals
        ):
            self.refusals += 1
            raise KMSBusy(60)

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def unwrap_async(self, wrapped, *, aad, **kwargs):
        self._gate(aad)
        return await self._inner.unwrap_async(wrapped, aad=aad)

    async def wrap_async(self, dek, *, aad, **kwargs):
        self._gate(aad)
        return await self._inner.wrap_async(dek, aad=aad)


async def _wraps(pg_race) -> dict:
    async with pg_race.observer() as session:
        return {row.family_id: row.wrapped_dek for row in await session.scalars(select(FamilyKey))}


async def _tno_families(pg_race) -> set:
    """TNO v3 families on the shared lane: no master wrap, so the rewrap leaves them alone."""
    async with pg_race.observer() as session:
        rows = await session.scalars(
            select(FamilyKey.family_id).where(FamilyKey.custody_mode == CUSTODY_TNO_V3)
        )
        return set(rows)


async def _rewrap_back(pg_race, current: LocalKMS, original) -> None:
    """Leave the shared lane's database readable under the configured master again."""
    async with pg_race.observer() as session:
        await rewrap_all(session, current, original)
        await session.commit()


async def _witness_nothing_held(pg_race, pid: int) -> tuple[int, int]:
    async with pg_race.observer() as session:
        open_tx = await session.scalar(
            text(
                "SELECT count(*) FROM pg_stat_activity"
                " WHERE pid = :pid AND state LIKE 'idle in transaction%'"
            ),
            {"pid": pid},
        )
    return open_tx, await _advisory_locks(pg_race, pid)


async def test_master_rewrap_paces_with_no_transaction_or_lock_held(pg_race):
    async with pg_race.observer() as setup:
        seeds = []
        for _ in range(3):
            seeds.append(await seed_crypto_family(setup))
            await setup.commit()
    original = get_kms()
    old = _Refusing(original)
    new = LocalKMS(secrets.token_bytes(32))
    witnessed: list[tuple[int, int]] = []
    clock = [0.0]
    try:
        async with pg_race.participant("operator") as operator:

            async def sleep(seconds: float) -> None:
                witnessed.append(await _witness_nothing_held(pg_race, operator.pid))
                clock[0] += seconds

            pacer = OperatorPacer(clock=lambda: clock[0], sleep=sleep)
            await rewrap_all(operator.session, old, new, pacer=pacer)
            await operator.session.commit()
        assert pacer.busy_count > 0 and witnessed
        assert all(state == (0, 0) for state in witnessed)  # nothing held at ANY wait
        after = await _wraps(pg_race)
        for seed in seeds:
            assert new.unwrap(after[seed.family_id], aad=_family_aad(seed.family_id))
    finally:
        await _rewrap_back(pg_race, new, original)


async def test_a_terminal_refusal_keeps_every_uncommitted_wrap_under_the_old_key(pg_race):
    async with pg_race.observer() as setup:
        for _ in range(2):
            await seed_crypto_family(setup)
            await setup.commit()
        # Credentials are opened before any family moves, so one is always there to open.
        user_id = uuid.uuid4()
        secret = get_kms().wrap(b"totp-secret", aad=f"totp:{user_id}".encode())
        setup.add(
            User(
                id=user_id,
                email=f"{user_id}@example.com",
                display_name="Synthetic",
                totp_secret=base64.b64encode(secret).decode(),
            )
        )
        await setup.commit()
    original = get_kms()
    before = await _wraps(pg_race)
    old = _Refusing(original, every=10**9)
    old.permanent_after = 1  # the first family's old-key unwrap succeeds, then never again
    new = LocalKMS(secrets.token_bytes(32))
    clock = [0.0]

    async def sleep(seconds: float) -> None:
        clock[0] += seconds

    try:
        async with pg_race.participant("operator") as operator:
            pacer = OperatorPacer(deadline_seconds=3600, clock=lambda: clock[0], sleep=sleep)
            with pytest.raises(KMSBusy):
                await rewrap_all(operator.session, old, new, pacer=pacer)
            await operator.session.rollback()
            assert await _advisory_locks(pg_race, operator.pid) == 0
        assert clock[0] >= 3600 - 60  # it paced up to the deadline, never past it
        after = await _wraps(pg_race)
        moved = [fid for fid in after if after[fid] != before.get(fid)]
        # Families commit one at a time (resumable): exactly the one admitted family moved,
        # under the new key; every other wrap is byte-for-byte the old one.
        assert len(moved) == 1
        assert new.unwrap(after[moved[0]], aad=_family_aad(moved[0]))
        tno = await _tno_families(pg_race)
        for fid, wrapped in after.items():
            if fid != moved[0]:
                assert wrapped == before[fid]
                # A TNO v3 family left by another test has no master wrap to unwrap.
                if fid not in tno:
                    assert await original.unwrap_async(wrapped, aad=_family_aad(fid))
    finally:
        await _rewrap_back(pg_race, new, original)
