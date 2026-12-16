"""An exact date of birth survives the family's own exports (ARCH-BD).

The portable archive's ``data/members.json`` (and the offline viewer's members shard, a
copy of it) and the readable JSON export used to carry only ``birth_year``, and neither
importer read a date back: a re-imported archive silently lost every exact date of birth
(growth charts and vaccine timing stopped working) and the viewer told every archive holder
the archive "records no date of birth". ``birth_date`` is Tier-0 and already returned to the
same family by ``FamilyMemberOut`` — this is the family's own egress, nothing third-party.
"""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from tests.recent_auth_cases import proof_headers
from tests.test_portable import _auth, _ctx
from tests.test_viewer_emit import shard_payload

BIRTH_DATE = "2019-06-01"


async def _archive_with_a_dated_child(client, email: str) -> tuple[bytes, str, str]:
    """A unit holding one relative with an exact date of birth; returns its archive bytes."""
    token, unit_id, _ = await _ctx(client, email)
    resp = await client.post(
        f"/families/{unit_id}/members",
        json={"display_name": "Robin", "birth_year": 2019, "birth_date": BIRTH_DATE},
        headers=_auth(token),
    )
    assert resp.status_code in (200, 201), resp.text
    archive = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert archive.status_code == 200, archive.text
    return archive.content, token, unit_id


async def _import_archive(client, email: str, archive: bytes) -> tuple[str, str]:
    token, unit_id, _ = await _ctx(client, email)
    imp = await client.post(
        f"/families/{unit_id}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=_auth(token),
    )
    assert imp.status_code == 200, imp.text
    return token, unit_id


async def _robin(client, token: str, unit_id: str) -> dict:
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    return next(m for m in members if m["display_name"] == "Robin")


@pytest.mark.asyncio
async def test_archive_members_carry_birth_date(client):
    archive, *_ = await _archive_with_a_dated_child(client, "bd-arch@example.com")
    z = zipfile.ZipFile(io.BytesIO(archive))

    rows = json.loads(z.read("data/members.json"))
    robin = next(m for m in rows if m["display_name"] == "Robin")
    assert robin["birth_date"] == BIRTH_DATE

    # The offline viewer reads its own copy of the rows — it must carry the date too, or
    # its growth charts say the archive records no date of birth.
    boot = shard_payload(z.read("viewer/data/boot.js").decode(), "boot")
    entry = next(d for d in boot["datasets"] if d["key"] == "members")
    shard_rows = []
    for part, name in enumerate(entry["files"]):
        payload = shard_payload(z.read(f"viewer/data/{name}").decode(), "members", part)
        shard_rows.extend(payload["rows"])
    shard_robin = next(m for m in shard_rows if m["display_name"] == "Robin")
    assert shard_robin["birth_date"] == BIRTH_DATE


@pytest.mark.asyncio
async def test_archive_import_round_trips_birth_date(client):
    archive, *_ = await _archive_with_a_dated_child(client, "bd-src@example.com")
    token2, unit2 = await _import_archive(client, "bd-dst@example.com", archive)

    assert (await _robin(client, token2, unit2))["birth_date"] == BIRTH_DATE


@pytest.mark.asyncio
async def test_readable_export_round_trips_birth_date(client):
    token, unit_id, _ = await _ctx(client, "bd-export@example.com")
    resp = await client.post(
        f"/families/{unit_id}/members",
        json={"display_name": "Robin", "birth_year": 2019, "birth_date": BIRTH_DATE},
        headers=_auth(token),
    )
    assert resp.status_code in (200, 201), resp.text

    exp = await client.get(
        f"/families/{unit_id}/export",
        params={"fmt": "json"},
        headers=await proof_headers(client, _auth(token), unit_id),
    )
    assert exp.status_code == 200, exp.text
    export = exp.json()
    robin = next(m for m in export["members"] if m["display_name"] == "Robin")
    assert robin["birth_date"] == BIRTH_DATE

    token2, unit2, _ = await _ctx(client, "bd-export-dst@example.com")
    imp = await client.post(f"/families/{unit2}/import", json=export, headers=_auth(token2))
    assert imp.status_code == 200, imp.text
    assert (await _robin(client, token2, unit2))["birth_date"] == BIRTH_DATE


@pytest.mark.asyncio
async def test_legacy_archive_without_birth_date_still_imports(client):
    """Guard (passes before the fix): an archive written before members carried
    ``birth_date`` has no such key — it must import exactly as it always did."""
    archive, *_ = await _archive_with_a_dated_child(client, "bd-legacy@example.com")
    src = zipfile.ZipFile(io.BytesIO(archive))
    rows = json.loads(src.read("data/members.json"))
    for row in rows:
        row.pop("birth_date", None)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
        for info in src.infolist():
            if info.filename == "data/members.json":
                out.writestr(info.filename, json.dumps(rows))
            else:
                out.writestr(info.filename, src.read(info.filename))

    token2, unit2 = await _import_archive(client, "bd-legacy-dst@example.com", buf.getvalue())

    robin = await _robin(client, token2, unit2)
    assert robin["birth_date"] is None
    assert robin["birth_year"] == 2019


# --- malformed life dates: a clean 422, never a 500 with the value in the log --------------

_BAD_LIFE_DATES = [
    ("birth_date", "PHI-not-a-date-1987"),
    ("deceased_on", "PHI-not-a-date-2001"),
    ("birth_date", 19870412),  # non-string: fromisoformat raised TypeError
]


def _rewrite_members(archive: bytes, field: str, value) -> bytes:
    src = zipfile.ZipFile(io.BytesIO(archive))
    rows = json.loads(src.read("data/members.json"))
    for row in rows:
        if row["display_name"] == "Robin":
            row[field] = value
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
        for info in src.infolist():
            data = (
                json.dumps(rows).encode()
                if info.filename == "data/members.json"
                else src.read(info.filename)
            )
            out.writestr(info.filename, data)
    return buf.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize(("field", "value"), _BAD_LIFE_DATES)
async def test_tree_import_with_a_malformed_life_date_is_a_clean_422(client, caplog, field, value):
    token, unit_id, _ = await _ctx(
        client, f"bd-bad-tree-{field}-{type(value).__name__}@example.com"
    )
    resp = await client.post(
        f"/families/{unit_id}/members",
        json={"display_name": "Robin", "birth_year": 2019, "birth_date": BIRTH_DATE},
        headers=_auth(token),
    )
    assert resp.status_code in (200, 201), resp.text
    export = (
        await client.get(
            f"/families/{unit_id}/export",
            params={"fmt": "json"},
            headers=await proof_headers(client, _auth(token), unit_id),
        )
    ).json()
    next(m for m in export["members"] if m["display_name"] == "Robin")[field] = value

    token2, unit2, _ = await _ctx(
        client, f"bd-bad-tree-dst-{field}-{type(value).__name__}@example.com"
    )
    imp = await client.post(f"/families/{unit2}/import", json=export, headers=_auth(token2))
    assert imp.status_code == 422, imp.text
    assert field in imp.text
    assert str(value) not in imp.text
    assert str(value) not in caplog.text
    # Nothing landed: the import is all-or-nothing.
    members = (await client.get(f"/families/{unit2}/members", headers=_auth(token2))).json()
    assert all(m["display_name"] != "Robin" for m in members)


@pytest.mark.asyncio
@pytest.mark.parametrize(("field", "value"), _BAD_LIFE_DATES)
async def test_archive_import_with_a_malformed_life_date_is_a_clean_422(
    client, caplog, field, value
):
    tag = f"{field}-{type(value).__name__}"
    archive, *_ = await _archive_with_a_dated_child(client, f"bd-bad-arch-{tag}@example.com")
    bad = _rewrite_members(archive, field, value)

    token2, unit2, _ = await _ctx(client, f"bd-bad-arch-dst-{tag}@example.com")
    imp = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", bad, "application/zip")},
        headers=_auth(token2),
    )
    assert imp.status_code == 422, imp.text
    assert field in imp.text
    assert str(value) not in imp.text
    assert str(value) not in caplog.text
    members = (await client.get(f"/families/{unit2}/members", headers=_auth(token2))).json()
    assert all(m["display_name"] != "Robin" for m in members)
