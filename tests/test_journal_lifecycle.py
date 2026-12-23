"""Journal authorship across the login lifecycle.

A person's journal belongs to the LOGIN that wrote it (``FamilyMember.journal_author_user_id``,
stamped on the first link and never cleared by a detach). While that login is still the
person's login the rules apply unchanged; once it is detached — membership removal,
move-out, account close + removal, the account row deleted — the journal is SEALED: nobody
in the family may read, write, re-share or export it, and no other login may be linked to the
person while it holds entries (409 ``person_reserved``). Rejoining with the same account
restores it. Every claim path forces visibility back to private.

Unless a test says otherwise the author writes a marker entry BEFORE the detach: a journal
with NO entries protects nothing and is released back to caregivers on detach
(``release_unused_journal``), so every "stays sealed" case needs at least one entry.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import delete, func, select

from app.api import units as units_api
from tests.account_acceptance import valid_acceptance
from tests.claim_helpers import authorize_claim
from tests.invitation_helpers import complete_invite_accept, complete_invite_signup
from tests.recent_auth_cases import proof_headers
from tests.test_journal_visibility import (
    PASSWORD,
    _add_managed,
    _archive_bytes,
    _auth,
    _ctx,
    _join,
    _read,
    _set_visibility,
    _write,
    _zip_contains,
)

MARKER = "SEALEDDIARYMARKER"


async def _no_advisory_mail(**_kwargs):
    return None


async def _me_id(client, token) -> str:
    resp = await client.get("/me", headers=_auth(token))
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


async def _remove(client, owner_token, unit_id, user_id) -> None:
    resp = await client.delete(
        f"/families/{unit_id}/memberships/{user_id}", headers=_auth(owner_token)
    )
    assert resp.status_code == 204, resp.text


async def _login(client, email) -> str:
    resp = await client.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


async def _member(client, token, unit_id, member_id) -> dict:
    resp = await client.get(f"/families/{unit_id}/members", headers=_auth(token))
    assert resp.status_code == 200, resp.text
    return next(m for m in resp.json() if m["id"] == member_id)


async def _claim_self(client, token, unit_id, member_id, *, owner, mail):
    grant = await authorize_claim(
        client, mail, token, unit_id, member_id, issuer=owner, adult_year=1990
    )
    return await client.post(
        f"/families/{unit_id}/members/{member_id}/claim-self",
        headers=_auth(token),
        json={"grant_token": grant["token"]},
    )


async def _invite(client, owner_token, unit_id, email, *, member_id=None, name=None) -> dict:
    body: dict = {"email": email, "role": "member"}
    if member_id is not None:
        body["member_id"] = member_id
    if name is not None:
        body["name"] = name
    resp = await client.post(f"/units/{unit_id}/invitations", json=body, headers=_auth(owner_token))
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _register_and_accept(client, token, *, mail):
    return await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": token,
            "password": PASSWORD,
            "display_name": "Joiner",
            "country": "GB",
        },
    )


async def _author_with_marker(client, owner, unit_id, mode, email="author@example.com", *, mail):
    """The author reaches a person in the owner's unit and writes a marker.

    ``named_invite``: an invite naming a new person, claimed on accept (the audit's repro).
    ``nameless_invite_then_claim_self``: a plain invite, then claim-self onto a managed
    person — the reproduced exploit path. ``self_move_out``: as named_invite; the detach is
    the author moving THEMSELVES out. Returns (author_token, author_user_id, member_id,
    entry_id)."""
    if mode == "nameless_invite_then_claim_self":
        member_id = await _add_managed(client, owner, unit_id, "Spouse")
        author = await _join(client, owner, unit_id, email, "member", mail=mail)
        claimed = await _claim_self(client, author, unit_id, member_id, owner=owner, mail=mail)
        assert claimed.status_code == 200, claimed.text
    else:
        inv = await _invite(client, owner, unit_id, email, name="Spouse")
        member_id = inv["member_id"]
        resp = await _register_and_accept(client, inv["token"], mail=mail)
        assert resp.status_code == 201, resp.text
        author = resp.json()["access_token"]
    entry = await _write(client, author, unit_id, member_id, MARKER)
    return author, await _me_id(client, author), member_id, entry["id"]


async def _detach(client, owner, unit_id, mode, author, author_uid, member_id) -> None:
    if mode == "self_move_out":
        resp = await client.post(
            f"/families/{unit_id}/members/{member_id}/move-out",
            json={"retention": "full_copy", "password": "correct horse battery staple"},
            headers=_auth(author),
        )
        assert resp.status_code == 200, resp.text
    else:
        await _remove(client, owner, unit_id, author_uid)


async def _assert_closed(client, token, unit_id, member_id, entry_id) -> None:
    """GET / PUT / DELETE-entry / PATCH-visibility are all refused, and nothing leaks."""
    got = await _read(client, token, unit_id, member_id)
    assert got.status_code == 403, got.text
    assert MARKER not in got.text
    put = await client.put(
        f"/families/{unit_id}/journal-entries",
        json={
            "member_id": member_id,
            "entry_date": datetime.date.today().isoformat(),
            "text": "overwritten by someone else",
        },
        headers=_auth(token),
    )
    assert put.status_code == 403, put.text
    deleted = await client.delete(
        f"/families/{unit_id}/journal-entries/{entry_id}",
        params={"expected_updated_at": "2026-01-01T00:00:00Z"},
        headers=_auth(token),
    )
    assert deleted.status_code == 403, deleted.text
    patched = await _set_visibility(client, token, unit_id, member_id, "family")
    assert patched.status_code == 403, patched.text


# ------------------------------------------------------------------------ authorship


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode", ["named_invite", "nameless_invite_then_claim_self", "self_move_out"]
)
async def test_removing_a_login_keeps_their_private_journal_closed(client, mode, *, mail):
    owner, unit_id, _ = await _ctx(client, "life-owner@example.com")
    admin = await _join(client, owner, unit_id, "life-admin@example.com", "admin", mail=mail)
    author, author_uid, member_id, entry_id = await _author_with_marker(
        client, owner, unit_id, mode, mail=mail
    )
    assert (await _read(client, owner, unit_id, member_id)).status_code == 403

    await _detach(client, owner, unit_id, mode, author, author_uid, member_id)

    await _assert_closed(client, owner, unit_id, member_id, entry_id)
    me = (await client.get("/me", headers=_auth(admin))).json()
    assert me["units"][0]["role"] == "admin"
    assert me["units"][0]["pending_role"] is None
    await _assert_closed(client, admin, unit_id, member_id, entry_id)


@pytest.mark.asyncio
async def test_removed_authors_journal_is_not_in_the_owners_archive(client, *, mail):
    owner, unit_id, _ = await _ctx(client, "life-arch@example.com")
    _author, author_uid, _member_id, _ = await _author_with_marker(
        client, owner, unit_id, "named_invite", mail=mail
    )
    await _remove(client, owner, unit_id, author_uid)

    blob = await _archive_bytes(client, owner, unit_id)
    assert not _zip_contains(blob, MARKER), "a removed author's private diary rode the archive"


@pytest.mark.asyncio
async def test_removing_a_login_lapses_their_family_sharing(client, *, mail):
    """Sharing is a live, revocable consent: once the author can no longer revoke it (they
    are not a member any more), the grant must not outlive them."""
    owner, unit_id, _ = await _ctx(client, "life-share@example.com")
    reader = await _join(client, owner, unit_id, "life-reader@example.com", "member", mail=mail)
    author, author_uid, member_id, _ = await _author_with_marker(
        client, owner, unit_id, "named_invite", mail=mail
    )
    assert (await _set_visibility(client, author, unit_id, member_id, "family")).status_code == 200
    assert (await _read(client, reader, unit_id, member_id)).status_code == 200

    await _remove(client, owner, unit_id, author_uid)

    after = await _read(client, reader, unit_id, member_id)
    assert after.status_code == 403, after.text
    assert MARKER not in after.text


@pytest.mark.asyncio
async def test_members_list_flags_a_sealed_journal(client, *, mail):
    """The flag the clients render must agree with what the server enforces.

    The flag alone is derived by the model (``FamilyMember.journal_sealed``) and so flips
    without this change; the end-to-end point here is that removal through the API flips it
    AND that access follows it — a journal flagged sealed that the owner can still open is
    exactly the leak, so the access assertions are what fail before the fix."""
    owner, unit_id, _ = await _ctx(client, "life-flag@example.com")
    author, author_uid, member_id, _ = await _author_with_marker(
        client, owner, unit_id, "named_invite", mail=mail
    )
    before = await _member(client, owner, unit_id, member_id)
    assert before["journal_sealed"] is False
    assert (await _read(client, author, unit_id, member_id)).status_code == 200

    await _remove(client, owner, unit_id, author_uid)

    after = await _member(client, owner, unit_id, member_id)
    assert after["journal_sealed"] is True
    assert "journal_author_user_id" not in after
    assert author_uid not in str(after)
    sealed = await _read(client, owner, unit_id, member_id)
    assert sealed.status_code == 403, "journal_sealed is true but the owner can still open it"
    assert MARKER not in sealed.text


# -------------------------------------------------------------------- rejoin (guards)


@pytest.mark.asyncio
async def test_rejoining_with_the_same_account_restores_the_authors_journal(client, *, mail):
    """Guard: sealing must not lock the author out of their own diary for good."""
    owner, unit_id, _ = await _ctx(client, "life-rejoin@example.com")
    _author, author_uid, member_id, _ = await _author_with_marker(
        client, owner, unit_id, "named_invite", email="rejoin-author@example.com", mail=mail
    )
    await _remove(client, owner, unit_id, author_uid)

    # The first invite, its proof, this re-invite and its accept proof would be four invitation mails
    # to one address inside an hour; the recipient budget (3/hour) then suppresses the accept proof.
    # Skip only this advisory invite mail; both inbox proofs stay real.
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(units_api, "_send_invite_email", _no_advisory_mail)
        inv = await _invite(
            client, owner, unit_id, "rejoin-author@example.com", member_id=member_id
        )
    author = await _login(client, "rejoin-author@example.com")
    accepted = await complete_invite_accept(
        client, mail, body={"token": inv["token"]}, headers=_auth(author)
    )
    assert accepted.status_code == 200, accepted.text

    mine = await _read(client, author, unit_id, member_id)
    assert mine.status_code == 200, mine.text
    assert mine.json()[0]["text"] == MARKER
    me = await _member(client, author, unit_id, member_id)
    assert me["journal_visibility"] == "private"
    assert me["journal_sealed"] is False
    assert (await _read(client, owner, unit_id, member_id)).status_code == 403


@pytest.mark.asyncio
async def test_rejoin_via_claim_self_restores_the_author(client, *, mail):
    """Guard: the claim-self path honours the same author."""
    owner, unit_id, _ = await _ctx(client, "life-rejoin2@example.com")
    _author, author_uid, member_id, _ = await _author_with_marker(
        client,
        owner,
        unit_id,
        "nameless_invite_then_claim_self",
        email="rejoin2@example.com",
        mail=mail,
    )
    await _remove(client, owner, unit_id, author_uid)

    with pytest.MonkeyPatch.context() as mp:  # the recipient budget, as in the test above
        mp.setattr(units_api, "_send_invite_email", _no_advisory_mail)
        inv = await _invite(client, owner, unit_id, "rejoin2@example.com")
    author = await _login(client, "rejoin2@example.com")
    accepted = await complete_invite_accept(
        client, mail, body={"token": inv["token"]}, headers=_auth(author)
    )
    assert accepted.status_code == 200, accepted.text
    claimed = await _claim_self(client, author, unit_id, member_id, owner=owner, mail=mail)
    assert claimed.status_code == 200, claimed.text

    mine = await _read(client, author, unit_id, member_id)
    assert mine.status_code == 200, mine.text
    assert mine.json()[0]["text"] == MARKER


# -------------------------------------------------------------- claim guard


@pytest.mark.asyncio
async def test_a_pending_claim_invite_cannot_deliver_a_sealed_journal(client, *, mail):
    """An invite minted while the person was still unclaimed must not hand a diary written
    since by a different login to whoever redeems it — and a refused register-and-accept
    leaves nothing behind."""
    import app.db as _db
    from app.models.family import Invitation, InvitationStatus, Membership
    from app.models.user import User

    owner, unit_id, _ = await _ctx(client, "life-pending@example.com")
    member_id = await _add_managed(client, owner, unit_id, "Spouse")
    stale = await _invite(client, owner, unit_id, "alt@example.com", member_id=member_id)

    author = await _join(client, owner, unit_id, "pending-author@example.com", "member", mail=mail)
    assert (
        await _claim_self(client, author, unit_id, member_id, owner=owner, mail=mail)
    ).status_code == 200
    await _write(client, author, unit_id, member_id, MARKER)
    author_uid = await _me_id(client, author)
    await _remove(client, owner, unit_id, author_uid)

    async with _db.SessionLocal() as session:
        memberships_before = (
            await session.execute(
                select(func.count())
                .select_from(Membership)
                .where(Membership.family_id == uuid.UUID(unit_id))
            )
        ).scalar_one()

    refused = await _register_and_accept(client, stale["token"], mail=mail)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"].startswith("person_reserved")
    assert "pending-author@example.com" not in refused.text
    assert author_uid not in refused.text

    async with _db.SessionLocal() as session:
        assert (
            await session.execute(select(User).where(User.email == "alt@example.com"))
        ).scalar_one_or_none() is None, "a refused register-and-accept created an account"
        memberships_after = (
            await session.execute(
                select(func.count())
                .select_from(Membership)
                .where(Membership.family_id == uuid.UUID(unit_id))
            )
        ).scalar_one()
        assert memberships_after == memberships_before
        invitation = await session.get(Invitation, uuid.UUID(stale["id"]))
        assert invitation is not None and invitation.status == InvitationStatus.pending
    login = await client.post(
        "/auth/login", json={"email": "alt@example.com", "password": PASSWORD}
    )
    assert login.status_code == 401, login.text
    assert (await _read(client, owner, unit_id, member_id)).status_code == 403


@pytest.mark.asyncio
async def test_claim_self_cannot_take_over_a_sealed_journal(client, *, mail):
    owner, unit_id, _ = await _ctx(client, "life-takeover@example.com")
    _author, author_uid, member_id, _ = await _author_with_marker(
        client, owner, unit_id, "named_invite", mail=mail
    )
    other = await _join(client, owner, unit_id, "takeover@example.com", "member", mail=mail)
    await _remove(client, owner, unit_id, author_uid)

    from tests.claim_helpers import verify_current_login

    await verify_current_login(client, mail, owner)
    await client.patch(
        f"/families/{unit_id}/members/{member_id}", headers=_auth(owner), json={"birth_year": 1990}
    )
    refused = await client.post(
        f"/families/{unit_id}/members/{member_id}/claim-grants",
        headers=_auth(owner),
        json={"claimant_user_id": await _me_id(client, other), "current_password": PASSWORD},
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"].startswith("person_reserved")
    assert author_uid not in refused.text

    assert (await _read(client, other, unit_id, member_id)).status_code == 403
    assert (await _read(client, owner, unit_id, member_id)).status_code == 403


@pytest.mark.asyncio
async def test_a_person_without_a_journal_can_be_linked_to_a_new_account(client, *, mail):
    """Guard: sealing an EMPTY journal would protect nothing, so the person stays claimable."""
    owner, unit_id, _ = await _ctx(client, "life-empty@example.com")
    inv = await _invite(client, owner, unit_id, "empty-author@example.com", name="Spouse")
    member_id = inv["member_id"]
    resp = await _register_and_accept(client, inv["token"], mail=mail)
    assert resp.status_code == 201, resp.text
    author_uid = await _me_id(client, resp.json()["access_token"])
    other = await _join(client, owner, unit_id, "empty-next@example.com", "member", mail=mail)
    await _remove(client, owner, unit_id, author_uid)

    claimed = await _claim_self(client, other, unit_id, member_id, owner=owner, mail=mail)
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["journal_sealed"] is False
    await _write(client, other, unit_id, member_id, "a fresh start")
    assert (await _read(client, other, unit_id, member_id)).status_code == 200


# ------------------------------------------------------------- other detach paths


@pytest.mark.asyncio
async def test_closing_an_account_keeps_the_journal_sealed(client, *, mail):
    owner, unit_id, _ = await _ctx(client, "life-close@example.com")
    author, author_uid, member_id, entry_id = await _author_with_marker(
        client, owner, unit_id, "named_invite", mail=mail
    )
    closed = await client.post(
        "/auth/close-account",
        json={"confirm": True, "password": "correct horse battery staple"},
        headers=_auth(author),
    )
    assert closed.status_code == 202, closed.text
    removed = await client.delete(
        f"/families/{unit_id}/memberships/{author_uid}", headers=_auth(owner)
    )
    assert removed.status_code == 404, removed.text  # closure already detached the login

    await _assert_closed(client, owner, unit_id, member_id, entry_id)


@pytest.mark.asyncio
async def test_deleting_the_authors_account_keeps_the_journal_sealed(client, *, mail):
    """A users hard-delete nulls family_members.user_id in the DATABASE (ON DELETE SET NULL)
    with no app code running — the sticky author must still seal the diary."""
    import app.db as _db
    from app.models.user import User

    owner, unit_id, _ = await _ctx(client, "life-delete@example.com")
    _author, author_uid, member_id, entry_id = await _author_with_marker(
        client, owner, unit_id, "named_invite", mail=mail
    )
    async with _db.SessionLocal() as session:
        await session.execute(delete(User).where(User.id == uuid.UUID(author_uid)))
        await session.commit()
    assert (await _member(client, owner, unit_id, member_id))["user_id"] is None

    await _assert_closed(client, owner, unit_id, member_id, entry_id)


# ------------------------------------------------------ visibility = write permission


@pytest.mark.asyncio
async def test_visibility_change_is_write_permission(client, *, mail):
    owner, unit_id, _ = await _ctx(client, "life-vis@example.com")
    # guard: the owner may not open another adult's (claimed) journal
    _author, author_uid, member_id, _ = await _author_with_marker(
        client, owner, unit_id, "named_invite", mail=mail
    )
    assert (await _set_visibility(client, owner, unit_id, member_id, "family")).status_code == 403
    # guard: the caregiver of a never-claimed person may
    child = await _add_managed(client, owner, unit_id, "Child")
    assert (await _set_visibility(client, owner, unit_id, child, "family")).status_code == 200

    await _remove(client, owner, unit_id, author_uid)

    sealed = await _set_visibility(client, owner, unit_id, member_id, "family")
    assert sealed.status_code == 403, sealed.text
    assert (await _member(client, owner, unit_id, member_id))["journal_visibility"] == "private"


@pytest.mark.asyncio
async def test_a_reader_of_a_shared_journal_cannot_change_its_visibility(client, *, mail):
    """Being allowed to READ a family-shared journal (rule 5) gives no say over who reads
    it: neither a co-member nor the owner may close the author's share or re-assert it.

    Passes before this change too (the old inline author check refused it). It pins that the
    visibility PATCH goes through the one chokepoint as a WRITE: with ``write=False`` both
    the co-reader and the owner could PATCH it (verified by mutation)."""
    owner, unit_id, _ = await _ctx(client, "life-vis-share@example.com")
    reader = await _join(
        client, owner, unit_id, "life-vis-coreader@example.com", "member", mail=mail
    )
    author, _author_uid, member_id, _ = await _author_with_marker(
        client, owner, unit_id, "named_invite", mail=mail
    )
    assert (await _set_visibility(client, author, unit_id, member_id, "family")).status_code == 200

    for token in (reader, owner):
        assert (await _read(client, token, unit_id, member_id)).status_code == 200
        for value in ("private", "family"):
            refused = await _set_visibility(client, token, unit_id, member_id, value)
            assert refused.status_code == 403, (value, refused.text)

    assert (await _member(client, author, unit_id, member_id))["journal_visibility"] == "family"
    assert (await _read(client, reader, unit_id, member_id)).status_code == 200


# ------------------------------------------------------------- fail-closed workers


@pytest.mark.asyncio
async def test_unknown_worker_principals_get_no_journals(client):
    """Only the allow-listed transports (operator CLI, move-out) read every journal; any
    other worker — the async export, a future job — gets none (fail closed)."""
    import app.db as _db
    from app.models.family import FamilyMember
    from app.security.principal import Principal
    from app.services.journal import readable_journal_member_ids

    owner, unit_id, self_id = await _ctx(client, "life-worker@example.com")
    child = await _add_managed(client, owner, unit_id, "Child")
    await _write(client, owner, unit_id, self_id, "owner words")
    await _write(client, owner, unit_id, child, "kept for the child")
    fid = uuid.UUID(unit_id)

    async with _db.SessionLocal() as session:
        everyone = set(
            (
                await session.execute(select(FamilyMember.id).where(FamilyMember.family_id == fid))
            ).scalars()
        )
        assert len(everyone) == 2
        assert await readable_journal_member_ids(session, fid, Principal.worker("export")) == []
        assert await readable_journal_member_ids(session, fid, Principal.worker("graduation")) == []
        for name in ("moveout", "cli"):
            got = await readable_journal_member_ids(session, fid, Principal.worker(name))
            assert set(got) == everyone, name


# ---------------------------------------------------------------- claim-self


@pytest.mark.asyncio
async def test_claim_self_resets_journal_visibility_to_private(client, *, mail):
    owner, unit_id, _ = await _ctx(client, "life-j4@example.com")
    member_id = await _add_managed(client, owner, unit_id, "Teenager")
    await _write(client, owner, unit_id, member_id, "kept on their behalf")
    assert (await _set_visibility(client, owner, unit_id, member_id, "family")).status_code == 200

    grown = await _join(client, owner, unit_id, "life-j4-grown@example.com", "member", mail=mail)
    claimed = await _claim_self(client, grown, unit_id, member_id, owner=owner, mail=mail)
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["journal_visibility"] == "private"

    assert (await _member(client, owner, unit_id, member_id))["journal_visibility"] == "private"
    gone = await _read(client, owner, unit_id, member_id)
    assert gone.status_code == 403, gone.text
    assert "kept on their behalf" not in gone.text


# ------------------------------------------------------------------ encrypted backup


@pytest.mark.asyncio
async def test_encrypted_backup_keeps_every_journal_but_not_the_author_column(client):
    """Journal authorship points at LOGIN accounts, which a family backup never carries —
    restored onto a fresh instance it would seal every adult's journal for good and 409
    every re-link. The journal rows themselves still ride the backup (it is the only
    complete copy)."""
    import io
    import json
    import zipfile

    owner, unit_id, self_id = await _ctx(client, "life-backup@example.com")
    await _write(client, owner, unit_id, self_id, "owner own")

    dl = await client.get(
        f"/families/{unit_id}/backup", headers=await proof_headers(client, _auth(owner), unit_id)
    )
    assert dl.status_code == 200, dl.text
    with zipfile.ZipFile(io.BytesIO(dl.content)) as z:
        tables = json.loads(z.read("manifest.json").decode())["tables"]
    people = tables["family_members"]
    assert people and all("journal_author_user_id" not in row for row in people)
    assert all("user_id" not in row for row in people)
    assert len(tables["journal_entries"]) == 1


# ------------------------------------------------------------ empty-journal release


@pytest.mark.asyncio
async def test_release_unused_journal_clears_authorship_only_when_empty(client):
    import app.db as _db
    from app.models.family import FamilyMember
    from app.services.journal import release_unused_journal

    owner, unit_id, self_id = await _ctx(client, "life-release@example.com")
    empty = await _add_managed(client, owner, unit_id, "Empty")
    written = await _add_managed(client, owner, unit_id, "Written")
    await _write(client, owner, unit_id, written, "one entry")
    departed = uuid.uuid4()

    async with _db.SessionLocal() as session:
        for mid in (empty, written):
            m = await session.get(FamilyMember, uuid.UUID(mid))
            m.journal_author_user_id = departed  # a detached author: user_id stays None
        await session.commit()

    async with _db.SessionLocal() as session:
        m_empty = await session.get(FamilyMember, uuid.UUID(empty))
        m_written = await session.get(FamilyMember, uuid.UUID(written))
        m_self = await session.get(FamilyMember, uuid.UUID(self_id))
        assert m_empty.journal_sealed and m_written.journal_sealed
        self_author = m_self.journal_author_user_id
        assert self_author is not None and not m_self.journal_sealed

        for m in (m_empty, m_written, m_self):
            await release_unused_journal(session, m)

        assert m_empty.journal_author_user_id is None and not m_empty.journal_sealed
        assert m_written.journal_author_user_id == departed and m_written.journal_sealed
        assert m_self.journal_author_user_id == self_author  # still linked: untouched
