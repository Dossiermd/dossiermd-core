# ruff: noqa: F811, F401 -- pytest discovers the explicitly imported `enforced_mode` fixture.
"""A password change whose answer is lost: the same device fetches its new session once more.

Losing the answer is modelled by ignoring the change's 200 and going on with what the device
still holds: its old refresh credential and the change ID it stored before it sent the change.
The concurrent orders are in tests/test_session_enforcement_pg.py.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app import db
from app.models import AuthSession, RefreshCredential, User, UserDevice
from app.models.audit import AuditAction, AuditLog
from app.services import sessions as core
from tests.session_cases import harness_policy, request_id
from tests.test_auth_session_end import PASSWORD, _register
from tests.test_session_enforcement_http import (
    NEW_PASSWORD,
    _auth,
    _browser_signin,
    _live,
    _login,
    _native,
    _refresh,
    _roomy_store_deadline,
    _rows,
    _user,
    enforced_mode,
    handle_store,
)

CHANGE, OTHER = request_id(801), request_id(802)


async def _change(client, pair, change_id=CHANGE, *, current=PASSWORD, new=NEW_PASSWORD, **headers):
    return await client.post(
        "/auth/change-password",
        json={"current_password": current, "new_password": new, "change_id": change_id},
        headers=_auth(pair["access_token"]) | headers,
    )


async def _probe(client, raw, change_id=CHANGE, operation=850):
    return await client.post(
        "/auth/refresh",
        json={
            "refresh_token": raw,
            "request_id": request_id(operation),
            **({"change_id": change_id} if change_id else {}),
        },
    )


async def _lost(client, email):
    """A committed change whose answer never arrived: (old pair, the answer that was lost)."""
    pair = await _register(client, email, "recovery-device")
    changed = await _change(client, pair)
    assert changed.status_code == 200, changed.text
    return pair, changed.json()


def _refused(reply, code):
    assert reply.status_code == 401, reply.text
    assert reply.json()["detail"]["code"] == code
    return reply.json()


async def test_the_same_device_gets_its_new_session_again(client, enforced_mode):
    pair = await _register(client, "lost@example.com", "recovery-device")
    other = (await _login(client, "lost@example.com", "other-device")).json()
    answer = (await _change(client, pair)).json()

    # A lost answer may be lost again: the same session and credential every time.
    for operation in (850, 851):
        again = await _probe(client, pair["refresh_token"], operation=operation)
        assert again.status_code == 200, again.text
        _native(again.json())
        for same in ("session_id", "refresh_token", "refresh_generation", "session_expires_at"):
            assert again.json()[same] == answer[same]
    me = await client.get("/me", headers=_auth(again.json()["access_token"]))
    assert me.status_code == 200

    # The change still ended every other session.
    _refused(await _probe(client, other["refresh_token"]), "revoked")
    user = await _user("lost@example.com")
    assert [str(row.id) for row in await _live(user.id)] == [answer["session_id"]]
    audited = await _rows(
        AuditLog,
        AuditLog.actor_id == str(user.id),
        AuditLog.action == AuditAction.session_change_recovered,
    )
    assert len(audited) == 2


async def test_the_old_credential_alone_or_with_another_id_stays_revoked(client, enforced_mode):
    pair, _ = await _lost(client, "stolen@example.com")
    plain = _refused(await _probe(client, pair["refresh_token"], None), "revoked")
    assert _refused(await _probe(client, pair["refresh_token"], OTHER), "revoked") == plain
    stranger = await _register(client, "stranger@example.com", "stranger-device")
    # The right ID with somebody else's credential is an ordinary refresh of theirs.
    theirs = await _probe(client, stranger["refresh_token"])
    assert theirs.json()["session_id"] == stranger["session_id"]


async def test_a_lost_rotation_before_the_change_still_recovers(client, enforced_mode):
    pair = await _register(client, "two-lost@example.com", "recovery-device")
    rotated = (await _probe(client, pair["refresh_token"], None)).json()
    answer = (await _change(client, rotated)).json()
    for raw in (pair["refresh_token"], rotated["refresh_token"]):
        assert (await _probe(client, raw)).json()["refresh_token"] == answer["refresh_token"]


async def test_older_credentials_of_the_chain_do_not_recover(client, enforced_mode):
    pair = await _register(client, "ancestor@example.com", "recovery-device")
    latest = pair
    for operation in (860, 861):
        latest = (await _probe(client, latest["refresh_token"], None, operation)).json()
    assert (await _change(client, latest)).status_code == 200
    _refused(await _probe(client, pair["refresh_token"]), "revoked")


async def test_a_change_the_client_gave_up_never_commits_late(client, enforced_mode):
    pair = await _register(client, "late@example.com", "recovery-device")
    other = (await _login(client, "late@example.com", "other-device")).json()
    before = await _user("late@example.com")

    # Nothing committed yet: an ordinary rotation of the same session, which rules it out.
    probed = await _probe(client, pair["refresh_token"])
    assert probed.status_code == 200, probed.text
    assert probed.json()["session_id"] == pair["session_id"]
    late = await _change(client, pair)
    assert late.status_code == 409 and late.json()["detail"]["code"] == "change_superseded"
    after = await _user("late@example.com")
    assert (after.password_hash, after.token_version) == (before.password_hash, 0)
    assert (await client.get("/me", headers=_auth(other["access_token"]))).status_code == 200

    # A new attempt has a new ID.
    assert (await _change(client, probed.json(), OTHER)).status_code == 200


async def test_using_the_new_session_ends_recovery(client, enforced_mode):
    pair, answer = await _lost(client, "used@example.com")
    assert (await _probe(client, answer["refresh_token"], None)).status_code == 200
    _refused(await _probe(client, pair["refresh_token"], operation=852), "revoked")
    user = await _user("used@example.com")
    assert [str(row.id) for row in await _live(user.id)] == [answer["session_id"]]
    [old] = await _rows(AuthSession, AuthSession.id == core.UUID(pair["session_id"]))
    assert old.replacement_session_id is None and old.change_envelope is None


@pytest.mark.parametrize(
    "end", ["logout", "revoke_all", "second_change", "new_signin", "inactive", "device"]
)
async def test_whatever_ends_the_new_session_ends_recovery(client, enforced_mode, end):
    email = f"ended-{end.replace('_', '-')}@example.com"
    pair, answer = await _lost(client, email)
    user = await _user(email)
    if end == "logout":
        done = await client.post("/auth/logout", json={"refresh_token": answer["refresh_token"]})
    elif end == "revoke_all":
        done = await client.post("/me/devices/revoke-all", headers=_auth(answer["access_token"]))
    elif end == "second_change":
        done = await _change(client, answer, OTHER, current=NEW_PASSWORD, new=PASSWORD)
    elif end == "new_signin":
        done = await _login(client, email, "recovery-device", NEW_PASSWORD)
    elif end == "device":
        [device] = await _rows(UserDevice, UserDevice.user_id == user.id)
        elsewhere = (await _login(client, email, "other-device", NEW_PASSWORD)).json()
        done = await client.post(
            f"/me/devices/{device.id}/revoke", headers=_auth(elsewhere["access_token"])
        )
    else:
        async with db.SessionLocal() as session:
            await session.execute(update(User).where(User.id == user.id).values(is_active=False))
            await session.commit()
        done = None
    assert done is None or done.status_code in (200, 204), done.text
    refused = await _probe(client, pair["refresh_token"])
    # Never refresh_expired: that keeps a phone's offline records.
    assert refused.status_code == 401
    assert refused.json()["detail"]["code"] in ("revoked", "device_revoked")


async def _age(pair, by):
    async with db.SessionLocal() as session:
        await session.execute(
            update(AuthSession)
            .where(AuthSession.id == core.UUID(pair["session_id"]))
            .values(revoked_at=datetime.now(UTC) - by)
        )
        await session.commit()


async def test_after_a_day_the_device_signs_in_again_and_keeps_its_entries(client, enforced_mode):
    pair, answer = await _lost(client, "window@example.com")
    await _age(pair, core.CHANGE_RECOVERY - timedelta(minutes=1))
    assert (await _probe(client, pair["refresh_token"])).status_code == 200
    await _age(pair, core.CHANGE_RECOVERY)
    _refused(await _probe(client, pair["refresh_token"]), "refresh_expired")
    # Pruning then drops the sealed copy, and the answer stays the same.
    policy = core.session_policy(enforced_mode.settings, "user")
    async with db.SessionLocal() as session:
        await core.prune(session, policy=policy, now=datetime.now(UTC))
        await session.commit()
        chain = await session.get(AuthSession, core.UUID(pair["session_id"]))
        assert chain is not None and chain.change_envelope is None
    _refused(await _probe(client, pair["refresh_token"]), "refresh_expired")
    # Only the device that made the change is told so.
    _refused(await _probe(client, pair["refresh_token"], OTHER), "revoked")


async def test_the_answer_survives_pruning_until_the_new_session_goes(client, enforced_mode):
    pair, answer = await _lost(client, "pruned@example.com")
    long_ago = datetime.now(UTC) - timedelta(days=31)
    policy = core.session_policy(enforced_mode.settings, "user")
    async with db.SessionLocal() as session:
        await session.execute(
            update(AuthSession)
            .where(AuthSession.id == core.UUID(pair["session_id"]))
            .values(
                created_at=long_ago - timedelta(days=90),
                absolute_expires_at=long_ago,
                idle_expires_at=long_ago,
                revoked_at=datetime.now(UTC) - timedelta(days=32),
            )
        )
        await session.commit()
        await core.prune(session, policy=policy, now=datetime.now(UTC))
        await session.commit()
    _refused(await _probe(client, pair["refresh_token"]), "refresh_expired")
    async with db.SessionLocal() as session:
        await session.execute(
            update(AuthSession)
            .where(AuthSession.id == core.UUID(pair["session_id"]))
            .values(replacement_session_id=None)
        )
        await session.commit()
        await core.prune(session, policy=policy, now=datetime.now(UTC))
        await session.commit()
        assert await session.get(AuthSession, core.UUID(pair["session_id"])) is None


async def test_the_stored_copy_opens_only_with_its_own_id_and_sessions(client, enforced_mode):
    pair, answer = await _lost(client, "sealed@example.com")
    [old] = await _rows(AuthSession, AuthSession.id == core.UUID(pair["session_id"]))
    assert CHANGE not in (old.change_id_hash or "")
    assert answer["refresh_token"].encode() not in (old.change_envelope or b"")
    salt = core._envelope_salt(old.change_envelope)
    aad = core._change_aad(old.id, old.replacement_session_id)
    key = core._change_key(CHANGE, salt)
    assert core._open_retry(key, old.change_envelope, aad) == answer["refresh_token"]
    for wrong_key, wrong_aad in (
        (core._change_key(OTHER, salt), aad),
        (key, core._change_aad(old.replacement_session_id, old.id)),
    ):
        with pytest.raises(core.InvalidTag):
            core._open_retry(wrong_key, old.change_envelope, wrong_aad)


async def test_a_malformed_id_changes_nothing(client, enforced_mode):
    pair = await _register(client, "malformed@example.com", "recovery-device")
    assert (await _change(client, pair, "short")).status_code == 422
    assert (await _probe(client, pair["refresh_token"], "short")).status_code == 422
    assert (await _probe(client, pair["refresh_token"], None)).status_code == 200


async def test_the_opaque_change_recovers_too(client, enforced_mode, monkeypatch):
    from tests.test_tno_account_credentials import _change_password
    from tests.test_tno_account_support import register

    monkeypatch.setattr(enforced_mode.settings, "tno_mode", "enforce")
    account = await register(client, email="opaque-lost@example.com", password=PASSWORD)
    changed, _ = await _change_password(
        client,
        account,
        current=PASSWORD,
        new=NEW_PASSWORD,
        tamper=lambda body: body.update(change_id=CHANGE),
    )
    assert changed.status_code == 200, changed.text
    again = await _probe(client, account["tokens"]["refresh_token"])
    assert again.status_code == 200, again.text
    assert again.json()["refresh_token"] == changed.json()["refresh_token"]


@pytest.mark.parametrize("cookie", ["old", "new"])
async def test_a_browser_tab_recovers_with_either_cookie(
    client, enforced_mode, monkeypatch, handle_store, cookie
):
    """The browser may have stored the new cookie although the page never read the answer."""
    origin = "https://app.eu.example.org"
    monkeypatch.setattr(enforced_mode.settings, "browser_user_origins", [origin])
    email = f"tab-{cookie}@example.com"
    await _register(client, email, "phone")
    tab = await _browser_signin(client, origin)

    def with_cookie(reply):
        [refresh] = [
            c.split(";", 1)[0]
            for c in reply.headers.get_list("set-cookie")
            if c.startswith("__Host-dossier-refresh=")
        ]
        return tab | {"Cookie": f"{tab['Cookie']}; {refresh}"}

    signed_in = await client.post(
        "/auth/login",
        json={"email": email, "password": PASSWORD},
        headers=tab | {"X-Device-Id": "tab"},
    )
    assert signed_in.status_code == 200, signed_in.text
    old = with_cookie(signed_in)
    changed = await _change(client, signed_in.json(), **old)
    assert changed.status_code == 200, changed.text
    held = old if cookie == "old" else with_cookie(changed)
    again = await client.post(
        "/auth/refresh",
        json={"request_id": request_id(870), "change_id": CHANGE},
        headers=held,
    )
    assert again.status_code == 200, again.text
    assert again.json()["session_id"] == changed.json()["session_id"]
    assert "refresh_token" not in again.json()
    # The cookie it now holds keeps the session alive.
    kept = await client.post(
        "/auth/refresh", json={"request_id": request_id(871)}, headers=with_cookie(again)
    )
    assert kept.status_code == 200, kept.text
