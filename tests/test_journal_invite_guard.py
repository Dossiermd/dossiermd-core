"""A sealed journal can't be offered to another account at invite time, and removing a
login that never wrote a journal leaves it to the caregivers.

The authoritative refusal is at accept/claim (``claim_journal_for``, tests/test_journal_lifecycle.py);
these tests pin the EARLY one: an owner/admin minting a link for a person whose journal a
removed login wrote gets 409 ``person_reserved`` up front — for a join invite naming the person
and for a graduation invite — instead of a link that can only fail later. Re-inviting the
author, and inviting anyone for a person with no journal, still work (guards).

Real ASGI app over in-memory SQLite (conftest ``client``).
"""

from __future__ import annotations

import datetime

import pytest

from tests.test_journal_lifecycle import _me_id, _member, _remove
from tests.test_journal_visibility import _add_managed, _auth, _ctx, _join, _read, _write

MARKER = "INVITEGUARDDIARYMARKER"
AUTHOR_EMAIL = "guard-author@example.com"


async def _removed_author(client, owner, unit_id, *, wrote: bool, email: str = AUTHOR_EMAIL, mail):
    """A login claims managed person M (invite naming M), optionally writes a journal entry,
    then the owner removes that login. Returns (member_id, author_user_id)."""
    member_id = await _add_managed(client, owner, unit_id, "Spouse")
    author = await _join(client, owner, unit_id, email, "member", member_id=member_id, mail=mail)
    if wrote:
        await _write(client, author, unit_id, member_id, MARKER)
    author_uid = await _me_id(client, author)
    await _remove(client, owner, unit_id, author_uid)
    return member_id, author_uid


async def _invite_for(client, owner, unit_id, member_id, email):
    return await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": email, "role": "member", "member_id": member_id},
        headers=_auth(owner),
    )


async def _pending_invitation_emails(client, owner, unit_id) -> set[str]:
    rows = await client.get(f"/units/{unit_id}/invitations", headers=_auth(owner))
    assert rows.status_code == 200, rows.text
    return {r["email"] for r in rows.json() if r["status"] == "pending"}


def _assert_reserved(resp, author_uid: str) -> None:
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"].startswith("person_reserved")
    # The refusal never says whose diary it is.
    assert AUTHOR_EMAIL not in resp.text
    assert author_uid not in resp.text


# ------------------------------------------------------------------- mint refusals


@pytest.mark.asyncio
@pytest.mark.parametrize("invitee", ["new_address", "existing_account"])
async def test_another_account_cannot_claim_a_sealed_journal_at_invite(client, invitee, *, mail):
    owner, unit_id, _ = await _ctx(client, "guard-mint-owner@example.com")
    alt = "guard-alt@example.com"
    if invitee == "existing_account":
        # Someone who already has an account (here, in this very family) is still not the author.
        await _join(client, owner, unit_id, alt, "member", mail=mail)
    member_id, author_uid = await _removed_author(client, owner, unit_id, wrote=True, mail=mail)

    refused = await _invite_for(client, owner, unit_id, member_id, alt)

    _assert_reserved(refused, author_uid)
    assert alt not in await _pending_invitation_emails(client, owner, unit_id)


@pytest.mark.asyncio
async def test_graduating_a_removed_authors_person_is_refused(client, *, mail):
    """A graduate is always a brand-new account, so it can never be the journal's author."""
    owner, unit_id, _ = await _ctx(client, "guard-grad-owner@example.com")
    member_id, author_uid = await _removed_author(client, owner, unit_id, wrote=True, mail=mail)

    refused = await client.post(
        f"/families/{unit_id}/members/{member_id}/graduation-invite",
        json={"email": "guard-graduate@example.com"},
        headers=_auth(owner),
    )

    _assert_reserved(refused, author_uid)
    assert "guard-graduate@example.com" not in await _pending_invitation_emails(
        client, owner, unit_id
    )


# ------------------------------------------------------------------------- guards


@pytest.mark.asyncio
async def test_reinviting_the_author_is_allowed(client, *, mail):
    """Guard: the author may always be offered their own person (and diary) back."""
    owner, unit_id, _ = await _ctx(client, "guard-reinvite-owner@example.com")
    member_id, _ = await _removed_author(client, owner, unit_id, wrote=True, mail=mail)

    resp = await _invite_for(client, owner, unit_id, member_id, AUTHOR_EMAIL)
    assert resp.status_code == 201, resp.text


@pytest.mark.asyncio
async def test_a_person_without_a_journal_can_be_invited(client, *, mail):
    """Guard: a removed login that never wrote anything reserves nothing."""
    owner, unit_id, _ = await _ctx(client, "guard-empty-owner@example.com")
    member_id, _ = await _removed_author(client, owner, unit_id, wrote=False, mail=mail)

    resp = await _invite_for(client, owner, unit_id, member_id, "guard-next@example.com")
    assert resp.status_code == 201, resp.text


# --------------------------------------------------------------- removal release


@pytest.mark.asyncio
async def test_removing_a_login_that_never_wrote_a_journal_leaves_it_to_caregivers(client, *, mail):
    owner, unit_id, _ = await _ctx(client, "guard-release-owner@example.com")

    # Never wrote an entry: sealing it would protect nothing, so the caregivers keep it again.
    empty_id, _ = await _removed_author(
        client, owner, unit_id, wrote=False, email="guard-empty-author@example.com", mail=mail
    )
    assert (await _member(client, owner, unit_id, empty_id))["journal_sealed"] is False
    await _write(client, owner, unit_id, empty_id, "kept by the caregiver now")
    assert (await _read(client, owner, unit_id, empty_id)).status_code == 200

    # Guard: one entry written under the removed login -> still sealed, the owner is refused.
    kept_id, _ = await _removed_author(client, owner, unit_id, wrote=True, mail=mail)
    assert (await _member(client, owner, unit_id, kept_id))["journal_sealed"] is True
    put = await client.put(
        f"/families/{unit_id}/journal-entries",
        json={
            "member_id": kept_id,
            "entry_date": datetime.date.today().isoformat(),
            "text": "overwritten by the caregiver",
        },
        headers=_auth(owner),
    )
    assert put.status_code == 403, put.text
    read = await _read(client, owner, unit_id, kept_id)
    assert read.status_code == 403, read.text
    assert MARKER not in read.text
