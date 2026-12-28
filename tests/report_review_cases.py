"""Report-review helpers: obtain a REAL review receipt before an ordinary mint or a template
review. Never a fake receipt and never a patched ``require_review``: every helper drives the
actual ``POST …/report-preview`` with the same scope the mint repeats."""

from __future__ import annotations

import re
from typing import Any

# Every module that mints or reviews re-exports this fixture and marks its tests with it.
from tests.test_session_enforcement_http import enforced_mode  # noqa: F401

PREVIEW_KEYS = ("hub_ref", "sections", "condition_ids", "expires_in_days", "window_days")


def preview_scope(body: dict[str, Any]) -> dict[str, Any]:
    """The part of a mint body a review covers."""
    return {k: body[k] for k in PREVIEW_KEYS if k in body}


def _preview(client, family_id, member_id, body: dict[str, Any], headers: dict[str, str]):
    return client.post(
        f"/families/{family_id}/members/{member_id}/report-preview",
        json=preview_scope(body),
        headers=headers,
    )


async def review_token(
    client, family_id: str, member_id: str, body: dict[str, Any], headers: dict[str, str]
) -> str:
    preview = await _preview(client, family_id, member_id, body, headers)
    assert preview.status_code == 200, preview.text
    return preview.json()["review_token"]


async def mint_report_link(
    client, family_id: str, member_id: str, body: dict[str, Any], headers: dict[str, str]
):
    """Preview, then mint with that receipt; returns the mint response — or the preview's own
    refusal (the same 404/409/422 a mint of that scope answers), with nothing created."""
    preview = await _preview(client, family_id, member_id, body, headers)
    if preview.status_code != 200:
        return preview
    token = preview.json()["review_token"]
    return await client.post(
        f"/families/{family_id}/members/{member_id}/report-links",
        json={**body, "review_token": token},
        headers=headers,
    )


async def reviewed_template(client, family_id: str, body: dict[str, Any], headers: dict[str, str]):
    """Create a template reviewed for exactly its person/sections/window; returns the response."""
    scope = {k: body[k] for k in ("sections", "window_days") if body.get(k) is not None}
    preview = await _preview(client, family_id, body["member_id"], scope, headers)
    if preview.status_code != 200:
        return preview
    token = preview.json()["review_token"]
    return await client.post(
        f"/families/{family_id}/report-templates",
        json={**body, "review_token": token},
        headers=headers,
    )


_REPORT_LINK_PATH = re.compile(r"/families/([^/]+)/members/([^/]+)/report-links")


async def post_link(client, path: str, body: dict[str, Any], headers: dict[str, str]):
    """POST a share-link mint at ``path``: a report-link mint is reviewed first; any other
    capability (document, collection, intake) is posted as is."""
    if match := _REPORT_LINK_PATH.fullmatch(path):
        return await mint_report_link(client, match[1], match[2], body, headers)
    return await client.post(path, json=body, headers=headers)


# --- Every selectable domain with a privacy flag, through every egress entry --

CANARY = "PRIVATE-REPORT-CANARY"
CONTROL = "PUBLIC-REPORT-CONTROL"
_PASSWORD = "correct horse battery staple"


async def _seed_record(c, private: bool, title: str, **extra: Any) -> list[bytes]:
    created = await c.client.post(
        f"/families/{c.family}/records",
        json={
            "member_id": extra.pop("member_id", c.member),
            "record_type": "condition",
            "title": title,
            "occurred_on": "2026-10-20",
            "exclude_from_processing": private,
            **extra,
        },
        headers=c.headers,
    )
    assert created.status_code == 201, created.text
    return [f"record:{created.json()['id']}".encode()]


async def _seed_hereditary(c, private: bool, title: str) -> list[bytes]:
    if not hasattr(c, "parent"):
        parent = await c.client.post(
            f"/families/{c.family}/members",
            json={
                "display_name": "Fixture Parent",
                "relationship": {"other_member_id": c.member, "relation_type": "parent"},
            },
            headers=c.headers,
        )
        assert parent.status_code == 201, parent.text
        c.parent = parent.json()["id"]
    return await _seed_record(
        c,
        private,
        title,
        member_id=c.parent,
        is_hereditary=True,
        inheritance_pattern="autosomal_dominant",
    )


async def _seed_lab(c, private: bool, title: str) -> list[bytes]:
    created = await c.client.post(
        f"/families/{c.family}/lab-panels",
        json={
            "member_id": c.member,
            "panel_type": "custom",
            "panel_name": title,
            "collected_on": "2026-10-20",
            "exclude_from_processing": private,
            "results": [{"analyte": "custom", "name": title, "value_text": "Negative"}],
        },
        headers=c.headers,
    )
    assert created.status_code == 201, created.text
    panel = created.json()
    return [
        f"labpanel:{panel['id']}".encode(),
        *(f"labresult:{r['id']}".encode() for r in panel.get("results", [])),
    ]


async def _seed_supplement(c, private: bool, title: str) -> list[bytes]:
    created = await c.client.post(
        f"/families/{c.family}/supplements",
        json={
            "member_id": c.member,
            "kind": "medication",
            "name": title,
            "frequency": "daily",
            "exclude_from_processing": private,
        },
        headers=c.headers,
    )
    assert created.status_code == 201, created.text
    return [f"supplement:{created.json()['id']}".encode()]


async def _seed_treatment(c, private: bool, title: str) -> list[bytes]:
    from tests.test_schedule import _enable_treatments_for_family

    await _enable_treatments_for_family(c.family)
    created = await c.client.post(
        f"/families/{c.family}/treatment-cycles",
        json={
            "member_id": c.member,
            "started_on": "2026-10-01",
            "cycle_length_days": 14,
            "cycles_planned": 6,
            "status": "active",
            "regimen": title,
            "exclude_from_processing": private,
        },
        headers=c.headers,
    )
    assert created.status_code == 201, created.text
    return [f"treatment_cycle:{created.json()['id']}".encode()]


async def _seed_document(c, private: bool, title: str) -> list[bytes]:
    created = await c.client.post(
        f"/families/{c.family}/documents",
        files={"file": (f"{title}.txt", b"synthetic fixture text", "text/plain")},
        data={
            "member_id": c.member,
            "document_type": "other",
            "document_date": "2026-10-20",
            "exclude_from_processing": "true" if private else "false",
        },
        headers=c.headers,
    )
    assert created.status_code == 201, created.text
    [document] = created.json()  # the upload answers with the documents it filed
    return [f"document:{document['id']}".encode()]


EGRESS_DOMAINS = {
    "records": _seed_record,
    "hereditary": _seed_hereditary,
    "labs": _seed_lab,
    "supplements": _seed_supplement,
    "treatments": _seed_treatment,
    "documents": _seed_document,
}


class ReportEgressCase:
    """One fixed private/public pair for one selectable section, created through its domain
    writer; ``read_report`` drives one real egress entry and returns the decoded ReportOut."""

    def __init__(self, client, monkeypatch, mail, section: str) -> None:
        self.client, self.monkeypatch, self.mail, self.section = client, monkeypatch, mail, section

    async def setup(self) -> ReportEgressCase:
        import uuid

        from tests.account_acceptance import valid_acceptance

        created = await self.client.post(
            "/auth/register",
            json={
                "acceptance": valid_acceptance(),
                "email": f"egress-{uuid.uuid4().hex[:10]}@example.com",
                "password": _PASSWORD,
                "display_name": "Fixture Owner",
                "family_name": "Unit",
                "country": "GB",
            },
            headers={"X-Device-Id": f"device-{uuid.uuid4().hex[:8]}"},
        )
        assert created.status_code == 201, created.text
        self.headers = {"Authorization": f"Bearer {created.json()['access_token']}"}
        me = (await self.client.get("/me", headers=self.headers)).json()
        self.family = me["units"][0]["id"]
        members = (
            await self.client.get(f"/families/{self.family}/members", headers=self.headers)
        ).json()
        self.member = next(m for m in members if m["is_self"])["id"]
        seed = EGRESS_DOMAINS[self.section]
        await seed(self, False, CONTROL)
        self.private_contexts = tuple(await seed(self, True, CANARY))
        return self

    def watch_forbidden_sources(self):
        from tests.policy_assertions import no_policy_effects

        return no_policy_effects(self.monkeypatch, forbidden_contexts=self.private_contexts)

    async def read_report(self, entry: str):
        from app.schemas import ReportOut

        scope = {"sections": [self.section], "expires_in_days": 14}
        if entry == "authenticated":
            response = await self.client.get(
                f"/families/{self.family}/members/{self.member}/report",
                params={"sections": self.section},
                headers=self.headers,
            )
            body = response.json() if response.status_code == 200 else None
        elif entry == "preview":
            response = await _preview(self.client, self.family, self.member, scope, self.headers)
            body = response.json()["report"] if response.status_code == 200 else None
        elif entry == "public":
            response = await mint_report_link(
                self.client,
                self.family,
                self.member,
                {**scope, "password_protect": False},
                self.headers,
            )
            assert response.status_code == 201, response.text
            response, body = await self._public(response.json()["url"], None)
        else:
            response, body = await self._scheduled()
        assert body is not None, response.text
        return ReportOut.model_validate(body)

    async def _public(self, url: str, password: str | None):
        from tests.capability_client import report_content
        from tests.capability_helpers import link_token

        response = await report_content(self.client, link_token(url), password=password)
        assert response.status_code == 200, response.text
        return response, response.json()

    async def _scheduled(self):
        import datetime
        import re
        import uuid

        from app import db
        from app.models.report import ReportSchedule
        from app.services.report_schedule import send_due_report_schedules
        from tests.capability_helpers import link_token
        from tests.schedule_helpers import ready_to_send, sent_report

        template = await reviewed_template(
            self.client,
            self.family,
            {"member_id": self.member, "name": "GP", "sections": [self.section]},
            self.headers,
        )
        assert template.status_code == 201, template.text
        created = await self.client.post(
            f"/families/{self.family}/report-schedules",
            json={
                "template_id": template.json()["id"],
                "recipient_email": "egress-gp@example.com",
                "cadence": "weekly",
                "shows_password": True,
            },
            headers=self.headers,
        )
        assert created.status_code == 201, created.text
        ready = await ready_to_send(self.client, self.headers, self.family, created.json()["id"])
        async with db.SessionLocal() as session:
            row = await session.get(ReportSchedule, uuid.UUID(created.json()["id"]))
            row.next_run_at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=1)
            await session.commit()
        async with db.SessionLocal() as session:
            assert await send_due_report_schedules(session) == 1
        await self.mail.flush()
        [sent] = self.mail.to("egress-gp@example.com")
        url = re.search(r"https?://\S+#\S+", sent["text"])
        assert url is not None, sent["text"]
        return created, await sent_report(self.client, link_token(url.group(0)), ready["password"])
