# ruff: noqa: F811 — pytest discovers explicitly imported fixtures.
"""Export then import a family tree (structure + records) into another unit."""

from __future__ import annotations

import io
import zipfile

import pytest

from tests.account_acceptance import valid_acceptance
from tests.edition import requires_hosted
from tests.recent_auth_cases import clock, egress_actor, proof_headers, receipt_store  # noqa: F401
from tests.target_policy_helpers import hosted_billing_on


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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "role,backup_status", [("viewer", 403), ("member", 403), ("admin", 200), ("owner", 200)]
)
async def test_viewer_cannot_download_backup(client, role, backup_status, *, mail):
    from tests.erasure_helpers import _add_co_member

    owner, unit, _ = await _ctx(client, "backup-owner@example.com")
    co = await _add_co_member(client, owner, unit, "backup-co@example.com", mail=mail)
    co_id = (await client.get("/me", headers=_auth(co))).json()["id"]
    changed = await client.patch(
        f"/families/{unit}/memberships/{co_id}", json={"role": role}, headers=_auth(owner)
    )
    assert changed.status_code == 200, changed.text
    backup_headers = (
        await proof_headers(client, _auth(co), unit) if backup_status == 200 else _auth(co)
    )
    backup = await client.get(f"/families/{unit}/backup", headers=backup_headers)
    assert backup.status_code == backup_status
    export = await client.get(
        f"/families/{unit}/export", headers=await proof_headers(client, _auth(co), unit)
    )
    assert export.status_code == 200 and export.json()["format"] == "dossiermd.export.v1"


@pytest.mark.asyncio
async def test_export_includes_relationships_and_hereditary(client):
    token, unit_id, me = await _ctx(client, "ana@example.com")
    dad = (
        await client.post(
            f"/families/{unit_id}/members",
            json={"display_name": "Dad", "sex": "male", "birth_year": 1955},
            headers=_auth(token),
        )
    ).json()["id"]
    await client.post(
        f"/families/{unit_id}/relationships",
        json={"from_member_id": dad, "to_member_id": me, "relation_type": "parent"},
        headers=_auth(token),
    )
    await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": dad,
            "record_type": "condition",
            "title": "Type 2 Diabetes",
            "is_hereditary": True,
            "inheritance_pattern": "multifactorial",
        },
        headers=_auth(token),
    )

    export = (
        await client.get(
            f"/families/{unit_id}/export",
            headers=await proof_headers(client, _auth(token), unit_id),
        )
    ).json()
    assert export["format"] == "dossiermd.export.v1"
    assert any(r["relation_type"] == "parent" for r in export["relationships"])
    dad_member = next(m for m in export["members"] if m["display_name"] == "Dad")
    assert dad_member["sex"] == "male" and dad_member["birth_year"] == 1955
    assert any(rec["is_hereditary"] for rec in export["records"])


@pytest.mark.asyncio
async def test_export_then_import_into_another_unit(client):
    src_token, src_unit, src_self = await _ctx(client, "bea@example.com")

    async def add(name: str) -> str:
        return (
            await client.post(
                f"/families/{src_unit}/members",
                json={"display_name": name},
                headers=_auth(src_token),
            )
        ).json()["id"]

    dad = await add("Dad")
    grandpa = await add("Grandpa")
    for frm, to in [(dad, src_self), (grandpa, dad)]:
        await client.post(
            f"/families/{src_unit}/relationships",
            json={"from_member_id": frm, "to_member_id": to, "relation_type": "parent"},
            headers=_auth(src_token),
        )
    await client.post(
        f"/families/{src_unit}/records",
        json={"member_id": dad, "record_type": "condition", "title": "Glaucoma"},
        headers=_auth(src_token),
    )

    export = (
        await client.get(
            f"/families/{src_unit}/export",
            headers=await proof_headers(client, _auth(src_token), src_unit),
        )
    ).json()

    # Import into a different user's unit.
    dst_token, dst_unit, _ = await _ctx(client, "cleo@example.com")
    result = await client.post(
        f"/families/{dst_unit}/import", json=export, headers=_auth(dst_token)
    )
    assert result.status_code == 200, result.text
    counts = result.json()
    # Source had self + Dad + Grandpa = 3 members, 2 relationships, 1 record.
    assert counts["members"] == 3
    assert counts["relationships"] == 2
    assert counts["records"] == 1

    # Imported people are not marked self, and the tree reconstructs.
    dst_members = (
        await client.get(f"/families/{dst_unit}/members", headers=_auth(dst_token))
    ).json()
    imported_selves = [m for m in dst_members if m["is_self"] and m["display_name"] != "cleo"]
    assert imported_selves == []
    names = {m["display_name"] for m in dst_members}
    assert {"Dad", "Grandpa"} <= names


@pytest.mark.asyncio
async def test_import_structure_only(client):
    src_token, src_unit, src_self = await _ctx(client, "deb@example.com")
    dad = (
        await client.post(
            f"/families/{src_unit}/members",
            json={"display_name": "Dad"},
            headers=_auth(src_token),
        )
    ).json()["id"]
    await client.post(
        f"/families/{src_unit}/records",
        json={"member_id": dad, "record_type": "condition", "title": "Secret"},
        headers=_auth(src_token),
    )
    export = (
        await client.get(
            f"/families/{src_unit}/export",
            headers=await proof_headers(client, _auth(src_token), src_unit),
        )
    ).json()

    dst_token, dst_unit, _ = await _ctx(client, "evan@example.com")
    result = await client.post(
        f"/families/{dst_unit}/import?include_records=false",
        json=export,
        headers=_auth(dst_token),
    )
    assert result.json()["records"] == 0
    assert result.json()["members"] == 2  # self + Dad


@pytest.mark.asyncio
async def test_non_admin_cannot_import(client):
    src_token, src_unit, _ = await _ctx(client, "fred@example.com")
    export = (
        await client.get(
            f"/families/{src_unit}/export",
            headers=await proof_headers(client, _auth(src_token), src_unit),
        )
    ).json()
    outsider_token, _, _ = await _ctx(client, "greg@example.com")
    # Outsider importing into the source unit they don't belong to.
    resp = await client.post(
        f"/families/{src_unit}/import", json=export, headers=_auth(outsider_token)
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_legacy_readable_formats_keep_record_scope_when_measurements_exist(client):
    from tests.test_scaling_backup import _seed

    token, family, member = await _ctx(client, "legacy-readable-scope@example.com")
    ids = await _seed(client, token, family, member)
    response = await client.get(
        f"/families/{family}/export", headers=await proof_headers(client, _auth(token), family)
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert "measurements" not in data
    assert ids["record_id"] in {r["id"] for r in data["records"]}
    assert ids["document_id"] in {d["id"] for d in data["documents"]}
    response = await client.get(
        f"/families/{family}/export",
        headers=await proof_headers(client, _auth(token), family),
        params={"fmt": "fhir"},
    )
    assert response.status_code == 200, response.text
    resources = [entry["resource"] for entry in response.json()["entry"]]
    assert ids["record_id"] in {r["id"] for r in resources}
    assert ids["measurement_id"] not in {r["id"] for r in resources}
    assert not any(r["resourceType"] == "Observation" for r in resources)


async def test_family_import_preserves_destination_inbound_account_setting(client):
    from sqlalchemy import select

    from app import db
    from app.models.inbound_mail import InboundAddress
    from tests.inbound_consent_helpers import assert_no_authority_bytes, seed_inbound_state

    source, source_family, source_member = await _ctx(client, "mail-export@example.com")
    destination, dest_family, dest_member = await _ctx(client, "mail-import@example.com")
    await seed_inbound_state(source, source_family, source_member)
    user, _, _ = await seed_inbound_state(
        destination, dest_family, dest_member, file_document=False, capability="npqrstuvwxyz"
    )
    async with db.SessionLocal() as session:
        before = (
            (
                await session.execute(
                    select(InboundAddress.__table__).where(InboundAddress.user_id == user.id)
                )
            )
            .mappings()
            .all()
        )
    exported = await client.get(
        f"/families/{source_family}/export",
        headers=await proof_headers(client, _auth(source), source_family),
    )
    assert exported.status_code == 200, exported.text
    assert_no_authority_bytes(exported.content)
    imported = await client.post(
        f"/families/{dest_family}/import", headers=_auth(destination), json=exported.json()
    )
    assert imported.status_code == 200, imported.text
    async with db.SessionLocal() as session:
        after = (
            (
                await session.execute(
                    select(InboundAddress.__table__).where(InboundAddress.user_id == user.id)
                )
            )
            .mappings()
            .all()
        )
    assert after == before


@pytest.mark.asyncio
async def test_json_and_fhir_contents_match_their_separate_help_claims(
    client, egress_actor, receipt_store
):
    from tests.recent_auth_cases import mint_receipt
    from tests.test_scaling_backup import DOC_BYTES, _seed

    actor = egress_actor
    seeded = await _seed(client, actor.token, actor.family_id, actor.self_id)
    base = f"/families/{actor.family_id}"
    person = await client.post(
        f"{base}/members",
        headers=actor.headers,
        json={"display_name": "Portability Parent"},
    )
    assert person.status_code == 201, person.text
    parent_id = person.json()["id"]
    relationship = await client.post(
        f"{base}/relationships",
        headers=actor.headers,
        json={
            "from_member_id": parent_id,
            "to_member_id": actor.self_id,
            "relation_type": "parent",
        },
    )
    assert relationship.status_code == 201, relationship.text
    headers = await mint_receipt(client, actor)
    json_reply = await client.get(f"{base}/export?fmt=json", headers=headers)
    fhir_reply = await client.get(f"{base}/export?fmt=fhir", headers=headers)
    assert json_reply.status_code == fhir_reply.status_code == 200
    data = json_reply.json()
    assert {m["id"] for m in data["members"]} == {actor.self_id, parent_id}
    assert any(
        r["from_member_id"] == parent_id and r["to_member_id"] == actor.self_id
        for r in data["relationships"]
    )
    document = next(d for d in data["documents"] if d["id"] == seeded["document_id"])
    assert document["filename"] == "report.pdf"
    assert document["size_bytes"] == len(DOC_BYTES)
    assert not {"file_bytes", "bytes", "file_ciphertext", "blob_ref"} & document.keys()
    bundle = fhir_reply.json()
    assert bundle["resourceType"] == "Bundle"
    resources = [entry["resource"] for entry in bundle["entry"]]
    assert {(r["resourceType"], r["id"]) for r in resources} == {
        ("Patient", actor.self_id),
        ("Patient", parent_id),
        ("DocumentReference", seeded["record_id"]),
    }
    assert seeded["document_id"] not in {r["id"] for r in resources}
    assert "relationships" not in bundle and "documents" not in bundle


@pytest.mark.asyncio
async def test_archive_readme_gives_operator_guidance_with_http_import_off(
    client, egress_actor, receipt_store, monkeypatch
):
    from app.config import get_settings
    from tests.recent_auth_cases import mint_receipt
    from tests.test_scaling_backup import _seed

    actor = egress_actor
    monkeypatch.setattr(get_settings(), "archive_import_enabled", False)
    await _seed(client, actor.token, actor.family_id, actor.self_id)
    response = await client.get(
        f"/families/{actor.family_id}/archive", headers=await mint_receipt(client, actor)
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/zip")
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        readme = archive.read("README.md").decode()
        assert "Settings → Your data → Import archive" not in readme
        assert "This archive opens offline." in readme
        assert "dossiermd import-archive --family <id> --in this.zip" in readme
        assert "Archive merge is additive and is not encrypted-backup restore." in readme
        assert "index.html" in archive.namelist()


@pytest.mark.parametrize("import_enabled", [False, True])
@pytest.mark.parametrize("billing_enabled", [False, pytest.param(True, marks=requires_hosted)])
@pytest.mark.parametrize("deployment", ["hosted", "self_hosted"])
def test_archive_readme_is_independent_of_destination_settings(
    monkeypatch, import_enabled, billing_enabled, deployment
):
    from app.config import get_settings
    from app.export.portable import _render_readme

    settings = get_settings()
    monkeypatch.setattr(settings, "archive_import_enabled", import_enabled)
    if billing_enabled:
        hosted_billing_on(monkeypatch)
    monkeypatch.setattr(settings, "deployment_kind", deployment)
    manifest = {
        "family": {"name": "Fictional family"},
        "created_at": "2026-10-20T12:00:00Z",
        "format": "dossiermd.archive.v2",
        "schema_version": 3,
        "counts": dict.fromkeys(
            (
                "members",
                "relationships",
                "records",
                "measurements",
                "events",
                "documents",
                "photos",
            ),
            0,
        ),
    }
    readme = _render_readme(manifest)
    assert "Settings → Your data → Import archive" not in readme
    assert "This archive opens offline." in readme
    assert "Archive merge is additive and is not encrypted-backup restore." in readme
    assert "it is separate from your recovery phrase" in readme
    assert "protected download cannot be opened directly in the offline viewer" in readme
    assert readme == _render_readme(manifest)


L25_FHIR_TITLE = (
    'A & B <script>bad()</script> "quoted" it\'s </div> 患者 &lt;literal&gt;'
    + chr(13)
    + chr(10)
    + "next"
    + chr(0)
)


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_fhir_title_is_one_xhtml_text_node(client):
    """The FHIR narrative is legal XHTML holding the title as ONE text node;
    every JSON string, the record title included, stays the original raw value."""
    import defusedxml.ElementTree as ET

    token, family, member = await _ctx(client, "enc-fhir@example.com")
    created = await client.post(
        f"/families/{family}/records",
        headers=_auth(token),
        json={"member_id": member, "record_type": "note", "title": L25_FHIR_TITLE},
    )
    assert created.status_code == 201, created.text
    stored = created.json()["title"]
    response = await client.get(
        f"/families/{family}/export",
        params={"fmt": "fhir"},
        headers=await proof_headers(client, _auth(token), family),
    )
    assert response.status_code == 200, response.text
    resource = next(e["resource"] for e in response.json()["entry"] if e["resource"].get("text"))
    root = ET.fromstring(resource["text"]["div"])
    assert root.tag == "{http://www.w3.org/1999/xhtml}div"
    # XML 1.0 cannot carry NUL: presentation shows U+FFFD; CR survives as &#13;.
    assert root.text == stored.replace(chr(0), chr(0xFFFD))
    assert list(root) == []
    ordinary = await client.get(
        f"/families/{family}/export", headers=await proof_headers(client, _auth(token), family)
    )
    assert ordinary.json()["records"][0]["title"] == stored


def _broken_export() -> dict:
    """A file from elsewhere: a death before birth, a future birth, and a parent loop."""
    people = [
        {"id": "a", "display_name": "Ada", "birth_year": 1950, "is_deceased": True}
        | {"deceased_on": "1940-01-01", "deceased_on_approximate": True},
        {"id": "b", "display_name": "Ben", "birth_date": "2999-01-01", "birth_year": 1970},
        {"id": "c", "display_name": "Cy"},
    ]
    parents = [("a", "b"), ("b", "c"), ("c", "a")]
    return {
        "format": "dossiermd.export.v1",
        "members": people,
        "relationships": [
            {"from_member_id": f, "to_member_id": t, "relation_type": "parent"} for f, t in parents
        ],
        "records": [],
    }


async def _assert_imported_sound(client, token, unit) -> None:
    people = (await client.get(f"/families/{unit}/members", headers=_auth(token))).json()
    by_name = {m["display_name"]: m for m in people}
    ada, ben = by_name["Ada"], by_name["Ben"]
    assert (ada["birth_year"], ada["is_deceased"], ada["deceased_on"]) == (1950, True, None)
    assert ada["deceased_on_approximate"] is False
    assert (ben["birth_year"], ben["birth_date"]) == (1970, None)
    rels = (await client.get(f"/families/{unit}/relationships", headers=_auth(token))).json()
    names = {m["id"]: m["display_name"] for m in people}
    assert {(names[r["from_member_id"]], names[r["to_member_id"]]) for r in rels} == {
        ("Ada", "Ben"),
        ("Ben", "Cy"),
    }


@pytest.mark.asyncio
async def test_import_leaves_out_impossible_dates_and_loops(client):
    token, unit, _ = await _ctx(client, "impossible-json@example.com")
    resp = await client.post(
        f"/families/{unit}/import", json=_broken_export(), headers=_auth(token)
    )
    assert resp.status_code in (200, 201), resp.text
    out = resp.json()
    assert (out["members"], out["relationships"]) == (3, 2)
    assert (out["life_dates_skipped"], out["relationships_skipped"]) == (2, 1)
    await _assert_imported_sound(client, token, unit)


@pytest.mark.asyncio
async def test_import_refuses_a_birth_year_that_is_no_year(client):
    token, unit, _ = await _ctx(client, "birth-year-json@example.com")
    payload = _broken_export()
    payload["members"][0]["birth_year"] = "1950"
    resp = await client.post(f"/families/{unit}/import", json=payload, headers=_auth(token))
    assert resp.status_code == 422, resp.text


@pytest.mark.asyncio
async def test_archive_import_leaves_out_impossible_dates_and_loops(client):
    """The same broken family in a portable archive; a sound archive reports nothing."""
    from tests.test_portable import _rewrite_dataset

    token, unit, _ = await _ctx(client, "impossible-src@example.com")
    ids = {}
    for name in ("Ada", "Ben", "Cy"):
        r = await client.post(
            f"/families/{unit}/members", json={"display_name": name}, headers=_auth(token)
        )
        ids[name] = r.json()["id"]
    for frm, to in (("Ada", "Ben"), ("Ben", "Cy")):
        r = await client.post(
            f"/families/{unit}/relationships",
            json={
                "from_member_id": ids[frm],
                "to_member_id": ids[to],
                "relation_type": "parent",
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text
    archive = (
        await client.get(
            f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
        )
    ).content
    broken = {m["display_name"]: m for m in _broken_export()["members"]}

    def spoil_people(rows):
        for row in rows:
            row.update({k: v for k, v in broken.get(row["display_name"], {}).items() if k != "id"})
        return rows

    def spoil_edges(rows):
        return [*rows, {**rows[0], "from_member_id": ids["Cy"], "to_member_id": ids["Ada"]}]

    spoiled = _rewrite_dataset(archive, "members", spoil_people)
    spoiled = _rewrite_dataset(spoiled, "relationships", spoil_edges)
    for blob, email, skipped in (
        (archive, "sound-dst@example.com", (0, 0)),
        (spoiled, "impossible-dst@example.com", (2, 1)),
    ):
        to_token, to_unit, _ = await _ctx(client, email)
        resp = await client.post(
            f"/families/{to_unit}/archive/import",
            files={"file": ("archive.zip", blob, "application/zip")},
            headers=_auth(to_token),
        )
        assert resp.status_code == 200, resp.text
        counts = resp.json()["counts"]
        assert (counts["life_dates_skipped"], counts["relationships_skipped"]) == skipped
        assert counts["relationships"] == 2
    await _assert_imported_sound(client, to_token, to_unit)


@pytest.mark.asyncio
async def test_import_keeps_half_siblings_apart(client):
    """Children of one father and two mothers: neither may be given the other's mother."""
    token, unit, _ = await _ctx(client, "half-import@example.com")
    people = ["Dad", "Mum1", "Mum2", "Kid1", "Kid2"]
    edges = {("Dad", "Kid1"), ("Mum1", "Kid1"), ("Dad", "Kid2"), ("Mum2", "Kid2")}
    export = {
        "format": "dossiermd.export.v1",
        "members": [{"id": p, "display_name": p} for p in people],
        "relationships": [
            {"from_member_id": a, "to_member_id": b, "relation_type": "parent"} for a, b in edges
        ],
    }
    resp = await client.post(f"/families/{unit}/import", json=export, headers=_auth(token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["relationships"] == len(edges)
    members = (await client.get(f"/families/{unit}/members", headers=_auth(token))).json()
    name = {m["id"]: m["display_name"] for m in members}
    rels = (await client.get(f"/families/{unit}/relationships", headers=_auth(token))).json()
    assert {(name[r["from_member_id"]], name[r["to_member_id"]]) for r in rels} == edges
