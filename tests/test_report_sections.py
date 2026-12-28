"""One report section policy, strict new input, stored-scope reads.

Safe defaults never include hereditary or a sensitive domain; an empty or unknown
selection is refused instead of broadened; a stored legacy scope is never re-defaulted.
"""

from __future__ import annotations

import datetime
import json
import uuid
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import select, update

from app import db
from app.models.report import ProfileShareLink, ReportSchedule, ReportTemplate
from app.schemas import (
    DEFAULT_OFF_REPORT_SECTIONS,
    REPORT_SECTION_LABELS,
    REPORT_SECTIONS,
    ReportLinkPrepare,
    ReportTemplateCreate,
    ReportTemplateUpdate,
)
from app.services.report_sections import (
    LEGACY_DEFAULT_SECTIONS,
    REVIEW_REQUIRED_STATUS,
    ReportSelectionError,
    effective_report_sections,
    legacy_selection_needs_review,
    normalise_sections,
    stored_report_sections,
)
from tests.capability_client import report_content
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
    review_token,
    reviewed_template,
)
from tests.schedule_helpers import set_schedule_password
from tests.test_report_builder import _auth, _ctx

pytestmark = pytest.mark.usefixtures("enforced_mode")

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "report_sections_doctor_v1.json").read_text("utf-8")
)

# Independently literal (never read from the fixture), so regenerating the fixture cannot
# bless a broader default.
SAFE = [
    "profile",
    "records",
    "measurements",
    "labs",
    "supplements",
    "treatments",
    "lifestyle",
    "exercise",
    "sleep",
    "documents",
]


# --- pure policy --------------------------------------------------------------------------


def test_omitted_means_safe_and_explicit_is_canonical():
    assert normalise_sections(None) == SAFE
    assert normalise_sections(["documents", "records", "records"]) == ["records", "documents"]
    assert normalise_sections([], hub_ref="r:fixture:0") == []


@pytest.mark.parametrize(
    "sections,code",
    [([], "report_sections_empty"), (["journals"], "report_section_unknown")],
)
def test_invalid_selection_never_expands(sections, code):
    with pytest.raises(ReportSelectionError) as raised:
        normalise_sections(sections)
    assert raised.value.code == code


def test_fixture_pins_the_registry_labels_and_groups():
    assert [s["key"] for s in FIXTURE["sections"]] == list(REPORT_SECTIONS)
    assert {s["key"]: s["label"] for s in FIXTURE["sections"]} == REPORT_SECTION_LABELS
    assert FIXTURE["safe"] == SAFE
    assert FIXTURE["optional"] == ["hereditary"]
    assert set(FIXTURE["sensitive"]) == {"cycle", "nutrition", "assessments", "triggers"}
    assert set(SAFE) | {"hereditary"} | set(FIXTURE["sensitive"]) == set(REPORT_SECTIONS)
    assert list(DEFAULT_OFF_REPORT_SECTIONS) == [s for s in REPORT_SECTIONS if s not in SAFE]
    # Journal and sexual-activity domains are never report sections.
    assert not {"journal", "intimacy_log", "sexual_activity"} & set(REPORT_SECTIONS)


@pytest.mark.parametrize("case", FIXTURE["normalise"], ids=lambda c: json.dumps(c["input"]))
def test_fixture_normalise_vectors(case):
    hub = case.get("hub_ref")
    if "error" in case:
        with pytest.raises(ReportSelectionError) as raised:
            normalise_sections(case["input"], hub_ref=hub)
        assert raised.value.code == case["error"]
    else:
        assert normalise_sections(case["input"], hub_ref=hub) == case["expected"]


def test_effective_scope_narrows_condition_reports_and_refuses_nothing_left():
    assert effective_report_sections(["records", "labs"], condition_scoped=False) == [
        "records",
        "labs",
    ]
    assert effective_report_sections(["records", "labs", "documents"], condition_scoped=True) == [
        "records",
        "documents",
    ]
    with pytest.raises(ReportSelectionError) as raised:
        effective_report_sections(["triggers"], condition_scoped=True)
    assert raised.value.code == "report_sections_empty"


def test_stored_scope_is_never_redefaulted():
    assert stored_report_sections("documents,records", legacy=False, hub_ref=None) == [
        "records",
        "documents",
    ]
    # Unknown keys drop; an unknown-only row is unavailable, never broadened.
    assert stored_report_sections("records,future", legacy=True, hub_ref=None) == ["records"]
    assert stored_report_sections("future", legacy=True, hub_ref=None) == []
    # A blank legacy row keeps its historical meaning; a blank reviewed row is nothing.
    assert stored_report_sections("", legacy=True, hub_ref=None) == list(LEGACY_DEFAULT_SECTIONS)
    assert stored_report_sections("", legacy=False, hub_ref=None) == []
    assert stored_report_sections("", legacy=True, hub_ref="r:x:0") == []


def test_legacy_review_classification():
    assert legacy_selection_needs_review("") is True
    assert legacy_selection_needs_review("profile,documents") is False
    for key in ("hereditary", "nutrition", "assessments", "cycle", "triggers", "future"):
        assert legacy_selection_needs_review(f"records,{key}") is True


# --- schema adapters ----------------------------------------------------------------------


def _codes(exc: ValidationError) -> list[str]:
    return [e["type"] for e in exc.errors()]


@pytest.mark.parametrize("model", [ReportLinkPrepare, ReportTemplateCreate, ReportTemplateUpdate])
@pytest.mark.parametrize(
    "sections,code",
    [
        (None, "report_sections_null"),
        ([], "report_sections_empty"),
        (["journals"], "report_section_unknown"),
        (["records", "journals"], "report_section_unknown"),
    ],
)
def test_schema_refuses_null_empty_and_unknown(model, sections, code):
    body = {"sections": sections}
    if model is not ReportTemplateUpdate:
        body.update(member_id=str(uuid.uuid4()), name="x")
    with pytest.raises(ValidationError) as raised:
        model.model_validate(body)
    assert _codes(raised.value) == [code]


def test_schema_keeps_omission_and_canonicalises():
    assert ReportLinkPrepare().sections is None
    assert ReportLinkPrepare(sections=["documents", "records", "records"]).sections == [
        "records",
        "documents",
    ]
    assert ReportTemplateUpdate().model_dump(exclude_unset=True) == {}
    assert ReportLinkPrepare(hub_ref="r:x:0", sections=[]).sections == []
    with pytest.raises(ValidationError) as raised:
        ReportLinkPrepare(hub_ref="r:x:0", sections=["records"])
    assert _codes(raised.value) == ["report_sections_hub_only"]


def test_ordinary_input_cannot_select_tier2():
    assert "include_tier2" not in ReportLinkPrepare.model_fields
    assert "include_private" not in ReportLinkPrepare.model_fields


# --- HTTP: authenticated GET, link mint, templates ------------------------------------------


def _body_code(response) -> str:
    detail = response.json()["detail"]
    return detail["code"] if isinstance(detail, dict) else detail[0]["type"]


@pytest.mark.asyncio
async def test_get_report_defaults_safe_and_refuses_empty_or_unknown(client):
    token, unit, me = await _ctx(client, "sections-get@example.com")
    url = f"/families/{unit}/members/{me}/report"
    r = await client.get(url, headers=_auth(token))
    assert r.status_code == 200, r.text
    # Treatments is flagged off by default, so the defaults narrow to what is available.
    assert r.json()["sections"] == [s for s in SAFE if s != "treatments"]
    for raw, code in (
        ("", "report_sections_empty"),
        (" , ", "report_sections_empty"),
        ("journals", "report_section_unknown"),
        ("records,journals", "report_section_unknown"),
    ):
        bad = await client.get(url, params={"sections": raw}, headers=_auth(token))
        assert bad.status_code == 422, (raw, bad.text)
        assert _body_code(bad) == code
    # Explicitly selected sensitive sections still work, deduplicated in canonical order.
    ok = await client.get(
        url, params={"sections": "cycle,nutrition,nutrition"}, headers=_auth(token)
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["sections"] == ["nutrition", "cycle"]
    # An explicitly chosen unavailable domain is refused, never silently dropped.
    off = await client.get(url, params={"sections": "treatments"}, headers=_auth(token))
    assert off.status_code == 404


@pytest.mark.asyncio
async def test_link_mint_defaults_safe_and_refuses_bad_input_without_effects(client):
    token, unit, me = await _ctx(client, "sections-link@example.com")
    url = f"/families/{unit}/members/{me}/report-links"
    for body, status, code in (
        ({"sections": None}, 422, "report_sections_null"),
        ({"sections": []}, 422, "report_sections_empty"),
        ({"sections": ["journals"]}, 422, "report_section_unknown"),
        ({"sections": ["records", "journals"]}, 422, "report_section_unknown"),
        ({"sections": ["triggers"], "condition_ids": [str(uuid.uuid4())]}, None, None),
        ({"sections": ["treatments"]}, 404, None),
    ):
        r = await client.post(url, json={**body, "password_protect": False}, headers=_auth(token))
        if status is None:
            # A foreign condition id is refused by the source check first; never a link.
            assert r.status_code in (404, 409, 422), r.text
            continue
        assert r.status_code == status, (body, r.text)
        if code:
            assert _body_code(r) == code
    async with db.SessionLocal() as session:
        assert (
            await session.scalars(
                select(ProfileShareLink).where(ProfileShareLink.family_id == uuid.UUID(unit))
            )
        ).all() == []

    # An ordinary client cannot set include_tier2: the extra field is ignored.
    made = await mint_report_link(
        client, unit, me, {"password_protect": False, "include_tier2": True}, _auth(token)
    )
    assert made.status_code == 201, made.text
    out = made.json()
    assert out["sections"] == [s for s in SAFE if s != "treatments"]
    assert out["selection_policy_version"] == "doctor-v1"
    assert out["label"] is None
    assert out["review_required"] is False
    async with db.SessionLocal() as session:
        row = await session.get(ProfileShareLink, uuid.UUID(out["id"]))
        assert row.sections == ",".join(s for s in SAFE if s != "treatments")
        assert row.include_tier2 is False

    explicit = await mint_report_link(
        client,
        unit,
        me,
        {"sections": ["hereditary", "records"], "password_protect": False},
        _auth(token),
    )
    assert explicit.status_code == 201, explicit.text
    assert explicit.json()["sections"] == ["records", "hereditary"]
    # A reviewed (doctor-v1) link with an optional section needs no further review; only a
    # null-policy legacy link does (test_unknown_only_legacy_link… covers that flag).
    assert explicit.json()["selection_policy_version"] == "doctor-v1"
    assert explicit.json()["review_required"] is False


@pytest.mark.asyncio
async def test_templates_store_explicit_scope_and_patch_keeps_or_refuses(client):
    token, unit, me = await _ctx(client, "sections-tpl@example.com")
    base = f"/families/{unit}/report-templates"
    for body, code in (
        ({"sections": None}, "report_sections_null"),
        ({"sections": []}, "report_sections_empty"),
        ({"sections": ["bogus"]}, "report_section_unknown"),
    ):
        r = await client.post(
            base, json={"member_id": me, "name": "T", **body}, headers=_auth(token)
        )
        assert r.status_code == 422, r.text
        assert _body_code(r) == code
    r = await client.post(base, json={"member_id": me, "name": "Defaults"}, headers=_auth(token))
    assert r.status_code == 201, r.text
    tpl = r.json()
    assert tpl["sections"] == [s for s in SAFE if s != "treatments"]
    assert tpl["selection_policy_version"] is None
    async with db.SessionLocal() as session:
        stored = await session.get(ReportTemplate, uuid.UUID(tpl["id"]))
        assert stored.sections  # materialised, never blank
    # Name-only edit keeps the scope; null/[] are refused; a new list replaces it.
    r = await client.patch(f"{base}/{tpl['id']}", json={"name": "Renamed"}, headers=_auth(token))
    assert r.status_code == 200 and r.json()["sections"] == tpl["sections"]
    for sections, code in ((None, "report_sections_null"), ([], "report_sections_empty")):
        bad = await client.patch(
            f"{base}/{tpl['id']}", json={"sections": sections}, headers=_auth(token)
        )
        assert bad.status_code == 422 and _body_code(bad) == code
    r = await client.patch(
        f"{base}/{tpl['id']}", json={"sections": ["labs", "profile"]}, headers=_auth(token)
    )
    assert r.json()["sections"] == ["profile", "labs"]
    disabled = await client.patch(
        f"{base}/{tpl['id']}", json={"sections": ["treatments"]}, headers=_auth(token)
    )
    assert disabled.status_code == 404


# --- stored legacy rows: public read, schedule, overview ------------------------------------


async def _legacy_link(client, token: str, unit: str, me: str, csv: str):
    from app.services.share_link import hash_token

    creator = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])

    raw = uuid.uuid4().hex
    async with db.SessionLocal() as session:
        link = ProfileShareLink(
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(me),
            token=hash_token(raw),
            sections=csv,
            created_by_user_id=creator,
            expires_at=datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=3),
        )
        session.add(link)
        await session.commit()
        return link.id, raw


@pytest.mark.asyncio
async def test_a_link_with_no_sealed_copy_is_unavailable_and_unlisted(client):
    token, unit, me = await _ctx(client, "sections-legacy-link@example.com")
    _, raw = await _legacy_link(client, token, unit, me, "future_domain")
    r = await report_content(client, raw)
    assert r.status_code == 404
    assert r.headers["cache-control"] == "no-store"
    _, safe_raw = await _legacy_link(client, token, unit, me, "records,future_domain")
    assert (await report_content(client, safe_raw)).status_code == 404
    path = f"/families/{unit}/members/{me}/report-links"
    # Nobody can open it, so the owner's list doesn't offer it as a live link.
    assert (await client.get(path, headers=_auth(token))).json() == []
    async with db.SessionLocal() as session:
        await session.execute(
            update(ProfileShareLink).values(activated_at=datetime.datetime.now(datetime.UTC))
        )
        await session.commit()
    listed = (await client.get(path, headers=_auth(token))).json()
    flags = {tuple(row["sections"]): row["review_required"] for row in listed}
    assert flags == {(): True, ("records",): True}


@pytest.mark.asyncio
async def test_unknown_only_template_pauses_its_schedule_without_a_link(client):
    from app.services.report_schedule import send_due_report_schedules

    token, unit, me = await _ctx(client, "sections-legacy-sched@example.com")
    fid = uuid.UUID(unit)
    async with db.SessionLocal() as session:
        template = ReportTemplate(
            family_id=fid, member_id=uuid.UUID(me), name="Old", sections="future_domain"
        )
        session.add(template)
        await session.flush()
        creator = (await client.get("/me", headers=_auth(token))).json()["id"]
        schedule = ReportSchedule(
            family_id=fid,
            template_id=template.id,
            recipient_email="gp@example.org",
            cadence="weekly",
            active=True,
            auth_verifier=b"v" * 32,
            next_run_at=datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=1),
            created_by_user_id=uuid.UUID(creator),
        )
        session.add(schedule)
        await session.commit()
        schedule_id = schedule.id
    async with db.SessionLocal() as session:
        assert await send_due_report_schedules(session) == 0
        await session.commit()
    async with db.SessionLocal() as session:
        row = await session.get(ReportSchedule, schedule_id)
        assert row.active is False
        assert row.last_status == REVIEW_REQUIRED_STATUS
        links = (
            await session.scalars(select(ProfileShareLink).where(ProfileShareLink.family_id == fid))
        ).all()
        assert links == []
    # The paused schedule stays visible on the sharing overview, with its state.
    overview = (await client.get(f"/families/{unit}/shares/overview", headers=_auth(token))).json()
    (item,) = overview["report_schedules"]
    assert item["id"] == str(schedule_id)
    assert item["template_id"] == str(template.id)
    assert item["active"] is False
    assert item["last_status"] == REVIEW_REQUIRED_STATUS
    # …and the schedule list keeps the review reason even though a password exists.
    listed = (await client.get(f"/families/{unit}/report-schedules", headers=_auth(token))).json()
    assert listed[0]["last_status"] == REVIEW_REQUIRED_STATUS


@pytest.mark.asyncio
async def test_hashless_review_paused_schedule_keeps_review_status(client):
    token, unit, me = await _ctx(client, "sections-hashless@example.com")
    fid = uuid.UUID(unit)
    async with db.SessionLocal() as session:
        template = ReportTemplate(family_id=fid, member_id=uuid.UUID(me), name="Old", sections="")
        session.add(template)
        await session.flush()
        session.add(
            ReportSchedule(
                family_id=fid,
                template_id=template.id,
                recipient_email="gp@example.org",
                cadence="weekly",
                active=False,
                last_status=REVIEW_REQUIRED_STATUS,
                next_run_at=datetime.datetime.now(datetime.UTC),
            )
        )
        await session.commit()
    listed = (await client.get(f"/families/{unit}/report-schedules", headers=_auth(token))).json()
    assert listed[0]["last_status"] == REVIEW_REQUIRED_STATUS
    assert listed[0]["password_set"] is False


# --- review cases ---------------------------------------------------------------------------


@pytest.mark.parametrize("case", FIXTURE["available"], ids=lambda c: c["name"])
def test_fixture_availability_vectors_match_the_server_map(case):
    from app.services.report_sections import REPORT_SECTION_FEATURES

    on = set(case["on"])
    available = [
        s
        for s in REPORT_SECTIONS
        if s not in REPORT_SECTION_FEATURES or any(f in on for f in REPORT_SECTION_FEATURES[s])
    ]
    assert available == case["expected"]


@pytest.mark.asyncio
async def test_client_default_list_limited_to_available_flags_succeeds(client):
    """The exact list every client opens with (safe keys ∩ its flags) is accepted on a default
    install; server and clients share the availability map (REPORT_SECTION_FEATURES twin)."""
    from app.services.report_sections import REPORT_SECTION_FEATURES
    from tests.hub_helpers import enable_flag

    assert {k: list(v) for k, v in REPORT_SECTION_FEATURES.items()} == FIXTURE["features"]
    token, unit, me = await _ctx(client, "sections-client-default@example.com")
    flags = (
        await client.get("/feature-flags", params={"family_id": unit}, headers=_auth(token))
    ).json()
    available = [
        s
        for s in REPORT_SECTIONS
        if s not in REPORT_SECTION_FEATURES
        or any(flags.get(f, False) for f in REPORT_SECTION_FEATURES[s])
    ]
    client_default = [s for s in SAFE if s in available]
    assert "treatments" not in client_default  # flagged off on a default install
    got = await client.get(
        f"/families/{unit}/members/{me}/report",
        params={"sections": ",".join(client_default)},
        headers=_auth(token),
    )
    assert got.status_code == 200, got.text
    assert got.json()["sections"] == client_default
    minted = await mint_report_link(
        client, unit, me, {"sections": client_default, "password_protect": False}, _auth(token)
    )
    assert minted.status_code == 201, minted.text
    saved = await reviewed_template(
        client,
        unit,
        {"member_id": me, "name": "Client default", "sections": client_default},
        _auth(token),
    )
    assert saved.status_code == 201, saved.text
    # Once the operator turns treatments on, the defaults include it.
    await enable_flag("treatments")
    full = await client.get(f"/families/{unit}/members/{me}/report", headers=_auth(token))
    assert full.json()["sections"] == SAFE


@pytest.mark.asyncio
async def test_resume_refuses_a_legacy_template_needing_review_until_edited(client):

    token, unit, me = await _ctx(client, "sections-resume@example.com")
    fid = uuid.UUID(unit)
    creator = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    async with db.SessionLocal() as session:
        template = ReportTemplate(
            family_id=fid,
            member_id=uuid.UUID(me),
            name="Legacy",
            sections="records,nutrition",
            created_by_user_id=creator,
        )
        session.add(template)
        await session.flush()
        schedule = ReportSchedule(
            family_id=fid,
            template_id=template.id,
            recipient_email="gp@example.org",
            cadence="weekly",
            active=False,
            last_status=REVIEW_REQUIRED_STATUS,
            auth_verifier=b"v" * 32,
            next_run_at=datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=1),
            created_by_user_id=creator,
        )
        session.add(schedule)
        await session.commit()
        template_id, schedule_id = template.id, schedule.id
    url = f"/families/{unit}/report-schedules/{schedule_id}"
    await set_schedule_password(client, _auth(token), unit, str(schedule_id))
    refused = await client.patch(url, json={"active": True}, headers=_auth(token))
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "report_review_required"
    async with db.SessionLocal() as session:
        row = await session.get(ReportSchedule, schedule_id)
        assert row.active is False and row.last_status == REVIEW_REQUIRED_STATUS
    # Pausing (cleanup) still works on the review-paused row.
    paused = await client.patch(url, json={"active": False}, headers=_auth(token))
    assert paused.status_code == 200, paused.text
    # Editing alone no longer clears the hold: a review of the edited scope does.
    unreviewed = await client.patch(
        f"/families/{unit}/report-templates/{template_id}",
        json={"sections": ["records"]},
        headers=_auth(token),
    )
    assert unreviewed.status_code == 200, unreviewed.text
    assert unreviewed.json()["selection_policy_version"] is None
    still = await client.patch(url, json={"active": True}, headers=_auth(token))
    assert still.status_code == 409, still.text
    edited = await client.patch(
        f"/families/{unit}/report-templates/{template_id}",
        json={
            "review_token": await review_token(
                client, unit, me, {"sections": ["records"]}, _auth(token)
            )
        },
        headers=_auth(token),
    )
    assert edited.status_code == 200, edited.text
    resumed = await client.patch(url, json={"active": True}, headers=_auth(token))
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["active"] is True


@pytest.mark.asyncio
async def test_template_list_shows_the_scope_it_would_send(client):
    token, unit, me = await _ctx(client, "sections-tpl-out@example.com")
    async with db.SessionLocal() as session:
        session.add(
            ReportTemplate(
                family_id=uuid.UUID(unit),
                member_id=uuid.UUID(me),
                name="Old",
                sections="records,future_domain",
            )
        )
        await session.commit()
    listed = (await client.get(f"/families/{unit}/report-templates", headers=_auth(token))).json()
    assert listed[0]["sections"] == ["records"]
