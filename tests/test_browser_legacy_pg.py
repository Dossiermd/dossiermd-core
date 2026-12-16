"""Bounded historical exchange; real-store races are explicit owner gates."""

from datetime import timedelta

import pytest
from sqlalchemy import delete, select

from app.models import AuthSession, LegacyRefreshExchange
from app.models.audit import AuditAction, AuditLog
from app.services import legacy_sessions as legacy_core
from app.services import sessions as core
from tests.browser_session_cases import browser_case
from tests.session_cases import request_id
from tests.test_sessions_pg import same_secret, secret_absent

pytestmark = [pytest.mark.pg, pytest.mark.security_foundation]


async def test_exchange_keeps_legacy_age_and_does_not_issue_json_refresh(pg_race):
    async with browser_case(pg_race, legacy=True) as c:
        issued, expires = c.core.now - timedelta(days=6), c.core.now + timedelta(days=4)
        legacy = await c.legacy_pair(issued_at=issued, expires_at=expires)
        reservation = await c.reserve()
        reply = await c.exchange(legacy, c.operation_id(21), reservation["epoch"])
        assert reply.status_code == 200
        assert reply.json()["transport"] == "browser" and "refresh_token" not in reply.json()
        chain = await c.core.read_session()
        assert chain.created_at == issued and chain.absolute_expires_at == expires
        assert (await c.core.device()).legacy_refresh_allowed is False
        before_cookie = c.client.cookies.get(c.refresh_cookie_name)
        with c.at(c.core.now + timedelta(seconds=31)):
            retry = await c.exchange(legacy, c.operation_id(21), reservation["epoch"])
        assert retry.status_code == 200 and retry.json()["session_id"] == reply.json()["session_id"]
        same_secret(c.client.cookies.get(c.refresh_cookie_name), before_cookie)
        assert (await c.core.read_session()).last_refreshed_at == chain.last_refreshed_at
        secret_absent(legacy, repr(await c.core.read_session()))


@pytest.mark.parametrize(
    "reason",
    [
        "attestation",
        "cutoff",
        "deadline",
        "post_cutoff",
        "expired",
        "type",
        "tv",
        "device",
        "user",
        "realm",
        "region",
        "opaque",
        "algorithm",
        "bool_iat",
        "future_iat",
    ],
)
async def test_legacy_refusal_never_creates_or_consumes(pg_race, reason):
    from uuid import uuid4

    import jwt

    async with browser_case(pg_race, legacy=True) as c:
        await c.reserve()
        claims = {}
        if reason == "post_cutoff":
            claims["iat"] = int((c.core.now + timedelta(seconds=1)).timestamp())
        if reason == "future_iat":
            claims["iat"] = int((c.core.now + timedelta(days=2)).timestamp())
        if reason == "bool_iat":
            claims["iat"] = True
        if reason == "expired":
            claims["exp"] = int(c.core.now.timestamp())
        if reason in ("type", "tv", "device", "user", "realm", "region"):
            claims.update({"type": {"type": "access"}.get(reason, "refresh")})
            claims.update(
                {"type": "access"}
                if reason == "type"
                else {"tv": 1}
                if reason == "tv"
                else {"did": str(uuid4())}
                if reason == "device"
                else {"sub": str(uuid4())}
                if reason == "user"
                else {"realm": "admin"}
                if reason == "realm"
                else {"iss": "https://app.us.example.org"}
            )
        token = await c.legacy_pair(**claims)
        if reason == "opaque":
            token = "dmr1.eu.user." + request_id(1)
        if reason == "algorithm":
            token = core._SecretString(
                jwt.encode(
                    {"sub": str(c.core.user_id), "type": "refresh"},
                    c.settings.jwt_secret.get_secret_value(),
                    algorithm="HS384",
                )
            )
        if reason == "attestation":
            c.settings.legacy_regional_keys_attested = False
        if reason == "cutoff":
            c.settings.legacy_issuance_cutoff = None
        if reason == "deadline":
            c.settings.legacy_refresh_until = None
        before = await c.core.device()
        reply = await c.exchange(token, c.operation_id(1))
        assert reply.status_code in (400, 401, 503)
        after = await c.core.device()
        assert before.auth_epoch == after.auth_epoch == 0 and after.legacy_refresh_allowed
        async with pg_race.observer() as session:
            assert (
                await session.scalar(
                    select(AuthSession.id).where(AuthSession.user_id == c.core.user_id)
                )
                is None
            )
            assert (
                await session.scalar(
                    select(LegacyRefreshExchange.id).where(
                        LegacyRefreshExchange.browser_context_id == c.context_id
                    )
                )
                is None
            )


@pytest.mark.parametrize("offset", [-1, 0, 1], ids=["before", "at", "after"])
async def test_legacy_deadline_enforced_without_mutation(pg_race, offset):
    async with browser_case(pg_race, legacy=True) as c:
        cutoff = c.settings.legacy_issuance_cutoff
        deadline = cutoff + timedelta(hours=1)
        c.settings.legacy_refresh_until = deadline
        assert cutoff < deadline <= cutoff + timedelta(days=30)
        legacy = await c.legacy_pair()
        await c.reserve()
        before = await c.authority_rows()
        with c.at(deadline + timedelta(seconds=offset)):
            reply = await c.exchange(legacy, c.operation_id(71))
        if offset < 0:
            assert reply.status_code == 200
            assert reply.json()["refresh_generation"] == 0
            assert (await c.core.device()).auth_epoch == 1
            assert (await c.core.device()).legacy_refresh_allowed is False
            return
        assert reply.status_code == 401
        assert reply.json()["detail"]["code"] == "invalid"
        assert reply.headers.get_list("set-cookie") == []
        same_secret(await c.authority_rows(), before)


async def test_device_less_exchange_creates_bound_device_and_deleted_sid_is_tombstoned(pg_race):
    async with browser_case(pg_race, legacy=True) as c:
        legacy = await c.legacy_pair(device=False)
        await c.reserve()
        reply = await c.exchange(legacy, c.operation_id(1))
        assert reply.status_code == 200
        row = await c.core.read_session()
        assert row.device_id and row.device_epoch == 1
        async with pg_race.observer() as session:
            await session.execute(delete(AuthSession).where(AuthSession.id == row.id))
            await session.commit()
        again = await c.exchange(legacy, c.operation_id(1))
        assert again.status_code == 401
        async with pg_race.observer() as session:
            tombstone = await session.scalar(
                select(LegacyRefreshExchange).where(
                    LegacyRefreshExchange.secret_hash == legacy_core._legacy_digest(legacy)
                )
            )
            assert tombstone.session_id is None
            assert (
                await session.scalar(
                    select(AuthSession.id).where(AuthSession.user_id == c.core.user_id)
                )
                is None
            )


async def test_legacy_retry_budget_supersession_and_reuse(pg_race):
    async with browser_case(pg_race, legacy=True) as c:
        legacy = await c.legacy_pair()
        other = await c.legacy_pair(issued_at=c.core.now - timedelta(days=2))
        await c.reserve()
        first = await c.exchange(legacy, c.operation_id(1))
        assert first.status_code == 200
        denied = await c.exchange(other, c.operation_id(2))
        assert denied.status_code == 401 and denied.json()["detail"]["code"] == "device_revoked"
        for n in range(2, 33):
            assert (await c.exchange(legacy, c.operation_id(n))).status_code == 200
        limited = await c.exchange(legacy, c.operation_id(33))
        assert limited.status_code == 429 and int(limited.headers["Retry-After"]) >= 1
        rotated = await c.post("/refresh", {"request_id": c.operation_id(40)})
        assert rotated.status_code == 200
        acknowledged = await c.exchange(legacy, c.operation_id(1))
        assert (
            acknowledged.status_code == 409
            and acknowledged.json()["detail"]["code"] == "refresh_superseded"
        )
        assert (await c.core.read_session()).revoked_at is None
        with c.at(c.core.now + timedelta(seconds=31)):
            reused = await c.exchange(legacy, c.operation_id(41))
        assert reused.status_code == 401 and reused.json()["detail"]["code"] == "revoked"
        assert (await c.core.read_session()).revoked_at is not None
        async with pg_race.observer() as session:
            audit = (
                await session.scalars(
                    select(AuditLog).where(
                        AuditLog.action == AuditAction.session_reuse,
                        # The PG lane's database is shared: only this chain's audit row.
                        AuditLog.resource == str(c.core.initial.session_id),
                    )
                )
            ).one()
            assert audit.format_version == 1
            assert audit.reason == "Action recorded."
            assert audit.resource == str(c.core.initial.session_id)


@pytest.mark.pg_race
@pytest.mark.parametrize("same_digest", [True, False])
async def test_simultaneous_exchanges_have_one_session_and_epoch(pg_race, same_digest):
    async with browser_case(pg_race, legacy=True) as c:
        await c.reserve()
        tokens = [
            await c.legacy_pair(),
            await c.legacy_pair(issued_at=c.core.now - timedelta(days=2)),
        ]
        if same_digest:
            tokens[1] = tokens[0]
        barrier = pg_race.checkpoint("exchange")
        barrier.start.set()
        pids = {}

        async def invoke(session, index):
            await session.rollback()
            return await legacy_core.exchange_legacy(
                session,
                presented=tokens[index],
                request_id=request_id(1 + index),
                realm="user",
                transport="browser",
                browser=c.core.browser,
                policy=c.core.policy,
                now=c.core.now,
            )

        async def holder():
            async with pg_race.participant("holder") as p:
                pids["holder"] = p.pid
                original = p.session.commit

                async def commit():
                    await p.session.flush()
                    await barrier.pause()
                    await original()

                p.session.commit = commit
                return await invoke(p.session, 0)

        async def waiter():
            await barrier.arrived.wait()
            async with pg_race.participant("waiter") as p:
                pids["waiter"] = p.pid
                return await invoke(p.session, 1)

        async def observer():
            import asyncio

            await barrier.arrived.wait()
            while "waiter" not in pids:
                await asyncio.sleep(0)
            assert pids["holder"] != pids["waiter"]
            await pg_race.assert_blocked(pids["waiter"], pids["holder"])
            barrier.release.set()

        a, b, _ = await pg_race.run(holder, waiter, observer)
        assert a.result is not None
        if same_digest:
            assert b.result.session_id == a.result.session_id
            same_secret(a.result.refresh_token, b.result.refresh_token)
        else:
            assert b.failure.code == "device_revoked"
        async with pg_race.observer() as session:
            rows = (
                await session.scalars(
                    select(AuthSession).where(AuthSession.user_id == c.core.user_id)
                )
            ).all()
            assert len(rows) == 1
            assert rows[0].device_epoch == 1


async def test_exchange_cookie_acknowledges_saved_operation_without_rotation(pg_race):
    async with browser_case(pg_race, legacy=True) as c:
        legacy = await c.legacy_pair()
        await c.reserve()
        first = await c.exchange(legacy, c.operation_id(91))
        assert first.status_code == 200
        reply = await c.post("/refresh", {"request_id": c.operation_id(91)})
        assert reply.status_code == 200 and reply.json()["refresh_generation"] == 0
        assert len(await c.core.credentials()) == 1


# --- The bounded historical validator and device-less cut ---------------


@pytest.mark.pg_race
async def test_prepare_device_epoch_exchanges_once(pg_race):
    async with browser_case(pg_race, legacy=True) as c:
        await c.reserve()
        device = await c.core.device()
        old_epoch = device.auth_epoch
        raw = await c.legacy_pair(de=old_epoch)
        first = await c.exchange(raw, c.operation_id(21), c.epoch)
        assert first.status_code == 200
        with c.at(c.core.now + timedelta(seconds=31)):
            retry = await c.exchange(raw, c.operation_id(21), c.epoch)
        assert retry.status_code == 200
        assert retry.json()["session_id"] == first.json()["session_id"]
        assert (await c.core.device()).auth_epoch == old_epoch + 1
        assert (await c.core.device()).legacy_refresh_allowed is False
        assert len(await c.core.credentials()) == 1


@pytest.mark.parametrize(
    "shape,code",
    [
        ("pre_realm", None),  # no realm, no regional claims, no de
        ("prepare_minted", None),  # realm, iss, av and the current de
        ("stale_epoch", "device_revoked"),
        ("bool_epoch", "invalid"),
        ("epoch_without_device", "invalid"),
        ("sid", "invalid"),
        ("foreign_audience", "invalid"),
        ("list_audience", "invalid"),
        ("issued_at_cutoff", "refresh_expired"),
    ],
)
async def test_historical_claim_shapes(pg_race, shape, code):
    async with browser_case(pg_race, legacy=True) as c:
        await c.reserve()
        epoch = (await c.core.device()).auth_epoch
        claims, omit, device = {}, (), True
        if shape == "pre_realm":
            omit = ("realm",)
        elif shape == "prepare_minted":
            claims = {
                "iss": c.settings.auth_user_issuer,
                "av": str(c.settings.auth_deployment_epoch),
                "de": epoch,
            }
        elif shape == "stale_epoch":
            claims = {"de": epoch + 1}
        elif shape == "bool_epoch":
            claims = {"de": True}
        elif shape == "epoch_without_device":
            claims, device = {"de": epoch}, False
        elif shape == "sid":
            from uuid import uuid4

            claims = {"sid": str(uuid4())}
        elif shape == "foreign_audience":
            claims = {"aud": "dossiermd:us:user"}
        elif shape == "list_audience":
            claims = {"aud": [c.settings.auth_user_audience]}
        elif shape == "issued_at_cutoff":
            claims = {"iat": int(c.settings.legacy_issuance_cutoff.timestamp())}
        raw = await c.legacy_pair(device=device, omit=omit, **claims)
        reply = await c.exchange(raw, c.operation_id(31))
        if code is None:
            assert reply.status_code == 200, reply.text
        else:
            assert reply.status_code == 401
            assert reply.json()["detail"]["code"] == code
            async with pg_race.observer() as session:
                assert (
                    await session.scalar(
                        select(AuthSession.id).where(AuthSession.user_id == c.core.user_id)
                    )
                    is None
                )


async def test_unattested_migration_means_sign_in_not_retry(pg_race):
    async with browser_case(pg_race, legacy=True) as c:
        await c.reserve()
        c.settings.legacy_regional_keys_attested = False
        reply = await c.exchange(await c.legacy_pair(), c.operation_id(41))
        # Sign-in guidance, never a 503 retry loop. A configuration
        # gap is refresh_expired, so native clients keep the vault and queue.
        assert reply.status_code == 401
        assert reply.json()["detail"]["code"] == "refresh_expired"
        assert "Retry-After" not in reply.headers


@pytest.mark.parametrize("bound", [True, False], ids=["current_epoch", "no_epoch"])
async def test_legacy_flag_gates_only_tokens_without_a_device_epoch(pg_race, bound):
    """A device re-signed-in after "sign out everywhere" keeps a
    false legacy flag, yet its token bound to the CURRENT epoch migrates. The flag only
    gates historical tokens that carry no device epoch."""
    from sqlalchemy import update

    from app.models import UserDevice

    async with browser_case(pg_race, legacy=True) as c:
        await c.reserve()
        epoch = (await c.core.device()).auth_epoch
        async with pg_race.observer() as session:
            await session.execute(
                update(UserDevice)
                .where(UserDevice.id == c.core.device_id)
                .values(legacy_refresh_allowed=False)
            )
            await session.commit()
        raw = await c.legacy_pair(**({"de": epoch} if bound else {}))
        reply = await c.exchange(raw, c.operation_id(42))
        if bound:
            assert reply.status_code == 200, reply.text
            assert (await c.core.device()).auth_epoch == epoch + 1
            return
        assert reply.status_code == 401
        assert reply.json()["detail"]["code"] == "device_revoked"
        assert (await c.core.device()).auth_epoch == epoch


async def test_device_less_cut_allows_one_chain_and_its_recorded_retry(pg_race):
    from app.models import User

    async with browser_case(pg_race, legacy=True) as c:
        first_raw = await c.legacy_pair(device=False)
        other_raw = await c.legacy_pair(device=False, issued_at=c.core.now - timedelta(days=2))
        await c.reserve()
        first = await c.exchange(first_raw, c.operation_id(51))
        assert first.status_code == 200
        async with pg_race.observer() as session:
            assert (await session.get(User, c.core.user_id)).token_version == 1
        # Unidentified history from the old version is signed out by the cut.
        other = await c.exchange(other_raw, c.operation_id(52))
        assert other.status_code == 401 and other.json()["detail"]["code"] == "revoked"
        # The recorded digest retry compares the post-cut version: no second bump.
        retry = await c.exchange(first_raw, c.operation_id(51))
        assert retry.status_code == 200
        assert retry.json()["session_id"] == first.json()["session_id"]
        async with pg_race.observer() as session:
            assert (await session.get(User, c.core.user_id)).token_version == 1
            exchange = await session.scalar(
                select(LegacyRefreshExchange).where(
                    LegacyRefreshExchange.secret_hash == legacy_core._legacy_digest(first_raw)
                )
            )
            assert exchange.token_version == 1
