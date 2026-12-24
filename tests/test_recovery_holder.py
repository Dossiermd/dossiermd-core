"""The family phrase recovers only the login it was shown to."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

import app.db as db
from app.config import get_settings
from app.models.family_key import FamilyKey
from tests.invitation_helpers import complete_invite_signup
from tests.test_closure import _register
from tests.test_journal_egress import _move_out
from tests.test_journal_visibility import PASSWORD, _auth, _join
from tests.test_moveout_recovery_guard import UNIFORM, _recover, _reissue


@pytest.fixture(autouse=True)
def ledger_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))


async def _owners(client, *, mail):
    holder = await _register(client, "holder@example.com")
    token = holder["access_token"]
    me = (await client.get("/me", headers=_auth(token))).json()
    family_id = me["units"][0]["id"]
    other = await _join(client, token, family_id, "other@example.com", "owner", mail=mail)
    other_id = (await client.get("/me", headers=_auth(other))).json()["id"]
    return holder, me["id"], family_id, other, other_id


async def _key(family_id):
    async with db.SessionLocal() as session:
        return await session.scalar(
            select(FamilyKey).where(FamilyKey.family_id == uuid.UUID(family_id))
        )


@pytest.mark.asyncio
async def test_co_owner_cannot_recover_with_the_holders_phrase(client, *, mail):
    holder, _, _, _, _ = await _owners(client, mail=mail)
    refused = await _recover(client, "other@example.com", holder["recovery_code"])
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == UNIFORM
    ok = await _recover(client, "holder@example.com", holder["recovery_code"])
    assert ok.status_code == 204 and ok.content == b""


async def _needed(client, token):
    return (await client.get("/me", headers=_auth(token))).json()["recovery_phrase_needed"]


@pytest.mark.asyncio
async def test_only_owners_are_told_when_nobody_holds_the_family_phrase(client, mail):
    holder, _, family_id, other, _ = await _owners(client, mail=mail)
    token = holder["access_token"]
    admin = await _join(client, token, family_id, "admin@example.com", "admin", mail=mail)
    # A normal account, and a co-owner of somebody else's phrase, are never prompted: the
    # co-owner's new phrase would void the holder's.
    for login in (token, other, admin):
        assert await _needed(client, login) == []
    left = await client.post(
        f"/families/{family_id}/leave",
        json={"password": PASSWORD, "stays": "everything"},
        headers=_auth(token),
    )
    assert left.status_code == 202, left.text
    assert await _needed(client, other) == [family_id]
    assert await _needed(client, admin) == []
    # The leaver's own fresh unit has a phrase nobody saw either.
    fresh = left.json()["new_family_id"]
    assert await _needed(client, token) == [fresh]
    await _reissue(client, other, family_id)
    await _reissue(client, token, fresh)
    assert await _needed(client, other) == await _needed(client, token) == []


@pytest.mark.asyncio
async def test_a_family_deletions_survivor_is_told_to_make_a_phrase(client, mail):
    from app.services.erasure.outbox import NOTICE_TEMPLATES

    holder = await _register(client, "deletes@example.com")
    token = holder["access_token"]
    family_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    survivor = await _join(client, token, family_id, "survives@example.com", "member", mail=mail)
    erased = await client.post(
        f"/families/{family_id}/erase",
        json={"password": PASSWORD, "confirm": "DELETE"},
        headers=_auth(token),
    )
    assert erased.status_code == 202, erased.text
    me = (await client.get("/me", headers=_auth(survivor))).json()
    assert me["recovery_phrase_needed"] == [me["units"][0]["id"]]
    assert "recovery phrase" in NOTICE_TEMPLATES["family_erased"][1]
    await _reissue(client, survivor, me["units"][0]["id"])
    assert await _needed(client, survivor) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("departure", ["removed", "departed", "demoted", "closed", "moved"])
async def test_departing_holder_is_cleared_and_remaining_owners_are_notified(
    client, mail, departure
):
    holder, holder_id, family_id, other, _ = await _owners(client, mail=mail)
    third = await _join(
        client, holder["access_token"], family_id, "third@example.com", "owner", mail=mail
    )
    await _join(
        client, holder["access_token"], family_id, "member@example.com", "member", mail=mail
    )
    await mail.flush()
    mail.sent.clear()
    path = f"/families/{family_id}/memberships/{holder_id}"
    if departure == "removed":
        response = await client.delete(path, headers=_auth(other))
        assert response.status_code == 204, response.text
    elif departure == "demoted":
        response = await client.patch(path, json={"role": "admin"}, headers=_auth(other))
        assert response.status_code == 200, response.text
    elif departure == "departed":
        response = await client.post(
            f"/families/{family_id}/leave",
            json={"password": PASSWORD, "stays": "everything"},
            headers=_auth(holder["access_token"]),
        )
        assert response.status_code == 202, response.text
        assert (await _key(response.json()["new_family_id"])).recovery_holder_user_id is None
    elif departure == "closed":
        response = await client.post(
            "/auth/close-account",
            json={"confirm": True, "password": PASSWORD},
            headers=_auth(holder["access_token"]),
        )
        assert response.status_code == 202, response.text
    else:
        people = (await client.get(f"/families/{family_id}/members", headers=_auth(other))).json()
        member_id = next(p["id"] for p in people if p["user_id"] == holder_id)
        result = await _move_out(client, holder["access_token"], family_id, member_id)
        assert (await _key(result["new_family_id"])).recovery_holder_user_id == uuid.UUID(holder_id)
        assert (
            await _recover(client, "holder@example.com", result["recovery_phrase"])
        ).status_code == 204

    assert (await _key(family_id)).recovery_holder_user_id is None
    await mail.flush()
    notices = [m for m in mail.sent if m["subject"] == "Replace your DossierMD recovery phrase"]
    assert {m["to"] for m in notices} == {"other@example.com", "third@example.com"}
    assert len(notices) == 2
    for notice in notices:
        assert (
            notice["text"]
            == "Your family's recovery phrase should be replaced — Settings → Security."
        )
        assert holder["recovery_code"] not in str(notice)
        assert family_id not in str(notice) and holder_id not in str(notice)
        assert "holder@example.com" not in str(notice)
    refused = await _recover(client, "other@example.com", holder["recovery_code"])
    assert refused.status_code == 400 and refused.json()["detail"] == UNIFORM
    # Recovery becomes available to the remaining owner after their own reissue.
    fresh = await _reissue(client, other, family_id)
    assert (await _recover(client, "other@example.com", fresh)).status_code == 204
    assert (await client.get("/me", headers=_auth(third))).status_code == 200


@pytest.mark.asyncio
async def test_owner_reissue_moves_holder_and_admin_reissue_clears_it(client, mail):
    holder, holder_id, family_id, other, other_id = await _owners(client, mail=mail)
    assert (await _key(family_id)).recovery_holder_user_id == uuid.UUID(holder_id)
    phrase = await _reissue(client, other, family_id)
    key = await _key(family_id)
    assert key.recovery_holder_user_id == uuid.UUID(other_id)
    assert not key.recovery_phrase_disclosed
    denied = await _recover(client, "holder@example.com", phrase)
    assert denied.status_code == 400 and denied.json()["detail"] == UNIFORM
    assert (await _recover(client, "other@example.com", phrase)).status_code == 204
    admin = await _join(
        client, holder["access_token"], family_id, "admin@example.com", "admin", mail=mail
    )
    await mail.flush()
    mail.sent.clear()
    phrase = await _reissue(client, admin, family_id)
    key = await _key(family_id)
    assert key.recovery_holder_user_id is None and key.recovery_phrase_disclosed
    await mail.flush()
    assert {m["to"] for m in mail.sent} == {"holder@example.com", "other@example.com"}
    for email in ("holder@example.com", "other@example.com"):
        assert (await _recover(client, email, phrase)).status_code == 400


@pytest.mark.asyncio
@pytest.mark.parametrize("framing", ["current", "legacy"])
async def test_holder_mismatch_and_wrong_phrase_do_the_same_kdf_work(
    client, monkeypatch, framing, *, mail
):
    from app.security import recovery
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    holder, holder_id, family_id, _, other_id = await _owners(client, mail=mail)
    if framing == "legacy":
        # A real legacy wrap, with a nonce that cannot be mistaken for a version byte.
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        async with db.SessionLocal() as session:
            async with open_family_cipher(
                session, uuid.UUID(family_id), Principal.worker("test"), reason="legacy fixture"
            ) as cipher:
                key = await session.scalar(select(FamilyKey))
                nonce = b"\x00" * 12
                aes = AESGCM(recovery._derive_key(holder["recovery_code"], key.recovery_salt, 1))
                key.recovery_wrapped_dek = nonce + aes.encrypt(
                    nonce, bytes(cipher._dek), recovery._aad(uuid.UUID(family_id))
                )
            await session.commit()
    calls = []
    real = recovery._derive_key

    def count(*args):
        calls.append(1)
        return real(*args)

    monkeypatch.setattr(recovery, "_derive_key", count)
    for recorded_holder, disclosed, phrase in (
        (holder_id, False, recovery.generate_recovery_code()),
        (other_id, False, holder["recovery_code"]),
        (holder_id, True, holder["recovery_code"]),
        (None, False, holder["recovery_code"]),
    ):
        async with db.SessionLocal() as session:
            key = await session.scalar(select(FamilyKey))
            key.recovery_holder_user_id = uuid.UUID(recorded_holder) if recorded_holder else None
            key.recovery_phrase_disclosed = disclosed
            await session.commit()
        calls.clear()
        refused = await _recover(client, "holder@example.com", phrase)
        assert refused.status_code == 400 and refused.json()["detail"] == UNIFORM
        assert len(calls) == (2 if framing == "current" else 1)
    for email, phrase in (
        ("unknown@example.com", holder["recovery_code"]),
        ("holder@example.com", "invalid phrase"),
    ):
        calls.clear()
        assert (await _recover(client, email, phrase)).status_code == 400
        assert len(calls) == 2


@pytest.mark.asyncio
async def test_known_account_negative_recovery_takes_no_locks(client, monkeypatch, *, mail):
    from app.api import auth as auth_api
    from app.security import locks, recovery

    await _owners(client, mail=mail)
    calls = []

    async def unexpected_lock(*args, **kwargs):
        calls.append(1)
        raise AssertionError("negative recovery acquired a lock")

    monkeypatch.setattr(auth_api, "lock_user_inbound_families", unexpected_lock)
    monkeypatch.setattr(locks, "acquire_family_crypto_lock", unexpected_lock)
    denied = await _recover(client, "holder@example.com", recovery.generate_recovery_code())
    assert denied.status_code == 400 and denied.json()["detail"] == UNIFORM
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["lookup", "http", "database"])
async def test_candidate_lock_failure_is_a_uniform_refusal(client, monkeypatch, error, *, mail):
    from fastapi import HTTPException
    from sqlalchemy.exc import OperationalError

    from app.api import auth as auth_api

    holder, holder_id, family_id, _, _ = await _owners(client, mail=mail)

    async def failed_lock(session, user_id, **kwargs):
        if error == "lookup":
            raise LookupError("departed")
        if error == "http":
            raise HTTPException(409, "changed")
        raise OperationalError("lock", {}, TimeoutError("lock timeout"))

    monkeypatch.setattr(auth_api, "lock_user_inbound_families", failed_lock)
    denied = await _recover(client, "holder@example.com", holder["recovery_code"])
    assert denied.status_code == 400 and denied.json()["detail"] == UNIFORM
    assert (await _key(family_id)).recovery_holder_user_id == uuid.UUID(holder_id)
    assert (await client.get("/me", headers=_auth(holder["access_token"]))).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "lifecycle, sent",
    [
        ("unrelated_rollback", 1),
        ("nested_rollback", 0),
        ("nested_release", 1),
        ("outer_rollback", 0),
        ("close_reuse", 0),
    ],
)
async def test_holder_notices_follow_the_clearing_transaction(client, mail, lifecycle, sent):
    from app.security.locks import acquire_family_crypto_lock
    from app.services.units import clear_recovery_holder

    _, holder_id, family_id, _, _ = await _owners(client, mail=mail)
    await mail.flush()
    mail.sent.clear()
    async with db.SessionLocal() as session:
        await acquire_family_crypto_lock(session, uuid.UUID(family_id), blocking=True)
        savepoint = None
        if lifecycle.startswith("nested_"):
            # SQLite needs a physical outer transaction before SAVEPOINT.
            from sqlalchemy import text

            if session.bind.dialect.name == "sqlite":
                await session.execute(text("BEGIN"))
            savepoint = await session.begin_nested()
        await clear_recovery_holder(session, uuid.UUID(family_id), uuid.UUID(holder_id))
        if lifecycle == "unrelated_rollback":
            savepoint = await session.begin_nested()
            await savepoint.rollback()
        elif lifecycle == "nested_rollback":
            await savepoint.rollback()
        elif lifecycle == "nested_release":
            await savepoint.commit()
        await mail.flush()
        assert mail.sent == [], "no notice may escape before the root commit"
        if lifecycle == "outer_rollback":
            await session.rollback()
        elif lifecycle == "close_reuse":
            await session.close()
        await session.commit()
        await session.commit()  # no duplicate notices on an unrelated transaction
    await mail.flush()
    assert len(mail.sent) == sent
    assert (await _key(family_id)).recovery_holder_user_id == (
        None if sent else uuid.UUID(holder_id)
    )


@pytest.mark.asyncio
async def test_removing_a_non_holder_preserves_recovery_and_sends_no_notice(client, mail):
    holder, holder_id, family_id, _, other_id = await _owners(client, mail=mail)
    await mail.flush()
    mail.sent.clear()
    removed = await client.delete(
        f"/families/{family_id}/memberships/{other_id}", headers=_auth(holder["access_token"])
    )
    assert removed.status_code == 204, removed.text
    await mail.flush()
    assert mail.sent == []
    assert (await _key(family_id)).recovery_holder_user_id == uuid.UUID(holder_id)
    assert (
        await _recover(client, "holder@example.com", holder["recovery_code"])
    ).status_code == 204


@pytest.mark.asyncio
async def test_pending_owner_cannot_recover_or_reissue(client, *, mail):
    from tests.account_acceptance import valid_acceptance

    holder = await _register(client, "holder@example.com")
    token = holder["access_token"]
    me = (await client.get("/me", headers=_auth(token))).json()
    family_id = me["units"][0]["id"]
    invite = await client.post(
        f"/units/{family_id}/invitations",
        json={"email": "pending@example.com", "role": "owner"},
        headers=_auth(token),
    )
    assert invite.status_code == 201, invite.text
    pending = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "token": invite.json()["token"],
            "password": PASSWORD,
            "country": "GB",
            "acceptance": valid_acceptance(),
            "display_name": "Pending",
        },
    )
    assert pending.status_code == 201, pending.text
    denied = await _recover(client, "pending@example.com", holder["recovery_code"])
    assert denied.status_code == 400 and denied.json()["detail"] == UNIFORM
    denied = await client.post(
        f"/units/{family_id}/recovery-phrase",
        json={"password": PASSWORD},
        headers=_auth(pending.json()["access_token"]),
    )
    assert denied.status_code == 403
    assert (await _key(family_id)).recovery_holder_user_id == uuid.UUID(me["id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["holder", "reissue"])
async def test_recovery_rechecks_holder_and_wrap_after_family_lock(
    client, monkeypatch, change, *, mail
):
    from app.api import auth as auth_api
    from app.security.boundary import reissue_recovery_phrase

    holder, holder_id, family_id, _, _ = await _owners(client, mail=mail)
    real = auth_api.lock_user_inbound_families

    async def changed_before_lock(session, user_id, **kwargs):
        async with db.SessionLocal() as other_session:
            if change == "reissue":
                await reissue_recovery_phrase(
                    other_session, uuid.UUID(family_id), actor_id=holder_id
                )
            else:
                key = await other_session.scalar(
                    select(FamilyKey).where(FamilyKey.family_id == uuid.UUID(family_id))
                )
                key.recovery_holder_user_id = None
            await other_session.commit()
        await real(session, user_id, **kwargs)

    monkeypatch.setattr(auth_api, "lock_user_inbound_families", changed_before_lock)
    denied = await _recover(client, "holder@example.com", holder["recovery_code"])
    assert denied.status_code == 400 and denied.json()["detail"] == UNIFORM
    assert (await client.get("/me", headers=_auth(holder["access_token"]))).json()[
        "id"
    ] == holder_id


@pytest.mark.asyncio
async def test_operator_rotation_does_not_assign_phrase_to_previous_holder(client, mail):
    from app.security.principal import Principal
    from tests.key_change_helpers import change_family_keys

    _, _, family_id, _, _ = await _owners(client, mail=mail)
    await mail.flush()
    mail.sent.clear()
    async with db.SessionLocal() as session:
        phrase = await change_family_keys(session, uuid.UUID(family_id), Principal.worker("cli"))
        await session.commit()
    refused = await _recover(client, "holder@example.com", phrase)
    assert refused.status_code == 400 and refused.json()["detail"] == UNIFORM
    assert (await _key(family_id)).recovery_holder_user_id is None
    await mail.flush()
    assert {m["to"] for m in mail.sent} == {"holder@example.com", "other@example.com"}


async def _membershipless(email: str) -> None:
    """POST /units creates only an account's FIRST family. Model the legitimate
    membershipless active login (e.g. after a departure) by removing its membership."""
    from sqlalchemy import delete

    from app.models.family import Membership
    from app.models.user import User

    async with db.SessionLocal() as session:
        user_id = await session.scalar(select(User.id).where(User.email == email))
        await session.execute(delete(Membership).where(Membership.user_id == user_id))
        await session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("provisioning", ["registration", "create_unit"])
async def test_provisioned_phrase_recovers_its_sole_owner(client, provisioning):
    holder = await _register(client, "personal@example.com")
    token = holder["access_token"]
    me = (await client.get("/me", headers=_auth(token))).json()
    family_id, phrase = me["units"][0]["id"], holder["recovery_code"]
    if provisioning == "create_unit":
        await _membershipless("personal@example.com")
        created = await client.post(
            "/units", json={"name": "Another unit", "password": PASSWORD}, headers=_auth(token)
        )
        assert created.status_code == 201, created.text
        family_id, phrase = created.json()["id"], created.json()["recovery_code"]
    assert (await _key(family_id)).recovery_holder_user_id == uuid.UUID(me["id"])
    assert "recovery_holder_user_id" not in str(me)  # policy metadata never reaches clients
    assert (await _recover(client, "personal@example.com", phrase)).status_code == 204


@pytest.mark.asyncio
async def test_family_erasure_does_not_assign_the_discarded_reprovisioning_phrase(client):
    holder = await _register(client, "erasing@example.com")
    token = holder["access_token"]
    family_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    erased = await client.post(
        f"/families/{family_id}/erase",
        json={"password": PASSWORD, "confirm": "DELETE"},
        headers=_auth(token),
    )
    assert erased.status_code == 202, erased.text
    key = await _key(erased.json()["new_family_id"])
    assert key.recovery_holder_user_id is None
    assert (
        await _recover(client, "erasing@example.com", holder["recovery_code"])
    ).status_code == 400


@pytest.mark.asyncio
async def test_smtp_failure_does_not_fail_holder_clear(client, mail, monkeypatch):

    _, holder_id, family_id, other, _ = await _owners(client, mail=mail)
    await mail.flush()

    class FailingSender:
        async def send(self, **kwargs):
            raise OSError("test delivery failure")

    monkeypatch.setattr("app.services.email.get_email_sender", lambda: FailingSender())
    response = await client.delete(
        f"/families/{family_id}/memberships/{holder_id}", headers=_auth(other)
    )
    assert response.status_code == 204
    await mail.flush()
    assert (await _key(family_id)).recovery_holder_user_id is None


@pytest.mark.asyncio
async def test_rotate_cli_drains_holder_notices_and_explains_recovery(
    client, mail, monkeypatch, capsys
):
    import asyncio
    import json

    from app import cli

    _, _, family_id, _, _ = await _owners(client, mail=mail)
    await mail.flush()
    sent = []
    release = asyncio.Event()
    real_drain = cli.drain_spawned_emails

    async def drain(timeout):
        assert timeout == 30
        release.set()
        await real_drain(timeout=timeout)

    class DelayedSender:
        async def send(self, **kwargs):
            await release.wait()
            sent.append(kwargs)

    monkeypatch.setattr("app.services.email.get_email_sender", lambda: DelayedSender())
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    monkeypatch.setattr(cli, "drain_spawned_emails", drain)
    capsys.readouterr()
    shown_first = []

    async def purge(_session):
        # The clean-up can be slow or be killed: the new phrase is already on the screen.
        shown_first.append(json.loads(capsys.readouterr().out)["new_recovery_phrase"])

    with monkeypatch.context() as during_purge:
        during_purge.setattr("app.security.rotation.purge_rotation_blobs", purge)
        await cli._rotate_dek(cli.build_parser().parse_args(["rotate-dek", "--family", family_id]))
    assert len(shown_first[0].split()) == 24
    assert {m["to"] for m in sent} == {"holder@example.com", "other@example.com"}
    output = capsys.readouterr()
    assert output.out == ""  # nothing after the phrase but the notice
    assert "Settings → Security" in output.err
    assert "still restores backups" in output.err

    # A terminal that closed during the rotation can't show the phrase, but the files under the
    # old key are still deleted at once.
    cleaned = []

    async def cleaned_up(session):
        cleaned.append(session)

    def closed(*_args, **_kwargs):
        raise BrokenPipeError

    monkeypatch.setattr("app.security.rotation.purge_rotation_blobs", cleaned_up)
    monkeypatch.setattr(cli, "print", closed, raising=False)
    with pytest.raises(BrokenPipeError):
        await cli._rotate_dek(cli.build_parser().parse_args(["rotate-dek", "--family", family_id]))
    assert len(cleaned) == 1


@pytest.mark.asyncio
async def test_restore_cli_explains_recovery_without_changing_json(
    client, monkeypatch, tmp_path, capsys
):
    import json

    from app import cli
    from app.security import recovery
    from app.services.erasure import ledger

    family_id = uuid.uuid4()
    backup = tmp_path / "backup.zip"
    backup.write_bytes(b"fixture")

    async def restored(*args, **limits):
        return family_id

    async def replayed(**kwargs):
        return ledger.ReapplySummary(inserted=0, families=0, persons=0, logins=0)

    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    @asynccontextmanager
    async def prepared_context():
        yield SimpleNamespace(backup=SimpleNamespace(tno_key_metadata=None), blobs={})

    async def admitted(*args):
        return prepared_context()

    monkeypatch.setattr("app.backup.runner.prepare_backup_restore", admitted)
    monkeypatch.setattr("app.backup.archive._restore_validated", restored)
    monkeypatch.setattr(ledger, "reapply_erasures", replayed)
    from app.services.erasure import restore

    async def resumed(*, summaries=None):
        # The stubbed restore wrote no marker: stand in for a verified replay.
        summaries[family_id] = await replayed()
        return 1

    async def verified(fid):
        return fid == family_id

    monkeypatch.setattr(restore, "resume_restore_replays", resumed)
    monkeypatch.setattr(cli, "_restore_verified", verified)
    await cli._restore(
        cli.build_parser().parse_args(
            ["restore", "--in", str(backup), "--recovery-code", recovery.generate_recovery_code()]
        )
    )
    output = capsys.readouterr()
    assert json.loads(output.out)["inserted"] == 0
    assert "Settings → Security" in output.err
    assert "still restores backups" in output.err


pytestmark = pytest.mark.usefixtures("host_restore_runner")


@pytest.mark.asyncio
async def test_graduate_can_reissue_after_losing_the_one_time_phrase(client, mail):
    """Lost completion guidance points at the existing password-authenticated reissue."""
    from tests.account_acceptance import valid_acceptance

    owner = await _register(client, "handover-owner@example.com")
    family_id = (await client.get("/me", headers=_auth(owner["access_token"]))).json()["units"][0][
        "id"
    ]
    person = await client.post(
        f"/families/{family_id}/members",
        headers=_auth(owner["access_token"]),
        json={"display_name": "Graduate", "relationship_label": "Child"},
    )
    assert person.status_code == 201, person.text
    invitation = await client.post(
        f"/families/{family_id}/members/{person.json()['id']}/graduation-invite",
        headers=_auth(owner["access_token"]),
        json={"email": "kid@example.com", "create_connection": False},
    )
    assert invitation.status_code == 201, invitation.text
    completed = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-graduate",
        body={
            "token": invitation.json()["token"],
            "password": PASSWORD,
            "country": "GB",
            "acceptance": valid_acceptance(),
        },
    )
    assert completed.status_code == 201, completed.text
    # Discard the one-time completion phrase and sign in normally, as the UI instructs.
    signed_in = await client.post(
        "/auth/login", json={"email": "kid@example.com", "password": PASSWORD}
    )
    assert signed_in.status_code == 200, signed_in.text
    token = signed_in.json()["access_token"]
    me = (await client.get("/me", headers=_auth(token))).json()
    graduate_family = me["units"][0]["id"]
    fresh = await _reissue(client, token, graduate_family)
    assert (await _key(graduate_family)).recovery_holder_user_id == uuid.UUID(me["id"])
    assert (await _recover(client, "kid@example.com", fresh)).status_code == 204


async def _unit_ids(client, token) -> set[str]:
    return {u["id"] for u in (await client.get("/me", headers=_auth(token))).json()["units"]}


@pytest.mark.asyncio
async def test_a_session_alone_cannot_mint_a_phrase_with_a_new_unit(client):
    """A new unit's phrase resets its holder's password, so creating one re-authenticates
    like leave. Without the password no unit, no phrase and no reset."""
    holder = await _register(client, "minting@example.com")
    token = holder["access_token"]
    await _membershipless("minting@example.com")
    before = await _unit_ids(client, token)
    for body, detail in (
        ({"name": "Sneaky"}, "current password is required"),
        ({"name": "Sneaky", "password": "not the password"}, "current password is incorrect"),
    ):
        refused = await client.post("/units", json=body, headers=_auth(token))
        assert refused.status_code == 400, refused.text
        assert refused.json()["detail"] == detail
        assert "recovery_code" not in refused.text
    assert await _unit_ids(client, token) == before
    created = await client.post(
        "/units", json={"name": "Another", "password": PASSWORD}, headers=_auth(token)
    )
    assert created.status_code == 201, created.text
    assert (
        await _recover(client, "minting@example.com", created.json()["recovery_code"])
    ).status_code == 204


@pytest.mark.asyncio
async def test_new_unit_needs_the_enrolled_factor_too(client):
    """The same password + factor rule as leave — a TOTP account must send its code."""
    from app.api import auth
    from app.models.user import User

    holder = await _register(client, "minting-totp@example.com")
    token = holder["access_token"]
    async with db.SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == "minting-totp@example.com"))
        user.totp_secret = auth.totp_lib.generate_secret()
        user.totp_enabled = True
        await session.commit()
    await _membershipless("minting-totp@example.com")
    refused = await client.post(
        "/units", json={"name": "Sneaky", "password": PASSWORD}, headers=_auth(token)
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == "two-factor code is required"


@pytest.mark.asyncio
async def test_a_new_unit_spends_its_proof_under_the_credential_lock(client, monkeypatch):
    """The proof was spent on the row create_unit locked for its
    membership insert. It is spent under the caller's credential lock, taken after the new
    family's lock, as phrase reissue and leave spend theirs."""
    from app.api import units

    calls: list[tuple] = []
    real_lock, real_recheck = units.lock_credential_user, units.recheck_reauth

    async def lock(session, user_id, **kwargs):
        calls.append(("lock", kwargs.get("token_version")))
        return await real_lock(session, user_id, **kwargs)

    async def recheck(session, user, proof, **kwargs):
        calls.append(("recheck", user.id))
        return await real_recheck(session, user, proof, **kwargs)

    monkeypatch.setattr(units, "lock_credential_user", lock)
    monkeypatch.setattr(units, "recheck_reauth", recheck)
    holder = await _register(client, "minting-lock@example.com")
    await _membershipless("minting-lock@example.com")
    created = await client.post(
        "/units",
        json={"name": "Another", "password": PASSWORD},
        headers=_auth(holder["access_token"]),
    )
    assert created.status_code == 201, created.text
    assert [call[0] for call in calls] == ["lock", "recheck"]
    assert calls[0][1] is not None  # bound to the session's token version


@pytest.mark.asyncio
async def test_a_session_alone_cannot_move_out_and_take_a_phrase(client, *, mail):
    """Self move-out returns the new family's phrase, so it needs the password too."""
    from tests.test_journal_visibility import _ctx
    from tests.test_moveout_recovery_guard import _login_member

    owner, unit_id, _ = await _ctx(client, "moveout-reauth-owner@example.com")
    moving, member_id = await _login_member(
        client, owner, unit_id, "moveout-reauth@example.com", mail=mail
    )
    path = f"/families/{unit_id}/members/{member_id}/move-out"
    refused = await client.post(path, json={"retention": "full_copy"}, headers=_auth(moving))
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == "current password is required"
    assert await _unit_ids(client, moving) == {unit_id}
    moved = await client.post(
        path, json={"retention": "full_copy", "password": PASSWORD}, headers=_auth(moving)
    )
    assert moved.status_code == 200, moved.text
    assert (
        await _recover(client, "moveout-reauth@example.com", moved.json()["recovery_phrase"])
    ).status_code == 204
