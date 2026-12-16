"""The egress-shaped review preview, its ten-minute receipt, reviewed link mints
and reviewed templates/schedules. Real routes, real assembly, real receipts — only the review
clock seam and the outward mail transport are controlled."""

from __future__ import annotations

import datetime
import json
import uuid
from typing import Any

import pytest
from sqlalchemy import func, select

from app import db
from app.models.report import ProfileShareLink, ReportSchedule
from app.schemas import RenderPreferencesOut, ReportOut, ReportRecordItem
from app.services import report_review, share_link
from app.services.report_schedule import send_due_report_schedules
from app.services.report_sections import REVIEW_REQUIRED_STATUS
from tests.account_acceptance import valid_acceptance
from tests.capability_client import open_capability, report_content, report_meta
from tests.capability_helpers import link_token
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    CANARY,
    CONTROL,
    EGRESS_DOMAINS,
    ReportEgressCase,
    enforced_mode,
    mint_report_link,
    review_token,
    reviewed_template,
)
from tests.session_cases import request_id

pytestmark = pytest.mark.usefixtures("enforced_mode")

T0 = datetime.datetime(2026, 11, 1, 12, 0, tzinfo=datetime.UTC)
PASSWORD = "correct horse battery staple"
REQUIRED = "Review this report before sharing. Update the app if you cannot see a review step."
CHANGED = "This report changed. Review it again before sharing."


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class Case:
    def __init__(self, client, monkeypatch, email: str) -> None:
        self.client, self.monkeypatch, self.email = client, monkeypatch, email
        self.now = T0
        self.kdf_calls = 0
        self.mail: list[str] = []
        monkeypatch.setattr(report_review, "review_now", lambda: self.now)
        real_kdf = share_link.hash_share_password_async

        async def counting_kdf(*args, **kwargs):
            self.kdf_calls += 1
            return await real_kdf(*args, **kwargs)

        monkeypatch.setattr(share_link, "hash_share_password_async", counting_kdf)
        import app.api.members as members_api

        async def sent(**kwargs):
            self.mail.append(kwargs["url"])
            return True

        monkeypatch.setattr(members_api, "send_link_email", sent)

    async def setup(self) -> Case:
        created = await self.client.post(
            "/auth/register",
            json={
                "acceptance": valid_acceptance(),
                "email": self.email,
                "password": PASSWORD,
                "display_name": "Fixture Owner",
                "family_name": "Unit",
                "country": "GB",
            },
            headers={"X-Device-Id": f"device-{uuid.uuid4().hex[:8]}"},
        )
        assert created.status_code == 201, created.text
        self.session = created.json()
        self.token = created.json()["access_token"]
        self.headers = _auth(self.token)
        me = (await self.client.get("/me", headers=self.headers)).json()
        self.family = me["units"][0]["id"]
        members = (
            await self.client.get(f"/families/{self.family}/members", headers=self.headers)
        ).json()
        self.member = next(m for m in members if m["is_self"])["id"]
        record = await self.client.post(
            f"/families/{self.family}/records",
            json={
                "member_id": self.member,
                "record_type": "condition",
                "title": "Fixture asthma",
                "occurred_on": "2026-10-20",
            },
            headers=self.headers,
        )
        assert record.status_code == 201, record.text
        self.record = record.json()["id"]
        return self

    def preview(self, body: dict[str, Any], headers: dict[str, str] | None = None):
        return self.client.post(
            f"/families/{self.family}/members/{self.member}/report-preview",
            json=body,
            headers=headers or self.headers,
        )

    def mint(self, body: dict[str, Any], headers: dict[str, str] | None = None):
        return self.client.post(
            f"/families/{self.family}/members/{self.member}/report-links",
            json=body,
            headers=headers or self.headers,
        )

    async def snapshot_effects(self) -> tuple[int, int, int, int]:
        async with db.SessionLocal() as session:
            links = await session.scalar(select(func.count()).select_from(ProfileShareLink))
            schedules = await session.scalar(select(func.count()).select_from(ReportSchedule))
        return links or 0, schedules or 0, self.kdf_calls, len(self.mail)

    async def second_session(self) -> dict[str, str]:
        login = await self.client.post(
            "/auth/login",
            json={"email": self.email, "password": PASSWORD},
            headers={"X-Device-Id": f"device-{uuid.uuid4().hex[:8]}"},
        )
        assert login.status_code == 200, login.text
        return _auth(login.json()["access_token"])

    async def edit_record(self, title: str) -> None:
        edited = await self.client.patch(
            f"/families/{self.family}/records/{self.record}",
            json={"title": title},
            headers=self.headers,
        )
        assert edited.status_code == 200, edited.text

    async def change_format(self) -> None:
        changed = await self.client.patch("/me", json={"date_style": "ymd"}, headers=self.headers)
        assert changed.status_code == 200, changed.text

    async def apply_review_change(self, change: str, request: dict[str, Any]) -> dict[str, Any]:
        if change == "missing":
            return {k: v for k, v in request.items() if k != "review_token"}
        if change == "expired":
            self.now = T0 + report_review.REVIEW_TTL  # now == expires_at is expired
        elif change == "second_session":
            self.headers = await self.second_session()
        elif change == "record_body":
            await self.edit_record("Fixture asthma, revised")
        elif change == "format":
            await self.change_format()
        elif change == "expiry_days":
            return {**request, "expires_in_days": 30}
        elif change == "sections":
            return {**request, "sections": ["records", "documents"]}
        elif change == "policy":
            self.monkeypatch.setattr(report_review, "CURRENT_REVIEW_POLICY", "doctor-v2")
        elif change == "window":
            return {**request, "window_days": 30}
        elif change == "forged":
            body, _mac = request["review_token"].split(".")
            return {**request, "review_token": f"{body}.AAAA"}
        elif change == "oversized":
            return {**request, "review_token": "a" * 4097}
        return request


@pytest.fixture
async def report_review_case(client, monkeypatch):
    return await Case(client, monkeypatch, f"review-{uuid.uuid4().hex[:8]}@example.com").setup()


async def test_preview_is_public_shaped_but_creates_no_capability(report_review_case):
    c = report_review_case
    before = await c.snapshot_effects()
    response = await c.preview({"sections": ["records"], "expires_in_days": 14})
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["report"]["sections"] == ["records"]
    assert preview["report"]["hereditary"] == []
    assert [r["title"] for r in preview["report"]["records"]] == ["Fixture asthma"]
    assert preview["review_token"]
    assert preview["review_expires_at"] == "2026-11-01T12:10:00Z"
    assert response.headers["cache-control"].startswith("no-store")
    assert await c.snapshot_effects() == before


@pytest.mark.parametrize(
    "body,code",
    [
        ({"sections": []}, "report_sections_empty"),
        ({"sections": ["journals"]}, "report_section_unknown"),
    ],
)
async def test_preview_refuses_empty_or_unknown_sections(report_review_case, body, code):
    response = await report_review_case.preview(body)
    assert response.status_code == 422, response.text
    assert code in response.text


async def test_preview_omitted_sections_are_the_safe_defaults(report_review_case):
    response = await report_review_case.preview({})
    assert response.status_code == 200, response.text
    sections = response.json()["report"]["sections"]
    assert "hereditary" not in sections and "nutrition" not in sections
    assert "triggers" not in sections and "assessments" not in sections


async def test_preview_condition_scope_reports_its_effective_sections(report_review_case):
    c = report_review_case
    response = await c.preview({"sections": ["records", "labs"], "condition_ids": [c.record]})
    assert response.status_code == 200, response.text
    assert response.json()["report"]["sections"] == ["records"]


async def test_preview_wrong_person_or_condition_is_404_before_any_boundary(report_review_case):
    c = report_review_case
    foreign = await c.client.post(
        f"/families/{c.family}/members/{uuid.uuid4()}/report-preview",
        json={"sections": ["records"]},
        headers=c.headers,
    )
    assert foreign.status_code == 404, foreign.text
    condition = await c.preview({"sections": ["records"], "condition_ids": [str(uuid.uuid4())]})
    assert condition.status_code in (404, 409), condition.text


async def test_preview_refuses_invalid_display_hints(report_review_case):
    c = report_review_case
    response = await c.preview(
        {"sections": ["records"]}, headers={**c.headers, "X-Display-Timezone": "Mars/Base"}
    )
    assert response.status_code == 422, response.text


@pytest.mark.parametrize(
    "change,code",
    [
        ("missing", "report_review_required"),
        ("expired", "report_review_required"),
        ("second_session", "report_review_required"),
        ("forged", "report_review_required"),
        ("oversized", None),
        ("record_body", "report_changed"),
        ("format", "report_changed"),
        ("expiry_days", "report_changed"),
        ("sections", "report_changed"),
        ("policy", "report_changed"),
        ("window", "report_changed"),
    ],
)
async def test_stale_review_has_zero_link_password_or_email_effects(
    report_review_case, change, code
):
    c = report_review_case
    body = {"sections": ["records"], "expires_in_days": 14, "recipient_email": "gp@example.com"}
    preview = (await c.preview({"sections": ["records"], "expires_in_days": 14})).json()
    request = {**body, "review_token": preview["review_token"]}
    request = await c.apply_review_change(change, request)
    before = await c.snapshot_effects()
    response = await c.mint(request)
    if code is None:  # an oversized receipt never reaches the review: 422 validation
        assert response.status_code == 422, response.text
    else:
        assert response.status_code == 409, response.text
        detail = response.json()["detail"]
        assert detail["code"] == code
        assert detail["message"] == (REQUIRED if code == "report_review_required" else CHANGED)
    assert await c.snapshot_effects() == before


async def test_current_review_mints_one_reviewed_link_matching_the_preview(report_review_case):
    c = report_review_case
    preview = (await c.preview({"sections": ["records"], "window_days": 30})).json()
    before = await c.snapshot_effects()
    response = await c.mint(
        {
            "sections": ["records"],
            "window_days": 30,
            "review_token": preview["review_token"],
            "label": "  Dr Fixture  ",
            "recipient_email": "gp@example.com",
        }
    )
    assert response.status_code == 201, response.text
    link = response.json()
    assert link["selection_policy_version"] == "doctor-v1"
    assert link["label"] == "Dr Fixture"
    assert link["review_required"] is False
    links, schedules, kdf, mail = await c.snapshot_effects()
    assert (links, schedules, kdf, mail) == (before[0] + 1, before[1], before[2] + 1, before[3] + 1)
    # The mail carries the link only — the password is shown once, to the creator.
    assert c.mail == [link["url"]] and link["password"] not in c.mail[0]
    async with db.SessionLocal() as session:
        row = await session.get(ProfileShareLink, uuid.UUID(link["id"]))
        assert row.token == share_link.hash_token(link["token"])
        assert row.format_preferences["timezone"] == "UTC"
        assert row.label == "Dr Fixture"
    raw = link_token(link["url"])
    meta = await report_meta(c.client, raw)
    assert "Dr Fixture" not in meta.text
    public = await report_content(c.client, raw, password=link["password"])
    assert public.status_code == 200, public.text
    seen, reviewed = public.json(), preview["report"]
    for doc in (seen, reviewed):
        doc.pop("generated_at"), doc.pop("expires_at")
    assert seen == reviewed
    # The label is a Tier-0 management name: never public metadata, never an audit reason.
    from app.models.audit import AuditLog

    async with db.SessionLocal() as session:
        audits = list(
            await session.scalars(select(AuditLog).where(AuditLog.family_id == uuid.UUID(c.family)))
        )
    assert audits and all(
        "Dr Fixture" not in f"{a.resource} {a.reason} {a.evidence_ids}" for a in audits
    )
    # A receipt is not a public capability.
    stolen = await open_capability(c.client, "report", preview["review_token"])
    assert stolen.status_code == 404


async def test_review_survives_a_token_refresh_in_the_same_session(report_review_case):
    c = report_review_case
    preview = (await c.preview({"sections": ["records"]})).json()
    refreshed = await c.client.post(
        "/auth/refresh",
        json={"refresh_token": c.session["refresh_token"], "request_id": request_id(1)},
    )
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["session_id"] == c.session["session_id"]
    c.headers = _auth(refreshed.json()["access_token"])
    minted = await c.mint(
        {
            "sections": ["records"],
            "password_protect": False,
            "review_token": preview["review_token"],
        }
    )
    assert minted.status_code == 201, minted.text


async def test_prepare_mode_session_cannot_hold_a_review(client, monkeypatch):
    """Identity-less (prepare/legacy) callers cannot review, so cannot mint: 409, no work."""
    from app.config import get_settings

    c = await Case(client, monkeypatch, "review-prepare@example.com").setup()
    monkeypatch.setattr(get_settings(), "session_mode", "prepare")
    login = await client.post("/auth/login", json={"email": c.email, "password": PASSWORD})
    assert login.status_code == 200, login.text
    before = await c.snapshot_effects()
    response = await c.preview(
        {"sections": ["records"]}, headers=_auth(login.json()["access_token"])
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "report_review_required"
    assert await c.snapshot_effects() == before


@pytest.mark.parametrize("label", ["   ", "x" * 81, "bad\u0007label"])
async def test_link_label_is_validated(report_review_case, label):
    c = report_review_case
    token = (await c.preview({"sections": ["records"]})).json()["review_token"]
    response = await c.mint({"sections": ["records"], "review_token": token, "label": label})
    assert response.status_code == 422, response.text


def _report(**overrides: Any) -> ReportOut:
    base: dict[str, Any] = {
        "member_name": "Fixture",
        "generated_at": T0,
        "expires_at": T0,
        "sections": ["records"],
        "records": [
            ReportRecordItem(record_type="condition", title="A"),
            ReportRecordItem(record_type="condition", title="B"),
        ],
    }
    return ReportOut(**{**base, **overrides})


FORMAT = RenderPreferencesOut(
    country="GB",
    date_style="auto",
    time_style="auto",
    date_order="dmy",
    hour_cycle="h24",
    timezone="UTC",
)


def test_report_digest_ignores_only_timestamps():
    digest = report_review.report_digest(_report(), FORMAT)
    later = T0 + datetime.timedelta(days=3)
    assert report_review.report_digest(_report(generated_at=later, expires_at=later), FORMAT) == (
        digest
    )
    swapped = _report(
        records=[
            ReportRecordItem(record_type="condition", title="B"),
            ReportRecordItem(record_type="condition", title="A"),
        ]
    )
    assert report_review.report_digest(swapped, FORMAT) != digest  # visible order is kept
    assert report_review.report_digest(_report(sections=["records", "documents"]), FORMAT) != digest
    body = _report(records=[ReportRecordItem(record_type="condition", title="A", body="x")])
    assert report_review.report_digest(body, FORMAT) != digest
    other_format = FORMAT.model_copy(update={"date_order": "ymd", "date_style": "ymd"})
    assert report_review.report_digest(_report(), other_format) != digest


async def test_hub_mint_without_a_review_creates_nothing(report_review_case):
    c = report_review_case
    before = await c.snapshot_effects()
    response = await c.mint({"hub_ref": "r:fixture:0", "sections": [], "password_protect": False})
    assert response.status_code in (404, 409), response.text
    assert await c.snapshot_effects() == before


# --- Reviewed templates, deliberate resume and worker rechecks -------------------------


async def _template(c: Case, *, reviewed: bool, **extra: Any) -> dict[str, Any]:
    body = {"member_id": c.member, "name": "For GP", "sections": ["records"], **extra}
    if reviewed:
        response = await reviewed_template(c.client, c.family, body, c.headers)
    else:
        response = await c.client.post(
            f"/families/{c.family}/report-templates", json=body, headers=c.headers
        )
    assert response.status_code == 201, response.text
    return response.json()


async def _schedule(c: Case, template_id: str):
    return await c.client.post(
        f"/families/{c.family}/report-schedules",
        json={
            "template_id": template_id,
            "recipient_email": "gp@example.com",
            "cadence": "weekly",
            "shows_password": True,
        },
        headers=c.headers,
    )


async def _schedules(c: Case) -> list[dict[str, Any]]:
    listed = await c.client.get(f"/families/{c.family}/report-schedules", headers=c.headers)
    assert listed.status_code == 200, listed.text
    return listed.json()


async def _make_due(schedule_id: str) -> None:
    async with db.SessionLocal() as session:
        row = await session.get(ReportSchedule, uuid.UUID(schedule_id))
        row.next_run_at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=1)
        await session.commit()


async def _run_due() -> int:
    async with db.SessionLocal() as session:
        return await send_due_report_schedules(session)


async def test_reviewed_template_is_doctor_v1_and_unreviewed_cannot_schedule(report_review_case):
    c = report_review_case
    reviewed = await _template(c, reviewed=True)
    assert reviewed["selection_policy_version"] == "doctor-v1"
    plain = await _template(c, reviewed=False)
    assert plain["selection_policy_version"] is None
    before = await c.snapshot_effects()
    refused = await _schedule(c, plain["id"])
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "report_review_required"
    assert await c.snapshot_effects() == before
    created = await _schedule(c, reviewed["id"])
    assert created.status_code == 201, created.text


async def test_reviewed_scope_edit_pauses_every_schedule_without_auto_resume(report_review_case):
    c = report_review_case
    template = await _template(c, reviewed=True)
    first = (await _schedule(c, template["id"])).json()
    second = (await _schedule(c, template["id"])).json()
    token = await review_token(
        c.client, c.family, c.member, {"sections": ["records", "documents"]}, c.headers
    )
    changed = await c.client.patch(
        f"/families/{c.family}/report-templates/{template['id']}",
        json={"sections": ["records", "documents"], "review_token": token},
        headers=c.headers,
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["selection_policy_version"] == "doctor-v1"
    schedules = await _schedules(c)
    assert {s["id"] for s in schedules} == {first["id"], second["id"]}
    assert all(s["active"] is False for s in schedules)
    assert all(s["last_status"] == REVIEW_REQUIRED_STATUS for s in schedules)
    await _make_due(first["id"])
    before = await c.snapshot_effects()
    assert await _run_due() == 0
    assert await c.snapshot_effects() == before
    # Resuming is a deliberate act, allowed on the reviewed definition.
    resumed = await c.client.patch(
        f"/families/{c.family}/report-schedules/{first['id']}",
        json={"active": True},
        headers=c.headers,
    )
    assert resumed.status_code == 200, resumed.text


async def test_unreviewed_scope_edit_clears_review_and_blocks_resume(report_review_case):
    c = report_review_case
    template = await _template(c, reviewed=True)
    schedule = (await _schedule(c, template["id"])).json()
    renamed = await c.client.patch(
        f"/families/{c.family}/report-templates/{template['id']}",
        json={"name": "Renamed"},
        headers=c.headers,
    )
    assert renamed.json()["selection_policy_version"] == "doctor-v1"  # a name is not scope
    assert (await _schedules(c))[0]["active"] is True
    edited = await c.client.patch(
        f"/families/{c.family}/report-templates/{template['id']}",
        json={"window_days": None, "sections": ["records", "documents"]},
        headers=c.headers,
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["selection_policy_version"] is None
    resumed = await c.client.patch(
        f"/families/{c.family}/report-schedules/{schedule['id']}",
        json={"active": True},
        headers=c.headers,
    )
    assert resumed.status_code == 409, resumed.text
    assert resumed.json()["detail"]["code"] == "report_review_required"


async def test_condition_or_hub_review_cannot_bless_broader_template(report_review_case):
    c = report_review_case
    template = await _template(c, reviewed=False)
    token = await review_token(
        c.client,
        c.family,
        c.member,
        {"sections": ["records"], "condition_ids": [c.record]},
        c.headers,
    )
    response = await c.client.patch(
        f"/families/{c.family}/report-templates/{template['id']}",
        json={"review_token": token},
        headers=c.headers,
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "report_changed"
    listed = await c.client.get(f"/families/{c.family}/report-templates", headers=c.headers)
    assert listed.json()[0]["selection_policy_version"] is None


async def test_template_review_does_not_mint_a_link_with_another_expiry(report_review_case):
    c = report_review_case
    token = await review_token(
        c.client, c.family, c.member, {"sections": ["records"], "expires_in_days": 30}, c.headers
    )
    created = await c.client.post(
        f"/families/{c.family}/report-templates",
        json={"member_id": c.member, "name": "GP", "sections": ["records"], "review_token": token},
        headers=c.headers,
    )
    assert created.status_code == 201, created.text
    assert created.json()["selection_policy_version"] == "doctor-v1"
    minted = await c.mint({"sections": ["records"], "expires_in_days": 14, "review_token": token})
    assert minted.status_code == 409 and minted.json()["detail"]["code"] == "report_changed"


async def test_worker_pauses_an_unreviewed_active_schedule_before_any_mint(report_review_case):
    c = report_review_case
    template = await _template(c, reviewed=True)
    schedule = (await _schedule(c, template["id"])).json()
    async with db.SessionLocal() as session:
        from app.models.report import ReportTemplate

        row = await session.get(ReportTemplate, uuid.UUID(template["id"]))
        row.selection_policy_version = None  # e.g. written by an older process mid-rollout
        await session.commit()
    await _make_due(schedule["id"])
    before = await c.snapshot_effects()
    assert await _run_due() == 0
    assert await c.snapshot_effects() == before
    [row] = await _schedules(c)
    assert (row["active"], row["last_status"]) == (False, REVIEW_REQUIRED_STATUS)


async def test_reviewed_link_mint_still_reaches_existing_link_management(report_review_case):
    c = report_review_case
    minted = await mint_report_link(
        c.client,
        c.family,
        c.member,
        {"sections": ["records"], "password_protect": False},
        c.headers,
    )
    assert minted.status_code == 201, minted.text
    listed = await c.client.get(
        f"/families/{c.family}/members/{c.member}/report-links", headers=c.headers
    )
    assert [row["label"] for row in listed.json()] == [None]
    revoked = await c.client.delete(
        f"/families/{c.family}/report-links/{minted.json()['id']}", headers=c.headers
    )
    assert revoked.status_code == 204


def test_preview_route_is_reviewed_with_the_closed_report_work_budget():
    import json
    from pathlib import Path

    from app.config import Settings
    from app.services.ratelimit import limiter_registry

    key = {"method": "POST", "path": "/families/{family_id}/members/{member_id}/report-preview"}
    review = json.loads(Path("tests/snapshots/route-policy-review.json").read_text())
    row = next(row for row in review["operations"] if row["key"] == key)
    assert (row["cost"], row["limiter_ids"], row["legacy_cost_debt"]) == (
        ["bounded-db", "decrypt"],
        ["report.work.family"],
        None,
    )
    budget = limiter_registry(Settings())["report.work.family"]
    assert (budget.key_source, budget.ceiling, budget.window_seconds, budget.outage_mode) == (
        "family",
        30,
        60,
        "closed",
    )
    # The strict lane credits a real recorded admission, so this may not name a mocked test.
    # ADR-0061: the three sealed prepares assemble a report too, so they spend the same
    # budget, each proven by its own PostgreSQL admission case.
    outward = "tests/test_outward_admission_pg.py::test_outward_route_admission"
    assert {ref.regression_node for ref in budget.enforcement} == {
        "tests/test_report_review_pg.py::test_report_work_admission",
        "tests/test_report_review_pg.py::test_report_work_admission_follows_authority",
        f"{outward}[report-prepare]",
        f"{outward}[run-prepare]",
        f"{outward}[snapshot-prepare]",
    }
    assert {ref.call_chain[0] for ref in budget.enforcement} == {
        "app.api.reports.create_report_preview",
        "app.api.members.create_member_report_link",
        "app.api.reports.create_report_template",
        "app.api.reports.update_report_template",
        "app.api.outward.prepare_report_link",
        "app.api.outward.prepare_schedule_run",
        "app.api.outward.prepare_emergency_snapshot",
    }


def test_the_http_mint_reviews_before_the_low_level_constructor():
    """No ordinary HTTP caller reaches create_report_link without require_review first."""
    import ast
    import inspect

    import app.api.members as members_api

    source = inspect.getsource(members_api.create_member_report_link)
    calls = [
        node.func.id
        for node in ast.walk(ast.parse(source.lstrip()))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    ]
    assert "require_review" in calls and "create_report_link" in calls
    assert source.index("require_review(") < source.index("create_report_link(")
    import pathlib

    for path in pathlib.Path("app/api").rglob("*.py"):
        if path.name != "members.py":
            assert "create_report_link" not in path.read_text(), path


# --- regressions -------------------------------------------------------------------------


async def _second_person(c: Case) -> str:
    created = await c.client.post(
        f"/families/{c.family}/members", json={"display_name": "Second"}, headers=c.headers
    )
    assert created.status_code == 201, created.text
    return created.json()["id"]


async def _template_rows(c: Case) -> list[tuple[Any, ...]]:
    async with db.SessionLocal() as session:
        from app.models.report import ReportTemplate

        templates = await session.execute(
            select(
                ReportTemplate.id,
                ReportTemplate.member_id,
                ReportTemplate.sections,
                ReportTemplate.selection_policy_version,
            ).order_by(ReportTemplate.id)
        )
        schedules = await session.execute(
            select(ReportSchedule.id, ReportSchedule.active, ReportSchedule.last_status).order_by(
                ReportSchedule.id
            )
        )
        return [*templates.all(), *schedules.all()]


async def test_template_person_change_needs_the_sharing_proof_and_changes_nothing(
    report_review_case, sharing_proof
):
    """Re-pointing a scheduled template at another person is a new outward
    share, so it needs the sharing proof like any widening; refused, it changes nothing."""
    c = report_review_case
    template = await _template(c, reviewed=True)
    assert (await _schedule(c, template["id"])).status_code == 201
    other = await _second_person(c)
    sharing_proof.enforce()
    before = await _template_rows(c)
    refused = await c.client.patch(
        f"/families/{c.family}/report-templates/{template['id']}",
        json={"member_id": other},
        headers=c.headers,
    )
    assert refused.status_code == 428, refused.text
    assert await _template_rows(c) == before


async def test_template_person_change_with_proof_pauses_every_schedule(report_review_case, mail):
    from tests.test_breakglass import _add_co_member

    c = report_review_case
    template = await _template(c, reviewed=True)
    own = (await _schedule(c, template["id"])).json()
    member_token = await _add_co_member(
        c.client, c.token, c.family, f"co-{uuid.uuid4().hex[:6]}@example.com", "member", mail=mail
    )
    theirs = await c.client.post(
        f"/families/{c.family}/report-schedules",
        json={
            "template_id": template["id"],
            "recipient_email": "clinic@example.com",
            "cadence": "weekly",
            "shows_password": True,
        },
        headers=_auth(member_token),
    )
    assert theirs.status_code == 201, theirs.text
    other = await _second_person(c)
    # The autouse ``sharing_proof`` hands this request a correctly bound sharing grant.
    moved = await c.client.patch(
        f"/families/{c.family}/report-templates/{template['id']}",
        json={"member_id": other},
        headers=c.headers,
    )
    assert moved.status_code == 200, moved.text
    assert (moved.json()["member_id"], moved.json()["selection_policy_version"]) == (other, None)
    schedules = {s["id"]: s for s in await _schedules(c)}
    assert set(schedules) == {own["id"], theirs.json()["id"]}
    assert all(
        (s["active"], s["last_status"]) == (False, REVIEW_REQUIRED_STATUS)
        for s in schedules.values()
    )


async def test_keyed_template_create_replays_after_its_receipt_expires(report_review_case):
    """The retry of a reviewed create answers the original 201, even once the
    receipt it carried has expired; it never makes a second template."""
    c = report_review_case
    token = await review_token(c.client, c.family, c.member, {"sections": ["records"]}, c.headers)
    body = {"member_id": c.member, "name": "GP", "sections": ["records"], "review_token": token}
    headers = {**c.headers, "Idempotency-Key": f"tmpl-{uuid.uuid4().hex}"}
    first = await c.client.post(
        f"/families/{c.family}/report-templates", json=body, headers=headers
    )
    assert first.status_code == 201, first.text
    c.now = T0 + report_review.REVIEW_TTL
    retry = await c.client.post(
        f"/families/{c.family}/report-templates", json=body, headers=headers
    )
    assert retry.status_code == 201, retry.text
    assert retry.json()["id"] == first.json()["id"]
    assert retry.json()["selection_policy_version"] == "doctor-v1"
    listed = await c.client.get(f"/families/{c.family}/report-templates", headers=c.headers)
    assert [t["id"] for t in listed.json()] == [first.json()["id"]]


async def test_keyed_template_replay_spends_no_report_work(report_review_case):
    """A keyed replay of a reviewed template create assembles nothing, so
    it is not admitted against the report-work budget — once the budget is spent it still
    answers the original 201, never a 429."""
    from fastapi import HTTPException

    from app.services import cost_admission

    c = report_review_case
    admitted = []

    async def spent_after_first(redis, family_id):
        admitted.append(family_id)
        if len(admitted) > 1:
            raise HTTPException(429, "report work budget spent")

    c.monkeypatch.setattr(cost_admission, "admit_report_work", spent_after_first)
    token = await review_token(c.client, c.family, c.member, {"sections": ["records"]}, c.headers)
    admitted.clear()  # the preview's own admission is not under test
    body = {"member_id": c.member, "name": "GP", "sections": ["records"], "review_token": token}
    headers = {**c.headers, "Idempotency-Key": f"tmpl-{uuid.uuid4().hex}"}
    url = f"/families/{c.family}/report-templates"
    first = await c.client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text
    assert len(admitted) == 1
    retry = await c.client.post(url, json=body, headers=headers)
    assert retry.status_code == 201, retry.text
    assert retry.json()["id"] == first.json()["id"]
    assert len(admitted) == 1  # the replay was never admitted
    # A fresh key is new work: it is admitted and, with the budget spent, refused.
    fresh = await c.client.post(
        url, json=body, headers={**c.headers, "Idempotency-Key": f"tmpl-{uuid.uuid4().hex}"}
    )
    assert fresh.status_code == 429, fresh.text
    listed = await c.client.get(url, headers=c.headers)
    assert [t["id"] for t in listed.json()] == [first.json()["id"]]


async def test_mint_holds_no_transaction_across_its_report_work_admission(report_review_case):
    """After the mint-authority pre-check the mint ends its read
    transaction before awaiting Redis admission, as the preview does, so no connection sits
    idle in a transaction across that await."""
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services import cost_admission

    c = report_review_case
    token = (await c.preview({"sections": ["records"]})).json()["review_token"]
    sessions, seen = [], []

    def traced(original):
        async def call(session, *args, **kwargs):
            sessions.append(session)
            return await original(session, *args, **kwargs)

        return call

    async def admit(redis, family_id):
        seen.append(sessions[-1].in_transaction())

    for name in ("execute", "scalar", "scalars", "get"):
        c.monkeypatch.setattr(AsyncSession, name, traced(getattr(AsyncSession, name)))
    c.monkeypatch.setattr(cost_admission, "admit_report_work", admit)
    response = await c.mint({"sections": ["records"], "review_token": token})
    assert response.status_code == 201, response.text
    assert seen == [False]


async def test_a_receipt_expiring_during_password_work_mints_nothing(report_review_case):
    """The post-KDF recheck reads the review clock afresh."""
    c = report_review_case
    token = (await c.preview({"sections": ["records"]})).json()["review_token"]
    counting = share_link.hash_share_password_async

    async def slow_kdf(*args, **kwargs):
        c.now = T0 + report_review.REVIEW_TTL  # the receipt lapses while the hash runs
        return await counting(*args, **kwargs)

    c.monkeypatch.setattr(share_link, "hash_share_password_async", slow_kdf)
    links, schedules, kdf, mail_sent = await c.snapshot_effects()
    response = await c.mint(
        {"sections": ["records"], "review_token": token, "recipient_email": "gp@example.com"}
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "report_review_required"
    # The discarded hash ran; no link, schedule or mail followed it.
    assert await c.snapshot_effects() == (links, schedules, kdf + 1, mail_sent)


@pytest.mark.parametrize("change", ["member", "family", "user"])
async def test_a_receipt_replayed_for_another_member_family_or_user_is_refused(
    report_review_case, client, monkeypatch, mail, change
):
    """A receipt is bound to its person, family and reviewer."""
    from tests.test_breakglass import _add_co_member

    c = report_review_case
    token = (await c.preview({"sections": ["records"]})).json()["review_token"]
    body = {"sections": ["records"], "review_token": token, "recipient_email": "gp@example.com"}
    family, member, headers = c.family, c.member, c.headers
    if change == "member":
        member = await _second_person(c)
    elif change == "family":
        # The same reviewer on the same path, holding a correctly signed receipt whose ONLY
        # difference is the family it names. One account has one family, so the receipt is
        # re-signed directly: its identity, person, scope and digest all still match, so the
        # family-id check alone refuses it (deleting that check would mint a link).
        body_part = token.split(".")[0]
        claims = report_review.ReportReviewClaims.model_validate(
            json.loads(report_review._unb64(body_part))
        )
        forged = report_review.issue_review(
            claims.model_copy(update={"family_id": str(uuid.uuid4())})
        )
        body = {**body, "review_token": forged}
    else:
        email = f"co-{uuid.uuid4().hex[:6]}@example.com"
        headers = _auth(
            await _add_co_member(c.client, c.token, c.family, email, "member", mail=mail)
        )
    before = await c.snapshot_effects()
    response = await c.client.post(
        f"/families/{family}/members/{member}/report-links", json=body, headers=headers
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == {"code": "report_review_required", "message": REQUIRED}
    assert await c.snapshot_effects() == before
    if change == "family":
        # Control: the genuine receipt for this family mints, so nothing else refused the forgery.
        genuine = await c.client.post(
            f"/families/{family}/members/{member}/report-links",
            json={**body, "review_token": token},
            headers=headers,
        )
        assert genuine.status_code == 201, genuine.text


# --- Every selected section filters private dependencies before decrypt --------------


@pytest.fixture(params=sorted(EGRESS_DOMAINS))
async def report_egress_case(request, client, monkeypatch, mail):
    return await ReportEgressCase(client, monkeypatch, mail, request.param).setup()


@pytest.mark.parametrize("entry", ["authenticated", "preview", "public", "scheduled"])
async def test_every_selected_section_filters_private_dependencies_before_decrypt(
    report_egress_case, entry
):
    c = report_egress_case
    with c.watch_forbidden_sources() as observed:
        report = await c.read_report(entry)
    assert observed.forbidden_decrypts == 0
    assert CANARY not in report.model_dump_json()
    assert CONTROL in report.model_dump_json()
    # The positive control decrypted through the boundary; documents are Tier-0 metadata only.
    assert observed.boundary_opens > 0 or c.section == "documents"


@pytest.mark.parametrize("subject", ["unknown", "foreign", "erasing"])
@pytest.mark.parametrize("entry", ["authenticated", "preview", "mint"])
async def test_a_whole_subject_denial_is_404_before_any_boundary_token_or_mail(
    report_review_case, client, monkeypatch, subject, entry
):
    """Flagless sections (profile, measurements) have no source to omit: an unknown, foreign or
    erasing person is refused whole, before a boundary, a token, password work or mail."""
    from tests.policy_assertions import no_policy_effects

    c = report_review_case
    if subject == "unknown":
        member = str(uuid.uuid4())
    elif subject == "foreign":
        other = await Case(client, monkeypatch, f"other-{uuid.uuid4().hex[:8]}@example.com").setup()
        member, c.mail = other.member, other.mail  # the later Case owns the mail seam
    else:
        member = await _second_person(c)
        erased = await c.client.request(
            "DELETE",
            f"/families/{c.family}/members/{member}",
            json={"password": PASSWORD},
            headers=c.headers,
        )
        assert erased.status_code == 202, erased.text
    scope = {"sections": ["profile", "measurements"], "expires_in_days": 14}
    base = f"/families/{c.family}/members/{member}"
    before = await c.snapshot_effects()
    with no_policy_effects(monkeypatch) as effects:
        if entry == "authenticated":
            response = await c.client.get(
                f"{base}/report", params={"sections": "profile,measurements"}, headers=c.headers
            )
        elif entry == "preview":
            response = await c.client.post(f"{base}/report-preview", json=scope, headers=c.headers)
        else:
            response = await c.client.post(
                f"{base}/report-links",
                json={**scope, "review_token": "x", "recipient_email": "gp@example.com"},
                headers=c.headers,
            )
    assert response.status_code == 404, response.text
    assert (effects.boundary_opens, effects.tokens, effects.password_work) == (0, 0, 0)
    assert await c.snapshot_effects() == before


async def test_archive_carries_no_report_authority_and_import_restores_none(
    report_review_case, client, monkeypatch
):
    """The portable archive omits links, templates and schedules (and every
    receipt, label, token and password), and injected rows of them import as nothing."""
    import io
    import json
    import zipfile

    from app.export.portable import build_portable_archive, import_portable_archive
    from app.models.report import ReportTemplate
    from app.security.principal import Principal
    from app.tasks import InlineDispatcher
    from tests.quota_cases import family_owner

    c = report_review_case
    template = await _template(c, reviewed=True)
    schedule = await _schedule(c, template["id"])
    assert schedule.status_code == 201, schedule.text
    token = (await c.preview({"sections": ["records"]})).json()["review_token"]
    minted = await c.mint({"sections": ["records"], "review_token": token, "label": "Dr Archive"})
    assert minted.status_code == 201, minted.text
    secrets = [token, minted.json()["token"], minted.json()["password"], "Dr Archive"]
    async with db.SessionLocal() as session:
        owner = await family_owner(uuid.UUID(c.family))
        spool, _ = await build_portable_archive(
            session, uuid.UUID(c.family), Principal.user(str(owner))
        )
        try:
            blob = spool.read()
        finally:
            spool.close()
    tables = ("profile_share_links", "report_templates", "report_schedules")
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        names = archive.namelist()
        assert not [n for n in names if any(t in n for t in tables)], names
        for name in names:
            data = archive.read(name)
            assert not [s for s in secrets if s.encode() in data], name
        target = await Case(
            client, monkeypatch, f"import-{uuid.uuid4().hex[:8]}@example.com"
        ).setup()
        injected = io.BytesIO()
        with zipfile.ZipFile(injected, "w") as rewritten:
            for item in archive.infolist():
                rewritten.writestr(item, archive.read(item.filename))
            row = {
                "id": template["id"],
                "member_id": c.member,
                "name": "Injected",
                "sections": "records",
                "selection_policy_version": "doctor-v1",
                "template_id": template["id"],
                "recipient_email": "attacker@example.com",
                "active": True,
                "token": "0" * 64,
            }
            for table in tables:
                rewritten.writestr(f"data/{table}.json", json.dumps([row]))
    async with db.SessionLocal() as session:
        await import_portable_archive(
            session,
            uuid.UUID(target.family),
            injected.getvalue(),
            Principal.worker("portable-test"),
            dispatcher=InlineDispatcher(),
            actor_user_id=await family_owner(uuid.UUID(target.family)),
        )
        await session.commit()
    async with db.SessionLocal() as session:
        for model in (ProfileShareLink, ReportTemplate, ReportSchedule):
            assert not await session.scalar(
                select(func.count())
                .select_from(model)
                .where(model.family_id == uuid.UUID(target.family))
            ), model
