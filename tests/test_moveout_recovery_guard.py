"""A recovery phrase shown to someone else can't reset its owner's password.

Admin-run move-out of a login-owned person is refused before any phrase is disclosed.
An admin may still reissue a unit's phrase for backup restore, but it is shown to THEM,
so the key is flagged ``recovery_phrase_disclosed`` and has no recovery holder.
``/auth/recover-account`` refuses it (the same uniform 400 as a wrong phrase, for the
same KDF work) until its owner reissues the phrase, which clears the flag. This also
protects historical phrases disclosed by admin-run move-outs. A self move-out and a
graduation hand the phrase to its owner and are unaffected.

Real ASGI app over in-memory SQLite (conftest ``client``).
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

import app.db as db
from app.models.family_key import FamilyKey
from app.security import recovery as recovery_mod
from tests.account_acceptance import valid_acceptance
from tests.erasure_helpers import committed_rows
from tests.invitation_helpers import complete_invite_signup
from tests.test_journal_egress import _move_out, _only_unit, _register_and_graduate
from tests.test_journal_lifecycle import _login
from tests.test_journal_visibility import PASSWORD, _add_managed, _auth, _ctx, _join

NEW_PASSWORD = "a brand new password 1"
UNIFORM = "email and recovery phrase don't match an account"


async def test_moveout_refuses_a_source_changed_during_archive_preparation(
    client, monkeypatch, mail
):
    from app.models.record import MedicalRecord, RecordType
    from app.security.principal import Principal
    from app.services import moveout
    from app.services.records import create_record
    from tests.device_transport import open_family_cipher

    owner, unit, _ = await _ctx(client, "move-source-fence@example.com")
    _, member = await _login_member(
        client, owner, unit, "move-source-person@example.com", mail=mail
    )
    principal = Principal.worker("moveout-regression")
    async with db.SessionLocal() as session:
        record = await create_record(
            session,
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(member),
            record_type=RecordType.condition,
            title="Before preparation",
            principal=principal,
        )
        record_id = record.id
        await session.commit()
    original = moveout.prepare_portable_import

    async def prepare(*args, **kwargs):
        prepared = await original(*args, **kwargs)
        async with db.SessionLocal() as competing:
            async with open_family_cipher(
                competing, uuid.UUID(unit), principal, reason="source changed"
            ) as cipher:
                record = await competing.get(MedicalRecord, record_id)
                record.title_ciphertext = cipher.encrypt_str(
                    "Latest medical history", context=record.aad_context("title_ciphertext")
                )
            await competing.commit()
        return prepared

    monkeypatch.setattr(moveout, "prepare_portable_import", prepare)
    response = await client.post(
        f"/families/{unit}/members/{member}/move-out",
        json={"retention": "placeholder", "password": "correct horse battery staple"},
        headers=_auth(owner),
    )
    assert response.status_code == 409, response.text
    async with db.SessionLocal() as session:
        assert await session.get(MedicalRecord, record_id) is not None


async def _login_member(client, owner, unit_id, email, *, mail) -> tuple[str, str]:
    """A co-member with a login (a known password) linked to a new person here."""
    inv = await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": email, "role": "member", "name": "Grown kid"},
        headers=_auth(owner),
    )
    assert inv.status_code == 201, inv.text
    joined = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": inv.json()["token"],
            "password": PASSWORD,
            "country": "GB",
        },
    )
    assert joined.status_code == 201, joined.text
    return joined.json()["access_token"], inv.json()["member_id"]


def _recover(client, email, phrase, new_password=NEW_PASSWORD):
    return client.post(
        "/auth/recover-account",
        json={"email": email, "recovery_code": phrase, "new_password": new_password},
    )


async def _admin_reissued_phrase(client, tag: str, *, mail) -> tuple[str, str, str]:
    email = f"c5-owner-{tag}@example.com"
    owner, unit_id, _ = await _ctx(client, email)
    admin = await _join(client, owner, unit_id, f"c5-admin-{tag}@example.com", "admin", mail=mail)
    return email, unit_id, await _reissue(client, admin, unit_id)


@pytest.mark.asyncio
async def test_admin_reissued_phrase_cannot_recover_the_account(client, *, mail):
    email, unit_id, phrase = await _admin_reissued_phrase(client, "takeover", mail=mail)

    async with db.SessionLocal() as session:
        key = await session.scalar(
            select(FamilyKey).where(FamilyKey.family_id == uuid.UUID(unit_id))
        )
        assert key.recovery_holder_user_id is None and key.recovery_phrase_disclosed

    taken = await _recover(client, email, phrase)
    assert taken.status_code == 400, taken.text
    assert taken.json()["detail"] == UNIFORM

    # Nothing was reset: the owner's own password still works.
    assert await _login(client, email)


@pytest.mark.asyncio
async def test_admin_run_move_out_of_login_owned_person_discloses_nothing(
    client, monkeypatch, *, mail
):
    from app.api import units

    owner, unit_id, _ = await _ctx(client, "c5-owner-refused@example.com")
    email = "c5-moved-refused@example.com"
    moved, member_id = await _login_member(client, owner, unit_id, email, mail=mail)
    await mail.flush()
    before_mail = list(mail.sent)
    before = await committed_rows()

    def forbidden(*args, **kwargs):
        pytest.fail("login-owned move-out must refuse before archive/key preparation")

    monkeypatch.setattr(units, "prepare_move_out", forbidden)
    refused = await client.post(
        f"/families/{unit_id}/members/{member_id}/move-out",
        json={"retention": "full_copy", "password": "correct horse battery staple"},
        headers=_auth(owner),
    )
    assert refused.status_code == 409, refused.text
    assert refused.json() == {
        "detail": {
            "code": "person_has_login",
            "message": "This person has their own login. They can leave this family from "
            "Settings → Families and choose what stays.",
        }
    }
    assert await committed_rows() == before
    await mail.flush()
    assert mail.sent == before_mail
    assert await _only_unit(client, moved) == unit_id
    assert await _login(client, email)


@pytest.mark.asyncio
async def test_self_move_out_phrase_still_recovers_the_account(client, *, mail):
    """Guard: a person who moved THEMSELVES out was shown their own phrase."""
    owner, unit_id, _ = await _ctx(client, "c5-owner-self@example.com")
    email = "c5-moved-self@example.com"
    moved, member_id = await _login_member(client, owner, unit_id, email, mail=mail)
    out = await _move_out(client, moved, unit_id, member_id)

    ok = await _recover(client, email, out["recovery_phrase"])
    assert ok.status_code == 204, ok.text
    assert ok.content == b""


@pytest.mark.asyncio
async def test_reissuing_the_phrase_restores_recovery(client, *, mail):
    email, unit_id, disclosed = await _admin_reissued_phrase(client, "reissue", mail=mail)
    refused = await _recover(client, email, disclosed)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == UNIFORM

    owner = await _login(client, email)
    assert await _only_unit(client, owner) == unit_id
    reissued = await client.post(
        f"/units/{unit_id}/recovery-phrase", json={"password": PASSWORD}, headers=_auth(owner)
    )
    assert reissued.status_code == 200, reissued.text
    fresh = reissued.json()["recovery_phrase"]
    me = (await client.get("/me", headers=_auth(owner))).json()
    async with db.SessionLocal() as session:
        key = await session.scalar(
            select(FamilyKey).where(FamilyKey.family_id == uuid.UUID(unit_id))
        )
        assert not key.recovery_phrase_disclosed
        assert key.recovery_holder_user_id == uuid.UUID(me["id"])

    ok = await _recover(client, email, fresh)
    assert ok.status_code == 204, ok.text
    stale = await _recover(client, email, disclosed, "another new password 2")
    assert stale.status_code == 400, stale.text
    assert stale.json()["detail"] == UNIFORM


@pytest.mark.asyncio
async def test_graduation_phrase_recovers_the_graduate(client, *, mail):
    """Guard: a graduation hands the phrase to the graduate who just registered."""
    owner, unit_id, _ = await _ctx(client, "c5-owner-grad@example.com")
    kid = await _add_managed(client, owner, unit_id, "Grown kid")
    inv = await client.post(
        f"/families/{unit_id}/members/{kid}/graduation-invite",
        json={"email": "c5-graduate@example.com"},
        headers=_auth(owner),
    )
    assert inv.status_code == 201, inv.text
    graduated = await _register_and_graduate(client, inv.json()["token"], mail=mail)
    assert graduated.status_code == 201, graduated.text
    me = (await client.get("/me", headers=_auth(graduated.json()["access_token"]))).json()
    async with db.SessionLocal() as session:
        key = await session.scalar(
            select(FamilyKey).where(FamilyKey.family_id == uuid.UUID(me["units"][0]["id"]))
        )
        assert key.recovery_holder_user_id == uuid.UUID(me["id"])
        assert not key.recovery_phrase_disclosed

    ok = await _recover(client, "c5-graduate@example.com", graduated.json()["recovery_code"])
    assert ok.status_code == 204, ok.text


async def _reissue(client, token, unit_id) -> str:
    resp = await client.post(
        f"/units/{unit_id}/recovery-phrase", json={"password": PASSWORD}, headers=_auth(token)
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["recovery_phrase"]


@pytest.mark.asyncio
async def test_an_admins_reissued_phrase_cannot_recover_the_owner(client, *, mail):
    """An admin co-member may reissue the unit's phrase (a backup restore still needs a current
    one), but it is shown to THEM — so it must not reset the owner's password. Before, the
    reissue cleared the flag unconditionally and the admin could take over the owner."""
    owner_email = "c5-admin-reissue-owner@example.com"
    owner, unit_id, _ = await _ctx(client, owner_email)
    admin = await _join(
        client, owner, unit_id, "c5-admin-reissue-admin@example.com", "admin", mail=mail
    )

    taken = await _recover(client, owner_email, await _reissue(client, admin, unit_id))
    assert taken.status_code == 400, taken.text
    assert taken.json()["detail"] == UNIFORM
    assert await _login(client, owner_email)  # nothing was reset

    # Guard: the owner's own reissue is trusted again.
    ok = await _recover(client, owner_email, await _reissue(client, owner, unit_id))
    assert ok.status_code == 204, ok.text


@pytest.mark.asyncio
@pytest.mark.parametrize("owned", ["disclosed_family_only", "plus_an_unflagged_unit"])
async def test_a_disclosed_phrase_costs_the_same_kdf_work_as_a_wrong_one(
    client, monkeypatch, owned, *, mail
):
    """Count actual Argon2 derivations, including the current-wrap legacy fallback.
    Disclosed and wrong phrases spend the same work for each owned family."""
    email, _unit_id, phrase = await _admin_reissued_phrase(client, f"kdf-{owned}", mail=mail)
    families = 1
    if owned == "plus_an_unflagged_unit":
        from tests.quota_cases import legacy_second_family

        await legacy_second_family(
            client, await _login(client, email), "Second unit", with_self=False
        )
        families = 2

    calls = 0
    real = recovery_mod._derive_key

    def counting(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(recovery_mod, "_derive_key", counting)

    async def kdf_runs(phrase: str) -> int:
        nonlocal calls
        calls = 0
        resp = await _recover(client, email, phrase)
        assert resp.status_code == 400, resp.text
        assert resp.json()["detail"] == UNIFORM
        return calls

    wrong = await kdf_runs(recovery_mod.generate_recovery_code())
    disclosed = await kdf_runs(phrase)
    assert wrong == 2 * families, f"a wrong phrase ran {wrong} KDFs for {families} owned families"
    assert disclosed == 2 * families, f"the disclosed phrase ran {disclosed} KDFs for {families}"
