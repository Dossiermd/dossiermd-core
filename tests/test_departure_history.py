"""Uncertain legacy period identity must survive every way of taking a copy."""

import datetime
import io
import json
import uuid
import zipfile

import pytest
from sqlalchemy import func, select, update

from app import db
from app.config import get_settings
from app.models.family import Family
from app.models.supplement import Supplement, SupplementSpan
from app.services import moveout
from tests.account_acceptance import valid_acceptance
from tests.invitation_helpers import complete_invite_signup
from tests.recent_auth_cases import proof_headers
from tests.test_api_v1 import _auth, _ctx
from tests.test_graduation import PASSWORD, _add_member, _graduation_invite
from tests.test_leave_family import _add_subject, _self_member
from tests.test_regimen_history import _clock, _stored_spans, _three_periods


def _rewrite_periods(blob, change):
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(blob)) as src, zipfile.ZipFile(out, "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == "data/supplements.json":
                rows = json.loads(data)
                change(rows[0])
                data = json.dumps(rows).encode()
            dst.writestr(name, data)
    return out.getvalue()


async def _assert_copy(client, monkeypatch, path, *, malformed=False, mail):
    token, family, member = await _ctx(client, f"copy-{uuid.uuid4()}@example.com")
    subject_token = token
    if path == "graduation":
        member = (await _add_member(client, token, family, "Synthetic adult"))["id"]
    elif path != "archive":
        subject_token = await _add_subject(
            client, token, family, f"subject-{uuid.uuid4()}@example.com", mail=mail
        )
        member = (await _self_member(client, subject_token, family))["id"]
    _clock(monkeypatch, "2026-01-01")
    response = await client.post(
        f"/families/{family}/supplements",
        headers=_auth(token),
        json={"member_id": member, "name": "Synthetic regimen", "started_on": "2026-01-01"},
    )
    assert response.status_code == 201, response.text
    sid = response.json()["id"]
    url = f"/families/{family}/supplements/{sid}"
    for day, active in (
        ("2026-03-01", False),
        ("2026-08-01", True),
        ("2026-09-01", False),
        ("2026-10-13", True),
        ("2026-10-20", False),
    ):
        _clock(monkeypatch, day)
        # An explicit null keeps the item's own end date unset; a plain stop is dated.
        body = {"active": True} if active else {"active": False, "ended_on": None}
        response = await client.patch(url, headers=_auth(token), json=body)
        assert response.status_code == 200, response.text
    expected = response.json()
    assert expected["ended_on"] is None
    async with db.SessionLocal() as session:
        await session.execute(
            update(SupplementSpan)
            .where(SupplementSpan.supplement_id == uuid.UUID(sid))
            .values(created_at=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC))
        )
        await session.commit()
        families_before = await session.scalar(select(func.count()).select_from(Family))
    source_before = await _stored_spans(sid)
    if malformed:
        original_build = moveout.build_portable_archive

        async def corrupt_build(*args, **kwargs):
            spool, filename = await original_build(*args, **kwargs)
            blob = _rewrite_periods(spool.read(), lambda row: row["spans"][0].update(ordinal=-1))
            spool.seek(0)
            spool.truncate()
            spool.write(blob)
            spool.seek(0)
            return spool, filename

        monkeypatch.setattr(moveout, "build_portable_archive", corrupt_build)

    async def check_failure(response):
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == (
            "We couldn't copy this person's regimen history. Try again, or contact support if it keeps happening."
        )
        assert await _stored_spans(sid) == source_before
        async with db.SessionLocal() as session:
            assert await session.scalar(select(func.count()).select_from(Family)) == families_before

    if path == "archive":
        archive = await client.get(
            f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
        )
        assert archive.status_code == 200, archive.text
        with zipfile.ZipFile(io.BytesIO(archive.content)) as zf:
            row = json.loads(zf.read("data/supplements.json"))[0]
        assert row["period_order_ambiguous"] is True
        subject_token, destination, _ = await _ctx(client, f"dest-{uuid.uuid4()}@example.com")
        response = await client.post(
            f"/families/{destination}/archive/import",
            headers=_auth(subject_token),
            files={"file": ("archive.zip", archive.content, "application/zip")},
        )
        assert response.status_code == 200, response.text
    else:
        # Internal person copies must work even when patient archive import is disabled.
        monkeypatch.setattr(get_settings(), "archive_import_enabled", False)
        if path == "move-out":
            response = await client.post(
                f"/families/{family}/members/{member}/move-out",
                headers=_auth(subject_token),
                json={"create_connection": False, "password": "correct horse battery staple"},
            )
            if malformed:
                return await check_failure(response)
            assert response.status_code == 200, response.text
            destination = response.json()["new_family_id"]
        elif path == "leave":
            response = await client.post(
                f"/families/{family}/leave",
                headers=_auth(subject_token),
                json={"stays": "everything", "take_copy": True, "password": PASSWORD},
            )
            if malformed:
                return await check_failure(response)
            assert response.status_code == 202, response.text
            destination = response.json()["copy_family_id"]
        else:
            invite = await _graduation_invite(
                client,
                token,
                family,
                member,
                f"adult-{uuid.uuid4()}@example.com",
                create_connection=False,
            )
            assert invite.status_code == 201, invite.text
            response = await complete_invite_signup(
                client,
                mail,
                path="/auth/register-and-graduate",
                body={
                    "acceptance": valid_acceptance(),
                    "token": invite.json()["token"],
                    "password": PASSWORD,
                    "country": "GB",
                },
            )
            if malformed:
                return await check_failure(response)
            assert response.status_code == 201, response.text
            subject_token = response.json()["access_token"]
            me = await client.get("/me", headers=_auth(subject_token))
            destination = me.json()["units"][0]["id"]
    response = await client.get(
        f"/families/{destination}/supplements",
        headers=_auth(subject_token),
        params={"include_inactive": True},
    )
    assert response.status_code == 200, response.text
    assert len(response.json()) == 1
    copied = response.json()[0]
    assert copied["spans"] == expected["spans"]
    assert copied["started_on"] == expected["started_on"]
    assert copied["ended_on"] is None
    copied_id = copied["id"]
    before = await _stored_spans(copied_id)
    async with db.SessionLocal() as session:
        spans = (
            await session.scalars(
                select(SupplementSpan).where(SupplementSpan.supplement_id == uuid.UUID(copied_id))
            )
        ).all()
        assert len(spans) == 3
        assert len({sp.created_at for sp in spans}) == 1
    for patch in ({"ended_on": "2026-10-19"}, {"started_on": None}, {"started_on": "2026-10-15"}):
        response = await client.patch(
            f"/families/{destination}/supplements/{copied_id}",
            headers=_auth(subject_token),
            json={**patch, "notes": "Must not be saved"},
        )
        assert response.status_code == 409, response.text
        assert await _stored_spans(copied_id) == before
        current = await client.get(
            f"/families/{destination}/supplements",
            headers=_auth(subject_token),
            params={"include_inactive": True},
        )
        assert current.json()[0] == copied


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["archive", "move-out", "graduation", "leave"])
async def test_legacy_tied_history_can_be_copied(client, monkeypatch, path, *, mail):
    await _assert_copy(client, monkeypatch, path, mail=mail)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["archive", "move-out", "graduation", "leave"])
async def test_legacy_tied_history_can_be_copied_pg(pg_client, monkeypatch, path, *, mail):
    await _assert_copy(pg_client, monkeypatch, path, mail=mail)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["move-out", "graduation", "leave"])
async def test_malformed_period_metadata_does_not_crash_departure(
    client, monkeypatch, path, *, mail
):
    await _assert_copy(client, monkeypatch, path, malformed=True, mail=mail)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["move-out", "graduation", "leave"])
async def test_malformed_period_metadata_does_not_crash_departure_pg(
    pg_client, monkeypatch, path, *, mail
):
    await _assert_copy(pg_client, monkeypatch, path, malformed=True, mail=mail)


@pytest.mark.asyncio
@pytest.mark.parametrize("flag_only", [False, True], ids=["creation-groups", "round-3-flag"])
async def test_import_does_not_select_older_matching_end_from_uncertain_newest_pair(
    client, monkeypatch, flag_only
):
    token, family, sid, url, _ = await _three_periods(
        client, monkeypatch, f"mixed-ties-{uuid.uuid4()}@example.com"
    )
    _clock(monkeypatch, "2026-10-20")
    response = await client.patch(
        url, headers=_auth(token), json={"active": False, "ended_on": None}
    )
    assert response.status_code == 200, response.text
    expected = response.json()["spans"]
    async with db.SessionLocal() as session:
        spans = (
            await session.scalars(
                select(SupplementSpan)
                .where(SupplementSpan.supplement_id == uuid.UUID(sid))
                .order_by(SupplementSpan.started_on)
            )
        ).all()
        spans[0].created_at = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
        for span in spans[1:]:
            span.created_at = datetime.datetime(2026, 8, 1, tzinfo=datetime.UTC)
        supp = await session.get(Supplement, uuid.UUID(sid))
        supp.ended_on = datetime.date(2026, 3, 1)
        await session.commit()
    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert archive.status_code == 200, archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zf:
        exported = json.loads(zf.read("data/supplements.json"))[0]
    assert exported["period_order_ambiguous"] is True
    assert [sp["creation_group"] for sp in exported["spans"]] == [0, 1, 1]
    blob = archive.content
    if flag_only:

        def remove_groups(row):
            for sp in row["spans"]:
                sp.pop("creation_group")

        blob = _rewrite_periods(blob, remove_groups)
    dest_token, destination, _ = await _ctx(client, f"mixed-copy-{uuid.uuid4()}@example.com")
    response = await client.post(
        f"/families/{destination}/archive/import",
        headers=_auth(dest_token),
        files={"file": ("archive.zip", blob, "application/zip")},
    )
    assert response.status_code == 200, response.text
    rows = await client.get(
        f"/families/{destination}/supplements",
        headers=_auth(dest_token),
        params={"include_inactive": True},
    )
    copied = rows.json()[0]
    assert copied["spans"] == expected
    before = await _stored_spans(copied["id"])
    response = await client.patch(
        f"/families/{destination}/supplements/{copied['id']}",
        headers=_auth(dest_token),
        json={"ended_on": "2026-10-19", "notes": "Must not be saved"},
    )
    assert response.status_code == 409, response.text
    assert await _stored_spans(copied["id"]) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("group", [None, "1", -1, 0, 99, True])
async def test_malformed_creation_groups_are_rejected_before_import_writes(
    client, monkeypatch, group
):
    token, family, _, _, _ = await _three_periods(
        client, monkeypatch, f"invalid-group-{uuid.uuid4()}@example.com"
    )
    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert archive.status_code == 200, archive.text
    blob = _rewrite_periods(
        archive.content, lambda row: row["spans"][-1].update(creation_group=group)
    )
    dest_token, destination, _ = await _ctx(client, f"invalid-copy-{uuid.uuid4()}@example.com")
    response = await client.post(
        f"/families/{destination}/archive/import",
        headers=_auth(dest_token),
        files={"file": ("archive.zip", blob, "application/zip")},
    )
    assert response.status_code == 409, response.text
    rows = await client.get(f"/families/{destination}/members", headers=_auth(dest_token))
    assert len(rows.json()) == 1
    rows = await client.get(f"/families/{destination}/supplements", headers=_auth(dest_token))
    assert rows.json() == []
