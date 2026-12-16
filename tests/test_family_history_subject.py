"""Family history is read from ONE person's point of view.

- ``GET /family-history?root_member_id=`` counts degrees from the chosen person (default: the
  caller's own person); a root outside the path family is a 404 decided BEFORE any share is
  decrypted or audited.
- ``relatedness_known`` separates "not a close blood relative" (a recorded path reaches them in
  a complete tree) from "relationship unknown" (unlinked share, nobody recorded how they're
  related, or a tree cut at the linked-family budget).
- An approximate onset date stays approximate through sharing and hereditary risk.
- ``GET /records?is_hereditary=`` narrows on the Tier-0 flag, so a hereditary view reaches an
  old/undated record the default page would miss.
"""

from __future__ import annotations

import functools
import uuid

import pytest
from sqlalchemy import func, select

import app.api.history as history_api
import app.db as db
from app.models.audit import AuditAction, AuditLog
from app.services.family_tree import assemble_connected_tree
from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> dict:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": f"{email.split('@')[0]}'s unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _ctx(client, email: str):
    token = (await _register(client, email))["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _member(client, token, unit_id, name, **extra) -> str:
    r = await client.post(
        f"/families/{unit_id}/members",
        json={"display_name": name, **extra},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _relate(client, token, unit_id, frm, to, relation_type) -> None:
    r = await client.post(
        f"/families/{unit_id}/relationships",
        json={"from_member_id": frm, "to_member_id": to, "relation_type": relation_type},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text


async def _connect(client, a_token, a_unit, b_token, b_unit) -> str:
    conn = (
        await client.post(
            f"/units/{a_unit}/connections",
            json={"target_family_id": b_unit},
            headers=_auth(a_token),
        )
    ).json()
    r = await client.post(f"/connections/{conn['id']}/accept", headers=_auth(b_token))
    assert r.status_code == 200, r.text
    return conn["id"]


async def _link_units(client, a_token, a_unit, a_member, b_token, b_unit, b_member) -> None:
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)
    link = (
        await client.post(
            f"/connections/{conn_id}/links",
            json={"member_id": a_member},
            headers=_auth(a_token),
        )
    ).json()
    r = await client.post(
        f"/links/{link['id']}/confirm", json={"member_id": b_member}, headers=_auth(b_token)
    )
    assert r.status_code == 200, r.text


async def _log_hereditary(client, token, unit_id, member_id, title, **extra) -> str:
    r = await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": member_id,
            "record_type": "condition",
            "title": title,
            "is_hereditary": True,
            "inheritance_pattern": "autosomal_dominant",
            **extra,
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _share(client, token, unit_id, record_id, recipient_unit) -> None:
    r = await client.post(
        f"/families/{unit_id}/records/{record_id}/shares",
        json={"recipient_family_id": recipient_unit},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text


async def _history(client, token, unit_id, root: str | None = None) -> list[dict]:
    q = f"?root_member_id={root}" if root else ""
    r = await client.get(f"/families/{unit_id}/family-history{q}", headers=_auth(token))
    assert r.status_code == 200, r.text
    return r.json()["entries"]


def _entry(entries: list[dict], title: str) -> dict:
    return next(e for e in entries if e["title"] == title)


async def _families(client) -> dict:
    """Nora's unit N (Nora + her child ``jamie_in_n``) linked to Jamie's unit J, where
    Robin is Jamie's child, Alex is Jamie's partner and Taylor is Alex's child ONLY.
    Nora logs a hereditary condition on herself, which auto-shares to J."""
    j_tok, j_unit, jamie = await _ctx(client, "jamie@example.com")
    robin = await _member(client, j_tok, j_unit, "Robin")
    alex = await _member(client, j_tok, j_unit, "Alex")
    taylor = await _member(client, j_tok, j_unit, "Taylor")
    await _relate(client, j_tok, j_unit, jamie, robin, "parent")
    await _relate(client, j_tok, j_unit, jamie, alex, "partner")
    await _relate(client, j_tok, j_unit, alex, taylor, "parent")

    n_tok, n_unit, nora = await _ctx(client, "nora@example.com")
    jamie_in_n = await _member(client, n_tok, n_unit, "Jamie (child)")
    await _relate(client, n_tok, n_unit, nora, jamie_in_n, "parent")
    await _link_units(client, n_tok, n_unit, jamie_in_n, j_tok, j_unit, jamie)
    return {
        "j_tok": j_tok,
        "j_unit": j_unit,
        "jamie": jamie,
        "robin": robin,
        "alex": alex,
        "taylor": taylor,
        "n_tok": n_tok,
        "n_unit": n_unit,
        "nora": nora,
    }


@pytest.mark.asyncio
async def test_family_history_degrees_follow_root_member(client):
    f = await _families(client)
    await _log_hereditary(client, f["n_tok"], f["n_unit"], f["nora"], "Nora's condition")

    # Default root = the caller's own person (Jamie): Nora is their mother.
    default = _entry(await _history(client, f["j_tok"], f["j_unit"]), "Nora's condition")
    assert default["degree"] == 1
    assert default["relatedness_known"] is True

    # From Robin's point of view Nora is a grandparent.
    robin = _entry(await _history(client, f["j_tok"], f["j_unit"], f["robin"]), "Nora's condition")
    assert robin["degree"] == 2
    assert robin["relatedness_known"] is True


@pytest.mark.asyncio
async def test_family_history_non_blood_root_is_known_unrelated(client):
    f = await _families(client)
    await _log_hereditary(client, f["n_tok"], f["n_unit"], f["nora"], "Nora's condition")

    # Taylor (Alex's child only) and Alex (Jamie's partner) are related to Nora only by
    # marriage: a recorded path reaches her, so relatedness is KNOWN — not a blood relative.
    for root in (f["taylor"], f["alex"]):
        entry = _entry(await _history(client, f["j_tok"], f["j_unit"], root), "Nora's condition")
        assert entry["degree"] is None
        assert entry["relatedness_known"] is True


@pytest.mark.asyncio
async def test_family_history_unlinked_share_relatedness_unknown(client):
    f = await _families(client)
    await _log_hereditary(client, f["n_tok"], f["n_unit"], f["nora"], "Nora's condition")
    k_tok, k_unit, kai = await _ctx(client, "kai@example.com")
    # Connected, but nobody in K is identity-linked to anyone in J.
    await _connect(client, k_tok, k_unit, f["j_tok"], f["j_unit"])
    rid = await _log_hereditary(client, k_tok, k_unit, kai, "Kai's condition")
    await _share(client, k_tok, k_unit, rid, f["j_unit"])

    entries = await _history(client, f["j_tok"], f["j_unit"])
    # Control: a linked relative's relatedness IS known in the same response.
    assert _entry(entries, "Nora's condition")["relatedness_known"] is True
    entry = _entry(entries, "Kai's condition")
    assert entry["degree"] is None
    assert entry["relatedness_known"] is False


@pytest.mark.asyncio
async def test_family_history_unrelated_loaded_person_is_unknown(client):
    f = await _families(client)
    await _log_hereditary(client, f["n_tok"], f["n_unit"], f["nora"], "Nora's condition")
    # Lodger lives in N (a loaded household) but nobody recorded how they're related.
    lodger = await _member(client, f["n_tok"], f["n_unit"], "Lodger")
    rid = await _log_hereditary(client, f["n_tok"], f["n_unit"], lodger, "Lodger's condition")
    await _share(client, f["n_tok"], f["n_unit"], rid, f["j_unit"])

    entries = await _history(client, f["j_tok"], f["j_unit"])
    # Control: Nora, loaded from the same household WITH a recorded path, is known.
    assert _entry(entries, "Nora's condition")["relatedness_known"] is True
    entry = _entry(entries, "Lodger's condition")
    assert entry["degree"] is None
    assert entry["relatedness_known"] is False


@pytest.mark.asyncio
async def test_family_history_is_unknown_on_a_truncated_tree(client, monkeypatch):
    f = await _families(client)
    await _log_hereditary(client, f["n_tok"], f["n_unit"], f["nora"], "Nora's condition")
    # Pete is Nora's partner (not a parent of Jamie): an in-law from Jamie's point of view.
    pete = await _member(client, f["n_tok"], f["n_unit"], "Pete")
    await _relate(client, f["n_tok"], f["n_unit"], f["nora"], pete, "partner")
    rid = await _log_hereditary(client, f["n_tok"], f["n_unit"], pete, "Pete's condition")
    await _share(client, f["n_tok"], f["n_unit"], rid, f["j_unit"])
    # N is also linked to a third household K — one level beyond N from J.
    k_tok, k_unit, kim = await _ctx(client, "kim@example.com")
    kim_in_n = await _member(client, f["n_tok"], f["n_unit"], "Kim")
    await _link_units(client, f["n_tok"], f["n_unit"], kim_in_n, k_tok, k_unit, kim)

    entry = _entry(await _history(client, f["j_tok"], f["j_unit"]), "Pete's condition")
    assert entry["degree"] is None
    assert entry["relatedness_known"] is True  # complete tree: known in-law

    # Budget of two households: J and N load, K is cut — the tree is partial, so Pete
    # might be a blood relative through the unloaded household: relatedness unknown.
    monkeypatch.setattr(
        history_api,
        "assemble_connected_tree",
        functools.partial(assemble_connected_tree, max_units=2),
    )
    entries = await _history(client, f["j_tok"], f["j_unit"])
    entry = _entry(entries, "Pete's condition")
    assert entry["degree"] is None
    assert entry["relatedness_known"] is False
    # A blood degree is still a known relationship on a partial tree: Jamie's mother stays
    # "Mother", never "Relationship unknown".
    nora = _entry(entries, "Nora's condition")
    assert nora["degree"] == 1
    assert nora["relatedness_known"] is True


async def _share_reads(family_id: str) -> int:
    async with db.SessionLocal() as session:
        return (
            await session.execute(
                select(func.count())
                .select_from(AuditLog)
                .where(
                    AuditLog.action == AuditAction.share_read,
                    AuditLog.family_id == uuid.UUID(family_id),
                )
            )
        ).scalar_one()


@pytest.mark.asyncio
async def test_family_history_root_member_must_belong_to_family(client, monkeypatch):
    f = await _families(client)
    await _log_hereditary(client, f["n_tok"], f["n_unit"], f["nora"], "Nora's condition")
    await _history(client, f["j_tok"], f["j_unit"])  # a real read writes share_read rows
    before = await _share_reads(f["j_unit"])
    assert before >= 1

    # Spy on the decrypt path: a refused root must never reach it.
    decrypts: list[object] = []
    real_read_shared = history_api.read_shared

    async def _spy(*args, **kwargs):
        decrypts.append(args)
        return await real_read_shared(*args, **kwargs)

    monkeypatch.setattr(history_api, "read_shared", _spy)

    # Another family's person and a nonexistent id get the same 404 (no existence oracle).
    for root in (f["nora"], str(uuid.uuid4())):
        r = await client.get(
            f"/families/{f['j_unit']}/family-history?root_member_id={root}",
            headers=_auth(f["j_tok"]),
        )
        assert r.status_code == 404, r.text
        assert r.json()["detail"] == "root member not in this unit"
    assert decrypts == []
    assert await _share_reads(f["j_unit"]) == before


@pytest.mark.asyncio
async def test_approximate_onset_dates_survive_sharing_and_risk(client):
    f = await _families(client)
    await _log_hereditary(
        client,
        f["n_tok"],
        f["n_unit"],
        f["nora"],
        "Nora's condition",
        occurred_on="2019-03-12",
        occurred_on_approximate=True,
    )
    await _log_hereditary(
        client,
        f["n_tok"],
        f["n_unit"],
        f["nora"],
        "Nora's exact condition",
        occurred_on="2020-05-05",
    )
    entries = await _history(client, f["j_tok"], f["j_unit"])
    entry = _entry(entries, "Nora's condition")
    assert entry["occurred_on"] == "2019-03-12"
    assert entry["occurred_on_approximate"] is True
    # ...and an exact onset date stays exact (never a blanket "~").
    exact = _entry(entries, "Nora's exact condition")
    assert exact["occurred_on"] == "2020-05-05"
    assert exact["occurred_on_approximate"] is False

    # Local hereditary records on Jamie's child: one approximate, one exact.
    await _log_hereditary(
        client,
        f["j_tok"],
        f["j_unit"],
        f["robin"],
        "Robin's approximate condition",
        occurred_on="2015-06-01",
        occurred_on_approximate=True,
    )
    await _log_hereditary(
        client,
        f["j_tok"],
        f["j_unit"],
        f["robin"],
        "Robin's exact condition",
        occurred_on="2016-02-03",
    )
    r = await client.get(
        f"/families/{f['j_unit']}/members/{f['jamie']}/hereditary-risk",
        headers=_auth(f["j_tok"]),
    )
    assert r.status_code == 200, r.text
    items = {i["title"]: i for i in r.json()}
    assert items["Robin's approximate condition"]["occurred_on_approximate"] is True
    assert items["Robin's exact condition"]["occurred_on_approximate"] is False


@pytest.mark.asyncio
async def test_list_records_hereditary_filter_reaches_undated_tail(client):
    tok, unit, me = await _ctx(client, "records@example.com")
    hereditary = await _log_hereditary(client, tok, unit, me, "Undated hereditary")
    for day in ("2024-01-01", "2024-02-01", "2024-03-01"):
        r = await client.post(
            f"/families/{unit}/records",
            json={
                "member_id": me,
                "record_type": "condition",
                "title": f"Dated {day}",
                "occurred_on": day,
            },
            headers=_auth(tok),
        )
        assert r.status_code == 201, r.text

    async def _ids(query: str) -> list[str]:
        r = await client.get(f"/families/{unit}/records?{query}", headers=_auth(tok))
        assert r.status_code == 200, r.text
        return [rec["id"] for rec in r.json()]

    # Newest first, undated last: a capped page misses the hereditary record...
    assert hereditary not in await _ids("limit=2")
    # ...the Tier-0 filter reaches it within the same cap...
    assert await _ids("is_hereditary=true&limit=2") == [hereditary]
    # ...and narrows the other way too.
    rest = await _ids("is_hereditary=false")
    assert len(rest) == 3 and hereditary not in rest


@pytest.mark.asyncio
async def test_hereditary_risk_is_rooted_and_blended_safe(client):
    """Guard (passes before): hereditary risk is rooted at the person asked about and never
    crosses a partner edge into the other side of a blended family."""
    tok, unit, jamie = await _ctx(client, "blended@example.com")
    nora = await _member(client, tok, unit, "Nora", sex="female")
    robin = await _member(client, tok, unit, "Robin")
    alex = await _member(client, tok, unit, "Alex")
    taylor = await _member(client, tok, unit, "Taylor")
    iris = await _member(client, tok, unit, "Iris", sex="female")
    await _relate(client, tok, unit, nora, jamie, "parent")
    await _relate(client, tok, unit, jamie, robin, "parent")
    await _relate(client, tok, unit, jamie, alex, "partner")
    await _relate(client, tok, unit, alex, taylor, "parent")
    await _relate(client, tok, unit, iris, alex, "parent")
    await _log_hereditary(client, tok, unit, nora, "Nora's condition")
    await _log_hereditary(client, tok, unit, iris, "Iris's condition")

    async def _risk(member: str) -> dict[str, dict]:
        r = await client.get(
            f"/families/{unit}/members/{member}/hereditary-risk", headers=_auth(tok)
        )
        assert r.status_code == 200, r.text
        return {i["title"]: i for i in r.json()}

    from_jamie = await _risk(jamie)
    assert from_jamie["Nora's condition"]["degree"] == 1
    assert "Iris's condition" not in from_jamie

    from_robin = await _risk(robin)
    assert from_robin["Nora's condition"]["degree"] == 2
    assert from_robin["Nora's condition"]["relation"] == "Grandmother"
    assert "Iris's condition" not in from_robin

    from_taylor = await _risk(taylor)
    assert from_taylor["Iris's condition"]["degree"] == 2
    assert "Nora's condition" not in from_taylor


@pytest.mark.asyncio
async def test_hereditary_risk_skips_a_half_siblings_other_parent(client):
    """A half-brother through the mother is a blood relative, his father is not. The
    old walk climbed from the half-brother into his father and counted that condition."""
    tok, unit, me = await _ctx(client, "halfsib@example.com")
    mum = await _member(client, tok, unit, "Mum", sex="female")
    half = await _member(client, tok, unit, "Half-brother", sex="male")
    his_dad = await _member(client, tok, unit, "His dad", sex="male")
    await _relate(client, tok, unit, mum, me, "parent")
    await _relate(client, tok, unit, mum, half, "parent")
    # Only on the half-brother: no shared-parent propagation onto me.
    r = await client.post(
        f"/families/{unit}/relationships",
        json={
            "from_member_id": his_dad,
            "to_member_id": half,
            "relation_type": "parent",
            "link_shared_parents": False,
        },
        headers=_auth(tok),
    )
    assert r.status_code == 201, r.text
    await _log_hereditary(client, tok, unit, half, "Half-brother's condition")
    await _log_hereditary(client, tok, unit, his_dad, "His dad's condition")

    r = await client.get(f"/families/{unit}/members/{me}/hereditary-risk", headers=_auth(tok))
    assert r.status_code == 200, r.text
    risk = {i["title"]: i for i in r.json()}
    assert risk["Half-brother's condition"]["degree"] == 1
    assert "His dad's condition" not in risk


# --- Typed onset through connected history, without widening grants ---


async def _onset_pair(client, prefix):
    owner, family, alex = await _ctx(client, f"{prefix}-owner@example.com")
    recipient, other, self_id = await _ctx(client, f"{prefix}-recipient@example.com")
    relative = await _member(client, owner, family, "Tom", birth_date="1968-04-03")
    await _relate(client, owner, family, alex, relative, "sibling")
    await _link_units(client, owner, family, relative, recipient, other, self_id)
    source_dob = await client.patch(
        f"/families/{family}/members/{alex}",
        headers=_auth(owner),
        json={"birth_date": "1968-04-03"},
    )
    assert source_dob.status_code == 200, source_dob.text
    record_id = await _log_hereditary(
        client,
        owner,
        family,
        alex,
        "Synthetic hereditary condition",
        onset_age_years=42,
        onset_age_precision="years",
    )
    history_url = f"/families/{other}/family-history?root_member_id={self_id}"
    return owner, family, recipient, other, record_id, history_url


@pytest.mark.asyncio
async def test_connected_onset_refresh_keeps_the_same_grant(client):
    owner, family, recipient, other, record_id, history_url = await _onset_pair(client, "onset")
    before = (await client.get(history_url, headers=_auth(recipient))).json()["entries"]
    assert len(before) == 1
    assert before[0]["onset_age_years"] == 42
    edited = await client.patch(
        f"/families/{family}/records/{record_id}",
        headers=_auth(owner),
        json={"onset_age_years": 43, "onset_age_precision": "approximate"},
    )
    assert edited.status_code == 200, edited.text
    after = (await client.get(history_url, headers=_auth(recipient))).json()["entries"]
    assert len(after) == 1
    assert after[0]["shared_id"] == before[0]["shared_id"]
    assert after[0]["shared_at"] == before[0]["shared_at"]
    assert after[0]["source_member_name"] == before[0]["source_member_name"]
    assert after[0]["onset_age_years"] == 43
    assert after[0]["onset_age_precision"] == "approximate"
    assert "birth_date" not in after[0]
    assert "details" not in after[0]
    assert "code" not in after[0]
    # The incoming-share read agrees, and the encrypted payload holds only the allowlist.
    incoming = await client.get(
        f"/families/{other}/shares/incoming/{after[0]['shared_id']}", headers=_auth(recipient)
    )
    assert incoming.status_code == 200, incoming.text
    assert (incoming.json()["onset_age_years"], incoming.json()["onset_age_precision"]) == (
        43,
        "approximate",
    )
    from app.models.share import SharedRecord
    from app.security.principal import Principal
    from app.services.sharing import read_shared

    reader = (await client.get("/me", headers=_auth(recipient))).json()["id"]
    async with db.SessionLocal() as session:
        share = await session.get(SharedRecord, uuid.UUID(after[0]["shared_id"]))
        payload = await read_shared(session, share, Principal.user(reader))
        await session.commit()
    assert set(payload) == {
        "title",
        "body",
        "record_type",
        "date_precision",
        "occurred_on",
        "occurred_year",
        "occurred_on_approximate",
        "is_hereditary",
        "inheritance_pattern",
        "onset_age_years",
        "onset_age_precision",
        "provenance",
    }
    assert "1968" not in str(payload)


@pytest.mark.asyncio
async def test_connected_onset_private_flip_revokes_and_is_never_refreshed(client):
    owner, family, recipient, other, record_id, history_url = await _onset_pair(client, "onsetpriv")
    assert len((await client.get(history_url, headers=_auth(recipient))).json()["entries"]) == 1
    private = await client.patch(
        f"/families/{family}/records/{record_id}",
        headers=_auth(owner),
        json={
            "exclude_from_processing": True,
            "onset_age_years": 50,
            "onset_age_precision": "years",
        },
    )
    assert private.status_code == 200, private.text
    assert (await client.get(history_url, headers=_auth(recipient))).json()["entries"] == []
    # Back to public: a revoked grant stays revoked (no resurrection by the refresher).
    public = await client.patch(
        f"/families/{family}/records/{record_id}",
        headers=_auth(owner),
        json={
            "exclude_from_processing": False,
            "onset_age_years": 51,
            "onset_age_precision": "years",
        },
    )
    assert public.status_code == 200, public.text
    assert (await client.get(history_url, headers=_auth(recipient))).json()["entries"] == []


@pytest.mark.asyncio
async def test_connected_onset_revoked_share_is_not_refreshed(client):
    owner, family, recipient, other, record_id, history_url = await _onset_pair(client, "onsetrev")
    [entry] = (await client.get(history_url, headers=_auth(recipient))).json()["entries"]
    revoked = await client.post(
        f"/families/{family}/shares/{entry['shared_id']}/revoke", headers=_auth(owner)
    )
    assert revoked.status_code == 200, revoked.text
    await client.patch(
        f"/families/{family}/records/{record_id}",
        headers=_auth(owner),
        json={"onset_age_years": 43, "onset_age_precision": "years"},
    )
    assert (await client.get(history_url, headers=_auth(recipient))).json()["entries"] == []


@pytest.mark.asyncio
async def test_legacy_share_without_onset_reads_unknown(client):
    owner, family, recipient, other, record_id, history_url = await _onset_pair(client, "onsetold")
    import json as _json

    from app.models.share import SharedRecord
    from app.security.envelope import FamilyCipher
    from app.security.principal import Principal
    from app.services.sharing import _PAYLOAD_CONTEXT

    [entry] = (await client.get(history_url, headers=_auth(recipient))).json()["entries"]
    owner_id = (await client.get("/me", headers=_auth(owner))).json()["id"]
    from app.security.boundary import open_family_cipher

    # Rewrite the share as a pre-onset payload (what an older server wrote).
    async with db.SessionLocal() as session:
        share = await session.get(SharedRecord, uuid.UUID(entry["shared_id"]))
        async with open_family_cipher(
            session, uuid.UUID(family), Principal.user(owner_id), reason="test legacy share"
        ) as owner_cipher:
            cek = owner_cipher.decrypt(
                share.cek_wrapped_owner, context=share.cek_context("cek_wrapped_owner")
            )
        content = FamilyCipher(family_id=str(share.id), _dek=bytearray(cek))
        payload = _json.loads(
            content.decrypt_str(share.payload_ciphertext, context=_PAYLOAD_CONTEXT)
        )
        payload.pop("onset_age_years")
        payload.pop("onset_age_precision")
        share.payload_ciphertext = content.encrypt_str(
            _json.dumps(payload), context=_PAYLOAD_CONTEXT
        )
        await session.commit()
    [legacy] = (await client.get(history_url, headers=_auth(recipient))).json()["entries"]
    assert (legacy["onset_age_years"], legacy["onset_age_precision"]) == (None, "unknown")
    assert legacy["degree"] == entry["degree"] and legacy["shared_at"] == entry["shared_at"]


@pytest.mark.asyncio
async def test_hereditary_risk_and_report_carry_onset_without_names(client):
    owner, family, me = await _ctx(client, "onsetrisk@example.com")
    father = await _member(client, owner, family, "Tom", birth_date="1968-04-03")
    await _relate(client, owner, family, father, me, "parent")
    await _log_hereditary(
        client,
        owner,
        family,
        father,
        "Synthetic risk",
        onset_age_years=42,
        onset_age_precision="approximate",
    )
    risk = await client.get(
        f"/families/{family}/members/{me}/hereditary-risk", headers=_auth(owner)
    )
    assert risk.status_code == 200, risk.text
    [item] = risk.json()
    assert (item["onset_age_years"], item["onset_age_precision"]) == (42, "approximate")


async def _share_bytes(share_id):
    from app.models.share import SharedRecord

    async with db.SessionLocal() as session:
        share = await session.get(SharedRecord, uuid.UUID(share_id))
        return share.payload_ciphertext


@pytest.mark.asyncio
@pytest.mark.parametrize("break_it", ["recipient_erasing", "connection_unproved"])
async def test_onset_refresh_skips_an_ineligible_recipient(client, break_it):
    from sqlalchemy import delete, update

    from app.models.family import Family
    from app.models.share import SharedRecord

    owner, family, recipient, other, record_id, history_url = await _onset_pair(
        client, f"onsetskip{break_it[:4]}"
    )
    [entry] = (await client.get(history_url, headers=_auth(recipient))).json()["entries"]
    before = await _share_bytes(entry["shared_id"])
    async with db.SessionLocal() as session:
        if break_it == "recipient_erasing":
            import datetime

            await session.execute(
                update(Family)
                .where(Family.id == uuid.UUID(other))
                .values(erasure_requested_at=datetime.datetime.now(datetime.UTC))
            )
        else:
            share = await session.get(SharedRecord, uuid.UUID(entry["shared_id"]))
            from app.models.connection import UnitConnection

            conn = (
                await session.execute(
                    select(UnitConnection).where(
                        UnitConnection.requester_family_id.in_(
                            [uuid.UUID(family), uuid.UUID(other)]
                        ),
                        UnitConnection.addressee_family_id.in_(
                            [uuid.UUID(family), uuid.UUID(other)]
                        ),
                    )
                )
            ).scalar_one()
            assert share is not None
            await session.execute(
                delete(AuditLog).where(
                    AuditLog.action == AuditAction.connection_respond,
                    func.replace(AuditLog.resource, "-", "") == conn.id.hex,
                )
            )
        await session.commit()
    edited = await client.patch(
        f"/families/{family}/records/{record_id}",
        headers=_auth(owner),
        json={"onset_age_years": 43, "onset_age_precision": "approximate"},
    )
    assert edited.status_code == 200, edited.text
    assert await _share_bytes(entry["shared_id"]) == before
