"""Journal visibility: private to its author by default, author-only opt-in to share.

The rules under test:

  1. no membership                                    -> 403
  2. own member record                                -> allow (any visibility)
  3. unclaimed person + member role or higher         -> allow (the caregiver)
  4. unclaimed person + viewer                        -> 403
  5. claimed person + visibility=family               -> allow, READ ONLY
  6. otherwise                                        -> 403

Writes/deletes require rule 2 or 3 — never rule 5.
"""

from __future__ import annotations

import datetime
import io
import json
import zipfile

import pytest

from tests.account_acceptance import valid_acceptance
from tests.invitation_helpers import complete_invite_signup
from tests.recent_auth_cases import proof_headers

PASSWORD = "correct horse battery staple"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": PASSWORD,
            "display_name": email.split("@")[0],
            "family_name": f"{email.split('@')[0]} unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _join(client, owner_token, unit_id, email, role, member_id=None, *, mail) -> str:
    """Invite a brand-new login with an approved role; return their access token.

    When ``member_id`` is given the invite also CLAIMS that managed person, which is
    the transition the graduation rule cares about.
    """
    body = {"email": email, "role": role}
    if member_id is not None:
        body["member_id"] = member_id
    inv = await client.post(f"/units/{unit_id}/invitations", json=body, headers=_auth(owner_token))
    assert inv.status_code == 201, inv.text
    resp = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": inv.json()["token"],
            "password": PASSWORD,
            "display_name": email.split("@")[0],
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    if role in ("owner", "admin"):
        uid = (await client.get("/me", headers=_auth(token))).json()["id"]
        confirmed = await client.post(
            f"/families/{unit_id}/memberships/{uid}/confirm-role", headers=_auth(owner_token)
        )
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["role"] == role
        assert confirmed.json()["pending_role"] is None
    return token


async def _add_managed(client, token, unit_id, name="Managed person") -> str:
    resp = await client.post(
        f"/families/{unit_id}/members", json={"display_name": name}, headers=_auth(token)
    )
    assert resp.status_code in (200, 201), resp.text
    return resp.json()["id"]


async def _write(client, token, unit_id, member_id, text="a private thought"):
    resp = await client.put(
        f"/families/{unit_id}/journal-entries",
        json={
            "member_id": member_id,
            "entry_date": datetime.date.today().isoformat(),
            "text": text,
        },
        headers=_auth(token),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _read(client, token, unit_id, member_id):
    return client.get(
        f"/families/{unit_id}/journal-entries?member_id={member_id}", headers=_auth(token)
    )


async def _set_visibility(client, token, unit_id, member_id, value):
    return await client.patch(
        f"/families/{unit_id}/members/{member_id}/journal-visibility",
        json={"journal_visibility": value},
        headers=_auth(token),
    )


# --------------------------------------------------------------------------- rule 2


@pytest.mark.asyncio
async def test_journal_defaults_to_private(client):
    """A newly created person's journal is private — the default is not 'family'."""
    token, unit_id, self_id = await _ctx(client, "vis-default@example.com")
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    me = next(m for m in members if m["id"] == self_id)
    assert me["journal_visibility"] == "private"


@pytest.mark.asyncio
async def test_author_reads_own_private_journal(client):
    token, unit_id, self_id = await _ctx(client, "vis-own@example.com")
    await _write(client, token, unit_id, self_id, "mine alone")
    resp = await _read(client, token, unit_id, self_id)
    assert resp.status_code == 200, resp.text
    assert resp.json()[0]["text"] == "mine alone"


# --------------------------------------------------------------------------- rule 6


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["admin", "member", "viewer"])
async def test_co_members_cannot_read_a_private_journal(client, role, *, mail):
    """No role — not even admin — reads another login's private diary."""
    token, unit_id, self_id = await _ctx(client, f"vis-priv-{role}@example.com")
    await _write(client, token, unit_id, self_id, "nobody else sees this")
    other = await _join(client, token, unit_id, f"co-{role}@example.com", role, mail=mail)
    me = (await client.get("/me", headers=_auth(other))).json()
    assert me["units"][0]["role"] == role
    assert me["units"][0]["pending_role"] is None

    resp = await _read(client, other, unit_id, self_id)
    assert resp.status_code == 403, resp.text
    assert "nobody else sees this" not in resp.text


# --------------------------------------------------------------------------- rule 5


@pytest.mark.asyncio
async def test_shared_journal_opens_to_co_members_with_its_words_still_sealed(client, *, mail):
    token, unit_id, self_id = await _ctx(client, "vis-share@example.com")
    written = await _write(client, token, unit_id, self_id, "shared on purpose")
    other = await _join(client, token, unit_id, "co-share@example.com", "member", mail=mail)

    assert (await _read(client, other, unit_id, self_id)).status_code == 403

    ok = await _set_visibility(client, token, unit_id, self_id, "family")
    assert ok.status_code == 200, ok.text

    resp = await _read(client, other, unit_id, self_id)
    assert resp.status_code == 200, resp.text
    [row] = resp.json()
    assert (row["text"], row["encrypted_text"]) == ("", written["encrypted_text"])


@pytest.mark.asyncio
async def test_sharing_is_read_only(client, *, mail):
    """Rule 5 grants READ. Nobody writes in someone else's diary."""
    token, unit_id, self_id = await _ctx(client, "vis-ro@example.com")
    entry = await _write(client, token, unit_id, self_id, "my words")
    await _set_visibility(client, token, unit_id, self_id, "family")
    other = await _join(client, token, unit_id, "co-ro@example.com", "member", mail=mail)

    assert (await _read(client, other, unit_id, self_id)).status_code == 200

    wrote = await client.put(
        f"/families/{unit_id}/journal-entries",
        json={
            "member_id": self_id,
            "entry_date": datetime.date.today().isoformat(),
            "text": "not your diary",
        },
        headers=_auth(other),
    )
    assert wrote.status_code == 403, wrote.text

    deleted = await client.delete(
        f"/families/{unit_id}/journal-entries/{entry['id']}",
        params={"expected_updated_at": entry["updated_at"]},
        headers=_auth(other),
    )
    assert deleted.status_code == 403, deleted.text

    # the author's own entry is untouched
    still = await _read(client, token, unit_id, self_id)
    assert still.json()[0]["text"] == "my words"


@pytest.mark.asyncio
async def test_revoking_sharing_closes_access_again(client, *, mail):
    token, unit_id, self_id = await _ctx(client, "vis-revoke@example.com")
    await _write(client, token, unit_id, self_id)
    await _set_visibility(client, token, unit_id, self_id, "family")
    other = await _join(client, token, unit_id, "co-revoke@example.com", "member", mail=mail)
    assert (await _read(client, other, unit_id, self_id)).status_code == 200

    await _set_visibility(client, token, unit_id, self_id, "private")
    assert (await _read(client, other, unit_id, self_id)).status_code == 403


# ------------------------------------------------------------------ author-only control


@pytest.mark.asyncio
async def test_only_the_author_may_change_visibility(client, *, mail):
    """The unit OWNER cannot open another claimed adult's journal. That is the point."""
    token, unit_id, self_id = await _ctx(client, "vis-owner@example.com")
    managed = await _add_managed(client, token, unit_id, "Spouse")
    spouse = await _join(
        client, token, unit_id, "spouse@example.com", "member", member_id=managed, mail=mail
    )

    # the owner may not flip the now-claimed spouse's journal to shared
    denied = await _set_visibility(client, token, unit_id, managed, "family")
    assert denied.status_code == 403, denied.text

    # the spouse themselves may
    allowed = await _set_visibility(client, spouse, unit_id, managed, "family")
    assert allowed.status_code == 200, allowed.text


# --------------------------------------------------------------- rules 3 and 4 (unclaimed)


@pytest.mark.asyncio
async def test_caregiver_reads_an_unclaimed_persons_journal(client):
    """A tracked child/relative has no login — the caregiver keeping the record can read it."""
    token, unit_id, _ = await _ctx(client, "vis-care@example.com")
    child = await _add_managed(client, token, unit_id, "Child")
    await _write(client, token, unit_id, child, "kept on their behalf")

    resp = await _read(client, token, unit_id, child)
    assert resp.status_code == 200, resp.text
    assert resp.json()[0]["text"] == "kept on their behalf"


@pytest.mark.asyncio
async def test_viewer_cannot_read_an_unclaimed_persons_journal(client, *, mail):
    """Rule 4 — a read-only guest has no business in a diary."""
    token, unit_id, _ = await _ctx(client, "vis-guest@example.com")
    child = await _add_managed(client, token, unit_id, "Child")
    await _write(client, token, unit_id, child, "kept on their behalf")
    guest = await _join(client, token, unit_id, "guest@example.com", "viewer", mail=mail)

    resp = await _read(client, guest, unit_id, child)
    assert resp.status_code == 403, resp.text
    assert "kept on their behalf" not in resp.text


# ------------------------------------------------------------------- graduation


@pytest.mark.asyncio
async def test_claiming_a_person_forces_private_and_revokes_the_caregiver(client, *, mail):
    """The sharp edge: on claim, access moves from caregiver to author, deliberately."""
    token, unit_id, _ = await _ctx(client, "vis-claim@example.com")
    child = await _add_managed(client, token, unit_id, "Teenager")
    await _write(client, token, unit_id, child, "their diary")
    # caregiver had opened it up while managing it
    await _set_visibility(client, token, unit_id, child, "family")
    assert (await _read(client, token, unit_id, child)).status_code == 200

    grown = await _join(
        client, token, unit_id, "grown@example.com", "member", member_id=child, mail=mail
    )

    # the claim resets visibility to private...
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(grown))).json()
    claimed = next(m for m in members if m["id"] == child)
    assert claimed["journal_visibility"] == "private"

    # ...the former caregiver loses access...
    gone = await _read(client, token, unit_id, child)
    assert gone.status_code == 403, gone.text
    assert "their diary" not in gone.text

    # ...and the new author keeps their history.
    kept = await _read(client, grown, unit_id, child)
    assert kept.status_code == 200, kept.text
    assert kept.json()[0]["text"] == "their diary"


# ------------------------------------------------------------------------------ IDOR


@pytest.mark.asyncio
async def test_journal_member_from_another_family_is_rejected(client):
    """The existing path-family_id guard, previously untested."""
    a_token, a_unit, a_self = await _ctx(client, "vis-fam-a@example.com")
    b_token, b_unit, b_self = await _ctx(client, "vis-fam-b@example.com")
    await _write(client, b_token, b_unit, b_self, "family B secret")

    resp = await _read(client, a_token, a_unit, b_self)
    assert resp.status_code in (403, 404), resp.text
    assert "family B secret" not in resp.text

    wrote = await client.put(
        f"/families/{a_unit}/journal-entries",
        json={
            "member_id": b_self,
            "entry_date": datetime.date.today().isoformat(),
            "text": "cross-family write",
        },
        headers=_auth(a_token),
    )
    assert wrote.status_code in (403, 404), wrote.text


@pytest.mark.asyncio
async def test_visibility_cannot_be_set_across_families(client):
    a_token, a_unit, _ = await _ctx(client, "vis-x-a@example.com")
    b_token, b_unit, b_self = await _ctx(client, "vis-x-b@example.com")

    resp = await _set_visibility(client, a_token, a_unit, b_self, "family")
    assert resp.status_code in (403, 404), resp.text


@pytest.mark.asyncio
async def test_visibility_rejects_an_unknown_value(client):
    token, unit_id, self_id = await _ctx(client, "vis-bad@example.com")
    resp = await _set_visibility(client, token, unit_id, self_id, "public")
    assert resp.status_code == 422, resp.text


# ------------------------------------------------------- archive must not leak


async def _archive_bytes(client, token, unit_id) -> bytes:
    dl = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert dl.status_code == 200, dl.text
    return dl.content


def _zip_contains(blob: bytes, needle: str) -> bool:
    """Whether the words are there, as their author's device sealed them. Search EVERY member of the archive — the browsable data/*.json AND the offline
    viewer's data shards both carry journal entries, so checking one would miss a leak."""
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        for name in z.namelist():
            try:
                if needle in z.read(name).decode("utf-8", "ignore"):
                    return True
            except KeyError:  # pragma: no cover - defensive
                continue
    return False


@pytest.mark.asyncio
async def test_private_journal_does_not_ride_a_co_members_archive(client, *, mail):
    """Exporting the family archive must not hand you someone else's private diary."""
    token, unit_id, self_id = await _ctx(client, "vis-arch@example.com")
    managed = await _add_managed(client, token, unit_id, "Spouse")
    spouse = await _join(
        client, token, unit_id, "arch-spouse@example.com", "member", member_id=managed, mail=mail
    )
    private = await _write(client, spouse, unit_id, managed, "SPOUSEPRIVATEDIARY")
    own = await _write(client, token, unit_id, self_id, "OWNEROWNDIARY")

    blob = await _archive_bytes(client, token, unit_id)
    assert _zip_contains(blob, own["encrypted_text"]), "the exporter's own diary should be present"
    assert not _zip_contains(blob, private["encrypted_text"]), "another person's diary leaked"
    assert not _zip_contains(blob, "SPOUSEPRIVATEDIARY")


@pytest.mark.asyncio
async def test_shared_journal_does_ride_a_co_members_archive(client, *, mail):
    """Once shared, it is readable — so it belongs in that reader's archive too."""
    token, unit_id, _ = await _ctx(client, "vis-arch2@example.com")
    managed = await _add_managed(client, token, unit_id, "Spouse")
    spouse = await _join(
        client, token, unit_id, "arch-spouse2@example.com", "member", member_id=managed, mail=mail
    )
    written = await _write(client, spouse, unit_id, managed, "SHAREDONPURPOSE")
    await _set_visibility(client, spouse, unit_id, managed, "family")

    blob = await _archive_bytes(client, token, unit_id)
    assert _zip_contains(blob, written["encrypted_text"])


@pytest.mark.asyncio
async def test_author_archive_still_contains_their_own_private_journal(client, *, mail):
    """Privacy must not cost the author their own data portability."""
    token, unit_id, _ = await _ctx(client, "vis-arch3@example.com")
    managed = await _add_managed(client, token, unit_id, "Spouse")
    spouse = await _join(
        client, token, unit_id, "arch-spouse3@example.com", "member", member_id=managed, mail=mail
    )
    written = await _write(client, spouse, unit_id, managed, "MYOWNPRIVATEWORDS")

    blob = await _archive_bytes(client, spouse, unit_id)
    assert _zip_contains(blob, written["encrypted_text"])


@pytest.mark.asyncio
async def test_encrypted_backup_keeps_every_journal_regardless_of_visibility(client, *, mail):
    """The DELIBERATE exception.

    The encrypted backup is a disaster-recovery artifact under the family DEK. Filtering
    it by visibility would silently corrupt restore (rows vanish from the only complete
    copy), so it keeps EVERY row. This test exists so nobody "fixes" that later.
    """
    token, unit_id, self_id = await _ctx(client, "vis-backup@example.com")
    managed = await _add_managed(client, token, unit_id, "Spouse")
    spouse = await _join(
        client, token, unit_id, "backup-spouse@example.com", "member", member_id=managed, mail=mail
    )
    await _write(client, spouse, unit_id, managed, "spouse private")
    await _write(client, token, unit_id, self_id, "owner own")

    dl = await client.get(
        f"/families/{unit_id}/backup", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert dl.status_code == 200, dl.text
    with zipfile.ZipFile(io.BytesIO(dl.content)) as z:
        manifest = json.loads(z.read("manifest.json").decode())

    tables = manifest.get("tables") or manifest.get("data") or {}
    rows = tables.get("journal_entries")
    assert rows is not None, f"journal_entries missing from backup manifest: {list(tables)[:20]}"
    assert len(rows) == 2, "the backup must carry BOTH journals — it is the only complete copy"
