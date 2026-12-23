"""Care provider <-> condition links (CareProviderRecordLink).

Optional context: a provider can be linked to the condition records they treat via
``record_ids`` on create/update (replace-set; [] clears), surfaced on
``CareProviderOut``. Every linked record must belong to the same family (404
otherwise — the IDOR rule).
"""

from __future__ import annotations

import io
import json
import re
import uuid
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import select

from app import db
from app.models.audit import AuditAction, AuditLog
from app.models.care_provider import CareProvider
from app.security.principal import Principal
from tests.account_acceptance import valid_acceptance
from tests.device_transport import open_family_cipher
from tests.recent_auth_cases import proof_headers

INVALID_CONTACT = {
    "code": "invalid_emergency_contact",
    "message": "Choose a person and enter a name and phone number for an emergency contact.",
}


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _condition(client, token, unit_id, member_id, title) -> str:
    r = await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": member_id,
            "record_type": "condition",
            "title": title,
            "occurred_on": "2026-01-01",
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.mark.asyncio
async def test_provider_condition_links_round_trip(client):
    token, unit_id, self_id = await _ctx(client, "cp-links@example.com")
    asthma = await _condition(client, token, unit_id, self_id, "Asthma")
    eczema = await _condition(client, token, unit_id, self_id, "Eczema")

    # Create with links.
    r = await client.post(
        f"/families/{unit_id}/care-providers",
        json={
            "member_id": self_id,
            "name": "Dr Aisha Bello",
            "specialty": "Pulmonology",
            "record_ids": [asthma],
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    provider = r.json()
    assert provider["record_ids"] == [asthma]

    # The list surfaces links too.
    listed = (await client.get(f"/families/{unit_id}/care-providers", headers=_auth(token))).json()
    assert listed[0]["record_ids"] == [asthma]

    # PATCH replace-set: swap to both conditions...
    r = await client.patch(
        f"/families/{unit_id}/care-providers/{provider['id']}",
        json={"record_ids": [asthma, eczema]},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert sorted(r.json()["record_ids"]) == sorted([asthma, eczema])

    # ...a PATCH that doesn't mention record_ids leaves them alone...
    r = await client.patch(
        f"/families/{unit_id}/care-providers/{provider['id']}",
        json={"notes": "Ask for the asthma clinic"},
        headers=_auth(token),
    )
    assert r.status_code == 200 and sorted(r.json()["record_ids"]) == sorted([asthma, eczema])

    # ...and [] clears.
    r = await client.patch(
        f"/families/{unit_id}/care-providers/{provider['id']}",
        json={"record_ids": []},
        headers=_auth(token),
    )
    assert r.status_code == 200 and r.json()["record_ids"] == []


@pytest.mark.asyncio
async def test_provider_links_reject_foreign_records(client):
    token_a, unit_a, self_a = await _ctx(client, "cp-links-a@example.com")
    token_b, unit_b, self_b = await _ctx(client, "cp-links-b@example.com")
    foreign = await _condition(client, token_b, unit_b, self_b, "Migraine")

    # Create with another family's record id -> uniform 404, nothing created.
    r = await client.post(
        f"/families/{unit_a}/care-providers",
        json={"name": "Dr X", "record_ids": [foreign]},
        headers=_auth(token_a),
    )
    assert r.status_code == 404
    listed = (await client.get(f"/families/{unit_a}/care-providers", headers=_auth(token_a))).json()
    assert listed == []

    # Same on update.
    mine = await _condition(client, token_a, unit_a, self_a, "Hay fever")
    r = await client.post(
        f"/families/{unit_a}/care-providers",
        json={"name": "Dr Y", "record_ids": [mine]},
        headers=_auth(token_a),
    )
    assert r.status_code == 201
    provider_id = r.json()["id"]
    r = await client.patch(
        f"/families/{unit_a}/care-providers/{provider_id}",
        json={"record_ids": [foreign]},
        headers=_auth(token_a),
    )
    assert r.status_code == 404
    listed = (await client.get(f"/families/{unit_a}/care-providers", headers=_auth(token_a))).json()
    assert listed[0]["record_ids"] == [mine]
    # (Record/provider deletion cleans link rows via ON DELETE CASCADE — a DB-schema
    # guarantee the sqlite test lane can't model; the pg smoke lane owns migrations.)


@pytest.mark.asyncio
async def test_provider_links_round_trip_portable_archive(client):
    """Backup & export are first-class: provider↔condition links ride the portable
    archive and remap onto the freshly-imported record ids — even when the archive
    carries duplicate record_ids (the import dedupes like the API path does)."""
    token, unit_id, self_id = await _ctx(client, "cp-arch-src@example.com")
    cond = await _condition(client, token, unit_id, self_id, "Asthma")
    r = await client.post(
        f"/families/{unit_id}/care-providers",
        json={"name": "Dr Aki Tanaka", "specialty": "Pulmonology", "record_ids": [cond]},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text

    archive = (
        await client.get(
            f"/families/{unit_id}/archive",
            headers=await proof_headers(client, _auth(token), unit_id),
        )
    ).content
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        providers = json.loads(z.read("data/care_providers.json"))
        assert providers[0]["record_ids"] == [cond]
        # Corrupt-in-a-plausible-way: a duplicated link id must not abort the import.
        providers[0]["record_ids"] = [cond, cond]
        rewritten = io.BytesIO()
        with zipfile.ZipFile(rewritten, "w") as out:
            for name in z.namelist():
                data = json.dumps(providers) if name == "data/care_providers.json" else z.read(name)
                out.writestr(name, data)

    token2, unit2, _ = await _ctx(client, "cp-arch-dst@example.com")
    imp = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", rewritten.getvalue(), "application/zip")},
        headers=_auth(token2),
    )
    assert imp.status_code == 200, imp.text
    assert imp.json()["counts"]["care_providers"] == 1

    # The link remapped onto the imported record's NEW id (exactly one, deduped).
    providers2 = (
        await client.get(f"/families/{unit2}/care-providers", headers=_auth(token2))
    ).json()
    assert providers2[0]["name"] == "Dr Aki Tanaka"
    records2 = (await client.get(f"/families/{unit2}/records", headers=_auth(token2))).json()
    imported_cond = next(rec for rec in records2 if rec["title"] == "Asthma")
    assert providers2[0]["record_ids"] == [imported_cond["id"]]
    assert imported_cond["id"] != cond  # genuinely remapped, not the old id


@pytest.mark.asyncio
async def test_emergency_contact_roles_round_trip_portable_archive(client):
    """An emergency contact keeps its role and relationship through the portable archive,
    on its remapped person; an archive row written before roles rode it imports as a plain
    care provider, a role this server doesn't know is dropped, and cleared roles stay cleared."""
    token, unit_id, self_id = await _ctx(client, "cp-ice-src@example.com")
    made = await client.post(
        f"/families/{unit_id}/care-providers",
        json={
            "member_id": self_id,
            "name": "Maya Lee",
            "phone": "+44 20 7946 0101",
            "roles": ["emergency_contact"],
            "contact_relationship": "Daughter",
        },
        headers=_auth(token),
    )
    assert made.status_code == 201, made.text

    archive = (
        await client.get(
            f"/families/{unit_id}/archive",
            headers=await proof_headers(client, _auth(token), unit_id),
        )
    ).content
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        providers = json.loads(z.read("data/care_providers.json"))
        assert [(p["roles"], p["contact_relationship"]) for p in providers] == [
            (["emergency_contact"], "Daughter")
        ]
        old = {k: v for k, v in providers[0].items() if k not in ("roles", "contact_relationship")}
        unknown = {**providers[0], "roles": ["next_of_kin", "care_provider"]}
        cleared = {**providers[0], "roles": [], "contact_relationship": None}
        providers += [
            {**old, "name": "Dr Old"},
            {**unknown, "name": "Dr Unknown", "contact_relationship": None},
            {**cleared, "name": "Cleared"},
        ]
        rewritten = io.BytesIO()
        with zipfile.ZipFile(rewritten, "w") as out:
            for name in z.namelist():
                data = json.dumps(providers) if name == "data/care_providers.json" else z.read(name)
                out.writestr(name, data)

    token2, unit2, _ = await _ctx(client, "cp-ice-dst@example.com")
    imp = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", rewritten.getvalue(), "application/zip")},
        headers=_auth(token2),
    )
    assert imp.status_code == 200, imp.text
    assert imp.json()["counts"]["care_providers"] == 4
    listed = (await client.get(f"/families/{unit2}/care-providers", headers=_auth(token2))).json()
    by_name = {p["name"]: p for p in listed}
    contact = by_name["Maya Lee"]
    assert contact["roles"] == ["emergency_contact"]
    assert contact["contact_relationship"] == "Daughter"
    assert contact["member_id"] is not None
    for name in ("Dr Old", "Dr Unknown"):
        assert by_name[name]["roles"] == ["care_provider"]
        assert by_name[name]["contact_relationship"] is None
    assert by_name["Cleared"]["roles"] == []


@pytest.mark.asyncio
async def test_emergency_contact_roles_preserve_omit_and_clear(client):
    token, family, member = await _ctx(client, "s07-contact@example.com")
    path = f"/families/{family}/care-providers"
    response = await client.post(
        path,
        headers=_auth(token),
        json={
            "member_id": member,
            "name": "Alex Contact",
            "phone": "555-0123",
            "roles": ["care_provider", "emergency_contact", "emergency_contact"],
            "contact_relationship": "  Sibling  ",
        },
    )
    assert response.status_code == 201, response.text
    provider = response.json()
    assert provider["roles"] == ["care_provider", "emergency_contact"]
    assert provider["contact_relationship"] == "Sibling"
    item = f"{path}/{provider['id']}"
    updated = await client.patch(item, headers=_auth(token), json={"notes": "Clinic hours"})
    assert updated.status_code == 200
    assert updated.json()["roles"] == provider["roles"]
    for change in ({"phone": " "}, {"member_id": None}, {"name": ""}):
        invalid = await client.patch(item, headers=_auth(token), json=change)
        assert invalid.status_code == 422
        assert invalid.json() == {"detail": INVALID_CONTACT}
    listed = (await client.get(path, headers=_auth(token))).json()
    assert listed[0] == updated.json()
    cleared = await client.patch(
        item,
        headers=_auth(token),
        json={
            "roles": ["care_provider"],
            "member_id": None,
            "phone": "",
            "contact_relationship": None,
        },
    )
    assert cleared.status_code == 200
    assert cleared.json()["roles"] == ["care_provider"]
    assert cleared.json()["member_id"] is None
    assert cleared.json()["contact_relationship"] is None
    assert cleared.json()["phone"] is None
    no_roles = await client.patch(item, headers=_auth(token), json={"roles": []})
    assert no_roles.status_code == 200
    assert no_roles.json()["roles"] == []
    assert (await client.get(path, headers=_auth(token))).json() == [no_roles.json()]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "roles", [None, [], ["emergency_contact"], ["care_provider", "emergency_contact"]]
)
async def test_emergency_contact_create_defaults_and_empty_roles(client, roles):
    token, family, member = await _ctx(client, "s07-defaults@example.com")
    body = {"name": "Alex Contact", "member_id": member, "phone": "555-0123"}
    if roles is not None:
        body["roles"] = roles
    path = f"/families/{family}/care-providers"
    created = await client.post(path, headers=_auth(token), json=body)
    assert created.status_code == 201, created.text
    expected = ["care_provider"] if roles is None else roles
    assert created.json()["roles"] == expected
    assert (await client.get(path, headers=_auth(token))).json()[0]["roles"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"name": ""},
        {"name": "   "},
        {"phone": ""},
        {"phone": "  "},
        {"member_id": None},
    ],
)
async def test_emergency_contact_create_refuses_incomplete_shape(client, change):
    token, family, member = await _ctx(client, "s07-incomplete@example.com")
    path = f"/families/{family}/care-providers"
    body = {"member_id": member, "name": "Alex", "phone": "123", "roles": ["emergency_contact"]}
    response = await client.post(path, headers=_auth(token), json={**body, **change})
    assert response.status_code == 422
    assert response.json() == {"detail": INVALID_CONTACT}
    assert (await client.get(path, headers=_auth(token))).json() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"roles": None},
        {"roles": ["unknown"]},
        {"contact_relationship": "x" * 101},
        {"name": "x" * 201},
        {"phone": "1" * 51},
    ],
)
async def test_emergency_contact_rejects_invalid_fields_without_mutation(client, change):
    token, family, member = await _ctx(client, "s07-fields@example.com")
    path = f"/families/{family}/care-providers"
    body = {"member_id": member, "name": "Alex", "phone": "123", "roles": ["emergency_contact"]}
    response = await client.post(path, headers=_auth(token), json={**body, **change})
    assert response.status_code == 422
    created = (await client.post(path, headers=_auth(token), json=body)).json()
    updated = await client.patch(f"{path}/{created['id']}", headers=_auth(token), json=change)
    assert updated.status_code == 422
    assert (await client.get(path, headers=_auth(token))).json() == [created]


@pytest.mark.asyncio
async def test_emergency_contact_relationship_bounds_and_blank_clear(client):
    token, family, member = await _ctx(client, "s07-relationship@example.com")
    path = f"/families/{family}/care-providers"
    response = await client.post(
        path,
        headers=_auth(token),
        json={
            "member_id": member,
            "name": "Alex",
            "phone": "123",
            "roles": ["emergency_contact"],
            "contact_relationship": "x" * 100,
        },
    )
    assert response.status_code == 201
    assert response.json()["contact_relationship"] == "x" * 100
    item = f"{path}/{response.json()['id']}"
    cleared = await client.patch(item, headers=_auth(token), json={"contact_relationship": "  "})
    assert cleared.status_code == 200
    assert cleared.json()["contact_relationship"] is None


@pytest.mark.asyncio
async def test_emergency_contact_legacy_payload_defaults_without_inference(client):
    token, family, _ = await _ctx(client, "s07-legacy@example.com")
    path = f"/families/{family}/care-providers"
    created = (
        await client.post(
            path,
            headers=_auth(token),
            json={
                "name": "Clinic",
                "specialty": "Emergency medicine",
            },
        )
    ).json()
    async with db.SessionLocal() as session:
        row = await session.get(CareProvider, uuid.UUID(created["id"]))
        async with open_family_cipher(
            session, row.family_id, Principal.worker("test"), reason="Action recorded."
        ) as cipher:
            row.payload_ciphertext = cipher.encrypt_str(
                json.dumps({"name": "Clinic", "specialty": "Emergency medicine"}),
                context=row.aad_context("payload_ciphertext"),
            )
        await session.commit()
    listed = (await client.get(path, headers=_auth(token))).json()
    assert listed[0]["roles"] == ["care_provider"]
    assert listed[0]["contact_relationship"] is None
    for name in ("", "  "):
        assert (
            await client.post(path, headers=_auth(token), json={"name": name})
        ).status_code == 422
        assert (
            await client.patch(f"{path}/{created['id']}", headers=_auth(token), json={"name": name})
        ).status_code == 422
    assert (await client.get(path, headers=_auth(token))).json() == listed


@pytest.mark.asyncio
async def test_emergency_contact_foreign_and_missing_ids_are_404(client):
    token, family, member = await _ctx(client, "s07-scope-a@example.com")
    other, foreign_family, foreign_member = await _ctx(client, "s07-scope-b@example.com")
    path = f"/families/{family}/care-providers"
    body = {"member_id": member, "name": "Alex", "phone": "123", "roles": ["emergency_contact"]}
    created = (await client.post(path, headers=_auth(token), json=body)).json()
    foreign = (
        await client.post(
            f"/families/{foreign_family}/care-providers",
            headers=_auth(other),
            json={**body, "member_id": foreign_member},
        )
    ).json()
    for bad_member in (foreign_member, str(uuid.uuid4())):
        assert (
            await client.post(path, headers=_auth(token), json={**body, "member_id": bad_member})
        ).status_code == 404
        assert (
            await client.patch(
                f"{path}/{created['id']}",
                headers=_auth(token),
                json={"member_id": bad_member, "phone": "changed"},
            )
        ).status_code == 404
        assert (
            await client.get(path, headers=_auth(token), params={"member_id": bad_member})
        ).status_code == 404
    for bad_provider in (foreign["id"], str(uuid.uuid4())):
        assert (
            await client.patch(
                f"{path}/{bad_provider}", headers=_auth(token), json={"phone": "changed"}
            )
        ).status_code == 404
    assert (await client.get(path, headers=_auth(token))).json() == [created]
    assert (
        await client.get(f"/families/{foreign_family}/care-providers", headers=_auth(other))
    ).json() == [foreign]


@pytest.mark.asyncio
async def test_emergency_contact_viewer_cannot_write(client, mail):
    from tests.test_roles import _add_co_member

    token, family, member = await _ctx(client, "s07-owner@example.com")
    viewer = await _add_co_member(
        client, token, family, "s07-viewer@example.com", "viewer", mail=mail
    )
    path = f"/families/{family}/care-providers"
    body = {"member_id": member, "name": "Alex", "phone": "123", "roles": ["emergency_contact"]}
    created = (await client.post(path, headers=_auth(token), json=body)).json()
    assert (await client.get(path, headers=_auth(viewer))).status_code == 200
    assert (await client.post(path, headers=_auth(viewer), json=body)).status_code == 403
    assert (
        await client.patch(f"{path}/{created['id']}", headers=_auth(viewer), json={"roles": []})
    ).status_code == 403
    assert (
        await client.delete(f"{path}/{created['id']}", headers=_auth(viewer))
    ).status_code == 403
    assert (await client.get(path, headers=_auth(token))).json() == [created]


@pytest.mark.asyncio
async def test_emergency_contact_fields_are_encrypted_and_audits_are_value_free(client):
    token, family, member = await _ctx(client, "s07-storage@example.com")
    path = f"/families/{family}/care-providers"
    sentinels = {
        "name": "ICE-NAME-SENTINEL",
        "phone": "ICE-PHONE-SENTINEL",
        "contact_relationship": "ICE-RELATIONSHIP-SENTINEL",
    }
    response = await client.post(
        path,
        headers=_auth(token),
        json={
            **sentinels,
            "member_id": member,
            "roles": ["care_provider", "emergency_contact"],
        },
    )
    assert response.status_code == 201, response.text
    async with db.SessionLocal() as session:
        row = await session.get(CareProvider, uuid.UUID(response.json()["id"]))
        for value in sentinels.values():
            assert value.encode() not in row.payload_ciphertext
        async with open_family_cipher(
            session, row.family_id, Principal.worker("test"), reason="Action recorded."
        ) as cipher:
            payload = json.loads(
                cipher.decrypt_str(
                    row.payload_ciphertext, context=row.aad_context("payload_ciphertext")
                )
            )
        assert payload["roles"] == ["care_provider", "emergency_contact"]
        assert all(payload[key] == value for key, value in sentinels.items())
        audits = (
            await session.scalars(select(AuditLog).where(AuditLog.family_id == row.family_id))
        ).all()
        assert audits
        for audit in audits:
            assert all(value not in (audit.reason or "") for value in sentinels.values())
            if audit.action == AuditAction.key_unwrap:
                assert audit.reason == "Action recorded." or re.fullmatch(
                    r"[1-9][0-9]* key unwraps?", audit.reason or ""
                )
            else:
                assert audit.reason == "Action recorded."


@pytest.mark.asyncio
async def test_emergency_contact_service_refuses_invalid_effective_shape(client):
    from app.services.care_team import InvalidEmergencyContact, create_provider

    _, family, member = await _ctx(client, "s07-service@example.com")
    async with db.SessionLocal() as session:
        with pytest.raises(InvalidEmergencyContact):
            await create_provider(
                session,
                family_id=uuid.UUID(family),
                member_id=uuid.UUID(member),
                name="Alex",
                phone=" ",
                roles=["emergency_contact"],
                principal=Principal.worker("test"),
            )
        assert list(await session.scalars(select(CareProvider))) == []


@pytest.mark.asyncio
async def test_ice_penicillin_records_are_scoped_and_readable(client, record_property):
    vectors = json.loads(
        (Path(__file__).parent / "fixtures/emergency_card_vectors.json").read_text()
    )
    token, family, member_a = await _ctx(client, "s07-penicillin@example.com")
    response = await client.post(
        f"/families/{family}/members",
        headers=_auth(token),
        json={"display_name": "Blair Fictional", "birth_year": 1990},
    )
    assert response.status_code == 201
    member_b = response.json()["id"]
    members = {"member-a": member_a, "member-b": member_b}
    saved = {}
    trace = []
    for record in vectors["records"]:
        body = {key: value for key, value in record.items() if key != "id"}
        body["member_id"] = members[record["member_id"]]
        response = await client.post(f"/families/{family}/records", headers=_auth(token), json=body)
        assert response.status_code == 201
        saved[record["id"]] = response.json()["id"]
    for symbolic_member, runtime_member in members.items():
        response = await client.get(
            f"/families/{family}/records",
            headers=_auth(token),
            params={"member_id": runtime_member},
        )
        assert response.status_code == 200
        actual = {row["id"]: row for row in response.json()}
        expected = [row for row in vectors["records"] if row["member_id"] == symbolic_member]
        assert set(actual) == {saved[row["id"]] for row in expected}
        for row in expected:
            received = actual[saved[row["id"]]]
            for key, value in row.items():
                if key not in ("id", "member_id"):
                    assert received[key] == value, f"{row['id']} {key} changed"
            assert received["member_id"] == runtime_member
            trace.append(
                {
                    "status": response.status_code,
                    "id": row["id"],
                    "member_id": symbolic_member,
                    "record_type": received["record_type"],
                    "ended_on": received["ended_on"],
                    "private": received["exclude_from_processing"],
                    "title_present": bool(received["title"]),
                    "body_present": bool(received["body"]),
                    "details_present": bool(received["details"]),
                    "code_present": bool(received["code"]),
                }
            )
    record_property("ice_api_trace", json.dumps(trace))


def test_emergency_card_vectors_use_complete_wire_shapes():
    from app.schemas import CareProviderOut, FamilyMemberOut, RecordOut, SupplementOut

    vectors = json.loads(
        (Path(__file__).parent / "fixtures/emergency_card_vectors.json").read_text()
    )
    for key, model in (
        ("members", FamilyMemberOut),
        ("records", RecordOut),
        ("medications", SupplementOut),
        ("contacts", CareProviderOut),
    ):
        for row in vectors[key]:
            # The cross-platform vectors use symbolic IDs; API tests substitute actual IDs.
            wire = dict(row)
            for field in ("id", "member_id"):
                if wire.get(field) is not None:
                    wire[field] = str(uuid.uuid5(uuid.NAMESPACE_URL, wire[field]))
            model.model_validate(wire)
            assert set(row) == set(model.model_fields) - (
                {"roles"} if row["id"] == "provider-family" else set()
            )
