"""Where a private journal may travel: move-out/graduation transports and async archives.

The async "Prepare archive" job ran under a worker principal and carried EVERY
adult's private journal, and any member (viewer included) could list and download anyone's
archive job. It is now built for its requester (their journal rules), only the requester can
see, download or delete it, and an expired one can't be downloaded.

A move-out or graduation carries the person's WHOLE record —
journal included — whoever runs it (the transport is built under ``worker("moveout")``); the
copy left behind in the old family is sealed when it holds entries and released back to the
caregivers when it holds none; and a removed author's person can't be graduated to a
different account (409 ``person_reserved``, nothing created).

Real ASGI app over in-memory SQLite (conftest ``client``), exports run inline.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import func, select

from tests.account_acceptance import valid_acceptance
from tests.claim_helpers import authorize_claim
from tests.invitation_helpers import complete_invite_signup
from tests.recent_auth_cases import proof_headers
from tests.test_journal_lifecycle import (
    MARKER,
    _author_with_marker,
    _login,
    _me_id,
    _member,
    _remove,
)
from tests.test_journal_visibility import (
    PASSWORD,
    _add_managed,
    _auth,
    _ctx,
    _join,
    _read,
    _write,
    _zip_contains,
)

RETENTIONS = ["full_copy", "placeholder", "placeholder_hereditary"]


async def _move_out(client, token, unit_id, member_id, retention="full_copy") -> dict:
    resp = await client.post(
        f"/families/{unit_id}/members/{member_id}/move-out",
        json={"retention": retention, "password": PASSWORD},
        headers=_auth(token),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _graduation_token(client, owner, unit_id, member_id, email, retention) -> str:
    resp = await client.post(
        f"/families/{unit_id}/members/{member_id}/graduation-invite",
        json={"email": email, "retention": retention},
        headers=_auth(owner),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["token"]


async def _register_and_graduate(client, token, *, mail):
    return await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-graduate",
        body={
            "acceptance": valid_acceptance(),
            "token": token,
            "password": PASSWORD,
            "country": "GB",
        },
    )


async def _graduate(
    client, owner, unit_id, member_id, email, retention="full_copy", *, mail
) -> str:
    """Mint a graduation invite for a managed person and redeem it; the graduate's token."""
    token = await _graduation_token(client, owner, unit_id, member_id, email, retention)
    resp = await _register_and_graduate(client, token, mail=mail)
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


async def _self_in(client, token, unit_id) -> str:
    resp = await client.get(f"/families/{unit_id}/members", headers=_auth(token))
    assert resp.status_code == 200, resp.text
    return next(m for m in resp.json() if m["is_self"])["id"]


async def _only_unit(client, token) -> str:
    units = (await client.get("/me", headers=_auth(token))).json()["units"]
    assert len(units) == 1, units
    return units[0]["id"]


async def _async_archive(client, token, unit_id) -> dict:
    resp = await client.post(
        f"/families/{unit_id}/exports",
        json={"kind": "archive"},
        headers=await proof_headers(client, _auth(token), unit_id),
    )
    assert resp.status_code == 202, resp.text
    job = resp.json()
    assert job["status"] == "ready", job
    return job


async def _download(client, token, unit_id, job_id):
    return await client.get(
        f"/families/{unit_id}/exports/{job_id}/download",
        headers=await proof_headers(client, _auth(token), unit_id),
    )


async def _listed_ids(client, token, unit_id) -> set[str]:
    resp = await client.get(f"/families/{unit_id}/exports", headers=_auth(token))
    assert resp.status_code == 200, resp.text
    return {j["id"] for j in resp.json()}


# -------------------------------------------------------------- move-out transport


@pytest.mark.asyncio
@pytest.mark.parametrize("retention", RETENTIONS)
async def test_self_move_out_carries_the_authors_journal(client, retention, *, mail):
    """An owner's move-out used to build the transport under the OWNER's principal, which
    may not read the author's private journal — so it was left behind (full_copy) or purged
    with the rest of the old copy (placeholder modes): the author lost it."""
    owner, unit_id, _ = await _ctx(client, "egress-carry-owner@example.com")
    author, _uid, member_id, _ = await _author_with_marker(
        client, owner, unit_id, "named_invite", email="egress-carry@example.com", mail=mail
    )

    out = await _move_out(client, author, unit_id, member_id, retention)
    assert out["imported_counts"]["journal_entries"] == 1, out

    author = await _login(client, "egress-carry@example.com")
    new_unit = await _only_unit(client, author)
    assert new_unit == out["new_family_id"]
    mine = await _read(client, author, new_unit, await _self_in(client, author, new_unit))
    assert mine.status_code == 200, mine.text
    assert [e["text"] for e in mine.json()] == [MARKER]


@pytest.mark.asyncio
async def test_old_family_cannot_read_a_moved_out_authors_journal(client, *, mail):
    runner = "self"
    """Guard — the author stamp and the sealed rule already close the old
    copy of a login member's journal. Also pins that the end-of-move-out
    release_unused_journal never unseals a journal that has entries."""
    owner, unit_id, _ = await _ctx(client, f"egress-old-{runner}@example.com")
    author, _uid, member_id, _ = await _author_with_marker(
        client,
        owner,
        unit_id,
        "named_invite",
        email=f"egress-old-author-{runner}@example.com",
        mail=mail,
    )

    await _move_out(client, author, unit_id, member_id)

    old = await _read(client, owner, unit_id, member_id)
    assert old.status_code == 403, old.text
    assert MARKER not in old.text
    assert (await _member(client, owner, unit_id, member_id))["journal_sealed"] is True


# ---------------------------------------------------------------------- graduation


@pytest.mark.asyncio
async def test_graduation_seals_the_old_familys_copy(client, *, mail):
    """A caregiver-kept diary goes WITH the graduate (the graduation transport used to run
    under worker("graduation"), which reads no journals) and the copy left behind becomes
    theirs — the caregiver who kept it can no longer open it."""
    owner, unit_id, _ = await _ctx(client, "egress-grad-owner@example.com")
    kid = await _add_managed(client, owner, unit_id, "Grown kid")
    await _write(client, owner, unit_id, kid, MARKER)

    graduate = await _graduate(
        client, owner, unit_id, kid, "egress-grad-kid@example.com", mail=mail
    )

    new_unit = await _only_unit(client, graduate)
    theirs = await _read(client, graduate, new_unit, await _self_in(client, graduate, new_unit))
    assert theirs.status_code == 200, theirs.text
    assert [e["text"] for e in theirs.json()] == [MARKER]

    old = await _read(client, owner, unit_id, kid)
    assert old.status_code == 403, old.text
    assert MARKER not in old.text


@pytest.mark.asyncio
async def test_register_and_graduate_refuses_a_sealed_journal(client, *, mail):
    """A graduation invite minted while the person was still unclaimed must not deliver a
    diary a DIFFERENT login wrote since (and was then removed) to a new account — and the
    refusal creates nothing: no account, no family, the invitation still pending."""
    import app.db as _db
    from app.models.family import Family, Invitation, InvitationStatus
    from app.models.user import User

    owner, unit_id, _ = await _ctx(client, "egress-reserved-owner@example.com")
    member_id = await _add_managed(client, owner, unit_id, "Spouse")
    stale = await _graduation_token(
        client, owner, unit_id, member_id, "egress-reserved-alt@example.com", "full_copy"
    )

    author = await _join(
        client, owner, unit_id, "egress-reserved-author@example.com", "member", mail=mail
    )
    grant = await authorize_claim(
        client, mail, author, unit_id, member_id, issuer=owner, adult_year=1990
    )
    claimed = await client.post(
        f"/families/{unit_id}/members/{member_id}/claim-self",
        headers=_auth(author),
        json={"grant_token": grant["token"]},
    )
    assert claimed.status_code == 200, claimed.text
    await _write(client, author, unit_id, member_id, MARKER)
    author_uid = await _me_id(client, author)
    await _remove(client, owner, unit_id, author_uid)

    async with _db.SessionLocal() as session:
        families_before = (
            await session.execute(select(func.count()).select_from(Family))
        ).scalar_one()

    refused = await _register_and_graduate(client, stale, mail=mail)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"].startswith("person_reserved")
    assert "egress-reserved-author@example.com" not in refused.text
    assert author_uid not in refused.text

    async with _db.SessionLocal() as session:
        assert (
            await session.execute(
                select(User).where(User.email == "egress-reserved-alt@example.com")
            )
        ).scalar_one_or_none() is None, "a refused register-and-graduate created an account"
        families_after = (
            await session.execute(select(func.count()).select_from(Family))
        ).scalar_one()
        assert families_after == families_before, "a refused register-and-graduate made a family"
        invitations = list(
            (
                await session.execute(
                    select(Invitation).where(Invitation.member_id == uuid.UUID(member_id))
                )
            ).scalars()
        )
        assert [i.status for i in invitations] == [InvitationStatus.pending]
    assert (await _read(client, owner, unit_id, member_id)).status_code == 403


# ------------------------------------------------------------ async archive


@pytest.mark.asyncio
async def test_async_archive_contains_only_what_the_requester_may_read(client, *, mail):
    """The async archive is built FOR its requester: their own diary rides it, a co-member's
    private one never does (it used to be built under a worker that read every journal,
    then — failing closed — under one that read none)."""
    owner, unit_id, self_id = await _ctx(client, "egress-async@example.com")
    spouse_member = await _add_managed(client, owner, unit_id, "Spouse")
    spouse = await _join(
        client,
        owner,
        unit_id,
        "egress-async-spouse@example.com",
        "member",
        spouse_member,
        mail=mail,
    )
    await _write(client, spouse, unit_id, spouse_member, "SPOUSEPRIVATEDIARY")
    await _write(client, owner, unit_id, self_id, "OWNEROWNDIARY")

    owners = await _async_archive(client, owner, unit_id)
    blob = (await _download(client, owner, unit_id, owners["id"])).content
    assert _zip_contains(blob, "OWNEROWNDIARY"), "the requester's own diary should be present"
    assert not _zip_contains(blob, "SPOUSEPRIVATEDIARY"), "another adult's private diary leaked"

    spouses = await _async_archive(client, spouse, unit_id)
    blob = (await _download(client, spouse, unit_id, spouses["id"])).content
    assert _zip_contains(blob, "SPOUSEPRIVATEDIARY"), "the requester's own diary should be present"
    assert not _zip_contains(blob, "OWNEROWNDIARY")


@pytest.mark.asyncio
async def test_only_the_requester_can_see_or_download_an_archive_job(client, *, mail):
    owner, unit_id, _ = await _ctx(client, "egress-jobs@example.com")
    viewer = await _join(
        client, owner, unit_id, "egress-jobs-viewer@example.com", "viewer", mail=mail
    )
    member = await _join(
        client, owner, unit_id, "egress-jobs-member@example.com", "member", mail=mail
    )
    admin = await _join(client, owner, unit_id, "egress-jobs-admin@example.com", "admin", mail=mail)

    archive = await _async_archive(client, owner, unit_id)
    backup = await client.post(
        f"/families/{unit_id}/exports",
        json={"kind": "backup"},
        headers=await proof_headers(client, _auth(owner), unit_id),
    )
    assert backup.status_code == 202, backup.text
    backup_id = backup.json()["id"]

    for token in (viewer, member):
        listed = await _listed_ids(client, token, unit_id)
        assert archive["id"] not in listed
        assert backup_id not in listed  # Backup jobs require owner/admin.
        dl = await _download(client, token, unit_id, archive["id"])
        assert dl.status_code == 404, dl.text
        assert dl.json()["detail"] == "export job not found"
        # The unchanged role gate answers first — a non-admin never reaches the lookup.
        gone = await client.delete(
            f"/families/{unit_id}/exports/{archive['id']}", headers=_auth(token)
        )
        assert gone.status_code == 403, gone.text

    listed = await _listed_ids(client, admin, unit_id)
    assert archive["id"] not in listed
    assert backup_id in listed
    dl = await _download(client, admin, unit_id, archive["id"])
    assert dl.status_code == 404, dl.text
    gone = await client.delete(f"/families/{unit_id}/exports/{archive['id']}", headers=_auth(admin))
    assert gone.status_code == 404, gone.text
    assert gone.json()["detail"] == "export job not found"

    assert archive["id"] in await _listed_ids(client, owner, unit_id)
    mine = await _download(client, owner, unit_id, archive["id"])
    assert mine.status_code == 200, mine.text
    assert mine.content[:2] == b"PK"


@pytest.mark.asyncio
async def test_an_expired_archive_cannot_be_downloaded(client):
    """An earlier migration expires every pre-fix archive at deploy; the download must refuse it
    at once rather than keep serving it until the nightly prune catches up."""
    import app.db as _db
    from app.models.export_job import ExportJob

    owner, unit_id, _ = await _ctx(client, "egress-expired@example.com")
    job = await _async_archive(client, owner, unit_id)
    async with _db.SessionLocal() as session:
        row = await session.get(ExportJob, uuid.UUID(job["id"]))
        assert row is not None and row.status == "ready"
        row.expires_at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=1)
        await session.commit()

    dl = await _download(client, owner, unit_id, job["id"])
    assert dl.status_code == 409, dl.text
    assert dl.json()["detail"] == "export is expired"


# ------------------------------------------------------- empty journals are released


@pytest.mark.asyncio
async def test_move_out_without_a_journal_leaves_the_old_copy_usable(client, *, mail):
    runner = "self"
    """Sealing an EMPTY journal protects nothing and would stop the family ever keeping one
    for the person left behind — so the old copy goes back to the caregivers."""
    owner, unit_id, _ = await _ctx(client, f"egress-empty-{runner}@example.com")
    inv = await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": f"egress-empty-mover-{runner}@example.com", "role": "member", "name": "Kid"},
        headers=_auth(owner),
    )
    assert inv.status_code == 201, inv.text
    member_id = inv.json()["member_id"]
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
    mover = joined.json()["access_token"]

    await _move_out(client, mover, unit_id, member_id)

    assert (await _member(client, owner, unit_id, member_id))["journal_sealed"] is False
    await _write(client, owner, unit_id, member_id, "kept by the family now")
    assert (await _read(client, owner, unit_id, member_id)).status_code == 200


@pytest.mark.asyncio
async def test_move_out_releases_every_empty_journal_it_detaches(client, *, mail):
    """The detach step unlinks EVERY person the moving login claimed here (a login linked to
    two people is an anomaly the loop exists for). Each one whose journal is empty must go
    back to the caregivers, as membership removal does — not only the person who moved; a
    journal with entries stays sealed."""
    import app.db as _db
    from app.models.family import FamilyMember

    owner, unit_id, _ = await _ctx(client, "egress-two-owner@example.com")
    author, author_uid, member_id, _ = await _author_with_marker(
        client, owner, unit_id, "named_invite", email="egress-two-author@example.com", mail=mail
    )
    extra = await _add_managed(client, owner, unit_id, "Second person")
    async with _db.SessionLocal() as session:
        row = await session.get(FamilyMember, uuid.UUID(extra))
        assert row is not None
        row.user_id = uuid.UUID(author_uid)  # the model hook stamps them as its author
        await session.commit()

    await _move_out(client, author, unit_id, member_id)

    assert (await _member(client, owner, unit_id, member_id))["journal_sealed"] is True
    assert (await _member(client, owner, unit_id, extra))["journal_sealed"] is False
    await _write(client, owner, unit_id, extra, "kept by the family now")
