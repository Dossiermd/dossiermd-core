"""Health-history intake: catalog, local wizard, capability links, public write path.

Exercises the real ASGI app over in-memory SQLite (InlineDispatcher; redis is None so
rate-limits/realtime no-op, fail-open). Focus is the NEW security boundary: an
unauthenticated third party can SUBMIT (into a review queue), never apply, never read
PHI, always bound server-side to one person by the token.
"""

from __future__ import annotations

import datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

import app.db as db
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.intake import IntakeLink, IntakeSubmission
from app.services import questionnaire_catalog
from app.services.share_link import hash_token
from tests.account_acceptance import valid_acceptance
from tests.capability_client import fragment_token, handle_headers


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_intake_stale_allergy_coding_uses_shared_guard(client):
    token, family, member = await _ctx(client, "catalogue-intake@example.com")
    submitted = await client.post(
        f"/families/{family}/members/{member}/intake-submissions",
        json={
            "answers": {
                "allergies": [
                    {
                        "substance": "Tree nut allergy",
                        "type": "allergy",
                        "code_system": "icd10",
                        "code": "Z91.011",
                        "display": "Tree nut allergy",
                    }
                ]
            }
        },
        headers=_auth(token),
    )
    assert submitted.status_code == 201, submitted.text
    assert submitted.json()["status"] == "applied"
    rows = await client.get(f"/families/{family}/records", headers=_auth(token))
    assert rows.json()[0]["code"] == "Z91.018"
    assert rows.json()[0]["code_display"] == "Tree nut allergy"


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


async def _member(client, token: str, unit_id: str, name: str) -> str:
    r = await client.post(
        f"/families/{unit_id}/members", json={"display_name": name}, headers=_auth(token)
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _token_from_url(url: str) -> str:
    return fragment_token(url)


async def _intake(client, surface: str, token: str, *, json=None, content=None, headers=None):  # type: ignore[no-untyped-def]
    """Open the intake link's raw token, then act with the handle. The password and
    any Idempotency-Key ride the ACTION, exactly as the fill page sends them."""
    opened = await handle_headers(client, "intake", token)
    if not isinstance(opened, dict):
        return opened
    headers = {**opened, **(headers or {})}
    path = f"/capabilities/intake/{surface}"
    if content is not None:
        return await client.post(path, content=content, headers=headers)
    return await client.post(path, json={} if json is None else json, headers=headers)


def _rich_answers() -> dict:
    """A submission touching every routed domain."""
    return {
        "answers": {
            "demographics": {
                "sex": "female",
                "birth_date": "1980-05-15",
                "blood_type": "O+",
            },
            "conditions": [
                {
                    "label": "Essential hypertension",
                    "display": "Essential hypertension",
                    "code_system": "icd10",
                    "code": "I10",
                }
            ],
            "medications": [
                {
                    "name": "Metformin",
                    "dose": 500,
                    "dose_unit": "mg",
                    "frequency": "twice_daily",
                    "route": "oral",
                }
            ],
            "allergies": [
                {
                    "type": "allergy",
                    "substance": "Penicillin",
                    "reaction": "Rash",
                    "severity": "moderate",
                }
            ],
            "procedures": [{"name": "Appendectomy", "year": 2005, "facility": "General Hospital"}],
            "family_history": [
                {"condition": "Breast cancer", "relative": "mother", "hereditary": True}
            ],
            "immunizations": [{"vaccine": "Influenza", "date": "2024-10-01"}],
            "lifestyle": {"smoking": "never", "alcohol": "monthly", "exercise": "moderate"},
            "screeners": [{"key": "auditc", "answers": {"q1": 1, "q2": 0, "q3": 0}}],
        }
    }


async def _mint_link(client, token, unit_id, member_id, **body):
    r = await client.post(
        f"/families/{unit_id}/members/{member_id}/intake-links",
        json=body,
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _records(client, token, unit_id, member_id):
    r = await client.get(f"/families/{unit_id}/records?member_id={member_id}", headers=_auth(token))
    assert r.status_code == 200, r.text
    return r.json()


# --- catalog ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_catalog_is_grouped_reference_content(client):
    token, unit_id, _ = await _ctx(client, "cat@example.com")
    r = await client.get(f"/families/{unit_id}/intake-catalog", headers=_auth(token))
    assert r.status_code == 200, r.text
    body = r.json()
    keys = {g["key"] for g in body["groups"]}
    assert {"demographics", "conditions", "medications", "family_history", "lifestyle"} <= keys
    conditions = next(g for g in body["groups"] if g["key"] == "conditions")
    assert conditions["kind"] == "conditions"
    # Body-system grouping with curated codes resolved from condition_catalog.
    systems = {s["key"] for s in conditions["by_system"]}
    assert "cardiovascular" in systems
    htn = next(
        i
        for s in conditions["by_system"]
        for i in s["items"]
        if i["label"] == "Essential hypertension"
    )
    assert htn["icd10"] == "I10" and htn["snomed"] == "59621000"
    # Lifestyle references scored screeners BY KEY (never reimplements scoring).
    lifestyle = next(g for g in body["groups"] if g["key"] == "lifestyle")
    assert "auditc" in lifestyle["screeners"]
    # Exactly the catalog's intake screeners: the form never names an instrument itself.
    assert lifestyle["screeners"] == [
        q.key for q in questionnaire_catalog.CATALOG.values() if q.intake_screener
    ]


# --- local wizard: applies immediately --------------------------------------------


@pytest.mark.asyncio
async def test_intake_merges_a_condition_the_person_already_has(client):
    """A second submission naming an active condition adds nothing (one condition, once)."""
    token, unit_id, _ = await _ctx(client, "intake-dup@example.com")
    person = await _member(client, token, unit_id, "Grandpa Al")
    answers = {
        "answers": {
            "conditions": [
                {"label": "Essential hypertension", "code_system": "icd10", "code": "I10"}
            ]
        }
    }
    for _ in range(2):
        r = await client.post(
            f"/families/{unit_id}/members/{person}/intake-submissions",
            json=answers,
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text
    conditions = [
        rec
        for rec in await _records(client, token, unit_id, person)
        if rec["record_type"] == "condition"
    ]
    assert len(conditions) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "demographics",
    [{"birth_date": "2999-05-15"}, {"birth_year": 2199}, {"birth_date": "1995-01-01"}],
)
async def test_intake_never_stores_an_impossible_birth(client, demographics):
    """A future birth, or one after the date of passing on record, is left out; the rest of
    the submission still applies."""
    token, unit_id, _ = await _ctx(client, "impossible-birth@example.com")
    created = await client.post(
        f"/families/{unit_id}/members",
        json={
            "display_name": "Gran",
            "birth_year": 1930,
            "is_deceased": True,
            "deceased_on": "1990-02-01",
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    person = created.json()["id"]
    r = await client.post(
        f"/families/{unit_id}/members/{person}/intake-submissions",
        json={"answers": {"demographics": {"sex": "female", **demographics}}},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    member = (
        await client.get(f"/families/{unit_id}/members/{person}", headers=_auth(token))
    ).json()
    assert (member["birth_year"], member["birth_date"]) == (1930, None)
    assert member["sex"] == "female"


@pytest.mark.asyncio
async def test_intake_birth_year_is_not_refused_for_an_old_bad_date(client):
    """A stored impossible date (a restored backup) is not the new answer's fault."""
    import datetime
    import uuid

    import app.db as db
    from app.models.family import FamilyMember

    token, unit_id, _ = await _ctx(client, "old-bad-date@example.com")
    person = await _member(client, token, unit_id, "Gran")
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, uuid.UUID(person))
        member.birth_date = datetime.date(2999, 1, 1)
        await session.commit()
    r = await client.post(
        f"/families/{unit_id}/members/{person}/intake-submissions",
        json={"answers": {"demographics": {"birth_year": 1950}}},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    got = await client.get(f"/families/{unit_id}/members/{person}", headers=_auth(token))
    assert got.json()["birth_year"] == 1950


@pytest.mark.asyncio
async def test_local_wizard_applies_immediately(client):
    token, unit_id, _ = await _ctx(client, "local@example.com")
    person = await _member(client, token, unit_id, "Grandma Jo")

    r = await client.post(
        f"/families/{unit_id}/members/{person}/intake-submissions",
        json=_rich_answers(),
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["status"] == "applied"
    assert out["summary"]["conditions"] == 1
    assert out["summary"]["medications"] == 1

    # Demographics landed on the person.
    member = (
        await client.get(f"/families/{unit_id}/members/{person}", headers=_auth(token))
    ).json()
    assert member["sex"] == "female"
    assert member["blood_type"] == "O+"
    assert member["birth_date"] == "1980-05-15"
    assert member["birth_year"] == 1980

    # Records: condition (coded), allergy (+details), procedure (approx year), immunization,
    # family history (hereditary).
    records = await _records(client, token, unit_id, person)
    by_type: dict[str, list] = {}
    for rec in records:
        by_type.setdefault(rec["record_type"], []).append(rec)

    cond = next(r for r in by_type["condition"] if r["title"] == "Essential hypertension")
    assert cond["code_system"] == "icd10" and cond["code"] == "I10"

    allergy = next(r for r in by_type["allergy"] if r["title"] == "Penicillin")
    assert (allergy.get("details") or {}).get("reaction") == "Rash"
    assert (allergy.get("details") or {}).get("severity") == "moderate"

    proc = next(r for r in by_type["procedure"] if r["title"] == "Appendectomy")
    # A questionnaire year is a year, never a fabricated January 1.
    assert (proc["date_precision"], proc["occurred_year"], proc["occurred_on"]) == (
        "year",
        2005,
        None,
    )
    assert proc["occurred_on_approximate"] is False

    imm = next(r for r in by_type["immunization"] if r["title"] == "Influenza")
    assert imm["occurred_on"] == "2024-10-01"

    fh = next(r for r in by_type["family_history"] if r["title"] == "Breast cancer")
    assert fh["is_hereditary"] is True

    # Medication → Supplement kind=medication.
    meds = (
        await client.get(
            f"/families/{unit_id}/supplements?member_id={person}&kind=medication",
            headers=_auth(token),
        )
    ).json()
    metformin = next(m for m in meds if m["name"] == "Metformin")
    assert metformin["kind"] == "medication"
    assert float(metformin["dose"]) == 500.0
    assert metformin["route"] == "oral"

    # Screener → Assessment (scored server-side).
    assessments = (
        await client.get(
            f"/families/{unit_id}/assessments?member_id={person}", headers=_auth(token)
        )
    ).json()
    assert any(a["questionnaire_key"] == "auditc" for a in assessments)


@pytest.mark.asyncio
async def test_custom_medication_frequency_falls_back_to_as_needed(client):
    """``custom`` is a derived summary ("richer than the legacy values"), not something an
    intake answer can mean on its own: without a schedule it would be a 422 from
    SupplementCreate and 500 the submission. It maps like any unknown frequency."""
    token, unit_id, _ = await _ctx(client, "custom-freq@example.com")
    person = await _member(client, token, unit_id, "Uncle Ray")
    answers = {"answers": {"medications": [{"name": "Warfarin", "frequency": "custom"}]}}

    r = await client.post(
        f"/families/{unit_id}/members/{person}/intake-submissions",
        json=answers,
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    assert r.json()["summary"]["medications"] == 1
    meds = (
        await client.get(
            f"/families/{unit_id}/supplements?member_id={person}&kind=medication",
            headers=_auth(token),
        )
    ).json()
    warfarin = next(m for m in meds if m["name"] == "Warfarin")
    assert warfarin["frequency"] == "as_needed"
    assert warfarin["schedule"]["pattern"] == "as_needed"


@pytest.mark.asyncio
async def test_intake_medication_starts_on_the_account_day(client):
    token, unit_id, _ = await _ctx(client, "intake-day@example.com")
    person = await _member(client, token, unit_id, "Uncle Ray")
    # A zone whose date differs from UTC's right now, whatever the time of day.
    now = datetime.datetime.now(datetime.UTC)
    zone, day = next(
        (z, d)
        for z in ("Pacific/Kiritimati", "Etc/GMT+12")
        if (d := now.astimezone(ZoneInfo(z)).date()) != now.date()
    )
    r = await client.patch("/me", headers=_auth(token), json={"timezone": zone})
    assert r.status_code == 200, r.text
    r = await client.post(
        f"/families/{unit_id}/members/{person}/intake-submissions",
        json={"answers": {"medications": [{"name": "Warfarin"}]}},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    (med,) = (
        await client.get(
            f"/families/{unit_id}/supplements?member_id={person}&kind=medication",
            headers=_auth(token),
        )
    ).json()
    assert med["started_on"] == day.isoformat()


# --- capability link + public write path ------------------------------------------


@pytest.mark.asyncio
async def test_public_submit_creates_pending_not_live_via_worker(client):
    token, unit_id, _ = await _ctx(client, "pub@example.com")
    person = await _member(client, token, unit_id, "Uncle Ray")
    link = await _mint_link(client, token, unit_id, person, password_protect=False)
    raw = _token_from_url(link["url"])

    # Meta: no-PHI gate info + no-store; the server can't open the person's name here.
    meta = await _intake(client, "meta", raw)
    assert meta.status_code == 200, meta.text
    assert meta.headers["cache-control"] == "no-store"
    assert meta.json()["person_name"] == "this person"
    assert meta.json()["requires_password"] is False

    # The public form returns the Tier-0 catalog only (no chart/PHI read-back).
    form = await _intake(client, "catalog", raw)
    assert form.status_code == 200, form.text
    assert form.headers["cache-control"] == "no-store"
    assert "groups" in form.json()

    # Submit → generic ack, no PHI.
    sub = await _intake(client, "submit", raw, json=_rich_answers())
    assert sub.status_code == 200, sub.text
    assert sub.json() == {"ok": True}
    assert sub.headers["cache-control"] == "no-store"

    # NOTHING is in the chart yet — it's pending review, not a live record.
    assert await _records(client, token, unit_id, person) == []

    # It IS in the review queue as a pending, link-sourced submission.
    pending = (
        await client.get(
            f"/families/{unit_id}/intake-submissions?status=pending", headers=_auth(token)
        )
    ).json()
    assert len(pending) == 1
    assert pending[0]["status"] == "pending"
    assert pending[0]["source"] == "link"
    assert "summary" not in pending[0] and "answers" not in pending[0]
    sub_id = pending[0]["id"]
    detail = await client.get(
        f"/families/{unit_id}/intake-submissions/{sub_id}", headers=_auth(token)
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["summary"]["conditions"] == 1

    # DB: source=link + the submit was attributed to the intake-link WORKER, never a user.
    async with db.SessionLocal() as s:
        row = (await s.execute(select(IntakeSubmission))).scalar_one()
        assert row.source == "link"
        assert row.status == "pending"
        submit_rows = (
            (
                await s.execute(
                    select(AuditLog).where(AuditLog.action == AuditAction.intake_link_submit)
                )
            )
            .scalars()
            .all()
        )
    assert submit_rows, "public submit must be audited"
    assert all(
        a.actor_type == ActorType.worker and a.actor_id == "intake-link" for a in submit_rows
    )

    # Owner approves → the same mapping runs; records now exist.
    ap = await client.post(
        f"/families/{unit_id}/intake-submissions/{sub_id}/apply", headers=_auth(token)
    )
    assert ap.status_code == 200, ap.text
    assert ap.json()["status"] == "applied"
    records = await _records(client, token, unit_id, person)
    assert any(r["title"] == "Essential hypertension" for r in records)

    # Idempotent: a second apply is a 409, no duplicate records.
    again = await client.post(
        f"/families/{unit_id}/intake-submissions/{sub_id}/apply", headers=_auth(token)
    )
    assert again.status_code == 409
    assert (
        len(
            [
                r
                for r in await _records(client, token, unit_id, person)
                if r["title"] == "Essential hypertension"
            ]
        )
        == 1
    )


@pytest.mark.asyncio
async def test_reject_writes_nothing(client):
    token, unit_id, _ = await _ctx(client, "reject@example.com")
    person = await _member(client, token, unit_id, "Aunt May")
    link = await _mint_link(client, token, unit_id, person, password_protect=False)
    raw = _token_from_url(link["url"])
    await _intake(client, "submit", raw, json=_rich_answers())

    pending = (
        await client.get(
            f"/families/{unit_id}/intake-submissions?status=pending", headers=_auth(token)
        )
    ).json()
    sub_id = pending[0]["id"]

    rej = await client.post(
        f"/families/{unit_id}/intake-submissions/{sub_id}/reject", headers=_auth(token)
    )
    assert rej.status_code == 200, rej.text
    assert rej.json()["status"] == "rejected"
    assert await _records(client, token, unit_id, person) == []

    # Can't apply a rejected submission.
    ap = await client.post(
        f"/families/{unit_id}/intake-submissions/{sub_id}/apply", headers=_auth(token)
    )
    assert ap.status_code == 409


# --- token hashed at rest ---------------------------------------------------------


@pytest.mark.asyncio
async def test_link_token_stored_hashed(client):
    token, unit_id, _ = await _ctx(client, "hash@example.com")
    person = await _member(client, token, unit_id, "Cousin Lee")
    link = await _mint_link(client, token, unit_id, person, password_protect=False)
    raw = _token_from_url(link["url"])
    async with db.SessionLocal() as s:
        row = (await s.execute(select(IntakeLink))).scalar_one()
    assert row.token_hash != raw, "raw capability token must not be persisted"
    assert row.token_hash == hash_token(raw), "stored value must be sha256(token)"
    # Listing never re-exposes the raw token/password.
    listed = (
        await client.get(f"/families/{unit_id}/members/{person}/intake-links", headers=_auth(token))
    ).json()
    assert listed[0]["token"] is None
    assert listed[0]["password"] is None


# --- password gate (default-on) + PHI-blind errors --------------------------------


@pytest.mark.asyncio
async def test_password_gate_and_no_phi_in_errors(client):
    token, unit_id, _ = await _ctx(client, "pw@example.com")
    person = await _member(client, token, unit_id, "Secret Sam")
    link = await _mint_link(client, token, unit_id, person)  # password_protect defaults True
    raw = _token_from_url(link["url"])
    password = link["password"]
    assert password and link["password_protected"] is True

    # No password → 401, and the body leaks no PHI (no member name).
    no_pw = await _intake(client, "catalog", raw)
    assert no_pw.status_code == 401
    assert no_pw.json()["detail"] == "password_required"
    assert "Sam" not in no_pw.text

    wrong = await _intake(client, "catalog", raw, headers={"X-Share-Password": "AAA-BBB-CCC"})
    assert wrong.status_code == 401
    assert wrong.json()["detail"] == "password_incorrect"

    # Submit without the password is refused too (write is gated).
    denied = await _intake(client, "submit", raw, json=_rich_answers())
    assert denied.status_code == 401
    async with db.SessionLocal() as s:
        assert (await s.execute(select(IntakeSubmission))).first() is None

    # /meta must withhold the person + family name for a PASSWORD-PROTECTED link — the
    # identity of who a health-history is collected for is itself PHI, so it gates like the
    # bytes (parity with the document-meta stance).
    meta = await _intake(client, "meta", raw)
    assert meta.status_code == 200
    assert meta.json()["requires_password"] is True
    assert "Sam" not in meta.text
    assert meta.json()["person_name"] == "this person"
    assert meta.json()["family_name"] == ""

    # Correct password → form + submit succeed.
    ok_form = await _intake(client, "catalog", raw, headers={"X-Share-Password": password})
    assert ok_form.status_code == 200
    ok_sub = await _intake(
        client,
        "submit",
        raw,
        json=_rich_answers(),
        headers={"X-Share-Password": password},
    )
    assert ok_sub.status_code == 200


# --- IDOR: token binds one person; path family_id is authoritative ----------------


@pytest.mark.asyncio
async def test_public_submit_binds_to_link_member_only(client):
    token, unit_id, _ = await _ctx(client, "idor@example.com")
    alice = await _member(client, token, unit_id, "Alice")
    bob = await _member(client, token, unit_id, "Bob")
    link = await _mint_link(client, token, unit_id, alice, password_protect=False)
    raw = _token_from_url(link["url"])

    # The public body carries NO member/family id; even a spoofed one is ignored — the
    # submission binds to the token's member (Alice), never Bob.
    payload = _rich_answers()
    payload["member_id"] = bob  # attacker-supplied; must be ignored
    payload["family_id"] = "00000000-0000-0000-0000-000000000000"
    r = await _intake(client, "submit", raw, json=payload)
    assert r.status_code == 200, r.text
    async with db.SessionLocal() as s:
        row = (await s.execute(select(IntakeSubmission))).scalar_one()
    assert str(row.member_id) == alice
    assert str(row.family_id) == unit_id


@pytest.mark.asyncio
async def test_cross_family_paths_404(client):
    a_token, a_unit, _ = await _ctx(client, "fa@example.com")
    b_token, b_unit, _ = await _ctx(client, "fb@example.com")
    a_person = await _member(client, a_token, a_unit, "A-person")

    # A's submission, reached via B's family path → 404 (not B's data).
    link = await _mint_link(client, a_token, a_unit, a_person, password_protect=False)
    raw = _token_from_url(link["url"])
    await _intake(client, "submit", raw, json=_rich_answers())
    sub_id = (
        await client.get(
            f"/families/{a_unit}/intake-submissions?status=pending", headers=_auth(a_token)
        )
    ).json()[0]["id"]

    # B (a member of their own family) can't apply/reject A's submission via B's path.
    assert (
        await client.post(
            f"/families/{b_unit}/intake-submissions/{sub_id}/apply", headers=_auth(b_token)
        )
    ).status_code == 404
    assert (
        await client.post(
            f"/families/{b_unit}/intake-submissions/{sub_id}/reject", headers=_auth(b_token)
        )
    ).status_code == 404

    # Minting a link for A's person under B's family path is a 404 (member not in family).
    assert (
        await client.post(
            f"/families/{b_unit}/members/{a_person}/intake-links",
            json={"password_protect": False},
            headers=_auth(b_token),
        )
    ).status_code == 404


# --- expiry + revoke --------------------------------------------------------------


@pytest.mark.asyncio
async def test_revoke_kills_the_link(client):
    token, unit_id, _ = await _ctx(client, "revoke@example.com")
    person = await _member(client, token, unit_id, "Revokee")
    link = await _mint_link(client, token, unit_id, person, password_protect=False)
    raw = _token_from_url(link["url"])
    assert (await _intake(client, "meta", raw)).status_code == 200

    dele = await client.delete(
        f"/families/{unit_id}/intake-links/{link['id']}", headers=_auth(token)
    )
    assert dele.status_code == 204

    # Every public surface is inert once revoked — and 404s generically.
    assert (await _intake(client, "meta", raw)).status_code == 404
    assert (await _intake(client, "catalog", raw)).status_code == 404
    assert (await _intake(client, "submit", raw, json=_rich_answers())).status_code == 404


@pytest.mark.asyncio
async def test_expired_link_is_inert(client):
    token, unit_id, _ = await _ctx(client, "expire@example.com")
    person = await _member(client, token, unit_id, "Expiree")
    link = await _mint_link(client, token, unit_id, person, password_protect=False)
    raw = _token_from_url(link["url"])

    async with db.SessionLocal() as s:
        row = (await s.execute(select(IntakeLink))).scalar_one()
        row.expires_at = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(days=1)
        await s.commit()

    assert (await _intake(client, "meta", raw)).status_code == 404
    assert (await _intake(client, "submit", raw, json=_rich_answers())).status_code == 404


@pytest.mark.asyncio
async def test_unknown_token_is_generic_404(client):
    r = await _intake(client, "meta", "not-a-real-token")
    assert r.status_code == 404
    assert r.json() == {"detail": {"code": "capability_unavailable"}}


# --- size cap ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_oversized_submission_rejected(client):
    token, unit_id, _ = await _ctx(client, "big@example.com")
    person = await _member(client, token, unit_id, "Bigly")
    link = await _mint_link(client, token, unit_id, person, password_protect=False)
    raw = _token_from_url(link["url"])

    # A >256 KB raw body is rejected (413) before it's parsed/stored.
    huge = b'{"answers": {"conditions": [' + b'{"label": "x"},' * 40000 + b'{"label": "y"}]}}'
    assert len(huge) > 256 * 1024
    r = await _intake(
        client,
        "submit",
        raw,
        content=huge,
        headers={"content-type": "application/json"},
    )
    assert r.status_code == 413
    # Nothing was stored.
    async with db.SessionLocal() as s:
        assert (await s.execute(select(IntakeSubmission))).first() is None


async def test_intake_medication_name_is_not_nutritionally_classified(client):
    token, unit_id, _ = await _ctx(client, "intake-class@example.com")
    person = await _member(client, token, unit_id, "Example")
    response = await client.post(
        f"/families/{unit_id}/members/{person}/intake-submissions",
        headers=_auth(token),
        json={"answers": {"medications": [{"name": "Vitamin D"}]}},
    )
    assert response.status_code == 201, response.text
    rows = (
        await client.get(f"/families/{unit_id}/supplements?kind=medication", headers=_auth(token))
    ).json()
    assert next(row for row in rows if row["name"] == "Vitamin D")["supplement_class"] == "other"


# Check committed state, including encrypted pending answers, on every refusal.
async def _intake_creation_state(family_id: str, member_id: str) -> dict:
    import uuid

    from sqlalchemy import func

    from app.models.assessment import Assessment
    from app.models.family import FamilyMember
    from app.models.idempotency import IdempotencyKey
    from app.models.record import MedicalRecord
    from app.models.schedule import CalendarEvent
    from app.models.supplement import Supplement, SupplementSpan
    from app.services.idempotency import form_endpoint

    fid = uuid.UUID(family_id)
    async with db.SessionLocal() as session:
        counts = {
            model.__name__: await session.scalar(
                select(func.count()).select_from(model).where(model.family_id == fid)
            )
            for model in (
                MedicalRecord,
                Supplement,
                SupplementSpan,
                CalendarEvent,
                Assessment,
                IntakeSubmission,
            )
        }
        # The log of the family keys a refused request opened is kept.
        counts["audit"] = await session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.family_id == fid, AuditLog.action != AuditAction.key_unwrap)
        )
        person = await session.get(FamilyMember, uuid.UUID(member_id))
        counts["person"] = (person.sex, person.birth_date, person.birth_year, person.blood_type)
        counts["submissions"] = list(
            (
                await session.execute(
                    select(
                        IntakeSubmission.id,
                        IntakeSubmission.status,
                        IntakeSubmission.applied_at,
                        IntakeSubmission.answers_ciphertext,
                    )
                    .where(IntakeSubmission.family_id == fid)
                    .order_by(IntakeSubmission.id)
                )
            ).all()
        )
        counts["receipts"] = list(
            (
                await session.execute(
                    select(
                        IdempotencyKey.key,
                        IdempotencyKey.resource_id,
                        IdempotencyKey.response_status,
                    )
                    .where(
                        IdempotencyKey.endpoint.in_(
                            [form_endpoint("intake_local", fid), form_endpoint("supplement", fid)]
                        )
                    )
                    .order_by(IdempotencyKey.key)
                )
            ).all()
        )
    return counts


@pytest.mark.parametrize("surface", ["local", "pending"])
@pytest.mark.parametrize(
    ("refusal", "status", "code"),
    [
        ("duplicate_public", 409, "regimen_duplicate_review_required"),
        ("duplicate_private", 409, "regimen_duplicate_review_required"),
        ("zero", 422, "regimen_dose_invalid"),
        ("half_pair", 422, "regimen_dose_invalid"),
        ("blank_unit", 422, "regimen_dose_invalid"),
    ],
)
async def test_intake_regimen_refusal_is_typed_and_atomic(
    client, monkeypatch, surface, refusal, status, code
):
    from unittest.mock import AsyncMock

    import app.api.intake as route

    token, fid, _ = await _ctx(client, "intake-refusal@example.com")
    person = await _member(client, token, fid, "Sam Rivera")
    medicine = {"name": "Ramipril", "dose": 5, "dose_unit": "mg"}
    if refusal.startswith("duplicate"):
        medicine["name"] = (
            "Private collision sentinel" if refusal.endswith("private") else "Ramipril"
        )
        seeded = await client.post(
            f"/families/{fid}/supplements",
            headers=_auth(token),
            json={
                **medicine,
                "member_id": person,
                "kind": "medication",
                "exclude_from_processing": refusal.endswith("private"),
            },
        )
        assert seeded.status_code == 201
    elif refusal == "zero":
        medicine["dose"] = 0
    elif refusal == "half_pair":
        medicine["dose_unit"] = None
    else:
        medicine["dose_unit"] = "   "
    payload = _rich_answers()
    payload["answers"]["medications"] = [
        {"name": "Earlier batch medicine", "dose": 1, "dose_unit": "mg"},
        medicine,
    ]
    url = f"/families/{fid}/members/{person}/intake-submissions"
    if surface == "pending":
        link = await _mint_link(client, token, fid, person, password_protect=False)
        submitted = await _intake(client, "submit", _token_from_url(link["url"]), json=payload)
        assert submitted.status_code == 200
        pending = await client.get(
            f"/families/{fid}/intake-submissions?status=pending", headers=_auth(token)
        )
        sub_id = pending.json()[0]["id"]
        url = f"/families/{fid}/intake-submissions/{sub_id}/apply"
    before = await _intake_creation_state(fid, person)
    published = AsyncMock()
    monkeypatch.setattr(route, "publish_change", published)
    response = await client.post(
        url,
        json=payload if surface == "local" else None,
        headers={**_auth(token), "Idempotency-Key": "intake-refused-create"},
    )
    assert response.status_code == status
    detail = response.json()["detail"]
    assert detail["code"] == code
    if status == 409:
        assert detail["candidates"] == []
        assert detail["review_version"] is None
        assert detail["message"] == "A medication needs review. Open Medications to review it."
    else:
        assert detail["message"] == "Enter an amount and unit, or choose Dose not known."
    assert "Private collision sentinel" not in response.text
    assert await _intake_creation_state(fid, person) == before
    published.assert_not_awaited()


async def test_intake_local_refusal_releases_original_key(client):
    token, fid, person = await _ctx(client, "intake-key-release@example.com")
    url = f"/families/{fid}/members/{person}/intake-submissions"
    headers = {**_auth(token), "Idempotency-Key": "intake-original-key"}
    bad = {"answers": {"medications": [{"name": "Ramipril", "dose": 0, "dose_unit": "mg"}]}}
    refused = await client.post(url, json=bad, headers=headers)
    assert refused.status_code == 422
    good = {"answers": {"medications": [{"name": "Ramipril", "dose": 5, "dose_unit": "mg"}]}}
    first = await client.post(url, json=good, headers=headers)
    assert first.status_code == 201, first.text
    replay = await client.post(url, json=good, headers=headers)
    assert replay.status_code == 201
    assert replay.json()["id"] == first.json()["id"]


@pytest.mark.parametrize("malformed", [False, True])
async def test_pending_regimen_refusal_keeps_submission_pending(client, malformed):
    import json
    import uuid

    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    token, fid, person = await _ctx(client, "intake-pending-refusal@example.com")
    existing = await client.post(
        f"/families/{fid}/supplements",
        headers=_auth(token),
        json={
            "member_id": person,
            "kind": "medication",
            "name": "Ramipril",
            "dose": 5,
            "dose_unit": "mg",
        },
    )
    assert existing.status_code == 201
    link = await _mint_link(client, token, fid, person, password_protect=False)
    payload = {"answers": {"medications": [{"name": "Ramipril", "dose": 5, "dose_unit": "mg"}]}}
    assert (
        await _intake(client, "submit", _token_from_url(link["url"]), json=payload)
    ).status_code == 200
    sub = (
        await client.get(f"/families/{fid}/intake-submissions?status=pending", headers=_auth(token))
    ).json()[0]
    if malformed:
        async with db.SessionLocal() as session:
            row = await session.get(IntakeSubmission, uuid.UUID(sub["id"]))
            async with open_family_cipher(
                session, uuid.UUID(fid), Principal.worker("test"), reason="apply intake submission"
            ) as cipher:
                row.answers_ciphertext = cipher.encrypt_str(
                    json.dumps(
                        {
                            "medications": [
                                {"name": "Ramipril", "dose": "not-a-dose", "dose_unit": "mg"}
                            ]
                        }
                    ),
                    context=row.aad_context("answers_ciphertext"),
                )
            await session.commit()
    before = await _intake_creation_state(fid, person)
    url = f"/families/{fid}/intake-submissions/{sub['id']}/apply"
    refused = await client.post(url, headers=_auth(token))
    assert refused.status_code == (422 if malformed else 409), refused.text
    assert await _intake_creation_state(fid, person) == before
    if not malformed:
        assert (
            await client.delete(
                f"/families/{fid}/supplements/{existing.json()['id']}", headers=_auth(token)
            )
        ).status_code == 204
        assert (await client.post(url, headers=_auth(token))).status_code == 200
        processed = await client.post(url, headers=_auth(token))
        assert processed.status_code == 409
        assert processed.json()["detail"] == "submission already processed"


@pytest.mark.parametrize("surface", ["local", "pending"])
@pytest.mark.parametrize("change", ["demoted", "removed", "session_revoked"])
async def test_intake_apply_rechecks_authority_after_family_lock(
    client, monkeypatch, surface, change
):
    import uuid
    from unittest.mock import AsyncMock

    import app.api.intake as route
    from app.models.family import Membership, Role
    from app.models.user import User

    token, fid, person = await _ctx(client, "intake-authority@example.com")
    payload = _rich_answers()
    url = f"/families/{fid}/members/{person}/intake-submissions"
    if surface == "pending":
        link = await _mint_link(client, token, fid, person, password_protect=False)
        submitted = await _intake(client, "submit", _token_from_url(link["url"]), json=payload)
        assert submitted.status_code == 200
        pending = await client.get(
            f"/families/{fid}/intake-submissions?status=pending", headers=_auth(token)
        )
        sub_id = pending.json()[0]["id"]
        url = f"/families/{fid}/intake-submissions/{sub_id}/apply"
    before = await _intake_creation_state(fid, person)
    real_lock = route.acquire_family_crypto_lock
    changed = False

    async def changed_before_lock(session, family_id, **kwargs):
        nonlocal changed
        assert family_id == uuid.UUID(fid)
        if not changed:
            changed = True
            # The request has passed its initial role check before this change commits.
            stale = await session.scalar(
                select(Membership).where(Membership.family_id == family_id)
            )
            assert stale.role == Role.owner
            async with db.SessionLocal() as other:
                membership = await other.get(Membership, stale.id)
                if change == "removed":
                    await other.delete(membership)
                elif change == "demoted":
                    membership.role = Role.member if surface == "pending" else Role.viewer
                else:
                    user = await other.get(User, stale.user_id)
                    user.token_version += 1
                await other.commit()
        return await real_lock(session, family_id, **kwargs)

    monkeypatch.setattr(route, "acquire_family_crypto_lock", changed_before_lock)
    apply = AsyncMock(wraps=route.apply_submission)
    monkeypatch.setattr(route, "apply_submission", apply)
    published = AsyncMock()
    monkeypatch.setattr(route, "publish_change", published)
    response = await client.post(
        url,
        json=payload if surface == "local" else None,
        headers={**_auth(token), "Idempotency-Key": "intake-authority-key"},
    )
    assert changed
    # Review (pending apply) refuses a non-admin with the generic 404.
    refused = 404 if surface == "pending" else 403
    assert response.status_code == (401 if change == "session_revoked" else refused), response.text
    if change == "session_revoked":
        assert response.json()["detail"]["code"] == "revoked"
    assert await _intake_creation_state(fid, person) == before
    apply.assert_not_awaited()
    published.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.security_foundation
@pytest.mark.parametrize("default_private", [False, True])
@pytest.mark.parametrize("path", ["local_intake", "reviewed_intake", "voice"])
async def test_creator_omission_inherits_family_default(client, default_private, path):
    import uuid

    from app.models.record import MedicalRecord
    from app.models.supplement import Supplement

    token, fid, mid = await _ctx(client, "creation-intake@example.com")
    response = await client.patch(
        f"/units/{fid}", json={"default_private": default_private}, headers=_auth(token)
    )
    assert response.status_code == 200, response.text
    answers = _rich_answers()
    # Public dictionary keys are data, never privacy authority.
    for key in (
        "conditions",
        "allergies",
        "procedures",
        "immunizations",
        "family_history",
        "medications",
    ):
        answers["answers"][key][0]["exclude_from_processing"] = False
    if path == "voice":
        response = await client.post(
            f"/families/{fid}/voice-intent/apply",
            headers=_auth(token),
            json={"kind": "supplement", "member_id": mid, "supplement_name": "CREATION-SECRET"},
        )
    elif path == "local_intake":
        response = await client.post(
            f"/families/{fid}/members/{mid}/intake-submissions", headers=_auth(token), json=answers
        )
    else:
        link = await _mint_link(client, token, fid, mid, password_protect=False)
        raw = _token_from_url(link["url"])
        submitted = await _intake(client, "submit", raw, json=answers)
        assert submitted.status_code == 200, submitted.text
        async with db.SessionLocal() as session:
            assert not list(
                await session.scalars(
                    select(MedicalRecord).where(MedicalRecord.family_id == uuid.UUID(fid))
                )
            )
            sub = await session.scalar(
                select(IntakeSubmission).where(IntakeSubmission.family_id == uuid.UUID(fid))
            )
            sub_id = sub.id
        response = await client.post(
            f"/families/{fid}/intake-submissions/{sub_id}/apply", headers=_auth(token)
        )
    assert response.status_code in (200, 201), response.text
    async with db.SessionLocal() as session:
        records = list(
            await session.scalars(
                select(MedicalRecord).where(MedicalRecord.family_id == uuid.UUID(fid))
            )
        )
        supplements = list(
            await session.scalars(select(Supplement).where(Supplement.family_id == uuid.UUID(fid)))
        )
        assert len(records) == (0 if path == "voice" else 5)
        assert len(supplements) == 1
        assert all(
            row.exclude_from_processing is default_private for row in [*records, *supplements]
        )
    report = await client.get(
        f"/families/{fid}/members/{mid}/report",
        params={"sections": "records,supplements"},
        headers=_auth(token),
    )
    assert report.status_code == 200, report.text
    secret = "CREATION-SECRET" if path == "voice" else "Metformin"
    assert (secret in report.text) is (not default_private)


@pytest.mark.asyncio
async def test_public_intake_response_loss_replays_generic_ack_once(client, monkeypatch):
    token, family, member = await _ctx(client, "w2b-public@example.com")
    link = await _mint_link(client, token, family, member)
    raw = _token_from_url(link["url"])
    url = raw  # raw intake token, opened per call
    headers = {"Idempotency-Key": "w2b-public-intake-0001", "X-Share-Password": link["password"]}
    first = await _intake(client, "submit", url, json=_rich_answers(), headers=headers)
    assert first.status_code == 200, first.text
    async with db.SessionLocal() as session:
        stored = (
            await session.execute(
                select(IntakeLink).where(IntakeLink.token_hash == hash_token(raw))
            )
        ).scalar_one()
        previous_used = stored.last_used_at
    replay = await _intake(
        client, "submit", url, json={"answers": {"conditions": []}}, headers=headers
    )
    assert replay.status_code == 200, replay.text
    for response in (first, replay):
        assert response.json() == {"ok": True}
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["pragma"] == "no-cache"
    async with db.SessionLocal() as session:
        rows = (await session.execute(select(IntakeSubmission))).scalars().all()
        assert len(rows) == 1
        assert rows[0].status == "pending"
        stored = (
            await session.execute(
                select(IntakeLink).where(IntakeLink.token_hash == hash_token(raw))
            )
        ).scalar_one()
        assert stored.use_count == 1
        assert stored.last_used_at == previous_used
        audits = (
            (
                await session.execute(
                    select(AuditLog).where(AuditLog.action == AuditAction.intake_link_submit)
                )
            )
            .scalars()
            .all()
        )
        assert len(audits) == 1
        assert audits[0].actor_type == ActorType.worker
        assert audits[0].actor_id == "intake-link"

    async def forbidden(*args, **kwargs):
        raise AssertionError("a replay must not create or decrypt a submission")

    monkeypatch.setattr("app.api.public.submit_intake_link", forbidden)
    monkeypatch.setattr("app.services.intake.open_family_cipher", forbidden)
    replay = await _intake(client, "submit", url, json=_rich_answers(), headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.json() == {"ok": True}


@pytest.mark.asyncio
async def test_public_intake_receipts_are_scoped_to_link(client):
    import uuid

    token, family, member = await _ctx(client, "w2b-links@example.com")
    second = await _member(client, token, family, "Fictional Robin")
    links = [await _mint_link(client, token, family, person) for person in (member, second)]
    other_token, other_family, other_member = await _ctx(client, "w2b-other-link@example.com")
    links.append(await _mint_link(client, other_token, other_family, other_member))
    for link in links:
        for _ in range(2):
            response = await _intake(
                client,
                "submit",
                _token_from_url(link["url"]),
                json={"answers": {}},
                headers={
                    "Idempotency-Key": "w2b-shared-key-0001",
                    "X-Share-Password": link["password"],
                },
            )
            assert response.status_code == 200, response.text
    async with db.SessionLocal() as session:
        rows = (await session.execute(select(IntakeSubmission))).scalars().all()
        assert sorted(r.member_id for r in rows) == sorted(
            [uuid.UUID(member), uuid.UUID(second), uuid.UUID(other_member)]
        )
    deliberate = await _intake(
        client,
        "submit",
        _token_from_url(links[0]["url"]),
        json={"answers": {}},
        headers={"Idempotency-Key": "w2b-deliberate-new", "X-Share-Password": links[0]["password"]},
    )
    assert deliberate.status_code == 200
    async with db.SessionLocal() as session:
        rows = (await session.scalars(select(IntakeSubmission))).all()
        assert len(rows) == 4
        assert sum(row.member_id == uuid.UUID(member) for row in rows) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "guard",
    [
        "unknown",
        "deleted_member",
        "revoked",
        "expired",
        "wrong_password",
        "missing_password",
        "malformed",
        "invalid_answers",
        "oversized",
    ],
)
async def test_public_intake_replay_rechecks_guards(client, guard):
    token, family, member = await _ctx(client, "w2b-guards@example.com")
    link = await _mint_link(client, token, family, member)
    raw = _token_from_url(link["url"])
    url = raw  # raw intake token, opened per call
    headers = {"Idempotency-Key": "w2b-public-guards-0001", "X-Share-Password": link["password"]}
    assert (
        await _intake(client, "submit", url, json={"answers": {}}, headers=headers)
    ).status_code == 200
    content = b'{"answers": {}}'
    expected = 404
    if guard == "unknown":
        url = "unknown-w2b-token"
    elif guard == "deleted_member":
        import uuid

        from app.models.family import FamilyMember

        async with db.SessionLocal() as session:
            person = await session.get(FamilyMember, uuid.UUID(member))
            person.erasure_requested_at = datetime.datetime(2026, 10, 16, tzinfo=datetime.UTC)
            await session.commit()
    elif guard in ("revoked", "expired"):
        async with db.SessionLocal() as session:
            stored = (
                await session.execute(
                    select(IntakeLink).where(IntakeLink.token_hash == hash_token(raw))
                )
            ).scalar_one()
            if guard == "revoked":
                stored.revoked_at = datetime.datetime.now(datetime.UTC)
            else:
                stored.expires_at = datetime.datetime(2020, 1, 1, tzinfo=datetime.UTC)
            await session.commit()
    elif guard == "wrong_password":
        headers["X-Share-Password"] = "incorrect"
        expected = 401
    elif guard == "missing_password":
        del headers["X-Share-Password"]
        expected = 401
    elif guard == "malformed":
        content = b"{"
        expected = 400
    elif guard == "invalid_answers":
        content = b'{"answers": {"conditions": "invalid"}}'
        expected = 400
    elif guard == "oversized":
        content = b" " * 262145
        expected = 413
    response = await _intake(client, "submit", url, content=content, headers=headers)
    assert response.status_code == expected, response.text
    assert not {"answers", "submission_id", "member_id", "status"} & response.json().keys()
    assert "no-store" in response.headers["cache-control"].split(", ")
    async with db.SessionLocal() as session:
        assert len((await session.execute(select(IntakeSubmission))).scalars().all()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["applied", "rejected"])
async def test_public_intake_replay_does_not_disclose_review_status(client, monkeypatch, status):
    token, family, member = await _ctx(client, "w2b-reviewed@example.com")
    link = await _mint_link(client, token, family, member)
    url = _token_from_url(link["url"])  # raw intake token, opened per call
    headers = {"Idempotency-Key": "w2b-reviewed-key", "X-Share-Password": link["password"]}
    assert (
        await _intake(client, "submit", url, json=_rich_answers(), headers=headers)
    ).status_code == 200
    async with db.SessionLocal() as session:
        stored = await session.scalar(select(IntakeSubmission))
        stored.status = status
        await session.commit()

    async def forbidden(*args, **kwargs):
        raise AssertionError("a replay cannot create, decrypt, or reapply review content")

    monkeypatch.setattr("app.api.public.submit_intake_link", forbidden)
    monkeypatch.setattr("app.services.intake.open_family_cipher", forbidden)
    replay = await _intake(client, "submit", url, json={"answers": {}}, headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.json() == {"ok": True}
    async with db.SessionLocal() as session:
        rows = (await session.scalars(select(IntakeSubmission))).all()
        assert len(rows) == 1 and rows[0].status == status


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [None, "invalid key"])
async def test_public_intake_unkeyed_compatibility(client, key):
    """Unkeyed and invalid-key submits still create (no receipt). The former ``?pw=`` query
    password is retired with the token URL; the password is a header."""
    from app.models.intake import IntakeSubmitReceipt

    token, family, member = await _ctx(client, "w2b-unkeyed-public@example.com")
    link = await _mint_link(client, token, family, member)
    url = _token_from_url(link["url"])  # raw intake token, opened per call
    for _ in range(2):
        response = await _intake(
            client,
            "submit",
            url,
            json={"answers": {}},
            headers={"X-Share-Password": link["password"]}
            | ({} if key is None else {"Idempotency-Key": key}),
        )
        assert response.status_code == 200, response.text
    async with db.SessionLocal() as session:
        assert len((await session.scalars(select(IntakeSubmission))).all()) == 2
        assert (await session.scalars(select(IntakeSubmitReceipt))).all() == []


@pytest.mark.asyncio
async def test_public_intake_commit_failure_rolls_back_receipt_and_audit(client, monkeypatch):
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.models.intake import IntakeSubmitReceipt

    token, family, member = await _ctx(client, "w2b-commit-public@example.com")
    link = await _mint_link(client, token, family, member)
    url = _token_from_url(link["url"])  # raw intake token, opened per call
    headers = {"Idempotency-Key": "w2b-commit-key", "X-Share-Password": link["password"]}

    async def fail_commit(session):
        raise RuntimeError("injected commit failure")

    with monkeypatch.context() as scoped:
        scoped.setattr(AsyncSession, "commit", fail_commit)
        assert (
            await _intake(client, "submit", url, json=_rich_answers(), headers=headers)
        ).status_code == 500
    async with db.SessionLocal() as session:
        for model in (IntakeSubmitReceipt, IntakeSubmission):
            assert (await session.scalars(select(model))).all() == []
        assert (
            await session.scalars(
                select(AuditLog).where(AuditLog.action == AuditAction.intake_link_submit)
            )
        ).all() == []
        assert (await session.scalar(select(IntakeLink))).use_count == 0
    assert (
        await _intake(client, "submit", url, json=_rich_answers(), headers=headers)
    ).status_code == 200


@pytest.mark.asyncio
async def test_public_intake_atomic_failure_retry_and_current_creator_guard(client, monkeypatch):
    from app.api import public
    from app.models.intake import IntakeSubmitReceipt

    token, family, member = await _ctx(client, "w2b-atomic-public@example.com")
    link = await _mint_link(client, token, family, member)
    raw = _token_from_url(link["url"])
    url = raw  # raw intake token, opened per call
    headers = {"Idempotency-Key": "w2b-public-atomic-0001", "X-Share-Password": link["password"]}
    create = public.submit_intake_link

    async def fail_after_flush(*args, **kwargs):
        await create(*args, **kwargs)
        raise RuntimeError("injected after encrypted submission flush")

    with monkeypatch.context() as scoped:
        scoped.setattr(public, "submit_intake_link", fail_after_flush)
        failed = await _intake(client, "submit", url, json=_rich_answers(), headers=headers)
        assert failed.status_code == 500
    async with db.SessionLocal() as session:
        assert list((await session.scalars(select(IntakeSubmitReceipt))).all()) == []
        assert list((await session.scalars(select(IntakeSubmission))).all()) == []
        assert (
            list(
                (
                    await session.scalars(
                        select(AuditLog).where(AuditLog.action == AuditAction.intake_link_submit)
                    )
                ).all()
            )
            == []
        )
        stored = await session.scalar(
            select(IntakeLink).where(IntakeLink.token_hash == hash_token(raw))
        )
        assert stored.use_count == 0
    retry = await _intake(client, "submit", url, json=_rich_answers(), headers=headers)
    assert retry.status_code == 200, retry.text
    async with db.SessionLocal() as session:
        stored = await session.scalar(
            select(IntakeLink).where(IntakeLink.token_hash == hash_token(raw))
        )
        stored.created_by_user_id = None
        await session.commit()
    # The current-capability policy is binding, including on spent receipts.
    refused = await _intake(client, "submit", url, json=_rich_answers(), headers=headers)
    assert refused.status_code == 404
    async with db.SessionLocal() as session:
        assert len((await session.scalars(select(IntakeSubmitReceipt))).all()) == 1
        assert len((await session.scalars(select(IntakeSubmission))).all()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("cascade", ["link", "member", "family"])
async def test_public_intake_receipt_prune_boundary_and_link_cascade(client, monkeypatch, cascade):
    import uuid

    from sqlalchemy import delete

    from app.models.family import Family, FamilyMember
    from app.models.intake import IntakeSubmitReceipt
    from app.services.idempotency import prune_idempotency_keys

    token, family, member = await _ctx(client, "w2b-ttl@example.com")
    link = await _mint_link(client, token, family, member)
    raw = _token_from_url(link["url"])
    now = datetime.datetime(2026, 10, 16, 12, tzinfo=datetime.UTC)
    real_datetime = datetime.datetime

    class FixedDateTime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz else now.replace(tzinfo=None)

    async with db.SessionLocal() as session:
        stored = await session.scalar(
            select(IntakeLink).where(IntakeLink.token_hash == hash_token(raw))
        )
        link_id = stored.id
        session.add_all(
            [
                IntakeSubmitReceipt(
                    link_id=link_id,
                    key="w2b-young",
                    created_at=now - datetime.timedelta(days=7) + datetime.timedelta(seconds=1),
                ),
                IntakeSubmitReceipt(
                    link_id=link_id,
                    key="w2b-old-key",
                    created_at=now - datetime.timedelta(days=7, seconds=1),
                ),
            ]
        )
        await session.commit()
        with monkeypatch.context() as scoped:
            scoped.setattr(datetime, "datetime", FixedDateTime)
            assert await prune_idempotency_keys(session) == 1
        assert [r.key for r in (await session.scalars(select(IntakeSubmitReceipt))).all()] == [
            "w2b-young"
        ]
        if cascade == "link":
            await session.delete(stored)
        elif cascade == "member":
            await session.execute(delete(FamilyMember).where(FamilyMember.id == uuid.UUID(member)))
        else:
            await session.execute(delete(Family).where(Family.id == uuid.UUID(family)))
        await session.commit()
    async with db.SessionLocal() as session:
        assert (await session.scalars(select(IntakeSubmitReceipt))).all() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", ["token", "network", "password"])
async def test_public_intake_spent_receipt_keeps_rate_limits(client, monkeypatch, budget):
    from fastapi import HTTPException

    from app.api import public

    token, family, member = await _ctx(client, "w2b-public-budget@example.com")
    link = await _mint_link(client, token, family, member)
    url = _token_from_url(link["url"])  # raw intake token, opened per call
    headers = {"Idempotency-Key": "w2b-public-budget-0001", "X-Share-Password": link["password"]}
    seen = []
    password_exhausted = False

    class Guesses:
        """The share-password limit: fail-closed, charged only by a wrong guess."""

        def __init__(self, redis, key, *, limit, window_seconds, fail_closed, unavailable):
            assert key.startswith("sharepw:") and (limit, window_seconds) == (12, 60)
            assert fail_closed is True

        async def check(self):
            seen.append("password")
            if password_exhausted:
                raise HTTPException(429, "rate limited")

        async def record_failure(self):
            raise AssertionError("the right password is never charged")

    async def rate(redis, key, *, limit, window_seconds):
        assert window_seconds == 60
        assert key.startswith("intakesubmit:tok:") and limit == 10
        seen.append("token")

    async def network(redis, request, key, *, limit, window_seconds):
        assert (key, limit, window_seconds) == ("intakesubmit", 20, 60)
        seen.append("network")

    monkeypatch.setattr(public, "FailureLimit", Guesses)
    monkeypatch.setattr(public, "rate_limit", rate)
    monkeypatch.setattr(public, "network_rate_limit", network)
    assert (
        await _intake(client, "submit", url, json={"answers": {}}, headers=headers)
    ).status_code == 200
    assert seen == ["password", "token", "network"]
    seen.clear()
    assert (
        await _intake(client, "submit", url, json={"answers": {}}, headers=headers)
    ).status_code == 200
    assert seen == ["password", "token", "network"]

    password_exhausted = budget == "password"

    async def exhausted_rate(redis, key, **kwargs):
        if budget == "token" and key.startswith("intakesubmit:"):
            raise HTTPException(429, "rate limited")
        await rate(redis, key, **kwargs)

    async def exhausted_network(*args, **kwargs):
        raise HTTPException(429, "rate limited")

    monkeypatch.setattr(public, "rate_limit", exhausted_rate)
    if budget == "network":
        monkeypatch.setattr(public, "network_rate_limit", exhausted_network)
    refused = await _intake(client, "submit", url, json={"answers": {}}, headers=headers)
    assert refused.status_code == 429
    assert "no-store" in refused.headers["cache-control"]
    async with db.SessionLocal() as session:
        assert len((await session.scalars(select(IntakeSubmission))).all()) == 1


@pytest.mark.asyncio
async def test_public_intake_revalidates_password_after_lock_wait(client, monkeypatch):
    from app.api import public
    from app.services.share_link import hash_password

    token, family, member = await _ctx(client, "w2b-password-race@example.com")
    link = await _mint_link(client, token, family, member)
    raw = _token_from_url(link["url"])
    url = raw  # raw intake token, opened per call
    headers = {"Idempotency-Key": "w2b-password-wait", "X-Share-Password": link["password"]}
    assert (
        await _intake(client, "submit", url, json={"answers": {}}, headers=headers)
    ).status_code == 200
    acquire = public.acquire_family_crypto_lock
    changed = False
    replacement = "fictional-new-password"

    async def change_before_lock(session, family_id, **kwargs):
        nonlocal changed
        if not changed:
            changed = True
            async with db.SessionLocal() as updater:
                stored = await updater.scalar(
                    select(IntakeLink).where(IntakeLink.token_hash == hash_token(raw))
                )
                stored.password_hash = hash_password(replacement)
                await updater.commit()
        return await acquire(session, family_id, **kwargs)

    monkeypatch.setattr(public, "acquire_family_crypto_lock", change_before_lock)
    refused = await _intake(client, "submit", url, json={"answers": {}}, headers=headers)
    assert refused.status_code == 401, refused.text
    assert "no-store" in refused.headers["cache-control"]
    headers["X-Share-Password"] = replacement
    replay = await _intake(client, "submit", url, json={"answers": {}}, headers=headers)
    assert replay.status_code == 200 and replay.json() == {"ok": True}
    async with db.SessionLocal() as session:
        assert len((await session.scalars(select(IntakeSubmission))).all()) == 1
        assert (await session.scalar(select(IntakeLink))).use_count == 1
